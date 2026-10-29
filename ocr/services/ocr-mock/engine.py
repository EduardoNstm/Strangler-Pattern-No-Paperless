from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

ENGINE = os.getenv("OCR_ENGINE", "mock").strip().lower()
OCR_TIMEOUT_SECONDS = int(os.getenv("OCR_ENGINE_TIMEOUT_SECONDS", "120"))
DEFAULT_LANGUAGE = os.getenv("OCR_ENGINE_LANGUAGE", "eng")

EXTENSOES = {
    "application/pdf": ".pdf",
    "image/png": ".png",
    "image/jpeg": ".jpg",
}


class EngineError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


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


def _motor_mock(document: bytes, mime_type: str, language: str) -> tuple[str, bytes]:
    return "OCR mock result", PDF_MOCK


def _achatar_transparencia(imagem: Path) -> None:
    """O ocrmypdf recusa imagem com canal alfa, e print de tela quase sempre tem."""
    try:
        from PIL import Image
    except ImportError:
        return

    try:
        with Image.open(imagem) as aberta:
            if aberta.mode not in {"RGBA", "LA", "PA"} and "transparency" not in aberta.info:
                return
            com_alfa = aberta.convert("RGBA")
            sobre_branco = Image.new("RGB", com_alfa.size, (255, 255, 255))
            sobre_branco.paste(com_alfa, mask=com_alfa.split()[3])
        sobre_branco.save(imagem)
    except OSError:
        return


def _motor_tesseract(document: bytes, mime_type: str, language: str) -> tuple[str, bytes]:
    if shutil.which("ocrmypdf") is None:
        raise EngineError("engine_unavailable")

    idioma = language if language else DEFAULT_LANGUAGE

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

        try:
            concluido = subprocess.run(
                comando,
                capture_output=True,
                timeout=OCR_TIMEOUT_SECONDS,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise EngineError("deadline_exceeded") from exc

        if concluido.returncode != 0 or not saida.is_file():
            # 2 e o codigo do ocrmypdf para arquivo de entrada invalido; o resto
            # e falha do proprio motor, que vale retentar.
            raise EngineError("input_invalid" if concluido.returncode == 2 else "engine_failed")

        return _texto_do_pdf(saida, texto), saida.read_bytes()


def _texto_do_pdf(pdf: Path, sidecar: Path) -> str:
    """Prefere o texto do PDF final; cai para o sidecar quando nao der."""
    if shutil.which("pdftotext") is not None:
        extracao = pdf.with_suffix(".extraido.txt")
        resultado = subprocess.run(
            ["pdftotext", "-q", str(pdf), str(extracao)],
            capture_output=True,
            timeout=OCR_TIMEOUT_SECONDS,
            check=False,
        )
        if resultado.returncode == 0 and extracao.is_file():
            conteudo = extracao.read_text(encoding="utf-8", errors="replace").strip()
            if conteudo:
                return conteudo

    if not sidecar.is_file():
        return ""
    conteudo = sidecar.read_text(encoding="utf-8", errors="replace").strip()
    if conteudo.startswith("[OCR skipped on page"):
        return ""
    return conteudo


MOTORES = {
    "mock": _motor_mock,
    "tesseract": _motor_tesseract,
}


def nome_do_motor() -> str:
    return "ocr-mock" if ENGINE == "mock" else "ocrmypdf-tesseract"


def versao_do_motor() -> str:
    if ENGINE == "mock":
        return "1.0"
    try:
        saida = subprocess.run(
            ["ocrmypdf", "--version"],
            capture_output=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return "desconhecida"
    return saida.stdout.decode().strip() or "desconhecida"


def processar(document: bytes, mime_type: str, language: str) -> tuple[str, bytes, str]:
    motor = MOTORES.get(ENGINE)
    if motor is None:
        raise EngineError("configuration_error")
    texto, pdf = motor(document, mime_type, language)
    return texto, pdf, hashlib.sha256(pdf).hexdigest()
