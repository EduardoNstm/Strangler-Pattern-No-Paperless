"""E2E worker-side routine, invoked by the pytest integration case via stdin."""

from __future__ import annotations

import base64
import hashlib
import math
import os
import sys
import time
from typing import NoReturn

import httpx


BASE_URL = os.environ.get("OCR_E2E_BASE_URL", "http://127.0.0.1:8000")
TIMEOUT_SECONDS = float(os.environ.get("OCR_E2E_TIMEOUT_SECONDS", "360"))
EXPECTED_ARCHIVE_SHA256 = os.environ.get("OCR_E2E_EXPECTED_ARCHIVE_SHA256", "")


def passed(message: str) -> None:
    print(f"[PASS] E2E {message}", flush=True)


def failed(stage: str, error: object) -> NoReturn:
    print(f"[FAIL] E2E {stage}: {error}", flush=True)
    raise SystemExit(1)


def validate_mock_health(payload: object) -> None:
    assert isinstance(payload, dict), "health do OCR Mock inválido"
    assert payload.get("status") == "ok", "status do OCR Mock inválido"
    if "ready" in payload:
        assert payload["ready"] is True, "OCR Mock não está pronto"
    if "engine" in payload:
        assert payload["engine"] == "mock", "motor do health diverge do cenário mock"
    # Legacy health has no engine/readiness. The fixed text, archive SHA and
    # correlated ACL/submission assertions below and in the host remain required.


def main() -> None:
    if not math.isfinite(TIMEOUT_SECONDS) or TIMEOUT_SECONDS <= 0:
        failed("configuration", "OCR_E2E_TIMEOUT_SECONDS deve ser finito e positivo")
    if not EXPECTED_ARCHIVE_SHA256:
        failed("configuration", "hash esperado do artefato OCR Mock não foi informado")

    username = os.environ.get("OCR_E2E_USERNAME", "")
    password = os.environ.get("OCR_E2E_PASSWORD", "")
    filename = os.environ.get("OCR_E2E_FILENAME", "")
    png_base64 = os.environ.get("OCR_E2E_PNG_BASE64", "")
    if not all((username, password, filename, png_base64)):
        failed("configuration", "fixtures de autenticação e documento estão incompletas")
    try:
        png = base64.b64decode(png_base64, validate=True)
    except ValueError as exc:
        failed("preparação do upload", type(exc).__name__)
    if not png.startswith(b"\x89PNG\r\n\x1a\n"):
        failed("preparação do upload", "fixture não contém PNG válido")

    sys.path.insert(0, "/usr/src/paperless/src")
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "paperless.settings")
    try:
        import django

        django.setup()
        from django.contrib.auth import get_user_model
        from django.db import close_old_connections, connection
        from documents.models import Document, PaperlessTask
        from paperless.celery import app as celery_app
    except Exception as exc:  # pragma: no cover - reported in the container
        failed("bootstrap Django", type(exc).__name__)

    test_user = None
    task_id = None
    document_id = None

    try:
        try:
            acl_enabled = os.getenv("PAPERLESS_OCR_ACL_ENABLED", "false").strip().lower()
            assert acl_enabled in {"1", "true", "yes", "on"}, "OCR_ACL_ENABLED não está ativo"
            with connection.cursor() as cursor:
                cursor.execute("SELECT 1")
                assert cursor.fetchone()[0] == 1, "banco indisponível"
            with celery_app.connection_for_read() as broker:
                broker.ensure_connection(max_retries=0)
            mock_response = httpx.get("http://ocr-mock:8080/health", timeout=3)
            assert mock_response.status_code == 200, "OCR Mock indisponível"
            validate_mock_health(mock_response.json())
            passed("serviços disponíveis (Paperless, banco, broker e OCR Mock); OCR_ACL_ENABLED=True")
        except Exception as exc:
            failed("disponibilidade/configuração", str(exc))

        try:
            User = get_user_model()
            test_user = User.objects.create_superuser(
                username=username,
                email=f"{username}@example.invalid",
                password=password,
            )
            passed("autenticação temporária preparada; credenciais omitidas dos logs")
        except Exception as exc:
            failed("preparação da autenticação", type(exc).__name__)

        try:
            with httpx.Client(
                base_url=BASE_URL,
                auth=(username, password),
                timeout=15,
                follow_redirects=True,
            ) as client:
                response = client.post(
                    "/api/documents/post_document/",
                    files={"document": (filename, png, "image/png")},
                )
                assert response.status_code == 200, f"upload HTTP {response.status_code}"
                task_id = response.json()
                assert isinstance(task_id, str) and task_id, "API não retornou task ID"
            print(f"TASK_ID={task_id}", flush=True)
            passed("upload pela API HTTP real; task ID recebido")
        except Exception as exc:
            failed("upload HTTP", str(exc))

        try:
            deadline = time.monotonic() + TIMEOUT_SECONDS
            delay = 0.1
            task = None
            while time.monotonic() < deadline:
                close_old_connections()
                task = PaperlessTask.objects.filter(task_id=task_id).first()
                if task and task.status in {
                    PaperlessTask.Status.FAILURE,
                    PaperlessTask.Status.REVOKED,
                }:
                    error_type = (task.result_data or {}).get("error_type", "unknown")
                    failed("task Celery", f"status={task.status}; error_type={error_type}")
                if task and task.status == PaperlessTask.Status.SUCCESS:
                    break
                time.sleep(min(delay, max(0, deadline - time.monotonic())))
                delay = min(delay * 1.6, 1.0)
            assert task is not None, "task não apareceu no banco"
            assert task.status == PaperlessTask.Status.SUCCESS, (
                f"timeout após {TIMEOUT_SECONDS:g}s; último status={task.status}"
            )
            passed("task Celery concluída com sucesso")
        except SystemExit:
            raise
        except Exception as exc:
            failed("task Celery", str(exc))

        try:
            document = Document.objects.filter(original_filename=filename).order_by("-id").first()
            assert document is not None, "documento não foi persistido"
            document_id = document.pk
            assert document.content == "OCR mock result", "conteúdo não corresponde ao OCR Mock"
            assert document.archive_path is not None and document.archive_path.is_file(), (
                "PDF de arquivo não foi criado"
            )
            archive_digest = hashlib.sha256(document.archive_path.read_bytes()).hexdigest()
            assert archive_digest == EXPECTED_ARCHIVE_SHA256, (
                "PDF persistido não corresponde ao artefato do OCR Mock"
            )
            print(f"DOCUMENT_ID={document_id}", flush=True)
            passed("documento persistido; conteúdo e PDF de arquivo conferidos")
        except Exception as exc:
            failed("persistência/conteúdo/arquivo", str(exc))

        try:
            with httpx.Client(
                base_url=BASE_URL,
                auth=(username, password),
                timeout=15,
                follow_redirects=True,
            ) as client:
                response = client.get(
                    "/api/documents/",
                    params={"query": "OCR mock result"},
                )
            assert response.status_code == 200, f"busca HTTP {response.status_code}"
            result = response.json()
            ids = {item["id"] for item in result.get("results", [])}
            assert document_id in ids, "documento recém-criado ausente nos resultados da busca"
            passed("busca pela API HTTP encontrou o documento recém-criado")
        except Exception as exc:
            failed("busca HTTP", str(exc))
    finally:
        if test_user is not None:
            test_user.set_unusable_password()
            test_user.save(update_fields=["password"])


if __name__ == "__main__":
    main()
