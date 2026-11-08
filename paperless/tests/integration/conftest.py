# ruff: noqa: INP001
"""Register only the infrastructure shared by the OCR integration targets."""

from support.ocr_e2e_harness import e2e_authentication  # noqa: F401
from support.ocr_e2e_harness import e2e_timeout_seconds  # noqa: F401
from support.ocr_e2e_harness import integration_compose  # noqa: F401
