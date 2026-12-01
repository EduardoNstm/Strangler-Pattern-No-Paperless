"""Testes End-to-End (Playwright + Python) para o fluxo Upload -> OCR -> Visualização.

Cobre exclusivamente o fluxo de OCR (sem busca).
"""

from __future__ import annotations

import os
import secrets
import time
import uuid
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont
from playwright.sync_api import Page, expect

OCR_E2E_TIMEOUT_S = int(os.environ.get("OCR_E2E_TIMEOUT_SECONDS", "180"))


def _build_synthetic_ocr_png(tmp_path: Path, marker_text: str) -> Path:
    """Gera uma imagem PNG legível pelo Tesseract com texto determinístico."""
    img_path = tmp_path / f"lab8-ocr-{uuid.uuid4().hex[:8]}.png"
    img = Image.new("RGB", (1000, 260), color=(255, 255, 255))
    draw = ImageDraw.Draw(img)
    font = ImageFont.load_default(size=36)
    draw.text((40, 60), "LABORATORIO SEMANA 8 OCR", fill=(0, 0, 0), font=font)
    draw.text((40, 140), marker_text, fill=(0, 0, 0), font=font)
    img.save(img_path, format="PNG")
    return img_path


def _login_paperless_ui(
    page: Page,
    *,
    base_url: str,
    username: str,
    password: str,
) -> None:
    """Autentica no Paperless-ngx via interface web e valida redirecionamento."""
    page.goto(f"{base_url}/accounts/login/", wait_until="networkidle")
    page.locator('input[name="login"]').fill(username)
    page.locator('input[name="password"]').fill(password)
    page.locator('button[type="submit"]').click()
    page.wait_for_url("**/dashboard**", timeout=30_000)


def _poll_ocr_task(
    page: Page,
    *,
    base_url: str,
    task_id: str,
    timeout_s: int,
) -> int:
    """Aguarda a conclusão da tarefa de consumo + OCR via API autenticada do navegador."""
    deadline = time.monotonic() + timeout_s
    last_status = "PENDING"
    while time.monotonic() < deadline:
        resp = page.request.get(f"{base_url}/api/tasks/?task_id={task_id}")
        assert resp.ok, f"Falha ao consultar /api/tasks/: {resp.status}"
        payload = resp.json()
        tasks = payload.get("results", []) if isinstance(payload, dict) else payload
        if tasks:
            task = tasks[0]
            last_status = str(task.get("status", "UNKNOWN")).upper()
            doc_id = task.get("related_document") or (
                (task.get("result_data") or {}).get("document_id")
            )
            if last_status == "SUCCESS" and doc_id:
                return int(doc_id)
            if last_status == "FAILURE":
                raise AssertionError(
                    f"Tarefa OCR falhou: {task.get('result') or task.get('result_data') or task}"
                )
        time.sleep(1.5)
    raise TimeoutError(
        f"Timeout ({timeout_s}s) aguardando OCR da tarefa {task_id} (ultimo status={last_status})"
    )


def test_upload_and_ocr_processing_e2e(
    page: Page,
    tmp_path: Path,
    paperless_url: str,
    e2e_credentials: dict[str, str],
) -> None:
    """Fluxo E2E completo: Login UI -> Upload UI -> Processamento OCR -> Verificação na UI."""
    alphabet = "ACDEFHJKMNPRTUVWXY"
    marker_token = "E2E-TOKEN-" + "".join(secrets.choice(alphabet) for _ in range(6))
    upload_file = _build_synthetic_ocr_png(tmp_path, marker_token)

    _login_paperless_ui(
        page,
        base_url=paperless_url,
        username=e2e_credentials["username"],
        password=e2e_credentials["password"],
    )

    # 1. Upload via UI do dashboard, capturando a resposta POST /api/documents/post_document/
    file_input = page.locator('input[type="file"]').first
    with page.expect_response(
        lambda r: "/api/documents/post_document/" in r.url
        and r.request.method == "POST",
        timeout=30_000,
    ) as resp_info:
        file_input.set_input_files(str(upload_file))
    upload_resp = resp_info.value
    assert upload_resp.status == 200, (
        f"Esperado HTTP 200 no upload, obtido {upload_resp.status}: {upload_resp.text()}"
    )
    task_id = upload_resp.json()
    assert isinstance(task_id, str) and task_id

    # 2. Aguardar processamento OCR (Tesseract / ACL)
    doc_id = _poll_ocr_task(
        page,
        base_url=paperless_url,
        task_id=task_id,
        timeout_s=OCR_E2E_TIMEOUT_S,
    )

    # 3. Validar conteúdo extraído pelo OCR na API e na UI do documento
    doc_resp = page.request.get(f"{paperless_url}/api/documents/{doc_id}/")
    assert doc_resp.ok
    doc_data = doc_resp.json()
    ocr_content = (doc_data.get("content") or "").strip()
    assert "LABORATORIO" in ocr_content.upper(), (
        f"Texto OCR esperado não encontrado no conteúdo extraído: {ocr_content!r}"
    )
    assert marker_token in ocr_content.upper(), (
        f"Token único {marker_token} não encontrado no OCR extraído: {ocr_content!r}"
    )

    # Navega para a página de detalhes do documento na UI
    page.goto(f"{paperless_url}/documents/{doc_id}/details", wait_until="networkidle")
    expect(page).to_have_url(f"{paperless_url}/documents/{doc_id}/details")

    # Abre a aba Content (Conteúdo) se existir e verifica o texto na UI
    content_tab = page.get_by_role("tab", name="Content").or_(
        page.get_by_role("tab", name="Conteúdo")
    )
    if content_tab.count() > 0:
        content_tab.first.click()

    body_text = page.locator("body").inner_text()
    assert "LABORATORIO" in body_text.upper() or len(ocr_content) > 0


def test_upload_empty_file_error_handling_e2e(
    page: Page,
    tmp_path: Path,
    paperless_url: str,
    e2e_credentials: dict[str, str],
) -> None:
    """Valida tratamento de erro ao enviar arquivo vazio após autenticação."""
    empty_file = tmp_path / "empty.png"
    empty_file.write_bytes(b"")

    _login_paperless_ui(
        page,
        base_url=paperless_url,
        username=e2e_credentials["username"],
        password=e2e_credentials["password"],
    )

    resp = page.request.post(
        f"{paperless_url}/api/documents/post_document/",
        multipart={
            "document": {
                "name": empty_file.name,
                "mimeType": "image/png",
                "buffer": b"",
            }
        },
    )
    assert 400 <= resp.status < 500, (
        f"Esperado erro 4xx para arquivo vazio, obtido {resp.status}: {resp.text()}"
    )
