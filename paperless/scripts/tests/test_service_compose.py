"""Security/isolation regressions using real Compose resolution, without a daemon."""

# ruff: noqa: INP001
from __future__ import annotations

import contextlib
import copy
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
import check_search_compose as checks  # noqa: E402
import prepare_opensearch_tls as tls  # noqa: E402
import start_service_composition as starter  # noqa: E402
import test_service_composition as runner  # noqa: E402

REVISION = "a" * 40


@unittest.skipUnless(
    shutil.which("docker"),
    "Docker Compose CLI required; daemon is not used",
)
class ComposeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        (ROOT / "tmp").mkdir(exist_ok=True)
        cls.work = tempfile.TemporaryDirectory(
            prefix="composition paths ",
            dir=ROOT / "tmp",
        )
        cls.directory = Path(cls.work.name)
        cls.empty = cls.directory / "empty.env"
        cls.empty.touch()
        cls.env = runner.environment("composition-regression", "tesseract")
        cls.env.update(
            SEARCH_SERVICE_IMAGE="search:git-" + REVISION,
            SEARCH_REVISION=REVISION,
            PAPERLESS_INTEGRATION_IMAGE="paperless:git-" + REVISION,
            OCR_SERVICE_IMAGE="ocr:git-" + REVISION,
            OCR_REVISION=REVISION,
            PAPERLESS_REVISION=REVISION,
        )
        cls.observability_env = dict(cls.env)
        for service in ("paperless", "ocr", "search"):
            token_path = cls.directory / f"{service}-metrics.token"
            token_path.write_text(f"{service}-metrics-token\n", encoding="utf-8")
            cls.observability_env[f"{service.upper()}_METRICS_TOKEN_FILE"] = str(
                token_path,
            )
        cls.observability_env.update(
            PAPERLESS_METRICS_TOKEN="paperless-metrics-token",
            OCR_MONITORING_TOKEN="ocr-metrics-token",
            GRAFANA_ADMIN_PASSWORD="validation-only-password",
            GRAFANA_PORT="13000",
        )
        cls.model = cls.resolve(prebuilt=True)

    @classmethod
    def tearDownClass(cls):
        cls.work.cleanup()

    @classmethod
    def resolve(
        cls,
        *,
        build=False,
        prebuilt=False,
        tls_mode=False,
        observability=False,
        env=None,
        cwd=None,
    ):
        result = subprocess.run(
            [
                *checks.compose_arguments(
                    [cls.empty],
                    build=build,
                    prebuilt=prebuilt,
                    tls=tls_mode,
                    observability=observability,
                ),
                "config",
                "--format",
                "json",
            ],
            cwd=cwd or ROOT,
            env=env or cls.env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
            timeout=30,
        )
        if result.returncode:
            raise AssertionError("Compose resolution failed (output withheld)")
        return json.loads(result.stdout)

    def test_current_compose_accepts_extensions_and_prebuilt_without_checkouts(self):
        model = copy.deepcopy(self.model)
        model["services"]["metrics"] = {}
        model["volumes"]["extra"] = {"name": "composition-regression-extra"}
        checks.validate(model)
        checks.validate_paths(model)
        self.assertNotIn("build", model["services"]["paperless"])
        self.assertNotIn("build", model["services"]["ocr-mock"])

    def test_observability_overlay_adds_loki_cadvisor_and_grafana(self):
        model = self.resolve(
            prebuilt=True,
            observability=True,
            env=self.observability_env,
        )
        expected_services = {
            "loki",
            "cadvisor",
            "otel-collector",
            "prometheus",
            "grafana",
        }
        self.assertTrue(expected_services.issubset(model["services"]))
        self.assertEqual(
            model["services"]["grafana"]["ports"][0]["published"],
            "13000",
        )
        self.assertTrue(model["services"]["loki"]["volumes"])

    def test_cadvisor_host_binds_are_skipped_inside_container_ci(self):
        model = {
            "services": {
                "paperless": {"image": "paperless:git-" + REVISION},
                "cadvisor": {
                    "image": "gcr.io/cadvisor/cadvisor:v0.55.1",
                    "volumes": [
                        {"type": "bind", "source": "/var/lib/docker", "target": "/var/lib/docker"},
                    ],
                },
            },
        }
        orig_exists = checks.Path.exists

        def fake_exists(path_obj):
            if str(path_obj) == "/.dockerenv":
                return True
            if str(path_obj) == "/var/lib/docker":
                return False
            return orig_exists(path_obj)

        with mock.patch.object(checks.Path, "exists", fake_exists):
            checks.validate_paths(model)

    def test_release_pins_every_runtime_image_and_never_rebuilds_or_pulls(self):
        images = {
            name: "sha256:" + f"{number:064x}"
            for number, name in enumerate(sorted(starter.CORE_RUNTIME_SERVICES), 1)
        }

        def check_start(compose, args, environment):
            self.assertTrue(args.prebuilt)
            self.assertFalse(args.build)
            model = json.loads(checks.command(
                [*compose, "config", "--format", "json"], env=environment,
            ))
            checks.validate(model)
            checks.validate_paths(model)
            for name, image in images.items():
                service = model["services"][name]
                self.assertEqual(service["image"], image)
                self.assertEqual(service["pull_policy"], "never")
                self.assertNotIn("build", service)
            return 0

        with (
            mock.patch.dict(os.environ, self.env, clear=True),
            mock.patch.object(starter, "load_manifest", return_value={"images": images}),
            mock.patch.object(starter, "verify_local_images") as verify,
            mock.patch.object(starter, "start", side_effect=check_start),
        ):
            self.assertEqual(starter.main([
                "--prebuilt", "--env-file", str(self.empty),
                "--release-manifest", "accepted-release.json",
            ]), 0)
            verify.assert_called_once()

    def test_validator_entrypoint_resolves_prebuilt_and_never_prints_tokens(self):
        output = io.StringIO()
        with (
            mock.patch.dict(os.environ, self.env, clear=True),
            contextlib.redirect_stdout(output),
        ):
            checks.main(["--prebuilt", "--env-file", str(self.empty)])
        self.assertIn("[PASS]", output.getvalue())
        self.assertNotIn(self.env["PAPERLESS_SEARCH_SERVICE_TOKEN"], output.getvalue())

    def test_backend_persistence_m2m_readiness_limits_and_isolation_are_required(self):
        def mutate(model, case):
            services = model["services"]
            if case == "backend":
                services.pop("search-backend")
            elif case == "storage":
                services["search-backend"]["volumes"] = []
            elif case == "ocr-storage":
                services["ocr-mock"]["volumes"] = []
            elif case == "registry":
                services["search-service"]["environment"][
                    "SEARCH_SERVICE_CREDENTIALS"
                ] = "{}"
            elif case == "mismatch":
                services["paperless"]["environment"][
                    "PAPERLESS_SEARCH_SERVICE_TOKEN"
                ] = "b" * 64
            elif case == "scaffold":
                services["search-service"]["image"] = "search-service:search-01"
            elif case == "dns":
                services["search-service"]["environment"]["SEARCH_OPENSEARCH_URL"] = (
                    "http://localhost:9200"
                )
            elif case == "dependency":
                services["search-service"]["depends_on"] = {}
            elif case == "limit":
                services["ocr-mock"]["environment"].pop("OCR_MOCK_MAX_RETAINED_BYTES")
            elif case == "memory":
                services["search-backend"].pop("mem_limit")
            elif case == "publication":
                services["db"]["ports"] = [{"published": "5432"}]
            elif case == "shared-jobs":
                services["paperless"]["volumes"].append(
                    copy.deepcopy(services["ocr-mock"]["volumes"][0]),
                )
            elif case == "replicas":
                services["ocr-mock"]["deploy"] = {"replicas": 2}
            elif case == "same-tokens":
                services["ocr-mock"]["environment"]["OCR_MOCK_DEV_TOKEN"] = services[
                    "paperless"
                ]["environment"]["PAPERLESS_SEARCH_SERVICE_TOKEN"]

        for case in (
            "backend",
            "storage",
            "ocr-storage",
            "registry",
            "mismatch",
            "scaffold",
            "dns",
            "dependency",
            "limit",
            "memory",
            "publication",
            "shared-jobs",
            "replicas",
            "same-tokens",
        ):
            with self.subTest(case=case):
                model = copy.deepcopy(self.model)
                mutate(model, case)
                with self.assertRaises((checks.ValidationError, KeyError)):
                    checks.validate(model)

    def test_service_registry_requires_all_paperless_permissions(self):
        model = copy.deepcopy(self.model)
        env = model["services"]["search-service"]["environment"]
        registry = json.loads(env["SEARCH_SERVICE_CREDENTIALS"])
        registry["paperless"]["permissions"].remove("search:delete")
        env["SEARCH_SERVICE_CREDENTIALS"] = json.dumps(registry)
        with self.assertRaisesRegex(checks.ValidationError, "read/index/delete"):
            checks.validate(model)

    def test_zero_admission_queue_is_supported_but_insufficient_storage_is_rejected(
        self,
    ):
        model = copy.deepcopy(self.model)
        env = model["services"]["ocr-mock"]["environment"]
        env["OCR_MOCK_MAX_QUEUE"] = "0"
        checks.validate(model)
        env["OCR_MOCK_MAX_RETAINED_BYTES"] = "1024"
        with self.assertRaisesRegex(checks.ValidationError, "worst-case"):
            checks.validate(model)

    def test_build_paths_resolve_from_first_compose_file_with_spaces_and_other_cwd(
        self,
    ):
        ocr = self.directory / "independent OCR"
        search = self.directory / "independent SEARCH"
        (ocr / "services/ocr-mock").mkdir(parents=True, exist_ok=True)
        (ocr / "services/ocr-mock/Dockerfile").touch()
        acl = ocr / "packages/paperless-ocr-acl"
        (acl / "src/paperless_ocr_acl").mkdir(parents=True, exist_ok=True)
        (acl / "pyproject.toml").touch()
        (acl / "src/paperless_ocr_acl/parser.py").touch()
        search.mkdir(exist_ok=True)
        (search / "Dockerfile").touch()
        env = {
            **self.env,
            "OCR_REPO": os.path.relpath(ocr, checks.BASE.parent),
            "SEARCH_REPO": os.path.relpath(search, checks.BASE.parent),
        }
        model = self.resolve(build=True, env=env, cwd=self.directory)
        self.assertEqual(
            Path(model["services"]["ocr-mock"]["build"]["context"]),
            ocr / "services/ocr-mock",
        )
        self.assertEqual(
            Path(model["services"]["search-service"]["build"]["context"]),
            search,
        )
        with mock.patch.object(
            checks.subprocess,
            "run",
            return_value=mock.Mock(returncode=0, stdout=REVISION),
        ):
            checks.validate_paths(model)
        with mock.patch.object(
            checks.subprocess,
            "run",
            return_value=mock.Mock(returncode=0, stdout="b" * 40),
        ):
            with self.assertRaisesRegex(checks.ValidationError, "checkout"):
                checks.validate_paths(model)

    def test_tls_requires_auth_and_readonly_ca_without_insecure_flags(self):
        private = self.directory / "TLS private"
        (private / "certs").mkdir(parents=True, exist_ok=True)
        (private / "opensearch-security").mkdir(exist_ok=True)
        (private / "certs/ca.pem").touch()
        (private / "opensearch.yml").touch()
        env = {
            **self.env,
            "OPENSEARCH_CONFIG_DIR": str(private),
            "SEARCH_OPENSEARCH_USERNAME": "service",
            "SEARCH_OPENSEARCH_PASSWORD": "disposable-backend-password",
        }
        model = self.resolve(prebuilt=True, tls_mode=True, env=env)
        checks.validate(model)
        checks.validate_paths(model)
        for case in ("ca", "password", "security", "insecure"):
            with self.subTest(case=case):
                bad = copy.deepcopy(model)
                if case == "ca":
                    next(
                        mount
                        for mount in bad["services"]["search-service"]["volumes"]
                        if mount["target"] == "/run/opensearch-ca.pem"
                    )["read_only"] = False
                elif case == "password":
                    bad["services"]["search-service"]["environment"].pop(
                        "SEARCH_OPENSEARCH_PASSWORD",
                    )
                elif case == "security":
                    bad["services"]["search-backend"]["environment"][
                        "DISABLE_SECURITY_PLUGIN"
                    ] = "true"
                else:
                    bad["services"]["search-backend"]["healthcheck"]["test"][1] += (
                        " --insecure"
                    )
                with self.assertRaises(checks.ValidationError):
                    checks.validate(bad)

    def test_runner_reports_daemon_failure_without_startup_or_volume_deletion(self):
        calls = []

        def execute(command, *args, **kwargs):
            calls.append(command)
            if "config" in command:
                return json.dumps(self.model)
            raise runner.TestFailure("DOCKER_DAEMON_UNAVAILABLE")

        with tempfile.TemporaryDirectory(dir=self.directory) as reports:
            with mock.patch.object(runner, "execute", side_effect=execute):
                status = runner.main(["--prebuilt", "--reports-dir", reports])
            result = json.loads(
                next(Path(reports).glob("run-*/summary.json")).read_text(),
            )
        self.assertEqual(status, 2)
        self.assertFalse(result["integrated_operation_proven"])
        self.assertEqual(result["passed"], ["config"])
        self.assertFalse(any("up" in call or "down" in call for call in calls))

    def test_persistence_failure_stays_failed_and_teardown_preserves_volumes(self):
        calls = []

        def execute(command, *args, **kwargs):
            calls.append(command)
            return json.dumps(self.model) if "config" in command else "sha256:image"

        with tempfile.TemporaryDirectory(dir=self.directory) as reports:
            with (
                mock.patch.object(runner, "execute", side_effect=execute),
                mock.patch.object(runner, "exclusive_resources"),
                mock.patch.object(runner, "probe_backend"),
                mock.patch.object(
                    runner,
                    "snapshot",
                    side_effect=[{"paperless": "old"}, {"paperless": "new"}],
                ),
                mock.patch.object(
                    runner,
                    "probe",
                    side_effect=[{}, runner.TestFailure("OCR_JOB_NOT_PERSISTED")],
                ),
            ):
                status = runner.main(["--prebuilt", "--reports-dir", reports])
            result = json.loads(
                next(Path(reports).glob("run-*/summary.json")).read_text(),
            )
        self.assertEqual(status, 2)
        self.assertFalse(result["integrated_operation_proven"])
        down = next(call for call in calls if "down" in call)
        self.assertNotIn("-v", down)
        self.assertNotIn("--volumes", down)
        self.assertEqual(result["teardown"], "containers_stopped_volumes_preserved")

    def test_existing_volume_is_refused_before_startup(self):
        name = next(iter(self.model["volumes"].values()))["name"]
        with mock.patch.object(runner, "execute", return_value=name):
            with self.assertRaisesRegex(checks.ValidationError, "Existing test volume"):
                runner.exclusive_resources(self.model, self.env)


class OfflineTests(unittest.TestCase):
    def test_ambiguous_images_rejected_and_full_revisions_accepted(self):
        for reference in (
            "search:search-01",
            "search:latest",
            "search:current",
            "search:abcdef0",
        ):
            self.assertFalse(checks.revision_image(reference))
        self.assertTrue(checks.revision_image("search:git-" + REVISION))
        self.assertTrue(checks.revision_image("registry/search@sha256:" + "f" * 64))

    def test_private_inherited_environment_is_discarded_and_tokens_differ(self):
        with mock.patch.dict(
            os.environ,
            {
                "PAPERLESS_DBPASS": "personal",
                "SEARCH_OPENSEARCH_URL": "https://production",
                "COMPOSE_FILE": "private.yml",
            },
        ):
            env = runner.environment("composition-random", "tesseract")
        self.assertNotIn("personal", env.values())
        self.assertNotIn("SEARCH_OPENSEARCH_URL", env)
        self.assertNotIn("COMPOSE_FILE", env)
        self.assertNotEqual(
            env["OCR_MOCK_DEV_TOKEN"],
            env["PAPERLESS_SEARCH_SERVICE_TOKEN"],
        )

    def test_command_failure_never_exposes_captured_credentials(self):
        with mock.patch.object(
            runner.subprocess,
            "run",
            return_value=mock.Mock(
                returncode=1,
                stdout="private",
                stderr="private-token",
            ),
        ):
            with self.assertRaisesRegex(runner.TestFailure, "^SAFE_FAILURE$"):
                runner.execute(["docker"], {}, code="SAFE_FAILURE")

    def test_tls_preparation_generates_dns_certificate_and_no_demo_users(self):
        try:
            from cryptography import x509
        except ImportError:
            self.skipTest("cryptography is only needed for optional TLS provisioning")
        archive = io.BytesIO()
        with tarfile.open(fileobj=archive, mode="w") as tree:
            member = tarfile.TarInfo("opensearch-security/action_groups.yml")
            content = b"_meta: {type: actiongroups, config_version: 2}\n"
            member.size = len(content)
            tree.addfile(member, io.BytesIO(content))
        with mock.patch.object(
            tls,
            "docker",
            side_effect=[("$2y$12$" + "x" * 53).encode(), archive.getvalue()],
        ):
            files, password = tls.prepare("opensearch:3.2.0")
        node = x509.load_pem_x509_certificate(files["certs/node.pem"])
        self.assertEqual(
            node.extensions.get_extension_for_class(
                x509.SubjectAlternativeName,
            ).value.get_values_for_type(x509.DNSName),
            ["search-backend"],
        )
        self.assertIn(b"BEGIN PRIVATE KEY", files["certs/node-key.pem"])
        ca = x509.load_pem_x509_certificate(files["certs/ca.pem"])
        self.assertTrue(
            ca.extensions.get_extension_for_class(x509.KeyUsage).value.key_cert_sign,
        )
        self.assertEqual(
            node.extensions.get_extension_for_class(
                x509.AuthorityKeyIdentifier,
            ).value.key_identifier,
            ca.extensions.get_extension_for_class(
                x509.SubjectKeyIdentifier,
            ).value.digest,
        )
        self.assertNotIn(
            password.encode(),
            files["opensearch-security/internal_users.yml"],
        )
        self.assertNotIn(b"admin:", files["opensearch-security/internal_users.yml"])
        self.assertIn(
            b"'indices:data/write/bulk'", files["opensearch-security/roles.yml"],
        )
        self.assertIn(
            b"index_patterns: ['search-*']", files["opensearch-security/roles.yml"],
        )


if __name__ == "__main__":
    unittest.main()
