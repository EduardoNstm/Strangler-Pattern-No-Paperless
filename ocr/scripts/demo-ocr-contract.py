"""Demonstração do contrato OCR v1 usado pela ACL, sem Docker.

Sobe o OCR Mock em processo, numa porta local livre, e percorre as mesmas
chamadas HTTP que `ACLDocumentParser.parse` faz: submissão multipart,
polling de status e download do artifact PDF com validação de tamanho,
SHA-256 e header Digest. Também exercita as rejeições do contrato.

Uso (a partir da raiz do checkout `ocr`):

    python scripts/demo-ocr-contract.py

Requer apenas Python 3.11+ e `httpx`. O token é gerado para a execução e
nunca é impresso por completo.
"""

from __future__ import annotations

import hashlib
import json
import secrets
import sys
import threading
import time
import uuid
from http.server import ThreadingHTTPServer
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "services" / "ocr-mock"))
import server as ocr_mock  # noqa: E402

CONTRACT_VERSION = "1"


def step(label: str, ok: bool, detail: str = "") -> None:
    status = "PASS" if ok else "FAIL"
    print(f"[{status}] {label}" + (f" — {detail}" if detail else ""))
    if not ok:
        raise SystemExit(1)


def options(task_id: str, mime_type: str = "application/pdf") -> str:
    return json.dumps(
        {
            "contract_version": CONTRACT_VERSION,
            "mime_type": mime_type,
            "filename": "demo.pdf",
            "produce_archive": True,
            "ocr_mode": "AUTO",
            "language": "eng",
            "correlation_id": task_id,
            "task_id": task_id,
        },
    )


def main() -> None:
    token = secrets.token_urlsafe(24)
    ocr_mock.TOKEN = token
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), ocr_mock.OCRMockHandler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    document = ocr_mock.PDF_ARTIFACT
    task_id = str(uuid.uuid4())
    headers = {
        "Authorization": f"Bearer {token}",
        "Idempotency-Key": task_id,
        "X-Correlation-ID": task_id,
    }

    print("Demonstração do contrato OCR v1 (ACL -> OCR Mock)")
    print(f"Serviço: {base} | token: {token[:4]}… (gerado para esta execução)")
    print(f"task_id/correlation_id: {task_id}\n")

    try:
        with httpx.Client(timeout=5) as client:
            health = client.get(f"{base}/health")
            step("GET /health sem autenticação", health.status_code == 200, health.text.strip())

            files = {
                "document": ("demo.pdf", document, "application/pdf"),
                "options": (None, options(task_id), "application/json"),
            }
            submit = client.post(f"{base}/v1/ocr-jobs", headers=headers, files=files)
            accepted = submit.json()
            operation_id = accepted.get("operation_id")
            step(
                "POST /v1/ocr-jobs (multipart + Bearer + Idempotency-Key)",
                submit.status_code == 202 and accepted.get("status") == "accepted",
                f"HTTP {submit.status_code}, operation_id={operation_id}",
            )

            replay = client.post(f"{base}/v1/ocr-jobs", headers=headers, files=files)
            step(
                "Reenvio com a mesma Idempotency-Key",
                replay.status_code == 202 and replay.json().get("operation_id") == operation_id,
                "mesma operação devolvida, sem job duplicado",
            )

            started = time.monotonic()
            while True:
                state = client.get(f"{base}/v1/ocr-jobs/{operation_id}", headers=headers).json()
                if state.get("status") in {"completed", "failed"}:
                    break
                time.sleep(0.1)
            step(
                "GET /v1/ocr-jobs/{id} até estado terminal",
                state.get("status") == "completed",
                f"status={state.get('status')}, text={state.get('text')!r}, "
                f"engine={state.get('engine')}, {round((time.monotonic() - started) * 1000)} ms",
            )

            artifact = state["artifacts"][0]
            pdf = client.get(
                f"{base}/v1/ocr-jobs/{operation_id}/artifacts/{artifact['id']}",
                headers=headers,
            )
            digest = hashlib.sha256(pdf.content).hexdigest()
            step(
                "GET artifact PDF e validação de integridade",
                pdf.status_code == 200
                and pdf.headers.get("content-type", "").startswith("application/pdf")
                and len(pdf.content) == artifact["size_bytes"]
                and digest == artifact["sha256"]
                and pdf.headers.get("Digest") == f"sha-256={digest}"
                and pdf.content.startswith(b"%PDF-"),
                f"{len(pdf.content)} bytes, sha256={digest[:16]}…, Digest confere",
            )

            print("\nRejeições previstas no contrato:")
            no_auth = client.get(f"{base}/v1/ocr-jobs/{operation_id}")
            step(
                "Consulta sem token de serviço",
                no_auth.status_code == 401,
                f"HTTP {no_auth.status_code} {no_auth.json().get('error')}",
            )

            changed = client.post(
                f"{base}/v1/ocr-jobs",
                headers=headers,
                files={
                    "document": ("demo.pdf", document + b"\n", "application/pdf"),
                    "options": (None, options(task_id), "application/json"),
                },
            )
            step(
                "Mesma Idempotency-Key com conteúdo diferente",
                changed.status_code == 409,
                f"HTTP {changed.status_code} {changed.json().get('error')}",
            )

            other = str(uuid.uuid4())
            tiff = client.post(
                f"{base}/v1/ocr-jobs",
                headers={**headers, "Idempotency-Key": other, "X-Correlation-ID": other},
                files={
                    "document": ("demo.tiff", b"II*\x00", "image/tiff"),
                    "options": (None, options(other, "image/tiff"), "application/json"),
                },
            )
            # O desenho do contrato (04-design.md) prevê 415 para MIME não
            # suportado; o mock atual responde 400. A divergência é uma
            # descoberta registrada na Wiki do Lab 3, Atividade 2.
            step(
                "MIME fora do escopo da PoC (image/tiff) é rejeitado",
                tiff.status_code == 400,
                f"HTTP {tiff.status_code} {tiff.json().get('error')} (desenho prevê 415)",
            )
    finally:
        httpd.shutdown()
        httpd.server_close()

    print("\n[PASS] Contrato v1 respeitado: o mock recebe, simula o OCR e responde no formato esperado.")


if __name__ == "__main__":
    main()
