from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass
from dataclasses import field
from functools import lru_cache
from pathlib import Path

ENGINE = os.getenv("OCR_ENGINE", "mock").strip().lower()
OCR_TIMEOUT_SECONDS = int(os.getenv("OCR_ENGINE_TIMEOUT_SECONDS", "120"))
DEFAULT_LANGUAGE = os.getenv("OCR_ENGINE_LANGUAGE", "eng")
READINESS_CACHE_SECONDS = 30.0
PROBE_TIMEOUT_SECONDS = 3.0
# Ghostscript rasterizes PDF pages; the other optional OCRmyPDF optimizers
# (unpaper, pngquant, jbig2) are not required by this pipeline's options.
REQUIRED_TOOLS = ("ocrmypdf", "tesseract", "pdftotext", "pdfinfo", "gs")
_READINESS_LOCK = threading.Lock()
_READINESS_CACHE: dict[tuple[str, str], tuple[float, EngineHealth]] = {}

EXTENSOES = {
    "application/pdf": ".pdf",
    "image/png": ".png",
    "image/jpeg": ".jpg",
}


class EngineError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class EngineHealth:
    ready: bool
    engine: str
    engine_version: str | None = None
    error_code: str | None = None

    def payload(self) -> dict[str, object]:
        payload: dict[str, object] = {
            "status": "ok" if self.ready else "unavailable",
            "ready": self.ready,
            "engine": self.engine,
            "contract_version": "1",
        }
        if self.engine_version is not None:
            payload["engine_version"] = self.engine_version
        if self.error_code is not None:
            payload["error_code"] = self.error_code
        return payload


@dataclass(frozen=True)
class EngineResult:
    text: str
    pdf: bytes
    page_count: int | None
    sha256: str = field(init=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "sha256", hashlib.sha256(self.pdf).hexdigest())


def _pdf_bytes() -> bytes:
    """Build a tiny structurally valid one-page PDF without external tools."""
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 144] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length 48 >>\nstream\nBT /F1 12 Tf 30 80 Td (OCR mock artifact) Tj ET\nendstream",
    ]
    output = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = [0]
    for number, body in enumerate(objects, 1):
        offsets.append(len(output))
        output.extend(f"{number} 0 obj\n".encode())
        output.extend(body)
        output.extend(b"\nendobj\n")
    xref_offset = len(output)
    output.extend(f"xref\n0 {len(offsets)}\n".encode())
    output.extend(b"0000000000 65535 f \n")
    for offset in offsets[1:]:
        output.extend(f"{offset:010d} 00000 n \n".encode())
    output.extend(
        f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref_offset}\n%%EOF\n".encode(),
    )
    return bytes(output)


PDF_MOCK = _pdf_bytes()


def _motor_mock(document: bytes, mime_type: str, language: str) -> EngineResult:
    # This PDF is built above with exactly one page; no external tools are needed.
    return EngineResult("OCR mock result", PDF_MOCK, 1)


def _achatar_transparencia(imagem: Path) -> None:
    """O ocrmypdf recusa imagem com canal alfa, e print de tela quase sempre tem."""
    try:
        from PIL import Image
    except ImportError as exc:
        raise EngineError("engine_unavailable") from exc

    try:
        with Image.open(imagem) as aberta:
            if aberta.mode not in {"RGBA", "LA", "PA"} and "transparency" not in aberta.info:
                return
            com_alfa = aberta.convert("RGBA")
            sobre_branco = Image.new("RGB", com_alfa.size, (255, 255, 255))
            sobre_branco.paste(com_alfa, mask=com_alfa.split()[3])
    except OSError as exc:
        raise EngineError("input_invalid") from exc
    sobre_branco.save(imagem)


def _executar(comando: list[str]) -> subprocess.CompletedProcess[bytes]:
    try:
        return subprocess.run(
            comando,
            capture_output=True,
            timeout=OCR_TIMEOUT_SECONDS,
            check=False,
            env={**os.environ, "LC_ALL": "C"},
        )
    except subprocess.TimeoutExpired as exc:
        raise EngineError("deadline_exceeded") from exc
    except OSError as exc:
        raise EngineError("engine_unavailable") from exc


def _idiomas_disponiveis(stdout: bytes) -> set[str]:
    return {
        linha.strip()
        for linha in stdout.decode("utf-8", errors="replace").splitlines()
        if re.fullmatch(r"[A-Za-z0-9_/-]+", linha.strip())
    }


def _validar_idiomas(idioma: str) -> None:
    resultado = _executar(["tesseract", "--list-langs"])
    if resultado.returncode != 0:
        raise EngineError("engine_failed")
    if not set(idioma.split("+")).issubset(_idiomas_disponiveis(resultado.stdout)):
        raise EngineError("language_unavailable")


def _contar_paginas(pdf: Path) -> int:
    resultado = _executar(["pdfinfo", str(pdf)])
    if resultado.returncode == 0:
        for linha in resultado.stdout.decode("utf-8", errors="replace").splitlines():
            chave, separador, valor = linha.partition(":")
            if separador and chave.strip() == "Pages" and valor.strip().isdigit():
                paginas = int(valor.strip())
                if paginas > 0:
                    return paginas
    raise EngineError("engine_failed")


def _motor_tesseract(document: bytes, mime_type: str, language: str) -> EngineResult:
    for ferramenta in ("ocrmypdf", "tesseract", "pdfinfo"):
        if shutil.which(ferramenta) is None:
            raise EngineError("engine_unavailable")

    idioma = language if language else DEFAULT_LANGUAGE
    _validar_idiomas(idioma)

    try:
        return _processar_tesseract(document, mime_type, idioma)
    except OSError as exc:
        raise EngineError("engine_failed") from exc


def _processar_tesseract(document: bytes, mime_type: str, idioma: str) -> EngineResult:
    with tempfile.TemporaryDirectory(prefix="ocr-engine-") as pasta:
        base = Path(pasta)
        entrada = base / f"entrada{EXTENSOES.get(mime_type, '.bin')}"
        saida = base / "saida.pdf"
        texto = base / "saida.txt"
        entrada.write_bytes(document)
        if mime_type != "application/pdf":
            _achatar_transparencia(entrada)

        comando = [
            "ocrmypdf",
            "--language", idioma,
            "--sidecar", str(texto),
            "--output-type", "pdf",
            "--quiet",
        ]
        if mime_type != "application/pdf":
            comando.append("--image-dpi")
            comando.append("300")
        else:
            comando.append("--skip-text")
        comando.append(str(entrada))
        comando.append(str(saida))

        concluido = _executar(comando)
        if concluido.returncode in {2, 8}:
            raise EngineError("input_invalid")
        if concluido.returncode == 3:
            raise EngineError("engine_unavailable")
        if concluido.returncode != 0 or not saida.is_file():
            raise EngineError("engine_failed")

        return EngineResult(_texto_do_pdf(saida, texto), saida.read_bytes(), _contar_paginas(saida))


def _texto_do_pdf(pdf: Path, sidecar: Path) -> str:
    """Use the final PDF, including text on pages skipped by --skip-text."""
    falha = "engine_unavailable"
    if shutil.which("pdftotext") is not None:
        extracao = pdf.with_suffix(".extraido.txt")
        resultado = _executar(["pdftotext", "-q", "-enc", "UTF-8", str(pdf), str(extracao)])
        if resultado.returncode == 0 and extracao.is_file():
            # Empty text is a valid result. Do not replace it with sidecar markers.
            return extracao.read_text(encoding="utf-8", errors="replace").strip()
        falha = "engine_failed"

    if not sidecar.is_file():
        raise EngineError(falha)
    conteudo = sidecar.read_text(encoding="utf-8", errors="replace").strip()
    if re.search(r"\[OCR skipped on page[^\]\r\n]*\]", conteudo):
        # This sidecar is incomplete, even if it also contains recognized text.
        # Report a tool failure instead of storing a partial document.
        raise EngineError(falha)
    return conteudo


MOTORES = {
    "mock": _motor_mock,
    "tesseract": _motor_tesseract,
}


def nome_do_motor() -> str:
    return {"mock": "ocr-mock", "tesseract": "ocrmypdf-tesseract"}.get(
        ENGINE, "unknown"
    )


@lru_cache(maxsize=2)
def _versao_identificada(motor: str) -> str | None:
    # Resolve once per process, including failures. Never expose raw tool output.
    if motor == "mock":
        return "1.0"
    if motor != "tesseract":
        return None
    try:
        saida = subprocess.run(
            ["ocrmypdf", "--version"],
            capture_output=True,
            timeout=PROBE_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    version = saida.stdout.decode("utf-8", errors="replace").strip()
    if saida.returncode == 0 and re.fullmatch(
        r"[0-9]+(?:\.[0-9]+){1,3}(?:(?:a|b|rc|\.post|\.dev)[0-9]+)?", version
    ):
        return version
    return None


def versao_do_motor() -> str | None:
    return _versao_identificada(ENGINE)


def _verificar_prontidao() -> EngineHealth:
    name = nome_do_motor()
    if ENGINE == "mock":
        return EngineHealth(True, name, versao_do_motor())
    if ENGINE not in MOTORES:
        return EngineHealth(False, name, error_code="configuration_error")
    version = versao_do_motor()
    if any(shutil.which(tool) is None for tool in REQUIRED_TOOLS):
        return EngineHealth(False, name, version, "engine_unavailable")
    try:
        from PIL import Image  # noqa: F401 - required for image inputs
    except ImportError:
        return EngineHealth(False, name, version, "engine_unavailable")
    if version is None:
        return EngineHealth(False, name, error_code="engine_version_unavailable")
    if not re.fullmatch(r"[A-Za-z0-9_-]+(?:\+[A-Za-z0-9_-]+)*", DEFAULT_LANGUAGE):
        return EngineHealth(False, name, version, "configuration_error")
    try:
        languages = subprocess.run(
            ["tesseract", "--list-langs"],
            capture_output=True,
            timeout=PROBE_TIMEOUT_SECONDS,
            check=False,
            env={**os.environ, "LC_ALL": "C"},
        )
    except subprocess.TimeoutExpired:
        return EngineHealth(False, name, version, "readiness_timeout")
    except OSError:
        return EngineHealth(False, name, version, "engine_unavailable")
    if languages.returncode != 0:
        return EngineHealth(False, name, version, "engine_unavailable")
    if not set(DEFAULT_LANGUAGE.split("+")).issubset(
        _idiomas_disponiveis(languages.stdout)
    ):
        return EngineHealth(False, name, version, "language_unavailable")
    return EngineHealth(True, name, version)


def verificar_prontidao() -> EngineHealth:
    # Recheck tools/languages at most every 30s; versions stay cached until restart.
    # This lock is independent of the service job lock, including during probes.
    key = (ENGINE, DEFAULT_LANGUAGE)
    with _READINESS_LOCK:
        cached = _READINESS_CACHE.get(key)
        if cached is not None and time.monotonic() < cached[0]:
            return cached[1]
        health = _verificar_prontidao()
        _READINESS_CACHE.clear()
        _READINESS_CACHE[key] = (time.monotonic() + READINESS_CACHE_SECONDS, health)
        return health


def processar(document: bytes, mime_type: str, language: str) -> EngineResult:
    motor = MOTORES.get(ENGINE)
    if motor is None:
        raise EngineError("configuration_error")
    return motor(document, mime_type, language)
