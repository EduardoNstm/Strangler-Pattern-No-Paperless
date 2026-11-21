"""Paperless adapter package for the versioned OCR service."""

from paperless_ocr_acl.parser import ACLDocumentParser
from paperless_ocr_acl.parser import OCRACLParseError
from paperless_ocr_acl.parser import acl_feature_enabled
from paperless_ocr_acl.parser import route_to_acl_if_eligible
from paperless_ocr_acl.comparison import ComparisonResult, compare_ocr
from paperless_ocr_acl.client import OCRACLConfig

__all__ = [
    "compare_ocr",
    "ComparisonResult",
    "OCRACLConfig",
    "ACLDocumentParser",
    "OCRACLParseError",
    "acl_feature_enabled",
    "route_to_acl_if_eligible",
]
