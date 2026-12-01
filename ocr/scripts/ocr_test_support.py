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
import shutil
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
    "OCR_MONITORING_TOKEN",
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
    "PAPERLESS_OCR_ACL_MAX_ARTIFACT_BYTES",
    "PAPERLESS_OCR_ACL_MAX_RESPONSE_BYTES",
    "PAPERLESS_OCR_ACL_MAX_RETRIES",
    "PAPERLESS_OCR_ACL_CIRCUIT_FAILURE_THRESHOLD",
    "PAPERLESS_OCR_ACL_CIRCUIT_COOLDOWN_SECONDS",
}


def write_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


def write_junit(path, cases, *, collected=None):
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
    if collected is not None:
        root.set("collected", str(collected))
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


def junit_counts(root):
    """Accept both JUnit roots without counting aggregate attributes twice."""
    if root.tag == "testsuite":
        return {key: int(root.get(key, "0")) for key in ("tests", "failures", "errors", "skipped")}
    if root.tag != "testsuites":
        raise RunnerConfigError("raiz JUnit inválida")
    totals = dict.fromkeys(("tests", "failures", "errors", "skipped"), 0)
    for child in root:
        for key, value in junit_counts(child).items():
            totals[key] += value
    return totals


def integration_plan(paperless, engine, directory):
    base = Path(paperless)
    targets = (["test_ocr_acl_e2e.py"] if engine == "mock" else
               ["test_ocr_acl_real_e2e.py", "test_ocr_acl_permissions_e2e.py"])
    targets = ["tests/integration/" + name for name in targets]
    config = "tests/integration/pytest.ini"
    # Persist the requested selection even if preflight fails before pytest.
    write_json(Path(directory) / "selection.json", {"selected_targets": targets, "pytest_config": config})
    required = [*targets, config, "tests/integration/conftest.py",
                "tests/integration/support/ocr_e2e_harness.py",
                "tests/integration/support/ocr_e2e_runtime.py",
                "src/paperless_testing/permissions.py"]
    workers = (["ocr_e2e_worker.py"] if engine == "mock" else
               ["ocr_e2e_real_worker.py", "ocr_e2e_permissions_worker.py"])
    required += ["tests/integration/support/" + name for name in workers]
    for name in required:
        if not (base / name).is_file():
            raise RunnerConfigError("arquivo obrigatório de integração ausente: " + name)


def prepare_build(ocr, paperless, run_dir, project, run_id):
    """The ACL context is an allowlist matching the current Dockerfile COPYs."""
    dockerfile = Path(paperless) / "poc/Dockerfile.paperless-ocr-poc"
    dockerfile_text = dockerfile.read_text(encoding="utf-8")
    copies = [line.split()[2:-1] for line in dockerfile_text.splitlines()
              if line.startswith("COPY --from=ocr_acl ")]
    # Accept the historical Dockerfile as well as explicit source paths. The
    # latter avoids a wildcard traversal of unrelated caches on Windows.
    supported_copies = (
        [["/pyproject.toml"], ["/src/paperless_ocr_acl/*.py"]],
        [["/pyproject.toml"], ["/src/paperless_ocr_acl/__init__.py", "/src/paperless_ocr_acl/parser.py"]],
    )
    if copies not in supported_copies:
        raise RunnerConfigError("COPY ocr_acl mudou; atualize a lista explícita do contexto ACL")
    package = Path(ocr) / "packages/paperless-ocr-acl"
    sources = [package / "pyproject.toml", *sorted((package / "src/paperless_ocr_acl").glob("*.py"))]
    if not all((package / "src/paperless_ocr_acl" / name).is_file() for name in ("__init__.py", "parser.py")):
        raise RunnerConfigError("fontes obrigatórias da ACL ausentes")
    context = Path(run_dir) / "work/acl-build-context"
    context.mkdir(parents=True, exist_ok=False)
    for source in sources:
        if not source.is_file() or source.is_symlink():
            raise RunnerConfigError("fonte ACL ausente ou link simbólico não permitido")
        target = context / source.relative_to(package)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
        if source.read_bytes() != target.read_bytes():
            raise RunnerConfigError("contexto ACL diverge do checkout atual")
    if set(path.relative_to(context) for path in context.rglob("*") if path.is_file()) != {
        source.relative_to(package) for source in sources
    }:
        raise RunnerConfigError("contexto ACL contém arquivos inesperados")
    # Keep the neighboring checkout read-only. Older Paperless Dockerfiles copy
    # two modules explicitly, so derive a runner-local recipe with every package
    # module in the already verified allowlist. All other instructions survive.
    module_sources = ["/" + source.relative_to(package).as_posix()
                      for source in sources if source.suffix == ".py"]
    generated_lines = []
    for line in dockerfile_text.splitlines():
        if line.startswith("COPY --from=ocr_acl /src/paperless_ocr_acl/"):
            line = "COPY --from=ocr_acl " + " ".join(module_sources) + " " + line.split()[-1]
        generated_lines.append(line)
    generated_dockerfile = Path(run_dir) / "work/Dockerfile.paperless-ocr-acl"
    generated_dockerfile.write_text("\n".join(generated_lines) + "\n", encoding="utf-8")
    write_json(Path(run_dir) / "work/compose.runner.json", {"services": {
        "ocr-mock": {"image": f"{project}-ocr:{run_id}"},
        "paperless": {"image": f"{project}-paperless:{run_id}",
                      "build": {"dockerfile": generated_dockerfile.resolve().as_posix(),
                                "additional_contexts": {"ocr_acl": context.resolve().as_posix()}}},
    }})


def acl_prerequisites(engine):
    # Run inside uv's frozen Paperless environment, never install OS packages here.
    try:
        import magic
        magic.from_buffer(b"OCR prerequisite", mime=True)
    except (ImportError, OSError):
        raise RunnerConfigError("pré-requisito ACL: python-magic/libmagic indisponível") from None
    if engine == "tesseract":
        tools = ("ocrmypdf", "tesseract", "pdftotext", "pdfinfo", "gs", "convert")
        missing = [name for name in tools if shutil.which(name) is None]
        if missing:
            raise RunnerConfigError("pré-requisitos ACL/Tesseract ausentes: " + ", ".join(missing))
        result = subprocess.run(["tesseract", "--list-langs"], capture_output=True, text=True, check=False, timeout=30)
        if result.returncode or not {"eng", "por"} <= {line.strip() for line in result.stdout.splitlines()}:
            raise RunnerConfigError("pré-requisito ACL/Tesseract: idiomas eng e por obrigatórios")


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


def compose_check(engine, project, namespace="", images_file=None):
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
    if images_file:
        images = {name: definition["image"] for name, definition in services.items() if "image" in definition}
        base = services.get("paperless", {}).get("build", {}).get("args", {}).get("PAPERLESS_BASE_IMAGE")
        if base:
            images["paperless_base"] = base
        write_json(images_file, images)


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
    suite = unittest.TestSuite()
    for pattern in (
            "test_corpus.py", "test_http_contract.py", "test_server.py",
            "test_engine.py", "test_lifecycle.py", "test_process.py",
            "test_limits.py", "test_storage.py", "test_observability.py",
        ):
        selected_suite = loader.discover("/tests", pattern=pattern)
        if not selected_suite.countTestCases():
            raise RunnerConfigError("alvo obrigatório sem testes: " + pattern)
        suite.addTests(selected_suite)
    if engine == "tesseract":
        real_suite = loader.discover("/tests", pattern="test_engine_real.py")
        if not real_suite.countTestCases():
            raise RunnerConfigError("alvo obrigatório sem testes: test_engine_real.py")
        suite.addTests(real_suite)

        class RecognitionProof(unittest.TestCase):
            def test_existing_rasterized_document_proof(self):
                with tempfile.TemporaryDirectory(prefix="test-recognition-") as directory:
                    result = subprocess.run(
                        [sys.executable, "/tools/ocr-arquivo.py", "ignored", str(Path(directory) / "output")],
                        env={**os.environ, "OCR_PROVA": "1", "TMPDIR": directory,
                             "OCR_MOCK_DATA_DIR": str(Path(directory) / "data")},
                        timeout=45,
                        check=False,
                    )
                self.assertEqual(result.returncode, 0, "real recognition proof failed")

        suite.addTest(RecognitionProof("test_existing_rasterized_document_proof"))
    ReportResult.cases = []
    result = unittest.TextTestRunner(verbosity=2, resultclass=ReportResult).run(suite)
    write_junit(report, result.cases)
    return int(
        not result.wasSuccessful() or not result.testsRun or (engine == "tesseract" and bool(result.skipped))
    )


# Carregado explicitamente por -p ocr_test_support, sem depender de outro teste.
_pytest_cases = {}


def pytest_addoption(parser):
    parser.addoption(
        "--ocr-junit", help="Relatório controlado, sem logs ou valores de parâmetros"
    )
    parser.addoption("--ocr-required-target", action="append", default=[])
    parser.addoption("--ocr-no-skips", action="store_true", default=False)


def pytest_configure(config):
    _pytest_cases.clear()


def pytest_runtest_logreport(report):
    name = Path(report.nodeid.split("::")[0]).name + "." + report.nodeid.split("::")[-1]
    previous = _pytest_cases.get(report.nodeid, (name, "passed", 0))
    status = previous[1]
    if report.failed:
        status = "failure" if report.when == "call" else "error"
    elif report.skipped and status == "passed":
        status = "skipped"
    _pytest_cases[report.nodeid] = (name, status, previous[2] + report.duration)


def pytest_collectreport(report):
    if report.failed:
        _pytest_cases[report.nodeid] = (Path(report.nodeid).name + ".collection", "error", 0)


def pytest_sessionfinish(session, exitstatus):
    targets = session.config.getoption("--ocr-required-target")
    observed = {Path(item.path).name for item in session.items}
    if (set(targets) - observed or
            (session.config.getoption("--ocr-no-skips") and any(c[1] == "skipped" for c in _pytest_cases.values()))):
        if not exitstatus:
            session.exitstatus = 1
    path = session.config.getoption("--ocr-junit")
    if path:
        cases = list(_pytest_cases.values())
        write_junit(path, cases, collected=session.testscollected)


def summary(args):
    report = Path(args.directory) / "junit.xml"
    counts = None
    collected = executed = 0
    target_results = []
    selection = Path(args.directory) / "selection.json"
    selected = json.loads(selection.read_text(encoding="utf-8")) if selection.is_file() else {}
    if report.is_file():
        root = ET.parse(report).getroot()
        counts = junit_counts(root)
        collected = int(root.get("collected", str(counts["tests"])))
        executed = sum(not c.get("name", "").endswith(".collection") for c in root.iter("testcase"))
        # Other producers may supply only aggregate attributes.
        if not list(root.iter("testcase")) and collected:
            executed = counts["tests"]
        for target in selected.get("selected_targets", []):
            cases = [case for case in root.iter("testcase") if Path(target).name + "." in case.get("name", "")]
            target_results.append({"target": target, "tests": len(cases), **{
                key: sum(case.find(tag) is not None for case in cases)
                for key, tag in (("failures", "failure"), ("errors", "error"), ("skipped", "skipped"))
            }})
    report_problem = (
        counts is None or collected == 0 or counts["failures"] or counts["errors"]
        or (args.engine == "tesseract" and counts["skipped"])
    )
    invalid_success = args.status == 0 and report_problem
    status = 2 if invalid_success else args.status
    images = dict(item.split("=", 1) for item in args.image)
    override = Path(args.directory).parent / "work/compose.runner.json"
    if args.suite == "integration" and override.is_file():
        images.update({name: value["image"] for name, value in
                       json.loads(override.read_text(encoding="utf-8"))["services"].items()})
    image_report = Path(args.directory).parent / "work/images.json"
    if args.suite == "integration" and image_report.is_file():
        images.update(json.loads(image_report.read_text(encoding="utf-8")))
    write_json(
        Path(args.directory) / "summary.json",
        {
            "suite": args.suite,
            "engine": args.engine,
            "controlled_server_engine": (
                ("mock+tesseract" if args.engine == "tesseract" else "mock")
                if args.suite == "acl" else None
            ),
            "exit_code": status,
            "stage": "test-reports" if args.stage == "completed" and report_problem else args.stage,
            "cleanup_exit_code": None if args.cleanup_status == "not-requested" else int(args.cleanup_status),
            "test_process_invoked": args.tests_started == "true",
            "pytest_invoked": args.suite != "contract" and args.tests_started == "true",
            "collected": collected,
            "tests_executed": executed,
            "target_results": target_results,
            **selected,
            "duration_seconds": args.duration,
            "ocr_commit": args.ocr_commit,
            "paperless_commit": args.paperless_commit,
            "ocr_dirty": args.ocr_dirty == "true",
            "paperless_dirty": None if args.paperless_dirty == "unavailable" else args.paperless_dirty == "true",
            "project": args.project,
            "namespace": args.namespace,
            "counts": counts,
            "images": images,
        },
    )
    if invalid_success:
        raise RunnerConfigError("sucesso sem testes obrigatórios aprovados ou sem relatório válido")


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
    cmd.add_argument("images_file", nargs="?")
    cmd = commands.add_parser("contract")
    cmd.add_argument("report")
    cmd.add_argument("engine", choices=("mock", "tesseract"))
    cmd = commands.add_parser("integration-plan")
    cmd.add_argument("paperless")
    cmd.add_argument("engine", choices=("mock", "tesseract"))
    cmd.add_argument("directory")
    cmd = commands.add_parser("prepare-build")
    for name in ("ocr", "paperless", "run_dir", "project", "run_id"):
        cmd.add_argument(name)
    cmd = commands.add_parser("acl-prerequisites")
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
    cmd.add_argument("--stage", default="unknown")
    cmd.add_argument("--cleanup-status", default="not-requested")
    cmd.add_argument("--tests-started", default="false")
    cmd.add_argument("--ocr-dirty", default="false")
    cmd.add_argument("--paperless-dirty", default="unavailable")
    cmd.add_argument("--image", action="append", default=[])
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
            compose_check(args.engine, args.project, args.namespace, args.images_file)
        elif args.command == "contract":
            return run_contract(args.report, args.engine)
        elif args.command == "summary":
            summary(args)
        elif args.command == "integration-plan":
            integration_plan(args.paperless, args.engine, args.directory)
        elif args.command == "prepare-build":
            prepare_build(args.ocr, args.paperless, args.run_dir, args.project, args.run_id)
        elif args.command == "acl-prerequisites":
            acl_prerequisites(args.engine)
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
