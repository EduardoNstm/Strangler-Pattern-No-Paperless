"""Paperless adapter package for the versioned OCR service."""

from paperless_ocr_acl.parser import ACLDocumentParser
from paperless_ocr_acl.parser import OCRACLParseError
from paperless_ocr_acl.parser import acl_feature_enabled
from paperless_ocr_acl.parser import route_to_acl_if_eligible

__all__ = [
    "ACLDocumentParser",
    "OCRACLParseError",
    "acl_feature_enabled",
    "route_to_acl_if_eligible",
]
