"""Immutable local delivery metadata, emitted only after full acceptance."""

# ruff: noqa: INP001

import json
import re
from pathlib import Path

from source_fingerprint import fingerprint

CORE_SERVICES = {"paperless", "ocr-mock", "search-service", "search-backend", "db", "broker"}
SOURCE_SERVICES = {"paperless", "ocr-mock", "search-service"}
REQUIRED_PROOFS = {
    "real_composition_and_source_identity", "e2e", "ui",
    "alert_rules_firing_and_recovery",
}
IMAGE_VARIABLES = {
    "paperless": "PAPERLESS_INTEGRATION_IMAGE",
    "ocr-mock": "OCR_SERVICE_IMAGE",
    "search-service": "SEARCH_SERVICE_IMAGE",
    "search-backend": "OPENSEARCH_IMAGE",
}


def validate_manifest(manifest):
    if (
        not isinstance(manifest, dict)
        or set(manifest) != {"version", "images", "source_sha256", "proofs"}
        or type(manifest["version"]) is not int
        or manifest["version"] != 1
        or not isinstance(manifest["images"], dict)
        or not CORE_SERVICES.issubset(manifest["images"])
        or not isinstance(manifest["source_sha256"], dict)
        or set(manifest["source_sha256"]) != SOURCE_SERVICES
        or not isinstance(manifest["proofs"], list)
        or any(not isinstance(proof, str) for proof in manifest["proofs"])
        or not REQUIRED_PROOFS.issubset(manifest["proofs"])
    ):
        raise ValueError("RELEASE_ACCEPTANCE_REQUIRED")
    for service, image in manifest["images"].items():
        if (
            not isinstance(service, str)
            or not re.fullmatch(r"[a-z][a-z0-9-]{0,62}", service)
            or not isinstance(image, str)
            or not re.fullmatch(r"sha256:[0-9a-f]{64}", image)
        ):
            raise ValueError("RELEASE_IMMUTABLE_IMAGES_REQUIRED")
    if any(
        not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value)
        for value in manifest["source_sha256"].values()
    ):
        raise ValueError("RELEASE_SOURCE_IDENTITY_REQUIRED")
    return manifest


def write_manifest(path, summary):
    if summary.get("status") != "passed" or summary.get("exit_code") != 0:
        raise ValueError("RELEASE_ACCEPTANCE_REQUIRED")
    manifest = validate_manifest({
        "version": 1,
        "images": summary.get("images"),
        "source_sha256": summary.get("source_sha256"),
        "proofs": sorted(set(summary.get("passed", []))),
    })
    Path(path).write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return manifest


def load_manifest(path, root):
    manifest = validate_manifest(json.loads(Path(path).read_text(encoding="utf-8")))
    # Bind mounts (notably search_bootstrap) must come from the accepted source,
    # even when every container is prebuilt. Never promote a different checkout.
    if fingerprint(root) != manifest["source_sha256"]["paperless"]:
        raise ValueError("RELEASE_CHECKOUT_SOURCE_MISMATCH")
    return manifest


def verify_local_images(manifest, command):
    for service, image in manifest["images"].items():
        metadata = json.loads(command(["docker", "image", "inspect", image]))[0]
        if metadata.get("Id") != image:
            raise ValueError("RELEASE_IMAGE_IDENTITY_MISMATCH")
        if service in SOURCE_SERVICES and (
            (metadata.get("Config", {}).get("Labels") or {}).get("io.lilly.source-sha256")
            != manifest["source_sha256"][service]
        ):
            raise ValueError("RELEASE_IMAGE_SOURCE_MISMATCH")
