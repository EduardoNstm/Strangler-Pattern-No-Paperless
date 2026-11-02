"""Regenerate the synthetic corpus. Pillow is needed only for regeneration.

No input documents, OCR tools or PDF libraries are used. Font/Pillow versions
can change raster bytes; review regenerated files and manifest together.
"""

from __future__ import annotations

import hashlib
import io
import json
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent
DIGITAL = "DIGITAL BLUE DOCUMENT"
SCANNED = "SCANNED ORANGE DOCUMENT"
PORTUGUESE = "AÇÃO CAFÉ ÓRGÃO SAÚDE INFORMAÇÃO"


def image(text="", *, alpha=False):
    canvas = Image.new(
        "RGBA" if alpha else "RGB",
        (1800, 600),
        (255, 255, 255, 0) if alpha else "white",
    )
    if text:
        for name in (
            "DejaVuSans.ttf",
            "C:/Windows/Fonts/arial.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        ):
            try:
                font = ImageFont.truetype(name, 64)
                break
            except OSError:
                continue
        else:
            raise RuntimeError("Install a TrueType font before regenerating fixtures")
        ImageDraw.Draw(canvas).text((100, 220), text, font=font, fill="black")
    return canvas


def pdf(pages):
    """Small PDF writer: a page is digital text or a JPEG image, never both."""
    objects = [b"", b""]
    kids = []
    for text, raster in pages:
        page_id = len(objects) + 1
        kids.append(f"{page_id} 0 R")
        if raster is None:
            stream = f"BT /F1 16 Tf 30 80 Td ({text}) Tj ET".encode("ascii")
            resource = b"<< /Font << /F1 << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> >> >>"
        else:
            stream = b"q 432 0 0 144 0 0 cm /Im0 Do Q"
            resource = f"<< /XObject << /Im0 {page_id + 2} 0 R >> >>".encode()
        objects.extend(
            [
                b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 432 144] /Resources "
                + resource
                + f" /Contents {page_id + 1} 0 R >>".encode(),
                f"<< /Length {len(stream)} >>\nstream\n".encode()
                + stream
                + b"\nendstream",
            ]
        )
        if raster is not None:
            output = io.BytesIO()
            raster.save(output, "JPEG", quality=95)
            data = output.getvalue()
            objects.append(
                f"<< /Type /XObject /Subtype /Image /Width 1800 /Height 600 /ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /DCTDecode /Length {len(data)} >>\nstream\n".encode()
                + data
                + b"\nendstream"
            )
    objects[0] = b"<< /Type /Catalog /Pages 2 0 R >>"
    objects[1] = (
        f"<< /Type /Pages /Kids [{' '.join(kids)}] /Count {len(kids)} >>".encode()
    )
    output = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = [0]
    for index, obj in enumerate(objects, 1):
        offsets.append(len(output))
        output.extend(f"{index} 0 obj\n".encode() + obj + b"\nendobj\n")
    xref = len(output)
    output.extend(f"xref\n0 {len(offsets)}\n0000000000 65535 f \n".encode())
    for offset in offsets[1:]:
        output.extend(f"{offset:010d} 00000 n \n".encode())
    output.extend(
        f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    )
    return bytes(output)


def main():
    entries = []

    def save(identifier, filename, data, mime, language, words, layers, accents=()):
        (ROOT / filename).write_bytes(data)
        entries.append(
            dict(
                id=identifier,
                file=filename,
                mime=mime,
                pages=len(layers),
                language=language,
                expected_words=words.split(),
                expected_accents=list(accents),
                text_layer_by_page=layers,
                input_sha256=hashlib.sha256(data).hexdigest(),
            )
        )

    scan = image(SCANNED)
    save(
        "digital",
        "digital.pdf",
        pdf([(DIGITAL, None)]),
        "application/pdf",
        "eng",
        DIGITAL,
        [True],
    )
    save(
        "scanned",
        "scanned.pdf",
        pdf([(None, scan)]),
        "application/pdf",
        "eng",
        SCANNED,
        [False],
    )
    save(
        "mixed",
        "mixed.pdf",
        pdf([(DIGITAL, None), (None, scan)]),
        "application/pdf",
        "eng",
        DIGITAL + " " + SCANNED,
        [True, False],
    )
    for identifier, filename, canvas, fmt, language, words, accents in (
        ("alpha", "alpha.png", image(SCANNED, alpha=True), "PNG", "eng", SCANNED, ()),
        ("jpeg", "document.jpg", scan, "JPEG", "eng", SCANNED, ()),
        (
            "portuguese",
            "portuguese.png",
            image(PORTUGUESE),
            "PNG",
            "por",
            PORTUGUESE,
            PORTUGUESE.split(),
        ),
    ):
        output = io.BytesIO()
        canvas.save(output, fmt, dpi=(300, 300))
        save(
            identifier,
            filename,
            output.getvalue(),
            "image/jpeg" if fmt == "JPEG" else "image/png",
            language,
            words,
            [False],
            accents,
        )
    save(
        "blank",
        "blank.pdf",
        pdf([(None, image())]),
        "application/pdf",
        "eng",
        "",
        [False],
    )
    (ROOT / "manifest.json").write_text(
        json.dumps(
            {
                "description": "Synthetic TEST-02 inputs. Hashes describe inputs, never generated OCR PDFs.",
                "fixtures": entries,
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )


if __name__ == "__main__":
    main()
