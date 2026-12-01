"""Probe executado no container paperless para validar o roteamento da ACL OCR."""

from __future__ import annotations

import json

from paperless.config import OcrConfig, RemoteOCRConfig
from paperless.parsers.tesseract import RasterisedDocumentParser
from paperless_ocr_acl.parser import route_to_acl_if_eligible

ocr_config = OcrConfig()
remote_config = RemoteOCRConfig()
mimes = ("application/pdf", "image/png", "image/jpeg")

decisions = {
    mime: route_to_acl_if_eligible(
        RasterisedDocumentParser,
        mime,
        allow_remote=remote_config.remote_ocr_by_default,
        ocr_mode=str(ocr_config.mode),
        output_type=str(ocr_config.output_type),
        ocr_config=ocr_config,
    ).name
    for mime in mimes
}

print(
    json.dumps(
        {
            "remote_allowed": remote_config.remote_ocr_by_default,
            "decisions": decisions,
        }
    )
)
