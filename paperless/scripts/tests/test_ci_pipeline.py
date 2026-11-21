"""Required acceptance jobs must be present in the pipeline used for merging."""

# ruff: noqa: INP001

import re
import unittest
from pathlib import Path

import yaml

CONFIG = yaml.safe_load(
    (Path(__file__).resolve().parents[2] / ".gitlab-ci.yml").read_text(encoding="utf-8"),
)
REQUIRED = (
    "paperless-ocr-compose",
    "paperless-ocr-focused",
    "paperless-ocr-e2e-mock",
    "paperless-ocr-e2e-tesseract",
    "paperless-search-integration",
    "paperless-release-acceptance",
)


def matches(expression, variables):
    def clause(term):
        parsed = re.fullmatch(r'\$(\w+)(?: == "([^"]*)")?', term.strip())
        if parsed is None:
            raise AssertionError(f"Unsupported CI rule expression: {term}")
        value = variables.get(parsed[1], "")
        return bool(value) if parsed[2] is None else value == parsed[2]

    return any(
        all(clause(term) for term in alternative.split(" && "))
        for alternative in expression.split(" || ")
    )


def selected(rules, variables):
    for rule in rules:
        if "if" not in rule or matches(rule["if"], variables):
            return rule.get("when", "on_success") != "never"
    return False


def job_rules(name):
    job = CONFIG[name]
    if "rules" in job:
        return job["rules"]
    parent = job.get("extends")
    if not isinstance(parent, str):
        raise AssertionError(f"Missing explicit rules for required job: {name}")
    return job_rules(parent)


class PipelinePolicyTests(unittest.TestCase):
    def test_required_jobs_run_for_merge_requests_and_supported_pipeline_sources(self):
        for variables in (
            {"CI_PIPELINE_SOURCE": "merge_request_event"},
            {"CI_PIPELINE_SOURCE": "push", "CI_COMMIT_BRANCH": "develop"},
            {"CI_PIPELINE_SOURCE": "push", "CI_COMMIT_TAG": "v1.0.0"},
            {"CI_PIPELINE_SOURCE": "schedule", "CI_COMMIT_BRANCH": "develop"},
            {"CI_PIPELINE_SOURCE": "web", "CI_COMMIT_BRANCH": "develop"},
        ):
            with self.subTest(variables=variables):
                self.assertTrue(selected(CONFIG["workflow"]["rules"], variables))
                for name in REQUIRED:
                    self.assertTrue(selected(job_rules(name), variables), name)
                    self.assertFalse(CONFIG[name].get("allow_failure", False), name)

    def test_open_merge_request_suppresses_only_the_duplicate_push_pipeline(self):
        variables = {
            "CI_PIPELINE_SOURCE": "push",
            "CI_COMMIT_BRANCH": "feature/search",
            "CI_OPEN_MERGE_REQUESTS": "group/project!17",
        }
        self.assertFalse(selected(CONFIG["workflow"]["rules"], variables))
        for name in REQUIRED:
            self.assertFalse(selected(job_rules(name), variables), name)
        variables["CI_PIPELINE_SOURCE"] = "merge_request_event"
        self.assertTrue(selected(CONFIG["workflow"]["rules"], variables))
        for name in REQUIRED:
            self.assertTrue(selected(job_rules(name), variables), name)

    def test_unrelated_pipeline_without_branch_or_tag_is_rejected(self):
        variables = {"CI_PIPELINE_SOURCE": "external"}
        self.assertFalse(selected(CONFIG["workflow"]["rules"], variables))
        for name in REQUIRED:
            self.assertFalse(selected(job_rules(name), variables), name)

    def test_real_ocr_and_browser_acceptance_cannot_be_replaced_by_mock_jobs(self):
        self.assertEqual(
            CONFIG["paperless-ocr-e2e-tesseract"]["variables"]["OCR_ENGINE"],
            "tesseract",
        )
        self.assertIn(
            ".venv/bin/python scripts/release_acceptance.py",
            CONFIG["paperless-release-acceptance"]["script"],
        )
        self.assertFalse(CONFIG["paperless-release-acceptance"]["allow_failure"])


if __name__ == "__main__":
    unittest.main()
