"""Consolidate only observed TEST-04 evidence, including unexecuted dependencies."""
from __future__ import annotations
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import xml.etree.ElementTree as ET

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
OCR = ROOT.parent / "ocr"
WORK = ROOT / "tmp" / HERE.name
SUMMARY = HERE / "summary.json"


def run(args, **kwargs):
    result = subprocess.run([str(a) for a in args], cwd=ROOT, capture_output=True,
                            text=True, encoding="utf-8", errors="replace", timeout=120, **kwargs)
    return result


def manual_junit(name, status, message, duration=0):
    suite = ET.Element("testsuite", name=name, tests="1", failures="0", errors="0", skipped="1", time=str(duration))
    case = ET.SubElement(suite, "testcase", name=name, classname="test04.dependency", time=str(duration))
    ET.SubElement(case, "skipped", message=message)
    ET.ElementTree(suite).write(HERE / (name + "-junit.xml"), encoding="utf-8", xml_declaration=True)


def dependency():
    target = HERE / "infra02-blocker.json"
    if target.exists():
        return json.loads(target.read_text(encoding="utf-8"))
    WORK.mkdir(exist_ok=True)
    empty = WORK / "empty.env"
    empty.touch()
    env = {k: v for k, v in os.environ.items() if not k.startswith(("OCR_", "PAPERLESS_", "CI"))}
    env.update(OCR_REPO=OCR.as_posix(), PAPERLESS_REPO=ROOT.as_posix(),
               OCR_ENGINE="tesseract", OCR_REPORTS_DIR=(WORK / "infra02-reports").as_posix(),
               PAPERLESS_OCR_POC_PROJECT_NAME="paperless-ocr-" + HERE.name + "-runnercheck",
               PAPERLESS_OCR_POC_VOLUME_NAMESPACE="paperless-ocr-" + HERE.name + "-runnercheck-v2",
               PYTHONDONTWRITEBYTECODE="1")
    bash = "C:/Program Files/Git/bin/bash.exe" if os.name == "nt" else "bash"
    args = [bash, (OCR / "scripts/test-ocr.sh").as_posix(), "--suite", "integration", "--engine", "tesseract",
            "--env-file", empty.as_posix(), "--reports-dir", (WORK / "infra02-reports").as_posix()]
    started = time.monotonic()
    response = run(args, env=env)
    output = response.stdout + response.stderr
    (HERE / "infra02-blocker.log").write_text(output, encoding="utf-8")
    proof = {"status": "não executado por dependência", "exit_code": response.returncode,
             "duration_seconds": round(time.monotonic()-started, 3),
             "rejection_observed": response.returncode != 0 and "integration/tesseract indisponível" in output,
             "runner": "../ocr/scripts/test-ocr.sh --suite integration --engine tesseract --env-file <empty disposable file>",
             "runner_sha256": hashlib.sha256((OCR / "scripts/test-ocr.sh").read_bytes()).hexdigest(),
             "reason": "INFRA-02 rejects the real integration target before pytest; direct existing Paperless target was used as documented in poc/README.md"}
    target.write_text(json.dumps(proof, indent=2, ensure_ascii=False), encoding="utf-8")
    manual_junit("infra02", proof["status"], proof["reason"], proof["duration_seconds"])
    return proof


def counts(path):
    root = ET.parse(path).getroot()
    cases = list(root.iter("testcase"))
    return {"tests": len(cases), "failures": sum(c.find("failure") is not None for c in cases),
            "errors": sum(c.find("error") is not None for c in cases),
            "skipped": sum(c.find("skipped") is not None for c in cases),
            "duration_seconds": round(sum(float(c.get("time", 0)) for c in cases), 3)}


def scenario(name, folder):
    records = [json.loads(line) for line in (HERE / folder / "evidence.jsonl").read_text(encoding="utf-8").splitlines()]
    record = next(item for item in records if item["kind"] == "worker")
    correlated = next(item for item in records if item["kind"] == "correlation")
    return {"scenario": name, "task_id": record["task_id"], "document_id": record["document_id"],
            "operation_id": correlated["acl"]["operation_id"], "engine": correlated["acl"]["engine"],
            "archive_sha256": record.get("archive_sha256"),
            "validation_failures": record.get("validation_failures", [])}


def main():
    data = json.loads(SUMMARY.read_text(encoding="utf-8"))
    data["stages"]["infra02_runner"] = dependency()
    data["stages"]["ui_smoke"] = {
        "status": "não executado por dependência",
        "reason": "Browser access host unavailable; native Edge get_window failed with 'Computer Use app approval timed out'. No UI login/upload/search was performed.",
        "ui_validated": False,
        "observed_tool_error": "Computer Use app approval timed out"}
    manual_junit("ui", "não executado por dependência", data["stages"]["ui_smoke"]["reason"])
    data["stages"]["integrated_failure_scenarios"] = {
        "status": "não executado por dependência",
        "reason": "No integrated fault-injection scenario exists in tests/integration. Existing focused test_remote_failure_does_not_fall_back_to_local ran; no missing test task was implemented.",
        "required_if_present": True, "existing_integrated_targets": 0}
    data["explicit_selection_skips"] = []
    paths = ["focused/junit.xml", "e2e-mock/junit.xml", "e2e-tesseract/junit.xml",
             "permissions/junit.xml", "e2e-remote-after-restore/junit.xml", "rollback-junit.xml"]
    data["final_test_reports"] = [{"path": p, **counts(HERE / p)} for p in paths if (HERE / p).exists()]
    data["final_test_totals"] = {k: sum(report[k] for report in data["final_test_reports"])
                                  for k in ("tests", "failures", "errors", "skipped")}
    data["final_test_totals"]["scope"] = "final attempts only; includes one manual rollback case; excludes dependency JUnit and historical/harness attempts"
    data["scenario_ids"] = [scenario(name, folder) for name, folder in (
        ("mock", "e2e-mock"), ("tesseract", "e2e-tesseract"),
        ("permissions", "permissions"), ("tesseract_after_restore", "e2e-remote-after-restore"))]
    if (HERE / "rollback-evidence.json").exists():
        rollback = json.loads((HERE / "rollback-evidence.json").read_text(encoding="utf-8"))
        data["scenario_ids"].append({"scenario": "rollback", **{k: rollback.get(k) for k in ("task_id", "document_id", "operation_id", "archive_sha256")}})
    data["conclusions"] = {"real_paperless_acl_tesseract_persistence_search_passed": data["stages"]["e2e_tesseract"]["status"] == "aprovado",
                           "local_rollback_passed": data["stages"]["rollback"]["status"] == "aprovado",
                           "ui_actually_validated": False,
                           "permissions_passed": data["stages"]["permissions"]["status"] == "aprovado"}
    data["overall_status"] = "reprovado"
    data["limitations"] = [
        "TEST-03 object-view grant: updated local index contains document, HTTP content search remains empty after 10 seconds; defect not fixed.",
        "INFRA-02 OCR runner still rejects Tesseract. HTTP integration used existing direct pytest targets; this does not approve the full CI runner.",
        "UI not operated: browser host unavailable and native application access approval timed out.",
        "Focused dependencies supplied by existing cached local test image, not a fresh uv --frozen install; exact image ID and package versions recorded.",
        "Legacy raster parser persists document.page_count=null for PNG; generated PDF independently validated as exactly one renderable page.",
        "No distributed rollback, cancellation/migration of already-started remote jobs, cross-store atomicity or workflow/signal deduplication claims.",
        "Existing test helpers delete their synthetic identities after assertions; owner checks were observed before that cleanup.",
        "No integrated fault-injection targets exist; only the existing focused failure checks were run."]
    dependency_image = run(["docker", "image", "inspect", "--format", "{{.Id}}", "paperless-test03-tests:local"])
    version_source = "import json,sys;from importlib.metadata import version;print(json.dumps({'python':sys.version,'packages':{p:version(p) for p in ['pytest','pytest-django','pytest-mock','pytest-env','Faker','django','celery','httpx','ocrmypdf','Pillow']}}))"
    versions = run(["docker", "run", "--rm", "--network", "none", "--entrypoint", "python3", "paperless-test03-tests:local", "-c", version_source])
    data["test_dependency_image"] = {"tag": "paperless-test03-tests:local", "id": dependency_image.stdout.strip(),
                                    "versions": json.loads(versions.stdout) if versions.returncode == 0 else {"unavailable": True}}
    # Prove product and OCR sources were preserved; identify the three harness-only changes.
    manifest = json.loads((HERE / "source-sha256.json").read_text(encoding="utf-8"))
    changes = {}
    for repo_name, base in (("paperless", ROOT), ("ocr", OCR)):
        changes[repo_name] = []
        for relative, before in manifest[repo_name].items():
            after = hashlib.sha256((base / relative).read_bytes()).hexdigest()
            if before != after:
                changes[repo_name].append({"path": relative, "before": before, "after": after})
    data["source_changes_during_test04"] = changes
    data["consolidated_at"] = dt.datetime.now(dt.timezone.utc).isoformat()
    start = dt.datetime.fromisoformat(data["started_at"])
    finish = dt.datetime.fromisoformat(data.get("finished_at", data["consolidated_at"]))
    data["elapsed_wall_seconds"] = round((finish-start).total_seconds(), 3)
    SUMMARY.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    rows = []
    for label, key in (("Focados: parser/contexto/políticas/permissões/harness", "focused"),
                       ("E2E determinístico mock", "e2e_mock"), ("E2E real Tesseract", "e2e_tesseract"),
                       ("Usuários comuns / permissões TEST-03", "permissions"), ("Reversão local por flag", "rollback"),
                       ("E2E remoto após restauração", "e2e_remote_after_restore"),
                       ("Runner INFRA-02 real", "infra02_runner"), ("Smoke visual UI", "ui_smoke")):
        item = data["stages"][key]
        rows.append(f"| {label} | {item['status']} | {item.get('duration_seconds', '—')} |")
    id_rows = [f"| {s['scenario']} | `{s['task_id']}` | {s['document_id']} | `{s['operation_id'] or 'nenhuma'}` |" for s in data["scenario_ids"]]
    focus_console = (HERE / "focused/console.log").read_text(encoding="utf-8")
    focus_outcome = next((line.strip('= \n') for line in focus_console.splitlines() if re.search(r'\d+ passed.* in [\d.]+s', line)), "ver focused/junit.xml")
    configs = {engine: json.loads((HERE / (engine + "-configuration.json")).read_text(encoding="utf-8")) for engine in ("mock", "tesseract")}
    image_rows = []
    seen = set()
    for engine, config in configs.items():
        for service in config["services"]:
            pair = (service["service"], service["image_id"])
            if pair in seen:
                continue
            seen.add(pair)
            image_rows.append(f"| {engine}/{service['service']} | `{service['image']}` | `{service['image_id']}` |")
    text = f"""# TEST-04 — Paperless — {HERE.name}

**Resultado geral: REPROVADO.** O percurso real **Paperless → ACL → Tesseract → persistência → busca passou**. A reversão local **{'passou' if data['conclusions']['local_rollback_passed'] else 'não passou'}**. A UI **não foi efetivamente validada**. A aprovação integral está bloqueada pela regressão de busca da TEST-03, pelo runner INFRA-02 e pela UI pendente.

Execução de {data['started_at']} a {data.get('finished_at', data['consolidated_at'])} (UTC; America/Fortaleza = UTC−03). Tempo observado: **{data['elapsed_wall_seconds']} s**, incluindo preparação, diagnósticos e repetições. Somente evidências desta execução; nenhum resultado histórico foi usado como aprovação.

## Resultados

| Etapa | Resultado | Duração de parede (s) |
| --- | --- | ---: |
{chr(10).join(rows)}

Suíte focada final: **{focus_outcome}**. Contagens e tempos de cada JUnit estão em [summary.json](summary.json). Os totais finais incluem um caso manual de reversão; os JUnits de dependências usam `skipped` com motivo explícito. Tentativas anteriores de harness ficam em pastas `*-attempt-*` e não entram nos totais finais. Não houve seleção explícita para pular testes. Não há cenários integrados de injeção de falhas neste checkout; `test_remote_failure_does_not_fall_back_to_local` foi exercitado na suíte focada, sem alegar injeção de falha remota por HTTP.

## Candidato, imagens e isolamento

- Paperless: `{data['identification']['paperless_commit']}`.
- OCR: `{data['identification']['ocr_commit']}`.
- Ambos tinham alterações locais; a relação completa está em [summary.json](summary.json). [source-sha256.json](source-sha256.json) registra os arquivos Python/configuração utilizados antes dos ajustes de harness; `source_changes_during_test04` identifica os hashes finais dos únicos arquivos ajustados. Nenhum código de produto mudou durante TEST-04; o checkout OCR foi somente lido.
- Docker cliente/servidor: **{data['identification']['docker_client']} / {data['identification']['docker_server']}**. Compose: **{data['identification']['compose']}**.
- Projeto mock: `paperless-ocr-{HERE.name}-mock`; namespace `paperless-ocr-{HERE.name}-mock-v2`.
- Projeto real: `paperless-ocr-{HERE.name}-tesseract`; namespace `paperless-ocr-{HERE.name}-tesseract-v2`.
- Namespaces verificados vazios antes de iniciar; banco/broker/OCR sem portas públicas e UI em loopback com porta dinâmica depois fixada. Imagens reconstruídas com os Dockerfiles do repositório e contextos mínimos dos fontes atuais. Nenhum volume antigo foi reutilizado ou apagado.

| Serviço | Referência usada | ID efetivo |
| --- | --- | --- |
{chr(10).join(image_rows)}

Imagem de dependências dos testes focados: `{data['test_dependency_image']['tag']}` / `{data['test_dependency_image']['id']}`. Fonte e ACL atuais montadas somente para leitura; temporários em tmpfs. Versões completas constam no JSON. Esse passo não equivale à validação de instalação `uv --frozen` do runner CI.

## Configuração efetiva e integridade

O registro `ApplicationConfiguration` ID 1 foi lido em ambos os bancos novos, com campos relevantes persistidos nulos; `OcrConfig` e `RemoteOCRConfig` resolveram **auto, por+eng, pdf, archive auto, remoto always, allow_remote=true, clean none, deskew/rotação false**. Não foi feita mutação da configuração persistida. Detalhes não secretos: [mock](mock-configuration.json), [Tesseract](tesseract-configuration.json), [reversão](rollback-configuration.json).

O motor remoto observado no caso real foi **ocrmypdf-tesseract**, versão OCRmyPDF **16.7.0**. Health só foi pré-condição: a prova usa POST 202, operação concluída, IDs correlacionados, texto reconhecido e comparação de tamanho/SHA-256 entre o archive persistido e o artifact autenticado daquela operação. A imagem sintética contém `BIBLIOTECA DOCUMENTO CENTRAL`, sem camada de texto. O PDF tem uma página, texto extraível e rasterização válida; a busca HTTP encontra o ID novo.

A TEST-03 percorreu upload comum, owner da task/documento, original byte a byte, preview, archive, miniatura, detalhe e busca do proprietário; rejeitou uploads anônimo/sem permissão e verificou bloqueio do secundário, concessão/revogação e ausência de consumo para filenames rejeitados. A falha final de busca após concessão permanece obrigatoriamente fatal. A remoção das identidades sintéticas pelos helpers ocorre depois dessas asserções; não implica que os documentos retidos conservem a FK do usuário removido.

Na reversão, somente o Paperless foi recriado, incluindo seu worker Celery, com a flag ACL false. Um novo PNG foi enviado por HTTP. Os logs do parser local usam os oito primeiros caracteres da task, cuja unicidade no banco foi conferida, e o sucesso Celery contém o UUID completo. Não houve evento ACL nem evento do OCR para a correlação dessa task. `/proc/environ` não expõe a flag após setproctitle; a evidência combina recriação real, flag do processo no contêiner recriado, worker vivo e o percurso observado. Não se inferiu alteração de processo a partir do shell. O legado registra `document.page_count=null` para PNG por implementação; o archive foi conferido independentemente com exatamente uma página. Evidência: [rollback-evidence.json](rollback-evidence.json). Depois a flag foi restaurada com nova recriação e o E2E remoto foi repetido.

## Correlações

| Cenário | Task | Documento no projeto | Operação |
| --- | --- | ---: | --- |
{chr(10).join(id_rows)}

Logs estruturados pertinentes e sanitizados estão em `*/evidence.jsonl`. Nenhum dump completo de inspect, Compose resolvido, ambiente, banco, documento pessoal, token, senha ou `.env` integra os relatórios.

## Bloqueadores e reprodução mínima

1. **TEST-03: `OBJECT_PERMISSION_HTTP_SEARCH_REGRESSION` / `GRANTED_HTTP_BODY_SEARCH_MISSING`.** Como usuário secundário comum, conceder somente `view_document` no objeto e atualizar o índice pelo helper existente: detalhe/lista/arquivos ficam acessíveis e o leitor local encontra `content:BIBLIOTECA`, mas GET `/api/documents/?query=content:BIBLIOTECA&id__in=2` retorna vazio no processo HTTP mesmo após 10 s. Revogação e integridade remota continuaram a ser conferidas. Reproduzir com `tests/integration/test_ocr_acl_permissions_e2e.py` no ambiente isolado. [Console](permissions/console.log), [JUnit](permissions/junit.xml), [eventos](permissions/evidence.jsonl). Nenhuma permissão adicional foi concedida para contornar a falha. A causa de propagação/leitura de índice é uma hipótese, não um diagnóstico confirmado.
2. **INFRA-02:** chamada atual do runner real observada com exit `{data['stages']['infra02_runner']['exit_code']}`. Ele rejeita `integration/tesseract` antes do pytest. [Registro](infra02-blocker.json), [saída controlada](infra02-blocker.log). O alvo real existente foi executado diretamente conforme `poc/README.md`; isso não conclui a dependência no outro repositório.
3. **UI pendente:** host de navegador indisponível; a alternativa nativa Edge retornou `Computer Use app approval timed out` no acesso à janela. Conta comum e fixture sintéticas foram preparadas, mas login, upload, acompanhamento, abertura e busca visuais não ocorreram. Nenhuma senha foi digitada/capturada. E2E HTTP não é descrito como teste visual.

## Ajustes de harness e reprodução

Os únicos ajustes fora desta pasta foram o nome exato obrigatório `ocr-mock` no helper e as regressões correspondentes em `scripts/tests/test_ocr_e2e.py` e `scripts/tests/test_ocr_infrastructure.py`. Nomes ausentes/incorretos continuam rejeitados. Ajustes deste executor: mount `/paperless` com tmpfs gravável para o runner existente, captura passiva de evidências, sondagem de processos com UID apropriado, correlação curta do logger existente e contrato legado PNG. O erro inicial de contagem local interrompeu a primeira ingestão de rollback após criar documento 4; a repetição usa outro PNG e outra task, sem reaproveitar esse resultado. Não foram criadas funcionalidades nem uma stack de navegador.

Para repetir sem reutilizar os volumes, criar **outra pasta com identificador único** sob `test-results/ocr-integration/` e copiar somente `reproduce.py`, `capture_plugin.py`, `rollback_worker.py` e `finalize_report.py`. Requer os dois checkouts compatíveis, Docker/Compose, Python/pytest no host e a imagem local de dependências registrada acima. Executar `python <nova-pasta>/reproduce.py validate`, verificar `summary.json` mesmo quando o executor continuar após falhas, executar a UI somente no ambiente sintético se houver ferramenta autorizada e concluir com `python <nova-pasta>/reproduce.py finish` e `python <nova-pasta>/reproduce.py finalize`. O executor não aceita volumes preexistentes como execução limpa. Não executar `continue/repair/rollback-final` em outros projetos: são fases de retomada desta execução.

Credenciais temporárias e sessões foram invalidadas conforme `cleanup` no JSON. Somente os contêineres destes dois projetos foram removidos; os dez volumes sintéticos e as imagens foram preservados para diagnóstico. Não houve prune, `down -v`, commit, push, merge, tag ou publicação.

Não foram validadas atomicidade entre banco/filesystem/índice, deduplicação de sinais/workflows ou migração/cancelamento de jobs remotos já iniciados.
"""
    (HERE / "README.md").write_text(text, encoding="utf-8")
    print(json.dumps({"overall_status": data["overall_status"], "final_test_totals": data["final_test_totals"],
                      "conclusions": data["conclusions"], "source_changes": {k:[v['path'] for v in values] for k,values in changes.items()}}, ensure_ascii=True), flush=True)


if __name__ == "__main__":
    main()
