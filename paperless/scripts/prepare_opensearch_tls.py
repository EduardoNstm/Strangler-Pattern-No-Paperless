"""Prepare a private development CA, DNS-valid node certificate and service user.

Requires cryptography and the selected OpenSearch image locally. Only writes a
new directory inside paperless/tmp; never changes an existing configuration.
"""

# ruff: noqa: INP001, T201
from __future__ import annotations

import argparse
import io
import os
import re
import subprocess
import tarfile
import uuid
from datetime import UTC
from datetime import datetime
from datetime import timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def docker(arguments, *, env=None):
    result = subprocess.run(
        ["docker", *arguments],
        capture_output=True,
        check=False,
        env=env,
        timeout=60,
    )
    if result.returncode:
        raise RuntimeError("Docker/image unavailable; no TLS configuration prepared.")
    return result.stdout


def prepare(image):
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import ExtendedKeyUsageOID
    from cryptography.x509.oid import NameOID

    password = uuid.uuid4().hex + "Aa9!"
    env = {**os.environ, "COMPOSITION_BACKEND_PASSWORD": password}
    hashed = docker(
        [
            "run",
            "--rm",
            "--network",
            "none",
            "--pull=never",
            "-e",
            "COMPOSITION_BACKEND_PASSWORD",
            "--entrypoint",
            "bash",
            image,
            "-c",
            '/usr/share/opensearch/plugins/opensearch-security/tools/hash.sh -p "$COMPOSITION_BACKEND_PASSWORD"',
        ],
        env=env,
    ).decode("utf-8")
    matches = re.findall(r"\$2[aby]\$\d{2}\$[./A-Za-z0-9]{53}", hashed)
    if len(matches) != 1:
        raise RuntimeError("OpenSearch password hashing failed.")
    archive = docker(
        [
            "run",
            "--rm",
            "--network",
            "none",
            "--pull=never",
            "--entrypoint",
            "tar",
            image,
            "-C",
            "/usr/share/opensearch/config",
            "-cf",
            "-",
            "opensearch-security",
        ],
    )
    files = {}
    with tarfile.open(fileobj=io.BytesIO(archive)) as tree:
        for member in tree.getmembers():
            path = Path(member.name)
            if (
                member.isfile()
                and len(path.parts) == 2
                and path.parts[0] == "opensearch-security"
                and path.suffix == ".yml"
            ):
                files[member.name] = tree.extractfile(member).read()
    if not files:
        raise RuntimeError("OpenSearch security configuration missing from image.")
    files["opensearch-security/internal_users.yml"] = (
        "_meta:\n  type: internalusers\n  config_version: 2\n"
        f'paperless-search:\n  hash: "{matches[0]}"\n  backend_roles: []\n'
    ).encode()
    files["opensearch-security/config.yml"] = b"""_meta:
  type: config
  config_version: 2
config:
  dynamic:
    http:
      anonymous_auth_enabled: false
    authc:
      basic_internal_auth_domain:
        http_enabled: true
        transport_enabled: true
        order: 0
        http_authenticator:
          type: basic
          challenge: true
        authentication_backend:
          type: intern
"""
    files["opensearch-security/roles.yml"] = b"""_meta:
  type: roles
  config_version: 2
paperless-search:
  # OpenSearch authorizes the bulk envelope at cluster level; each item still
  # requires the scoped index permissions below (including single-doc writes).
  cluster_permissions: [cluster_monitor, 'indices:data/write/bulk', 'indices:data/read/scroll', 'indices:data/read/scroll/clear', 'indices:admin/analyze', 'indices:admin/aliases/get', 'indices:admin/aliases/exists', 'indices:admin/aliases']
  index_permissions:
    # SEARCH discovers its active alias without an index parameter. OpenSearch
    # authorizes that metadata operation against all indexes, including when
    # the alias does not exist yet. This grants metadata only, never documents.
    - index_patterns: ['*']
      allowed_actions: ['indices:admin/analyze', 'indices:admin/aliases/get', 'indices:admin/aliases/exists']
    - index_patterns: ['search-*']
      allowed_actions: [indices_all]
"""
    files["opensearch-security/roles_mapping.yml"] = b"""_meta:
  type: rolesmapping
  config_version: 2
paperless-search:
  users: [paperless-search]
"""
    files["opensearch.yml"] = b"""cluster.name: paperless-search
node.name: search-backend
network.host: 0.0.0.0
network.publish_host: search-backend
discovery.type: single-node
plugins.security.ssl.transport.pemcert_filepath: certs/node.pem
plugins.security.ssl.transport.pemkey_filepath: certs/node-key.pem
plugins.security.ssl.transport.pemtrustedcas_filepath: certs/ca.pem
plugins.security.ssl.http.enabled: true
plugins.security.ssl.http.pemcert_filepath: certs/node.pem
plugins.security.ssl.http.pemkey_filepath: certs/node-key.pem
plugins.security.ssl.http.pemtrustedcas_filepath: certs/ca.pem
plugins.security.allow_default_init_securityindex: true
plugins.security.nodes_dn: ['CN=search-backend']
"""
    ca_key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
    node_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    now = datetime.now(UTC)
    ca_name = x509.Name(
        [
            x509.NameAttribute(
                NameOID.COMMON_NAME,
                "paperless disposable development CA",
            ),
        ],
    )
    ca = (
        x509.CertificateBuilder()
        .subject_name(ca_name)
        .issuer_name(ca_name)
        .public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(days=7))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(
            x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()),
            critical=False,
        )
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()),
            critical=False,
        )
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=True,
                crl_sign=True,
                encipher_only=None,
                decipher_only=None,
            ),
            critical=True,
        )
        .sign(ca_key, hashes.SHA256())
    )
    node = (
        x509.CertificateBuilder()
        .subject_name(
            x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "search-backend")]),
        )
        .issuer_name(ca_name)
        .public_key(node_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(days=7))
        .add_extension(
            x509.SubjectAlternativeName([x509.DNSName("search-backend")]),
            critical=False,
        )
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.SubjectKeyIdentifier.from_public_key(node_key.public_key()),
            critical=False,
        )
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()),
            critical=False,
        )
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=True,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=False,
                crl_sign=False,
                encipher_only=None,
                decipher_only=None,
            ),
            critical=True,
        )
        .add_extension(
            x509.ExtendedKeyUsage(
                [ExtendedKeyUsageOID.SERVER_AUTH, ExtendedKeyUsageOID.CLIENT_AUTH],
            ),
            critical=False,
        )
        .sign(ca_key, hashes.SHA256())
    )
    files["certs/ca.pem"] = ca.public_bytes(serialization.Encoding.PEM)
    files["certs/node.pem"] = node.public_bytes(serialization.Encoding.PEM)
    files["certs/node-key.pem"] = node_key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    # The signing key is deliberately not retained; this dev config expires in
    # seven days. Existing data/security indexes require their existing password.
    return files, password


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--image",
        default="opensearchproject/opensearch:3.2.0@sha256:23297b8d8545e129dd58c254ed08d786dc552410ba772983ad2af31048d2f04b",
    )
    args = parser.parse_args()
    files, password = prepare(args.image)
    directory = ROOT / "tmp" / ("opensearch-tls-" + uuid.uuid4().hex)
    directory.mkdir(parents=True, mode=0o700)
    for name, content in files.items():
        path = directory / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        path.chmod(0o644)  # Container uid 1000; private parent protects host access.
    env_file = directory / "tls.env"
    env_file.write_text(
        f"OPENSEARCH_CONFIG_DIR='{directory.as_posix()}'\n"
        f"OPENSEARCH_IMAGE={args.image}\n"
        "SEARCH_OPENSEARCH_USERNAME=paperless-search\n"
        f"SEARCH_OPENSEARCH_PASSWORD='{password}'\n",
        encoding="utf-8",
    )
    env_file.chmod(0o600)
    print(
        "[PASS] Private development TLS config (valid for seven days): "
        + str(env_file),
    )


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, OSError, ImportError, subprocess.TimeoutExpired):
        raise SystemExit(
            "[FAIL] TLS preparation requires cryptography, Docker and the local OpenSearch image.",
        ) from None
