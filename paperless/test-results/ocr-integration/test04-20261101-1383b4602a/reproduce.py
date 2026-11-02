"""Reproduce TEST-04 in disposable Compose projects; never reads personal dotenv.

Usage: python <this-file> validate; then perform optional UI smoke; then finish.
Secrets exist only in tmp/<run-id>/private.json and are removed by finish.
Requires Docker, host pytest, and the existing local test-dependency image.
No product fixes, no changes in OCR checkout, no removal of volumes.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import time
import uuid
import xml.etree.ElementTree as ET
import pytest

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
OCR = ROOT.parent / "ocr"
RUN = HERE.name
WORK = ROOT / "tmp" / RUN
PRIVATE = WORK / "private.json"
COMPOSE = ROOT / "docker/compose/docker-compose.ocr-poc-integration.yml"
SUMMARY = HERE / "summary.json"
SECRETS = []
DATA = {}


def save():
    SUMMARY.write_text(json.dumps(DATA, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def redact(value):
    for secret in SECRETS:
        value = value.replace(secret, "[REDACTED]")
    return value


def command(args, *, env=None, source=None, timeout=300):
    return subprocess.run([str(a) for a in args], cwd=ROOT, env=env,
                          input=source, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=timeout)


def checked(args, **kwargs):
    response = command(args, **kwargs)
    if response.returncode:
        raise RuntimeError("Command failed: " + str(args[0:3]) + "\n" + redact(response.stderr[-3000:]))
    return response.stdout.strip()


def git(repo, *args):
    return checked(["git", "-c", "safe.directory=" + repo.as_posix(), "-C", repo, *args])


def stage(name, action):
    started = time.monotonic()
    print("START " + name, flush=True)
    previous = DATA.get("stages", {}).get(name)
    if previous:
        DATA.setdefault("stage_attempts", {}).setdefault(name, []).append(previous)
    try:
        details = action() or {}
        item = {"status": "aprovado", **details}
    except (Exception, pytest.fail.Exception) as exc:
        item = {"status": "reprovado", "error": redact(str(exc))[:4000]}
    item["duration_seconds"] = round(time.monotonic() - started, 3)
    DATA.setdefault("stages", {})[name] = item
    save()
    print("END " + name + " " + item["status"], flush=True)
    return item["status"] == "aprovado"


def compose(engine, *args, timeout=300, source=None, extra_env=None):
    state = json.loads(PRIVATE.read_text(encoding="utf-8"))
    env = {**os.environ, **state["common"], **state[engine], **(extra_env or {})}
    return command(["docker", "compose", "--env-file", os.devnull,
                    "--project-name", env["PAPERLESS_OCR_POC_PROJECT_NAME"],
                    "-f", COMPOSE, "-f", WORK / (engine + ".json"), *args],
                   env=env, timeout=timeout, source=source)


def compose_checked(engine, *args, **kwargs):
    response = compose(engine, *args, **kwargs)
    if response.returncode:
        raise RuntimeError(redact(response.stderr[-3000:]) or "Compose command failed")
    return response.stdout.strip()


def junit_report(path):
    root = ET.parse(path).getroot()
    cases = list(root.iter("testcase"))
    return {"tests": len(cases),
            "failures": sum(case.find("failure") is not None for case in cases),
            "errors": sum(case.find("error") is not None for case in cases),
            "skipped": sum(case.find("skipped") is not None for case in cases),
            "duration_seconds": round(sum(float(c.get("time", 0)) for c in cases), 3)}


def synthetic_junit(name, status, duration, message=""):
    suite = ET.Element("testsuite", name=name, tests="1", failures=str(int(status == "reprovado")),
                       skipped=str(int(status.startswith("não executado"))), time=str(duration))
    case = ET.SubElement(suite, "testcase", name=name, classname="test04.manual_harness", time=str(duration))
    if status == "reprovado":
        ET.SubElement(case, "failure", message=message)
    elif status.startswith("não executado"):
        ET.SubElement(case, "skipped", message=message)
    ET.ElementTree(suite).write(HERE / (name + "-junit.xml"), encoding="utf-8", xml_declaration=True)


def identify():
    WORK.mkdir(parents=True, exist_ok=True)
    common = {"OCR_REPO": str(OCR), "OCR_ENGINE_LANGUAGE": "por+eng",
              "PAPERLESS_OCR_POC_DB_PASSWORD": secrets.token_urlsafe(32),
              "PAPERLESS_OCR_POC_SECRET_KEY": secrets.token_urlsafe(48),
              "OCR_MOCK_DEV_TOKEN": secrets.token_urlsafe(32),
              "OCR_E2E_TIMEOUT_SECONDS": "360", "PYTHONDONTWRITEBYTECODE": "1"}
    SECRETS.extend(common[k] for k in ("PAPERLESS_OCR_POC_DB_PASSWORD", "PAPERLESS_OCR_POC_SECRET_KEY", "OCR_MOCK_DEV_TOKEN"))
    state = {"common": common}
    for engine in ("mock", "tesseract"):
        project = "paperless-ocr-" + RUN + "-" + engine
        state[engine] = {"PAPERLESS_OCR_POC_PROJECT_NAME": project,
                         "PAPERLESS_OCR_POC_VOLUME_NAMESPACE": project + "-v2",
                         "PAPERLESS_OCR_POC_HOST_PORT": "0",
                         "PAPERLESS_OCR_POC_URL": "http://127.0.0.1",
                         "OCR_ENGINE": engine}
        override = {"services": {
            "paperless": {"image": RUN + "-paperless:current"},
            "ocr-mock": {"image": RUN + "-ocr:" + engine}}}
        (WORK / (engine + ".json")).write_text(json.dumps(override), encoding="utf-8")
    PRIVATE.write_text(json.dumps(state), encoding="utf-8")
    version = json.loads(checked(["docker", "version", "--format", "{{json .}}" ]))
    DATA.update({"run_id": RUN, "started_at": dt.datetime.now(dt.timezone.utc).isoformat(),
                 "overall_status": "incompleto", "stages": {},
                 "identification": {
                     "paperless_commit": git(ROOT, "rev-parse", "HEAD"),
                     "ocr_commit": git(OCR, "rev-parse", "HEAD"),
                     "paperless_local_changes": git(ROOT, "status", "--porcelain").splitlines(),
                     "ocr_local_changes": git(OCR, "status", "--porcelain").splitlines(),
                     "docker_client": version["Client"]["Version"],
                     "docker_server": version["Server"]["Version"],
                     "compose": checked(["docker", "compose", "version", "--short"]),
                     "projects": {engine: {k: v for k, v in values.items() if k != "OCR_ENGINE"}
                                  for engine, values in state.items() if engine != "common"}}})
    # Hash dirty source too: a commit alone does not identify this candidate.
    manifests = {}
    for name, base, relative_paths in (
        ("paperless", ROOT, ["src", "tests/integration", "scripts", "poc/Dockerfile.paperless-ocr-poc",
                             "docker/compose/docker-compose.ocr-poc-integration.yml"]),
        ("ocr", OCR, ["packages/paperless-ocr-acl/src", "services/ocr-mock/server.py",
                      "services/ocr-mock/engine.py", "services/ocr-mock/openapi.json",
                      "services/ocr-mock/Dockerfile", "scripts/test-ocr.sh", "scripts/ocr_test_support.py"]),
    ):
        manifest = {}
        for relative in relative_paths:
            path = base / relative
            for file in sorted(path.rglob("*.py")) if path.is_dir() else [path]:
                if file.is_file() and not any(part.startswith(".") or part == "__pycache__" for part in file.relative_to(base).parts):
                    manifest[file.relative_to(base).as_posix()] = hashlib.sha256(file.read_bytes()).hexdigest()
        manifests[name] = manifest
    (HERE / "source-sha256.json").write_text(json.dumps(manifests, indent=2), encoding="utf-8")
    save()


def build():
    acl = WORK / "acl-context"
    (acl / "src/paperless_ocr_acl").mkdir(parents=True, exist_ok=True)
    package = OCR / "packages/paperless-ocr-acl"
    shutil.copy2(package / "pyproject.toml", acl / "pyproject.toml")
    for file in (package / "src/paperless_ocr_acl").glob("*.py"):
        shutil.copy2(file, acl / "src/paperless_ocr_acl" / file.name)
    ocr = WORK / "ocr-context"
    ocr.mkdir(exist_ok=True)
    for name in ("Dockerfile", "server.py", "engine.py", "openapi.json"):
        shutil.copy2(OCR / "services/ocr-mock" / name, ocr / name)
    response = command(["docker", "build", "--build-context", "ocr_acl=" + str(acl),
                        "-f", ROOT / "poc/Dockerfile.paperless-ocr-poc",
                        "-t", RUN + "-paperless:current", ROOT], timeout=1200)
    (HERE / "build-paperless.log").write_text(redact(response.stdout + response.stderr), encoding="utf-8")
    if response.returncode:
        raise RuntimeError("Paperless build failed; see build-paperless.log")
    for engine in ("mock", "tesseract"):
        response = command(["docker", "build", "--build-arg", "OCR_ENGINE=" + engine,
                            "-t", RUN + "-ocr:" + engine, ocr], timeout=1200)
        (HERE / ("build-" + engine + ".log")).write_text(redact(response.stdout + response.stderr), encoding="utf-8")
        if response.returncode:
            raise RuntimeError(engine + " build failed")
    return {"source": "current checkout incl. dirty files; exact repository Dockerfiles; staged ACL/OCR contexts"}


def focused():
    reports = HERE / "focused"
    if (reports / "junit.xml").exists():
        destination = HERE / ("focused-attempt-" + str(len(DATA.get("stage_attempts", {}).get("focused", []))))
        assert reports.resolve().is_relative_to(ROOT.resolve()) and destination.resolve().is_relative_to(ROOT.resolve())
        reports.rename(destination)
    reports.mkdir(exist_ok=True)
    tests = ["src/paperless/tests/test_registry.py", "src/documents/tests/test_parsers.py",
             "src/documents/tests/test_consumer.py::TestConsumerRemoteOCR",
             "src/documents/tests/test_consumer.py::TestConsumerACL",
             "src/paperless/tests/test_ocr_config.py", "src/paperless/tests/test_remote_ocr_config.py",
             "src/documents/tests/test_ocr_permissions.py", "scripts/tests"]
    # Current source/ACL are mounted read-only; the cached image supplies only test dependencies.
    env = {"PYTHONPATH": "/ocr/scripts:/ocr/packages/paperless-ocr-acl/src:/paperless/src",
           "PYTHONDONTWRITEBYTECODE": "1", "PAPERLESS_SECRET_KEY": "test04-disposable",
           "PAPERLESS_DBENGINE": "sqlite", "PAPERLESS_DB_OPTIONS": "",
           "PAPERLESS_DISABLE_DBHANDLER": "true", "PAPERLESS_CONFIGURATION_PATH": "/tmp/test04.conf",
           "PAPERLESS_DATA_DIR": "/tmp/test04/data", "PAPERLESS_MEDIA_ROOT": "/tmp/test04/media",
           "PAPERLESS_CONSUMPTION_DIR": "/tmp/test04/consume", "PAPERLESS_SCRATCH_DIR": "/tmp/test04/scratch",
           "PAPERLESS_LOGGING_DIR": "/tmp/test04/log",
           "PAPERLESS_CACHE_BACKEND": "django.core.cache.backends.locmem.LocMemCache",
           "PAPERLESS_CHANNELS_BACKEND": "channels.layers.InMemoryChannelLayer"}
    bootstrap = "import pathlib,runpy,sys; [pathlib.Path(p).mkdir(parents=True,exist_ok=True) for p in ['/tmp/test04/data','/tmp/test04/media','/tmp/test04/consume','/tmp/test04/scratch','/tmp/test04/log']];pathlib.Path('/tmp/test04.conf').touch();sys.argv=['pytest',*sys.argv[1:]];runpy.run_module('pytest',run_name='__main__')"
    args = ["docker", "run", "--rm", "--network", "none", "--entrypoint", "python3", "--tmpfs", "/paperless/tmp:rw",
            "--mount", f"type=bind,src={ROOT},dst=/paperless,readonly",
            "--mount", f"type=bind,src={OCR},dst=/ocr,readonly",
            "--mount", f"type=bind,src={reports},dst=/reports", "-w", "/paperless"]
    for k, v in env.items():
        args += ["-e", k + "=" + v]
    args += ["paperless-test03-tests:local", "-c", bootstrap, "-c", "scripts/ocr-focused-pytest.ini",
             "-p", "ocr_test_support", "--ocr-junit", "/reports/junit.xml",
             "-p", "no:cacheprovider", "--tb=short", "--color=no", "-v", *tests]
    started = time.monotonic()
    response = command(args, timeout=900)
    (reports / "console.log").write_text(redact(response.stdout + response.stderr), encoding="utf-8")
    counts = junit_report(reports / "junit.xml") if (reports / "junit.xml").exists() else {}
    DATA["focused_results"] = {"exit_code": response.returncode, "wall_seconds": round(time.monotonic()-started, 3), **counts}
    if response.returncode:
        raise RuntimeError("Focused suite failed; see focused/console.log")
    return DATA["focused_results"]


def start(engine):
    state = json.loads(PRIVATE.read_text(encoding="utf-8"))
    project = state[engine]["PAPERLESS_OCR_POC_PROJECT_NAME"]
    namespace = state[engine]["PAPERLESS_OCR_POC_VOLUME_NAMESPACE"]
    for suffix in ("db", "data", "media", "export", "consume"):
        name = namespace + "-" + suffix
        if checked(["docker", "volume", "ls", "--filter", "name=^" + name + "$", "--format", "{{.Name}}"]):
            raise RuntimeError("New namespace unexpectedly exists: " + name)
    compose_checked(engine, "up", "-d", "--no-build", "--pull", "never", "--wait", "--wait-timeout", "300", timeout=330)
    address = compose_checked(engine, "port", "paperless", "8000")
    if not address.startswith("127.0.0.1:"):
        raise RuntimeError("Unexpected published address")
    state[engine]["PAPERLESS_OCR_POC_HOST_PORT"] = address.split(":")[-1]
    state[engine]["PAPERLESS_OCR_POC_URL"] = "http://" + address
    PRIVATE.write_text(json.dumps(state), encoding="utf-8")
    compose_checked(engine, "up", "-d", "--no-deps", "--wait", "--wait-timeout", "180", "paperless", timeout=210)
    DATA["identification"]["projects"][engine].update({"url": "http://" + address})
    return observe(engine)


def observe(engine):
    source = '''import json,os,sys
sys.path.insert(0,"/usr/src/paperless/src")
os.environ.setdefault("DJANGO_SETTINGS_MODULE","paperless.settings")
import django; django.setup()
from paperless.models import ApplicationConfiguration
from paperless.config import OcrConfig, RemoteOCRConfig
from paperless_ocr_acl.parser import OCRACLConfig
from importlib.metadata import version
row=ApplicationConfiguration.objects.first()
assert row is not None
c,r,a=OcrConfig(),RemoteOCRConfig(),OCRACLConfig()
fields=("mode","language","output_type","remote_ocr_mode","archive_file_generation","unpaper_clean","deskew","rotate_pages","pages")
print("OBSERVED="+json.dumps({"application_configuration_id":row.pk,"persisted_overrides":{key:getattr(row,key) for key in fields},"effective":{"mode":str(c.mode),"language":c.language,"output_type":str(c.output_type),"archive_file_generation":str(c.archive_file_generation),"clean":str(c.clean),"deskew":c.deskew,"rotate":c.rotate,"pages":c.pages,"user_args_present":bool(c.user_args),"remote_mode":str(r.remote_ocr_mode),"allow_remote_default":r.remote_ocr_by_default,"acl_flag":os.environ.get("PAPERLESS_OCR_ACL_ENABLED"),"acl_endpoint":a.endpoint},"versions":{key:version(key) for key in ("django","celery","httpx","ocrmypdf","Pillow","paperless-ocr-acl")}}))
'''
    output = compose_checked(engine, "exec", "-T", "paperless", "python3", "-", source=source)
    config = json.loads(next(line.removeprefix("OBSERVED=") for line in output.splitlines() if line.startswith("OBSERVED=")))
    health = compose_checked(engine, "exec", "-T", "ocr-mock", "python", "-c",
                             "import json,urllib.request;print(json.dumps(json.load(urllib.request.urlopen('http://127.0.0.1:8080/health',timeout=15))))")
    config["ocr_health"] = json.loads(health)
    config["services"] = json.loads(compose_checked(engine, "ps", "--format", "json")) if False else []
    rows = compose_checked(engine, "ps", "--format", "json")
    rows = json.loads(rows) if rows.lstrip().startswith("[") else [json.loads(line) for line in rows.splitlines() if line.strip()]
    for row in rows:
        # Allowlist selected inspection fields only; never dump environment.
        image = json.loads(checked(["docker", "inspect", "--format", "{{json .Image}}", row["ID"]]))
        mounts = json.loads(checked(["docker", "inspect", "--format", "{{json .Mounts}}", row["ID"]]))
        config["services"].append({"service": row["Service"], "image": row["Image"], "image_id": image,
                                   "health": row.get("Health"), "state": row.get("State"),
                                   "volumes": [mount["Name"] for mount in mounts if mount["Type"] == "volume"]})
    (HERE / (engine + "-configuration.json")).write_text(json.dumps(config, indent=2), encoding="utf-8")
    return config


def integration(engine, name, target):
    reports = HERE / name
    if (reports / "junit.xml").exists():
        count = 1
        while (HERE / (name + "-attempt-" + str(count))).exists():
            count += 1
        destination = HERE / (name + "-attempt-" + str(count))
        assert reports.resolve().is_relative_to(ROOT.resolve()) and destination.resolve().is_relative_to(ROOT.resolve())
        reports.rename(destination)
    reports.mkdir(exist_ok=True)
    state = json.loads(PRIVATE.read_text(encoding="utf-8"))
    env = {**os.environ, **state["common"], **state[engine],
           "TEST04_EVIDENCE": str(reports / "evidence.jsonl"),
           "PYTHONPATH": os.pathsep.join((str(HERE), str(ROOT / "tests/integration")))}
    response = command([sys.executable, "-m", "pytest", "-c", "tests/integration/pytest.ini",
                        "-p", "capture_plugin", "-p", "no:cacheprovider", "-v", "-s", "--color=no",
                        "--junitxml", reports / "junit.xml", target], env=env, timeout=540)
    (reports / "console.log").write_text(redact(response.stdout + response.stderr), encoding="utf-8")
    counts = junit_report(reports / "junit.xml") if (reports / "junit.xml").exists() else {}
    DATA.setdefault("integration_results", {})[name] = {"exit_code": response.returncode, **counts}
    if response.returncode:
        raise RuntimeError(name + " failed; see " + name + "/console.log")
    return counts


def rollback():
    engine = "tesseract"
    override_file = WORK / (engine + ".json")
    override = json.loads(override_file.read_text(encoding="utf-8"))
    override["services"]["paperless"]["environment"] = {"PAPERLESS_OCR_ACL_ENABLED": "false"}
    override_file.write_text(json.dumps(override), encoding="utf-8")
    before = compose_checked(engine, "ps", "-q", "paperless")
    compose_checked(engine, "up", "-d", "--no-deps", "--force-recreate", "--wait", "--wait-timeout", "180", "paperless", timeout=210)
    after = compose_checked(engine, "ps", "-q", "paperless")
    assert before != after, "Paperless container not recreated"
    # /init starts web and Celery together. setproctitle clears /proc/environ;
    # prove recreation, live worker identity and container flag, then require
    # positive local-parser evidence and no remote event for the NEW task.
    proc = '''import glob,json,os
workers=[]
for path in glob.glob('/proc/[0-9]*/cmdline'):
 try:
  command=open(path,'rb').read().replace(b'\\0',b' ')
  if b'celery' in command and b'worker' in command:
   raw=open(path.replace('cmdline','environ'),'rb').read().split(b'\\0')
   flags=[v.split(b'=',1)[1].decode() for v in raw if v.startswith(b'PAPERLESS_OCR_ACL_ENABLED=')]
   workers.append({'pid':path.split('/')[2],'command':command.decode(errors='replace')[:300],'proc_acl_flags':flags})
 except (OSError,PermissionError): pass
assert workers and os.environ.get('PAPERLESS_OCR_ACL_ENABLED')=='false'
print(json.dumps({'live_workers':workers,'recreated_container_exec_flag':os.environ['PAPERLESS_OCR_ACL_ENABLED'],'proc_environment_exposes_flag':all(bool(w['proc_acl_flags']) for w in workers)}))
'''
    workers = json.loads(compose_checked(engine, "exec", "-T", "--user", "1000:1000", "paperless", "python3", "-", source=proc))
    config = observe(engine)
    (HERE / "rollback-configuration.json").write_text(json.dumps(config, indent=2), encoding="utf-8")
    # Reuse the runtime, real fixture, authentication, polling, PDF and HTTP helpers.
    sys.path.insert(0, str(ROOT / "tests/integration"))
    from support import ocr_e2e_harness as harness
    state = json.loads(PRIVATE.read_text(encoding="utf-8"))
    env = {**os.environ, **state["common"], **state[engine]}
    compose_args = ["docker", "compose", "--env-file", os.devnull, "--project-name", state[engine]["PAPERLESS_OCR_POC_PROJECT_NAME"],
                    "-f", str(COMPOSE), "-f", str(override_file)]
    values = {"OCR_E2E_USERNAME": "ocr-e2e-" + uuid.uuid4().hex,
              "OCR_E2E_PASSWORD": secrets.token_urlsafe(48),
              "OCR_E2E_FILENAME": "ocr-acl-rollback-" + uuid.uuid4().hex + ".png",
              "OCR_E2E_VISUAL_SEED": uuid.uuid4().hex, "OCR_E2E_TIMEOUT_SECONDS": "360"}
    SECRETS.append(values["OCR_E2E_PASSWORD"])
    source = harness.worker_source("ocr_e2e_real_worker.py", "main")
    # Load the real helpers as a module before invoking the manual rollback worker.
    source = source.rsplit("runtime.execute(main)", 1)[0]
    source += "real=types.ModuleType('ocr_e2e_real_worker');sys.modules[real.__name__]=real;real.__dict__.update(globals())\n"
    source += (HERE / "rollback_worker.py").read_text(encoding="utf-8") + "\nruntime.execute(main)\n"
    try:
        output = harness.compose_run((compose_args, env), ["exec", "-T", *sum((["-e", key] for key in values), []),
                                      "paperless", "timeout", "--kill-after=10s", "375", "python3", "-"],
                                     env=values, source=source, timeout=450).stdout
        result = harness.result_fields(output)
        acl = [e for e in harness.events((compose_args, env), "paperless") if e.get("correlation_id") == result["task_id"]]
        remote = [e for e in harness.events((compose_args, env), "ocr-mock") if e.get("correlation_id") == result["task_id"] or e.get("task_id") == result["task_id"]]
        # Also require positive local-parser/consumer evidence for this exact task.
        logs = compose_checked(engine, "logs", "--no-color", "--since", "10m", "paperless")
        relevant = [line for line in logs.splitlines() if result["task_id"] in line or "[" + result["unique_task_log_prefix"] + "]" in line]
        file_source = '''import json,os,sys
sys.path.insert(0,'/usr/src/paperless/src');os.environ.setdefault('DJANGO_SETTINGS_MODULE','paperless.settings')
import django;django.setup()
from django.conf import settings
from pathlib import Path
task=os.environ['OCR_E2E_TASK_ID'];prefix='['+task[:8]+']'
lines=[]
for file in Path(settings.LOGGING_DIR).glob('paperless.log*'):
 if file.is_file():
  lines += [line for line in file.read_text(errors='replace').splitlines() if (task in line or prefix in line) and ('paperless.parsing.tesseract' in line or 'paperless.consumer' in line)]
print(json.dumps(lines))
'''
        file_logs = json.loads(compose_checked(engine, "exec", "-T", "-e", "OCR_E2E_TASK_ID", "paperless", "python3", "-",
                                               source=file_source, extra_env={"OCR_E2E_TASK_ID": result["task_id"]}))
        relevant.extend(file_logs)
        evidence = {**result, "recreated_container": before != after, "worker_processes": workers,
                    "correlated_acl_events": acl, "correlated_remote_events": remote,
                    "local_task_log": relevant}
        (HERE / "rollback-evidence.json").write_text(json.dumps(evidence, indent=2), encoding="utf-8")
        assert any("paperless.parsing.tesseract" in line for line in relevant), "Local parser event missing"
        assert any("succeeded" in line for line in relevant), "Consumer success event missing"
        assert not acl and not remote, "Unexpected remote activity for rollback task"
        return evidence
    finally:
        cleanup = harness.worker_source(None, "runtime.cleanup_identity")
        compose_checked(engine, "exec", "-T", "-e", "OCR_E2E_USERNAME", "paperless", "python3", "-",
                        source=cleanup, extra_env=values)


def restore():
    path = WORK / "tesseract.json"
    override = json.loads(path.read_text(encoding="utf-8"))
    override["services"]["paperless"].pop("environment", None)
    path.write_text(json.dumps(override), encoding="utf-8")
    compose_checked("tesseract", "up", "-d", "--no-deps", "--force-recreate", "--wait", "--wait-timeout", "180", "paperless", timeout=210)
    return observe("tesseract")


def ui_prepare():
    state = json.loads(PRIVATE.read_text(encoding="utf-8"))
    ui = {"username": "test04-ui-" + uuid.uuid4().hex, "password": secrets.token_urlsafe(40)}
    SECRETS.append(ui["password"])
    state["ui"] = ui
    PRIVATE.write_text(json.dumps(state), encoding="utf-8")
    source = '''import os,sys,json
sys.path.insert(0,"/usr/src/paperless/src");os.environ.setdefault("DJANGO_SETTINGS_MODULE","paperless.settings")
import django;django.setup()
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
u=get_user_model().objects.create_user(username=os.environ['TEST04_UI_USERNAME'],password=os.environ['TEST04_UI_PASSWORD'])
u.user_permissions.set(Permission.objects.filter(content_type__app_label='documents',codename__in=['add_document','view_document']))
assert not u.is_staff and not u.is_superuser
print('UI_READY')
'''
    compose_checked("tesseract", "exec", "-T", "-e", "TEST04_UI_USERNAME", "-e", "TEST04_UI_PASSWORD", "paperless", "python3", "-", source=source,
                    extra_env={"TEST04_UI_USERNAME": ui["username"], "TEST04_UI_PASSWORD": ui["password"]})
    sys.path.insert(0, str(ROOT / "tests/integration/support"))
    # Raster generated inside Paperless, as TEST-01 does; copy only this synthetic file.
    real_source = (ROOT / "tests/integration/support/ocr_e2e_real_worker.py").read_text(encoding="utf-8")
    fixture_source = "import sys,types\nr=types.ModuleType('ocr_e2e_runtime');sys.modules[r.__name__]=r\n" + \
        "[setattr(r,k,None) for k in ['CONTEXT','authenticated_client','bootstrap','check','document_for_task','passed','result','search','services_available','stage','upload','wait_for_task']]\n" + \
        "exec(" + repr(real_source) + ")\ncheck=lambda c,m: c or (_ for _ in ()).throw(Exception(m))\n" + \
        "from pathlib import Path\nPath('/tmp/test04-ui.png').write_bytes(make_scanned_png('" + uuid.uuid4().hex + "'))\n"
    compose_checked("tesseract", "exec", "-T", "paperless", "python3", "-", source=fixture_source)
    container = compose_checked("tesseract", "ps", "-q", "paperless")
    checked(["docker", "cp", container + ":/tmp/test04-ui.png", WORK / "test04-ui.png"])
    return {"status": "pendente", "url": state["tesseract"]["PAPERLESS_OCR_POC_URL"],
            "synthetic_fixture": str((WORK / "test04-ui.png").relative_to(ROOT))}


def finish():
    state = json.loads(PRIVATE.read_text(encoding="utf-8"))
    SECRETS.extend(state["common"][k] for k in ("PAPERLESS_OCR_POC_DB_PASSWORD", "PAPERLESS_OCR_POC_SECRET_KEY", "OCR_MOCK_DEV_TOKEN"))
    if state.get("ui"):
        SECRETS.append(state["ui"]["password"])
    matches = []
    for file in HERE.rglob("*"):
        if file.is_file():
            content = file.read_bytes()
            if any(secret.encode() in content for secret in SECRETS):
                matches.append(file.relative_to(HERE).as_posix())
    DATA["secret_scan"] = {"status": "aprovado" if not matches else "reprovado", "matching_files": matches,
                           "scope": "generated DB password, Django key, OCR token and UI password; no values persisted"}
    if matches:
        save()
        raise RuntimeError("Generated credential found in a report; clean before delivery")
    # Delete only identities generated for this run, including UI sessions/tokens by cascade.
    username = state.get("ui", {}).get("username", "__no_ui_identity__")
    cleanup = '''import os,sys,json
sys.path.insert(0,"/usr/src/paperless/src");os.environ.setdefault("DJANGO_SETTINGS_MODULE","paperless.settings")
import django;django.setup()
from django.contrib.auth import get_user_model
from django.contrib.sessions.models import Session
users=get_user_model().objects.filter(username__in=[os.environ['TEST04_UI_USERNAME']])
for u in users: u.set_unusable_password();u.is_active=False;u.save()
users.delete()
Session.objects.all().delete()
assert not get_user_model().objects.filter(username__startswith='ocr-e2e-').exists()
assert not get_user_model().objects.filter(username__startswith='test04-ui-').exists()
print('TEMPORARY_IDENTITIES_AND_SESSIONS_INVALIDATED')
'''
    results = {}
    for engine in ("mock", "tesseract"):
        response = compose(engine, "exec", "-T", "-e", "TEST04_UI_USERNAME", "paperless", "python3", "-", source=cleanup,
                           extra_env={"TEST04_UI_USERNAME": username})
        results[engine] = {"credentials_invalidated": response.returncode == 0}
        # Preserve volumes. Removing this run's containers invalidates their OCR token/runtime secrets.
        response = compose(engine, "down", "--timeout", "15", timeout=60)
        results[engine]["containers_removed_volumes_retained"] = response.returncode == 0
    PRIVATE.unlink()
    DATA["cleanup"] = results
    DATA["finished_at"] = dt.datetime.now(dt.timezone.utc).isoformat()
    save()


def audit_integrity():
    results = {}
    for engine, folders in (("mock", ["e2e-mock"]), ("tesseract", ["e2e-tesseract", "permissions", "e2e-remote-after-restore"])):
        ids = []
        for folder in folders:
            records = [json.loads(line) for line in (HERE / folder / "evidence.jsonl").read_text(encoding="utf-8").splitlines()]
            ids.append(next(item["task_id"] for item in records if item["kind"] == "worker"))
        if engine == "tesseract" and (HERE / "rollback-evidence.json").exists():
            ids.append(json.loads((HERE / "rollback-evidence.json").read_text(encoding="utf-8"))["task_id"])
        source = '''import os,sys,json,hashlib,subprocess,re
from pathlib import Path
sys.path.insert(0,'/usr/src/paperless/src');os.environ.setdefault('DJANGO_SETTINGS_MODULE','paperless.settings')
import django;django.setup()
from documents.models import PaperlessTask,Document
rows=[]
for task_id in json.loads(os.environ['TEST04_AUDIT_TASK_IDS']):
 task=PaperlessTask.objects.get(task_id=task_id)
 assert task.status==PaperlessTask.Status.SUCCESS
 filename=task.input_data['filename']
 docs=Document.global_objects.filter(original_filename=filename)
 assert docs.count()==1
 d=docs.get();original=Path(d.source_path).read_bytes();archive=Path(d.archive_path).read_bytes()
 assert hashlib.sha256(original).hexdigest()==d.checksum
 assert hashlib.sha256(archive).hexdigest()==d.archive_checksum
 assert archive.startswith(b'%PDF-') and Path(d.thumbnail_path).is_file()
 info=subprocess.run(['pdfinfo',str(d.archive_path)],capture_output=True,text=True,check=True,timeout=15).stdout
 pages=int(re.search(r'(?m)^Pages:\\s+(\\d+)\\s*$',info).group(1));assert pages==1
 rows.append({'task_id':task_id,'document_id':d.pk,'filename':filename,'documents_for_filename':docs.count(),'original_sha256':hashlib.sha256(original).hexdigest(),'original_checksum_matches_database':True,'archive_sha256':hashlib.sha256(archive).hexdigest(),'archive_page_count':pages,'document_page_count':d.page_count,'thumbnail_file_exists':True,'owner_id_after_test_identity_cleanup':d.owner_id})
print('AUDIT='+json.dumps(rows))
'''
        output = compose_checked(engine, "exec", "-T", "-e", "TEST04_AUDIT_TASK_IDS", "paperless", "python3", "-", source=source,
                                 extra_env={"TEST04_AUDIT_TASK_IDS": json.dumps(ids)})
        results[engine] = json.loads(next(line.removeprefix("AUDIT=") for line in output.splitlines() if line.startswith("AUDIT=")))
    (HERE / "integrity-audit.json").write_text(json.dumps(results, indent=2), encoding="utf-8")
    return {"documents_checked": sum(len(rows) for rows in results.values()), "evidence": "integrity-audit.json"}


def main():
    global DATA
    action = sys.argv[1] if len(sys.argv) > 1 else "validate"
    if SUMMARY.exists():
        DATA = json.loads(SUMMARY.read_text(encoding="utf-8"))
    if action == "finish":
        finish()
        return
    if action == "finalize":
        if "rollback" in DATA.get("stages", {}):
            item = DATA["stages"]["rollback"]
            synthetic_junit("rollback", item["status"], item["duration_seconds"], item.get("error", ""))
        import runpy
        runpy.run_path(str(HERE / "finalize_report.py"), run_name="__main__")
        return
    if action == "audit":
        stage("integrity_audit", audit_integrity)
        return
    if action == "focused":
        stage("focused", focused)
        return
    if action == "rollback":
        stage("rollback", rollback)
        return
    if action == "probe":
        source = '''import glob,json
workers=[]
for path in glob.glob('/proc/[0-9]*/cmdline'):
 try:
  command=open(path,'rb').read().replace(b'\\0',b' ')
  if b'celery' in command:
   try:
    raw=open(path.replace('cmdline','environ'),'rb').read().split(b'\\0')
    flags=[v.split(b'=',1)[1].decode() for v in raw if v.startswith(b'PAPERLESS_OCR_ACL_ENABLED=')]
   except PermissionError:flags=['permission_denied']
   workers.append({'pid':path.split('/')[2],'command':command.decode(errors='replace')[:300],'acl_flags':flags})
 except (OSError,PermissionError):pass
print(json.dumps(workers))
'''
        print(compose_checked("tesseract", "exec", "-T", "--user", "1000:1000", "paperless", "python3", "-", source=source), flush=True)
        return
    if action == "repair":
        stage("focused", focused)
        stage("e2e_mock", lambda: integration("mock", "e2e-mock", "tests/integration/test_ocr_acl_e2e.py"))
        stage("rollback", rollback)
        stage("restore_remote", restore)
        stage("e2e_remote_after_restore", lambda: integration("tesseract", "e2e-remote-after-restore", "tests/integration/test_ocr_acl_real_e2e.py"))
        item = DATA["stages"]["rollback"]
        synthetic_junit("rollback", item["status"], item["duration_seconds"], item.get("error", ""))
        DATA["validation_finished_at"] = dt.datetime.now(dt.timezone.utc).isoformat()
        save()
        return
    if action == "rollback-final":
        stage("rollback", rollback)
        stage("restore_remote", restore)
        stage("e2e_remote_after_restore", lambda: integration("tesseract", "e2e-remote-after-restore", "tests/integration/test_ocr_acl_real_e2e.py"))
        item = DATA["stages"]["rollback"]
        synthetic_junit("rollback", item["status"], item["duration_seconds"], item.get("error", ""))
        DATA["validation_finished_at"] = dt.datetime.now(dt.timezone.utc).isoformat()
        save()
        return
    if action != "continue":
        identify()
    DATA["dependencies"] = {
        "DEV-01": "integrated Paperless/ACL; current source validated by focused suite and E2E",
        "INFRA-01": "integration Compose present; new projects required",
        "INFRA-02": "blocked: OCR scripts/test-ocr.sh rejects integration/tesseract unconditionally; existing pytest target used directly per poc/README.md",
        "TEST-01": "real target and harness present as local uncommitted changes",
        "TEST-03": "present as local changes; historical failure is not evidence for this run; rerun required"}
    # Independent focused checks still run even when image preparation fails.
    images_ready = stage("build_current_candidate", build)
    if DATA.get("stages", {}).get("focused", {}).get("status") != "aprovado":
        stage("focused", focused)
    if not images_ready:
        return
    for engine in ("mock", "tesseract"):
        if not stage("start_" + engine, lambda e=engine: start(e)):
            continue
        target = "tests/integration/test_ocr_acl_e2e.py" if engine == "mock" else "tests/integration/test_ocr_acl_real_e2e.py"
        stage("e2e_" + engine, lambda e=engine,t=target: integration(e, "e2e-" + e, t))
        if engine == "tesseract":
            stage("permissions", lambda: integration(engine, "permissions", "tests/integration/test_ocr_acl_permissions_e2e.py"))
            stage("rollback", rollback)
            restored = stage("restore_remote", restore)
            if restored:
                stage("e2e_remote_after_restore", lambda: integration(engine, "e2e-remote-after-restore", "tests/integration/test_ocr_acl_real_e2e.py"))
                stage("ui_prepare", ui_prepare)
    DATA["validation_finished_at"] = dt.datetime.now(dt.timezone.utc).isoformat()
    DATA["overall_status"] = "reprovado" if any(v["status"] == "reprovado" for v in DATA["stages"].values()) else "incompleto"
    for name in ("rollback",):
        if name in DATA["stages"]:
            item = DATA["stages"][name]
            synthetic_junit(name, item["status"], item["duration_seconds"], item.get("error", ""))
    save()
    print("REPORT=" + str(HERE), flush=True)


if __name__ == "__main__":
    main()
    if len(sys.argv) > 1 and sys.argv[1] in {"validate", "continue", "repair", "finalize"}:
        outcome = json.loads(SUMMARY.read_text(encoding="utf-8"))
        raise SystemExit(0 if outcome.get("overall_status") == "aprovado" else 1)
