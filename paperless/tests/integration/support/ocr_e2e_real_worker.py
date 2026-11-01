# ruff: noqa: INP001
"""Real recognition expectations, independent of OCR server/engine modules."""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import httpx
from ocr_e2e_runtime import CONTEXT
from ocr_e2e_runtime import authenticated_client
from ocr_e2e_runtime import bootstrap
from ocr_e2e_runtime import check
from ocr_e2e_runtime import document_for_task
from ocr_e2e_runtime import passed
from ocr_e2e_runtime import result
from ocr_e2e_runtime import search
from ocr_e2e_runtime import services_available
from ocr_e2e_runtime import stage
from ocr_e2e_runtime import upload
from ocr_e2e_runtime import wait_for_task

WORDS = ("BIBLIOTECA", "DOCUMENTO", "CENTRAL")
EXPECTED_PAGES = 1


def recognized(text):
    normalized = " ".join(text.upper().split())
    words = set(re.findall(r"\w+", normalized))
    check(set(WORDS) <= words, "EXPECTED_OCR_WORDS_MISSING")


def make_scanned_png(seed):
    """2400x1100 RGB at 300 DPI; bundled Pillow font; pixels only.

    The phrase is fixed, 90px black glyphs on white. A 128-bit visual mark
    beneath the text varies the actual raster bytes without OCR expectations.
    Pillow's bundled default font needs no host fonts or network downloads.
    """
    from PIL import Image
    from PIL import ImageDraw
    from PIL import ImageFont

    image = Image.new("RGB", (2400, 1100), "white")
    draw = ImageDraw.Draw(image)
    font = ImageFont.load_default(size=90)
    phrase = " ".join(WORDS)
    box = draw.textbbox((0, 0), phrase, font=font)
    check(box[2] - box[0] < 2200, "FIXTURE_TEXT_TOO_WIDE")
    draw.text((120, 330), phrase, font=font, fill="black")
    check(re.fullmatch(r"[a-f0-9]{32}", seed), "INVALID_VISUAL_SEED")
    for bit in range(128):
        if int(seed, 16) & (1 << bit):
            x = 120 + (bit % 32) * 5
            y = 900 + (bit // 32) * 5
            draw.rectangle((x, y, x + 3, y + 3), fill="black")
    output = io.BytesIO()
    image.save(output, format="PNG", dpi=(300, 300))
    return output.getvalue()


def validate_real_health(payload):
    check(isinstance(payload, dict), "INVALID_REAL_HEALTH")
    check(payload.get("engine") == "ocrmypdf-tesseract", "TESSERACT_NOT_SELECTED")
    check(
        payload.get("status") == "ok" and payload.get("ready") is True,
        "TESSERACT_NOT_READY",
    )
    # DEV-04 may add metadata; do not compare the full JSON object.


def prerequisites(filename, png):
    from paperless_ocr_acl.parser import ACLDocumentParser
    from paperless_ocr_acl.parser import OCRACLConfig
    from paperless_ocr_acl.parser import route_to_acl_if_eligible

    from paperless.config import OcrConfig
    from paperless.config import RemoteOCRConfig
    from paperless.models import ApplicationConfiguration
    from paperless.parsers.registry import get_parser_registry

    stage("prerequisites_real")
    services_available()
    # BaseConfig would create a row if missing. Require migrations instead.
    check(
        ApplicationConfiguration.objects.exists(),
        "APPLICATION_CONFIGURATION_MISSING",
    )
    ocr, remote, acl = OcrConfig(), RemoteOCRConfig(), OCRACLConfig()
    check(str(ocr.mode) == "auto", "EFFECTIVE_MODE_NOT_AUTO")
    check(str(ocr.output_type) == "pdf", "EFFECTIVE_OUTPUT_NOT_PDF")
    check(remote.remote_ocr_by_default, "EFFECTIVE_REMOTE_MODE_NOT_ALWAYS")
    check(str(ocr.archive_file_generation) != "never", "EFFECTIVE_ARCHIVE_DISABLED")
    languages = json.loads(os.environ["OCR_E2E_AVAILABLE_LANGUAGES"])
    check(
        bool(ocr.language) and set(ocr.language.split("+")) <= set(languages),
        "EFFECTIVE_LANGUAGE_UNAVAILABLE",
    )
    check(acl.endpoint == "http://ocr-mock:8080", "ACL_ENDPOINT_OUTSIDE_TEST_NETWORK")
    check(bool(acl.api_token), "ACL_TOKEN_MISSING")
    check(len(png) <= acl.max_document_bytes, "FIXTURE_EXCEEDS_ACL_LIMIT")
    # Use the same registry selection and eligibility check as the consumer.
    # No parser instance, parse call or global registry/configuration mutation.
    selected = get_parser_registry().get_parser_for_file(
        "image/png",
        filename,
        allow_remote=remote.remote_ocr_by_default,
    )
    routed = route_to_acl_if_eligible(
        selected,
        "image/png",
        allow_remote=remote.remote_ocr_by_default,
        ocr_mode=str(ocr.mode),
        output_type=str(ocr.output_type),
        ocr_config=ocr,
    )
    check(routed is ACLDocumentParser, "EFFECTIVE_CONFIGURATION_NOT_ACL_ELIGIBLE")
    with httpx.Client(timeout=15, trust_env=False) as client:
        health = client.get(acl.endpoint + "/health")
    check(health.status_code == 200, "OCR_HEALTH_HTTP_FAILED")
    validate_real_health(health.json())
    for tool in ("pdfinfo", "pdftotext", "pdftoppm"):
        check(shutil.which(tool), "PDF_TOOLS_MISSING")
    passed("serviços e configuração efetiva compatíveis com ACL/Tesseract")


def pdf_command(command):
    response = subprocess.run(command, capture_output=True, check=False, timeout=15)
    check(response.returncode == 0, "PDF_TOOL_FAILED")
    return response.stdout


def validate_archive(path):
    check(path.read_bytes().startswith(b"%PDF-"), "ARCHIVE_NOT_PDF")
    info = pdf_command(["pdfinfo", str(path)]).decode("utf-8", errors="replace")
    pages = re.search(r"(?m)^Pages:\s+(\d+)\s*$", info)
    check(
        pages and int(pages.group(1)) == EXPECTED_PAGES,
        "ARCHIVE_PAGE_COUNT_MISMATCH",
    )
    text = pdf_command(["pdftotext", "-enc", "UTF-8", str(path), "-"]).decode("utf-8")
    recognized(text)
    # Render the persisted page too, proving its contents are decodable.
    raster = pdf_command(
        ["pdftoppm", "-f", "1", "-singlefile", "-scale-to", "600", str(path)],
    )
    from PIL import Image

    with Image.open(io.BytesIO(raster)) as image:
        image.load()
        check(min(image.size) > 0, "ARCHIVE_UNREADABLE")


def main():
    bootstrap()
    stage("scanned_fixture")
    png = make_scanned_png(os.environ["OCR_E2E_VISUAL_SEED"])
    prerequisites(os.environ["OCR_E2E_FILENAME"], png)
    with authenticated_client() as client:
        task = wait_for_task(upload(client, png))
        document = document_for_task(task)
        recognized(document.content)
        check(document.page_count == EXPECTED_PAGES, "DOCUMENT_PAGE_COUNT_MISMATCH")
        stage("searchable_archive")
        validate_archive(Path(document.archive_path))
        passed("documento e PDF persistidos; página legível e palavras reconhecidas")
        search(client, document.pk, " ".join(WORDS))
        result(
            archive_sha256=hashlib.sha256(
                document.archive_path.read_bytes(),
            ).hexdigest(),
        )


def verify_remote():
    bootstrap()
    from paperless_ocr_acl.parser import OCRACLConfig

    from documents.models import Document

    context = json.loads(os.environ["OCR_E2E_REMOTE_CONTEXT"])
    CONTEXT.update(
        {key: context[key] for key in ("task_id", "document_id", "operation_id")},
    )
    stage("remote_artifact_integrity")
    acl = OCRACLConfig()
    check(acl.endpoint == "http://ocr-mock:8080", "ACL_ENDPOINT_OUTSIDE_TEST_NETWORK")
    operation = context["operation_id"]
    check(re.fullmatch(r"[A-Za-z0-9_-]{1,200}", operation), "INVALID_OPERATION_ID")
    with httpx.Client(
        base_url=acl.endpoint,
        headers={
            "Authorization": f"Bearer {acl.api_token}",
            "X-Correlation-ID": context["task_id"],
        },
        timeout=15,
        follow_redirects=False,
        trust_env=False,
    ) as client:
        response = client.get(f"/v1/ocr-jobs/{operation}")
    check(response.status_code == 200, "REMOTE_RESULT_HTTP_FAILED")
    payload = response.json()
    check(payload.get("operation_id") == operation, "REMOTE_OPERATION_MISMATCH")
    check(payload.get("status") == "completed", "REMOTE_OPERATION_NOT_COMPLETED")
    check(payload.get("engine") == "ocrmypdf-tesseract", "REMOTE_ENGINE_NOT_TESSERACT")
    if "page_count" in payload:
        check(payload["page_count"] == EXPECTED_PAGES, "REMOTE_PAGE_COUNT_MISMATCH")
    recognized(payload.get("text", ""))
    artifacts = [
        item
        for item in payload.get("artifacts", [])
        if item.get("id") == "archive-pdf"
        and item.get("media_type") == "application/pdf"
    ]
    check(len(artifacts) == 1, "REMOTE_ARCHIVE_METADATA_MISSING")
    artifact = artifacts[0]
    check(
        isinstance(artifact.get("sha256"), str)
        and re.fullmatch(r"[a-f0-9]{64}", artifact["sha256"]),
        "REMOTE_ARCHIVE_SHA256_INVALID",
    )
    document = Document.objects.get(pk=context["document_id"])
    archive = document.archive_path.read_bytes()
    check(len(archive) == artifact.get("size_bytes"), "REMOTE_ARCHIVE_SIZE_MISMATCH")
    check(
        hashlib.sha256(archive).hexdigest()
        == context["archive_sha256"]
        == artifact["sha256"],
        "REMOTE_ARCHIVE_SHA256_MISMATCH",
    )
    passed(
        "operação Tesseract correlacionada; SHA-256 do archive igual ao artifact remoto",
    )
    result()
