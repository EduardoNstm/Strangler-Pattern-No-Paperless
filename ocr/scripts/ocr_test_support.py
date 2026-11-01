"""Infraestrutura de testes: dotenv seguro e relatórios sem dados dos documentos.

Não persiste logs, stdout/stderr, parâmetros de testes ou mensagens de exceção.
Os detalhes continuam disponíveis apenas no console da execução.
"""

from __future__ import annotations

import argparse
import importlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path


class RunnerConfigError(ValueError):
    """Mensagem controlada, sem conteúdo de configuração."""


# Não permitir que dotenv sobrescreva caminhos/variáveis internos dos runners.
CONFIG_KEYS = {
    "OCR_ENGINE",
    "OCR_ENGINE_LANGUAGE",
    "OCR_ENGINE_TIMEOUT_SECONDS",
    "OCR_IDIOMA",
    "OCR_IMAGE",
    "OCR_REPORTS_DIR",
    "OCR_UV_CACHE_DIR",
    "OCR_COMPOSE_WAIT_SECONDS",
    "OCR_MOCK_DEV_TOKEN",
    "OCR_MOCK_MAX_DOCUMENT_BYTES",
    "OCR_MOCK_RETENTION_SECONDS",
    "OCR_TMPFS_SIZE",
    "PAPERLESS_REPO",
    "PAPERLESS_TIME_ZONE",
    "PAPERLESS_OCR_POC_PROJECT_NAME",
    "PAPERLESS_OCR_POC_VOLUME_NAMESPACE",
    "PAPERLESS_OCR_POC_HOST_PORT",
    "PAPERLESS_OCR_POC_URL",
    "PAPERLESS_OCR_POC_BASE_IMAGE",
    "PAPERLESS_OCR_POC_DB_PASSWORD",
    "PAPERLESS_OCR_POC_SECRET_KEY",
    "PAPERLESS_OCR_POC_MAX_DOCUMENT_BYTES",
    "PAPERLESS_OCR_ACL_ENABLED",
    "PAPERLESS_OCR_ACL_ENDPOINT",
    "PAPERLESS_OCR_ACL_API_TOKEN",
    "PAPERLESS_OCR_ACL_TIMEOUT_SECONDS",
    "PAPERLESS_OCR_ACL_REQUEST_TIMEOUT_SECONDS",
    "PAPERLESS_OCR_ACL_MAX_DOCUMENT_BYTES",
    "PAPERLESS_OCR_ACL_MAX_RETRIES",
}


def write_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


def write_junit(path, cases):
    counts = {
        status: sum(c[1] == status for c in cases)
        for status in ("failure", "error", "skipped")
    }
    root = ET.Element(
        "testsuite",
        name="ocr",
        tests=str(len(cases)),
        failures=str(counts["failure"]),
        errors=str(counts["error"]),
        skipped=str(counts["skipped"]),
        time=f"{sum(c[2] for c in cases):.3f}",
    )
    for index, (name, status, duration) in enumerate(cases, 1):
        # Parâmetros podem conter tokens/documentos. Só o nome da função é público.
        name = re.sub(r"[^A-Za-z0-9_.-]", "_", name.split("[")[0])[:160]
        node = ET.SubElement(
            root,
            "testcase",
            classname="ocr",
            name=f"{index}.{name}",
            time=f"{duration:.3f}",
        )
        if status in ("failure", "error", "skipped"):
            ET.SubElement(
                node,
                status,
                message="See execution console; details omitted from artifacts.",
            )
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    ET.ElementTree(root).write(target, encoding="utf-8", xml_declaration=True)


def dotenv(path):
    values = dict(os.environ)
    exported = {}
    for line in Path(path).read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        match = re.fullmatch(r"(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)", line)
        if not match:
            raise ValueError("invalid dotenv assignment")
        name, value = match.groups()
        if name not in CONFIG_KEYS:
            continue
        quote = value[:1]
        if quote in ("'", '"'):
            quoted = re.fullmatch(r"(['\"])(.*?)\1\s*(?:#.*)?", value)
            if not quoted:
                raise ValueError("invalid quoted value")
            value = quoted[2]
        else:
            value = re.split(r"\s+#", value, maxsplit=1)[0].rstrip()
        if quote != "'":

            def expand(match):
                key, operator, default = match.groups()
                if operator == ":-":
                    return values.get(key) or (default or "")
                return values.get(key, default or "")

            value = re.sub(
                r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?:(:-|-)([^}]*))?\}", expand, value
            )
        if "\x00" in value:
            raise ValueError("invalid NUL")
        if name not in os.environ:
            exported[name] = values[name] = value
    for name, value in exported.items():
        sys.stdout.buffer.write(name.encode() + b"\0" + value.encode() + b"\0")


def compose_check(engine, project, namespace=""):
    try:
        # Docker emite JSON UTF-8 mesmo quando o Python nativo usa CP1252.
        config = json.load(sys.stdin.buffer)
    except (ValueError, OSError):
        raise RunnerConfigError(
            "Compose inválido; confira variáveis obrigatórias e suporte a additional_contexts."
        ) from None
    if config.get("name") != project:
        raise RunnerConfigError("projeto Compose divergente")
    services = config["services"]
    observed = services["ocr-mock"]["build"]["args"]["OCR_ENGINE"]
    if observed not in ("mock", "tesseract") or (engine and engine != observed):
        raise RunnerConfigError("motor Compose divergente ou inválido")
    for service in services.values():
        build = service.get("build")
        if not build:
            continue
        context = Path(build["context"])
        if (
            not context.is_dir()
            or not (context / build.get("dockerfile", "Dockerfile")).is_file()
        ):
            raise RunnerConfigError("contexto/Dockerfile Compose ausente")
        additional = build.get("additional_contexts", {})
        if isinstance(additional, list):
            additional = dict(item.split("=", 1) for item in additional)
        for path in additional.values():
            if not Path(path).is_dir():
                raise RunnerConfigError("additional_contexts ausente")
    if namespace:
        if not {"paperless", "ocr-mock", "db", "broker"} <= services.keys():
            raise RunnerConfigError("serviços do Compose integrado ausentes")
        for volume in config.get("volumes", {}).values():
            if not volume["name"].startswith(namespace + "-") or volume.get("external"):
                raise RunnerConfigError("volume fora do namespace selecionado")
            print(volume["name"])
        ports = services["paperless"].get("ports", [])
        if (
            len(ports) != 1
            or not str(ports[0].get("published", "")).isdigit()
            or not 0 <= int(ports[0]["published"]) <= 65535
            or ports[0].get("host_ip") != "127.0.0.1"
        ):
            raise RunnerConfigError(
                "integração exige publicação de uma porta válida em loopback"
            )
    else:
        print(observed)


class ReportResult(unittest.TextTestResult):
    def startTest(self, test):
        self.started = time.monotonic()
        self.status = "passed"
        super().startTest(test)

    def addFailure(self, test, err):
        self.status = "failure"
        super().addFailure(test, err)

    def addError(self, test, err):
        self.status = "error"
        super().addError(test, err)

    def addSkip(self, test, reason):
        self.status = "skipped"
        super().addSkip(test, reason)

    def addSubTest(self, test, subtest, err):
        if err is not None:
            self.status = "failure"
        super().addSubTest(test, subtest, err)

    def stopTest(self, test):
        self.cases.append((test.id(), self.status, time.monotonic() - self.started))
        super().stopTest(test)


def run_contract(report, engine):
    sys.path.insert(0, "/app")
    selected = importlib.import_module("engine")
    if selected.ENGINE != engine:
        raise RunnerConfigError("imagem com motor divergente")
    loader = unittest.TestLoader()
    suite = unittest.TestSuite(
        loader.discover("/tests", pattern=pattern)
        for pattern in (
            "test_corpus.py", "test_http_contract.py", "test_server.py",
            "test_engine.py", "test_lifecycle.py", "test_process.py",
        )
    )
    if engine == "tesseract":
        suite.addTests(loader.discover("/tests", pattern="test_engine_real.py"))

        class RecognitionProof(unittest.TestCase):
            def test_existing_rasterized_document_proof(self):
                with tempfile.TemporaryDirectory(prefix="test-recognition-") as directory:
                    result = subprocess.run(
                        [sys.executable, "/tools/ocr-arquivo.py", "ignored", str(Path(directory) / "output")],
                        env={**os.environ, "OCR_PROVA": "1", "TMPDIR": directory},
                        timeout=45,
                        check=False,
                    )
                self.assertEqual(result.returncode, 0, "real recognition proof failed")

        suite.addTest(RecognitionProof("test_existing_rasterized_document_proof"))
    ReportResult.cases = []
    result = unittest.TextTestRunner(verbosity=2, resultclass=ReportResult).run(suite)
    if engine == "tesseract" and result.skipped:
        result.cases.append(("real_recognition_must_not_skip", "failure", 0))
    write_junit(report, result.cases)
    return int(
        not result.wasSuccessful() or (engine == "tesseract" and bool(result.skipped))
    )


# Carregado explicitamente por -p ocr_test_support, sem depender de outro teste.
_pytest_cases = {}


def pytest_addoption(parser):
    parser.addoption(
        "--ocr-junit", help="Relatório controlado, sem logs ou valores de parâmetros"
    )


def pytest_configure(config):
    _pytest_cases.clear()


def pytest_runtest_logreport(report):
    name = report.nodeid.split("::")[-1]
    previous = _pytest_cases.get(report.nodeid, (name, "passed", 0))
    status = previous[1]
    if report.failed:
        status = "failure" if report.when == "call" else "error"
    elif report.skipped and status == "passed":
        status = "skipped"
    _pytest_cases[report.nodeid] = (name, status, previous[2] + report.duration)


def pytest_collectreport(report):
    if report.failed:
        _pytest_cases[report.nodeid] = ("collection", "error", 0)


def pytest_sessionfinish(session, exitstatus):
    path = session.config.getoption("--ocr-junit")
    if path:
        cases = list(_pytest_cases.values())
        if exitstatus and not any(c[1] in ("failure", "error") for c in cases):
            cases.append(("pytest_exit", "error", 0))
        write_junit(path, cases)


def summary(args):
    report = Path(args.directory) / "junit.xml"
    counts = None
    if report.is_file():
        root = ET.parse(report).getroot()
        counts = {
            name: int(root.get(name, "0"))
            for name in ("tests", "failures", "errors", "skipped")
        }
    write_json(
        Path(args.directory) / "summary.json",
        {
            "suite": args.suite,
            "engine": args.engine,
            "controlled_server_engine": (
                ("mock+tesseract" if args.engine == "tesseract" else "mock")
                if args.suite == "acl" else None
            ),
            "exit_code": args.status,
            "duration_seconds": args.duration,
            "ocr_commit": args.ocr_commit,
            "paperless_commit": args.paperless_commit,
            "project": args.project,
            "namespace": args.namespace,
            "counts": counts,
        },
    )


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    cmd = commands.add_parser("dotenv")
    cmd.add_argument("path")
    cmd = commands.add_parser("compose-version")
    cmd.add_argument("version")
    cmd = commands.add_parser("compose-check")
    cmd.add_argument("engine")
    cmd.add_argument("project")
    cmd.add_argument("namespace", nargs="?", default="")
    cmd = commands.add_parser("contract")
    cmd.add_argument("report")
    cmd.add_argument("engine", choices=("mock", "tesseract"))
    cmd = commands.add_parser("summary")
    for name in (
        "directory",
        "suite",
        "engine",
        "ocr_commit",
        "paperless_commit",
        "project",
        "namespace",
    ):
        cmd.add_argument("--" + name.replace("_", "-"), required=True)
    cmd.add_argument("--status", type=int, required=True)
    cmd.add_argument("--duration", type=int, required=True)
    args = parser.parse_args()
    try:
        if args.command == "dotenv":
            dotenv(args.path)
        elif args.command == "compose-version":
            match = re.match(r"v?(\d+)\.(\d+)\.(\d+)", args.version)
            if not match or tuple(map(int, match.groups())) < (2, 24, 0):
                raise RunnerConfigError(
                    "Docker Compose >= 2.24 é necessário (additional_contexts e --wait)."
                )
        elif args.command == "compose-check":
            compose_check(args.engine, args.project, args.namespace)
        elif args.command == "contract":
            return run_contract(args.report, args.engine)
        elif args.command == "summary":
            summary(args)
    except RunnerConfigError as error:
        print("[FAIL] " + str(error), file=sys.stderr)
        return 2
    except (ValueError, KeyError, OSError, ET.ParseError):
        # Não incluir conteúdo de configuração ou exceções em artifacts/erros.
        print(
            "[FAIL] configuração/relatório inválido ou recurso ausente ("
            + args.command
            + ").",
            file=sys.stderr,
        )
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
