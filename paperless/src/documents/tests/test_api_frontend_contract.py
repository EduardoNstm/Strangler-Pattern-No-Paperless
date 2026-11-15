"""Lab 7 — Frontend <-> Backend: status codes and response schemas the SPA relies on.

Each response body is validated with JSON Schema. Schemas list only the fields
the Angular client reads, so new backend fields do not break the contract.
"""

from unittest import mock

from jsonschema import Draft202012Validator
from rest_framework import status
from rest_framework.test import APITestCase

from documents.models import Document
from documents.models import Tag
from paperless_testing.dirs import DirectoriesMixin
from paperless_testing.factories import UserFactory

TAG = {
    "type": "object",
    "required": ["id", "slug", "name", "color", "text_color", "is_inbox_tag"],
    "properties": {
        "id": {"type": "integer", "minimum": 1},
        "slug": {"type": "string"},
        "name": {"type": "string", "minLength": 1},
        "color": {"type": "string", "pattern": "^#[0-9a-fA-F]{6}$"},
        "text_color": {"type": "string", "pattern": "^#[0-9a-fA-F]{6}$"},
        "is_inbox_tag": {"type": "boolean"},
        "document_count": {"type": "integer", "minimum": 0},
    },
}
DOCUMENT = {
    "type": "object",
    "required": ["id", "title", "content", "tags", "created", "added"],
    "properties": {
        "id": {"type": "integer", "minimum": 1},
        "title": {"type": "string"},
        "content": {"type": "string"},
        "tags": {"type": "array", "items": {"type": "integer"}},
        "correspondent": {"type": ["integer", "null"]},
        "document_type": {"type": ["integer", "null"]},
        "created": {"type": "string", "pattern": r"^\d{4}-\d{2}-\d{2}"},
        "added": {"type": "string", "pattern": r"^\d{4}-\d{2}-\d{2}T"},
    },
}
DOCUMENT_PAGE = {
    "type": "object",
    "required": ["count", "next", "previous", "results"],
    "properties": {
        "count": {"type": "integer", "minimum": 0},
        "next": {"type": ["string", "null"]},
        "previous": {"type": ["string", "null"]},
        "results": {"type": "array", "items": DOCUMENT},
    },
}
# DRF error shapes: {"detail": "..."} or {"<field>": ["...", ...]}
DETAIL_ERROR = {
    "type": "object",
    "required": ["detail"],
    "properties": {"detail": {"type": "string", "minLength": 1}},
}
FIELD_ERRORS = {
    "type": "object",
    "minProperties": 1,
    "additionalProperties": {"type": "array", "items": {"type": "string"}},
}


class TestApiFrontendContract(DirectoriesMixin, APITestCase):
    def setUp(self) -> None:
        super().setUp()
        self.user = UserFactory(username="lab7_admin", superuser=True)
        self.client.force_authenticate(user=self.user)

    def assert_schema(self, schema: dict, payload: object) -> None:
        Draft202012Validator(schema).validate(payload)

    def test_200_document_list_matches_page_schema(self) -> None:
        tag = Tag.objects.create(name="fatura")
        doc = Document.objects.create(
            title="Fatura Enel",
            content="consumo kWh",
            checksum="lab7-a",
            mime_type="application/pdf",
        )
        doc.tags.add(tag)

        response = self.client.get("/api/documents/")

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response["Content-Type"], "application/json")
        body = response.json()
        self.assert_schema(DOCUMENT_PAGE, body)
        self.assertEqual(body["count"], 1)
        self.assertEqual(body["results"][0]["tags"], [tag.id])

    def test_201_create_tag_returns_created_resource(self) -> None:
        response = self.client.post(
            "/api/tags/",
            {"name": "contrato", "color": "#a6cee3"},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        body = response.json()
        self.assert_schema(TAG, body)
        self.assertEqual(body["name"], "contrato")
        self.assertTrue(Tag.objects.filter(id=body["id"]).exists())

    def test_204_delete_tag_has_no_body(self) -> None:
        tag = Tag.objects.create(name="temporaria")

        response = self.client.delete(f"/api/tags/{tag.id}/")

        self.assertEqual(response.status_code, status.HTTP_204_NO_CONTENT)
        self.assertEqual(response.content, b"")
        self.assertFalse(Tag.objects.filter(id=tag.id).exists())

    def test_400_401_404_return_error_schemas(self) -> None:
        Tag.objects.create(name="duplicada")
        cases = [
            # (status, schema, method, path, payload, authenticated)
            (400, FIELD_ERRORS, "post", "/api/tags/", {"name": ""}, True),
            (400, FIELD_ERRORS, "post", "/api/tags/", {"name": "duplicada"}, True),
            (401, DETAIL_ERROR, "get", "/api/documents/", None, False),
            (401, DETAIL_ERROR, "post", "/api/tags/", {"name": "x"}, False),
            (404, DETAIL_ERROR, "get", "/api/documents/999999/", None, True),
            (404, DETAIL_ERROR, "delete", "/api/tags/999999/", None, True),
        ]
        for expected, schema, method, path, payload, authenticated in cases:
            with self.subTest(status=expected, method=method, path=path):
                self.client.force_authenticate(self.user if authenticated else None)
                response = getattr(self.client, method)(path, payload, format="json")
                self.assertEqual(response.status_code, expected)
                self.assert_schema(schema, response.json())
        self.assertEqual(Tag.objects.count(), 1)  # no rejected request wrote data

    def test_500_unexpected_failure_does_not_leak_internals(self) -> None:
        # Induced: the queryset blows up the way a lost database would.
        self.client.raise_request_exception = False
        with mock.patch(
            "documents.views.TagViewSet.get_queryset",
            side_effect=RuntimeError("SECRET /usr/src/paperless/data"),
        ):
            response = self.client.get("/api/tags/")

        self.assertEqual(response.status_code, status.HTTP_500_INTERNAL_SERVER_ERROR)
        self.assertNotIn(b"SECRET", response.content)
        self.assertNotIn(b"/usr/src", response.content)
