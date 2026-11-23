"""Testes End-to-End (Playwright + Python) para o fluxo Busca -> Serviço de Busca -> Exibição."""

from __future__ import annotations

import os
import secrets
import time
import uuid
from pathlib import Path
from urllib.parse import parse_qs
from urllib.parse import urlsplit

from PIL import Image, ImageDraw, ImageFont
from playwright.sync_api import Browser, Page, expect

SEARCH_E2E_TIMEOUT_S = int(os.environ.get("SEARCH_E2E_TIMEOUT_SECONDS", "180"))


def _unambiguous_token(prefix: str) -> str:
    """Gera token alfabético sem caracteres ambíguos para OCR."""
    alphabet = "ACDEFHJKMNPRTUVWXY"
    suffix = "".join(secrets.choice(alphabet) for _ in range(8))
    return f"{prefix}{suffix}"


def _build_searchable_png(tmp_path: Path, marker_token: str) -> Path:
    """Gera uma imagem PNG com token único para validar OCR + indexação + busca."""
    img_path = tmp_path / f"lab8-search-{uuid.uuid4().hex[:8]}.png"
    img = Image.new("RGB", (1200, 300), color=(255, 255, 255))
    draw = ImageDraw.Draw(img)
    font = ImageFont.load_default(size=48)
    draw.text((40, 60), "BUSCA INTEGRADA LAB", fill=(0, 0, 0), font=font)
    draw.text((40, 150), marker_token, fill=(0, 0, 0), font=font)
    img.save(img_path, format="PNG")
    return img_path


def _login_ui(page: Page, *, base_url: str, username: str, password: str) -> None:
    page.goto(f"{base_url}/accounts/login/", wait_until="networkidle")
    page.locator('input[name="login"]').fill(username)
    page.locator('input[name="password"]').fill(password)
    page.locator('button[type="submit"]').click()
    page.wait_for_url("**/dashboard**", timeout=30_000)


def _upload_and_wait_indexed(
    page: Page,
    *,
    base_url: str,
    file_path: Path,
    marker_token: str,
    timeout_s: int,
) -> int:
    """Envia documento pela UI, aguarda conclusão do consumo/OCR e visibilidade na busca."""
    file_input = page.locator('input[type="file"]').first
    with page.expect_response(
        lambda r: "/api/documents/post_document/" in r.url
        and r.request.method == "POST",
        timeout=30_000,
    ) as resp_info:
        file_input.set_input_files(str(file_path))
    upload_resp = resp_info.value
    assert upload_resp.status == 200, (
        f"Falha no upload: {upload_resp.status} {upload_resp.text()}"
    )
    task_id = upload_resp.json()
    assert isinstance(task_id, str) and task_id

    deadline = time.monotonic() + timeout_s
    doc_id: int | None = None
    while time.monotonic() < deadline:
        resp = page.request.get(f"{base_url}/api/tasks/?task_id={task_id}")
        assert resp.ok
        payload = resp.json()
        tasks = payload.get("results", []) if isinstance(payload, dict) else payload
        if tasks:
            task = tasks[0]
            status = str(task.get("status", "")).upper()
            related = task.get("related_document") or (
                (task.get("result_data") or {}).get("document_id")
            )
            if status == "SUCCESS" and related:
                doc_id = int(related)
                break
            if status == "FAILURE":
                raise AssertionError(f"Tarefa falhou: {task}")
        time.sleep(1.5)

    assert doc_id is not None, f"Timeout aguardando processamento do documento ({task_id})"

    # Aguarda propagação eventual para o índice de busca
    while time.monotonic() < deadline:
        search_resp = page.request.get(f"{base_url}/api/documents/?query={marker_token}")
        if search_resp.ok:
            data = search_resp.json()
            ids = [int(item["id"]) for item in data.get("results", [])]
            if doc_id in ids:
                return doc_id
        time.sleep(1.0)

    raise TimeoutError(
        f"Documento {doc_id} processado, mas não ficou pesquisável para '{marker_token}' em {timeout_s}s"
    )


def _search_in_documents_ui(page: Page, term: str) -> dict:
    """Executa busca na lista de documentos e aguarda resposta GET /api/documents/."""
    field = page.locator('pngx-filter-editor input[role="combobox"].form-control-sm')
    expect(field).to_be_visible(timeout=20_000)
    same_value = field.input_value() == term
    with page.expect_response(
        lambda r: (
            urlsplit(r.url).path == "/api/documents/"
            and r.request.method == "GET"
            and any(term in vals for vals in parse_qs(urlsplit(r.url).query).values())
        ),
        timeout=30_000,
    ) as pending:
        field.fill(term)
        if same_value:
            field.press("Enter")
    resp = pending.value
    assert resp.status == 200, f"Erro HTTP na busca: {resp.status}"
    expect(page.locator('pngx-document-list [role="status"].spinner-border')).to_have_count(0)
    return resp.json()


def test_search_indexed_document_and_clear_e2e(
    page: Page,
    tmp_path: Path,
    paperless_url: str,
    e2e_credentials: dict[str, str],
) -> None:
    """Fluxo E2E: Upload/OCR -> Indexação -> Busca na UI -> Exibição -> Limpar busca."""
    marker_token = _unambiguous_token("LABSEARCH")
    upload_file = _build_searchable_png(tmp_path, marker_token)

    _login_ui(
        page,
        base_url=paperless_url,
        username=e2e_credentials["username"],
        password=e2e_credentials["password"],
    )

    doc_id = _upload_and_wait_indexed(
        page,
        base_url=paperless_url,
        file_path=upload_file,
        marker_token=marker_token,
        timeout_s=SEARCH_E2E_TIMEOUT_S,
    )

    page.goto(f"{paperless_url}/documents", wait_until="networkidle")
    expect(page.locator("pngx-document-list")).to_be_visible(timeout=20_000)

    payload = _search_in_documents_ui(page, marker_token)
    assert payload["count"] == 1
    assert [int(item["id"]) for item in payload["results"]] == [doc_id]
    expect(page.locator('pngx-document-list [role="alert"]')).to_have_count(0)

    clear_btn = page.get_by_role("button", name="Clear search", exact=True)
    if clear_btn.count() > 0:
        with page.expect_response(
            lambda r: urlsplit(r.url).path == "/api/documents/" and r.request.method == "GET",
            timeout=20_000,
        ) as cleared:
            clear_btn.click()
        assert cleared.value.status == 200


def test_search_no_results_state_e2e(
    page: Page,
    paperless_url: str,
    e2e_credentials: dict[str, str],
) -> None:
    """Valida exibição limpa de estado vazio (0 resultados) sem alertas de erro."""
    _login_ui(
        page,
        base_url=paperless_url,
        username=e2e_credentials["username"],
        password=e2e_credentials["password"],
    )
    page.goto(f"{paperless_url}/documents", wait_until="networkidle")
    expect(page.locator("pngx-document-list")).to_be_visible(timeout=20_000)

    nonexistent = f"nonexistent{uuid.uuid4().hex[:10]}"
    payload = _search_in_documents_ui(page, nonexistent)
    assert payload["count"] == 0
    assert payload["results"] == []
    expect(page.locator("pngx-document-list")).to_contain_text("0 documents")
    expect(page.locator('pngx-document-list [role="alert"]')).to_have_count(0)


def test_search_permission_isolation_e2e(
    browser: Browser,
    tmp_path: Path,
    paperless_url: str,
    e2e_credentials: dict[str, str],
    e2e_viewer_credentials: dict[str, str],
) -> None:
    """Valida que um usuário sem permissão não enxerga documento privado na busca."""
    private_token = _unambiguous_token("LABPRIV")
    upload_file = _build_searchable_png(tmp_path, private_token)

    owner_ctx = browser.new_context()
    owner_page = owner_ctx.new_page()
    doc_id: int | None = None
    try:
        _login_ui(
            owner_page,
            base_url=paperless_url,
            username=e2e_credentials["username"],
            password=e2e_credentials["password"],
        )
        doc_id = _upload_and_wait_indexed(
            owner_page,
            base_url=paperless_url,
            file_path=upload_file,
            marker_token=private_token,
            timeout_s=SEARCH_E2E_TIMEOUT_S,
        )
    finally:
        owner_ctx.close()

    viewer_ctx = browser.new_context()
    viewer_page = viewer_ctx.new_page()
    try:
        _login_ui(
            viewer_page,
            base_url=paperless_url,
            username=e2e_viewer_credentials["username"],
            password=e2e_viewer_credentials["password"],
        )
        # 1. Busca global na UI não pode retornar o documento privado
        search_box = viewer_page.get_by_role("textbox", name="Search", exact=True)
        expect(search_box).to_be_visible(timeout=20_000)
        with viewer_page.expect_response(
            lambda response: (
                urlsplit(response.url).path == "/api/search/"
                and private_token
                in parse_qs(urlsplit(response.url).query).get("query", [])
            ),
            timeout=30_000,
        ) as pending_search:
            search_box.fill(private_token)
        global_response = pending_search.value
        assert global_response.status == 200, (
            f"Busca global retornou HTTP {global_response.status}"
        )
        assert global_response.json()["documents"] == [], (
            "A busca global retornou documentos para o termo privado"
        )
        dropdown = viewer_page.locator("pngx-global-search [ngbDropdownMenu]")
        expect(dropdown).to_be_visible(timeout=10_000)
        expect(dropdown).to_contain_text("No results")

        # 2. API de busca e detalhe do documento não podem vazar o registro privado
        api_search = viewer_page.request.get(
            f"{paperless_url}/api/documents/?query={private_token}"
        )
        assert api_search.status in (200, 403)
        if api_search.status == 200:
            payload = api_search.json()
            assert payload["count"] == 0, (
                f"Vazamento de permissão na busca: usuário sem acesso recebeu {payload['results']}"
            )
        doc_detail = viewer_page.request.get(f"{paperless_url}/api/documents/{doc_id}/")
        assert doc_detail.status in (403, 404)
    finally:
        viewer_ctx.close()
