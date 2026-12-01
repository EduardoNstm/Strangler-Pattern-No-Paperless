"""Lab 7 — Frontend <-> Backend: status codes and response schemas the SPA relies on.

Each response body is validated with JSON Schema. Schemas list only the fields
the Angular client reads, so new backend fields do not break the contract.
"""

from unittest import mock

from jsonschema import Draft202012Validator
from rest_framework import status
from rest_framework.test import APITestCase

from documents.models import Correspondent
from documents.models import Document
from documents.models import DocumentType
from documents.models import MatchingModel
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
CORRESPONDENT = {
    "type": "object",
    "required": [
        "id",
        "slug",
        "name",
        "match",
        "matching_algorithm",
        "is_insensitive",
        "owner",
        "user_can_change",
    ],
    "properties": {
        "id": {"type": "integer", "minimum": 1},
        "slug": {"type": "string", "minLength": 1},
        "name": {"type": "string", "minLength": 1},
        "match": {"type": "string"},
        "matching_algorithm": {"type": "integer", "minimum": 0},
        "is_insensitive": {"type": "boolean"},
        "document_count": {"type": "integer", "minimum": 0},
        "owner": {"type": ["integer", "null"]},
        "user_can_change": {"type": "boolean"},
    },
}
DOCUMENT_TYPE = {
    "type": "object",
    "required": [
        "id",
        "slug",
        "name",
        "match",
        "matching_algorithm",
        "is_insensitive",
        "owner",
        "user_can_change",
    ],
    "properties": {
        "id": {"type": "integer", "minimum": 1},
        "slug": {"type": "string", "minLength": 1},
        "name": {"type": "string", "minLength": 1},
        "match": {"type": "string"},
        "matching_algorithm": {"type": "integer", "minimum": 0},
        "is_insensitive": {"type": "boolean"},
        "document_count": {"type": "integer", "minimum": 0},
        "owner": {"type": ["integer", "null"]},
        "user_can_change": {"type": "boolean"},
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
PERMISSIONS = {
    "type": "object",
    "required": ["view", "change"],
    "properties": {
        "view": {
            "type": "object",
            "required": ["users", "groups"],
            "properties": {
                "users": {"type": "array", "items": {"type": "integer"}},
                "groups": {"type": "array", "items": {"type": "integer"}},
            },
        },
        "change": {
            "type": "object",
            "required": ["users", "groups"],
            "properties": {
                "users": {"type": "array", "items": {"type": "integer"}},
                "groups": {"type": "array", "items": {"type": "integer"}},
            },
        },
    },
}
DOCUMENT_DETAIL = {
    "type": "object",
    "required": [
        "id",
        "title",
        "content",
        "correspondent",
        "document_type",
        "storage_path",
        "tags",
        "created",
        "modified",
        "added",
        "archive_serial_number",
        "original_file_name",
        "archived_file_name",
        "owner",
        "notes",
        "custom_fields",
    ],
    "properties": {
        **DOCUMENT["properties"],
        "storage_path": {"type": ["integer", "null"]},
        "modified": {"type": "string", "pattern": r"^\d{4}-\d{2}-\d{2}T"},
        "archive_serial_number": {"type": ["integer", "null"]},
        "original_file_name": {"type": ["string", "null"]},
        "archived_file_name": {"type": ["string", "null"]},
        "owner": {"type": ["integer", "null"]},
        "user_can_change": {"type": "boolean"},
        "permissions": PERMISSIONS,
        "notes": {"type": "array"},
        "custom_fields": {"type": "array"},
    },
    # GET returns user_can_change (full_perms=False); PATCH/PUT forces full_perms=True and returns permissions
    "oneOf": [
        {"required": ["user_can_change"]},
        {"required": ["permissions"]},
    ],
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

    def test_201_create_correspondent_and_document_type_match_schemas(self) -> None:
        corr_resp = self.client.post(
            "/api/correspondents/",
            {
                "name": "Fornecedor Energia",
                "match": "enel",
                "matching_algorithm": MatchingModel.MATCH_ALL,
                "is_insensitive": True,
            },
            format="json",
        )
        self.assertEqual(corr_resp.status_code, status.HTTP_201_CREATED)
        corr_body = corr_resp.json()
        self.assert_schema(CORRESPONDENT, corr_body)
        self.assertEqual(corr_body["slug"], "fornecedor-energia")
        self.assertEqual(corr_body["owner"], self.user.id)

        dtype_resp = self.client.post(
            "/api/document_types/",
            {
                "name": "Nota Fiscal",
                "match": "nf-e",
                "matching_algorithm": MatchingModel.MATCH_ANY,
                "is_insensitive": True,
            },
            format="json",
        )
        self.assertEqual(dtype_resp.status_code, status.HTTP_201_CREATED)
        dtype_body = dtype_resp.json()
        self.assert_schema(DOCUMENT_TYPE, dtype_body)
        self.assertEqual(dtype_body["slug"], "nota-fiscal")
        self.assertEqual(dtype_body["owner"], self.user.id)

    def test_200_patch_document_updates_metadata_and_matches_schema(self) -> None:
        correspondent = Correspondent.objects.create(name="Sabesp")
        doc_type = DocumentType.objects.create(name="Recibo")
        tag = Tag.objects.create(name="mensal")
        doc = Document.objects.create(
            title="Rascunho",
            content="conta de agua",
            checksum="lab7-patch-doc",
            mime_type="application/pdf",
        )

        response = self.client.patch(
            f"/api/documents/{doc.id}/",
            {
                "title": "Conta Sabesp Novembro",
                "correspondent": correspondent.id,
                "document_type": doc_type.id,
                "tags": [tag.id],
            },
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        body = response.json()
        self.assert_schema(DOCUMENT_DETAIL, body)
        self.assertEqual(body["title"], "Conta Sabesp Novembro")
        self.assertEqual(body["correspondent"], correspondent.id)
        self.assertEqual(body["document_type"], doc_type.id)
        self.assertEqual(body["tags"], [tag.id])

    def test_204_delete_correspondent_removes_entity_and_clears_document_fk(
        self,
    ) -> None:
        correspondent = Correspondent.objects.create(name="Temporario")
        doc = Document.objects.create(
            title="Doc Vinculado",
            content="texto",
            checksum="lab7-del-corr",
            mime_type="application/pdf",
            correspondent=correspondent,
        )

        del_resp = self.client.delete(f"/api/correspondents/{correspondent.id}/")
        self.assertEqual(del_resp.status_code, status.HTTP_204_NO_CONTENT)
        self.assertEqual(del_resp.content, b"")
        self.assertFalse(Correspondent.objects.filter(id=correspondent.id).exists())

        doc_resp = self.client.get(f"/api/documents/{doc.id}/")
        self.assertEqual(doc_resp.status_code, status.HTTP_200_OK)
        doc_body = doc_resp.json()
        self.assert_schema(DOCUMENT_DETAIL, doc_body)
        self.assertIsNone(doc_body["correspondent"])

    def test_400_401_404_on_correspondents_document_types_and_document_patch(
        self,
    ) -> None:
        doc = Document.objects.create(
            title="Intacto",
            content="conteudo original",
            checksum="lab7-neg-cases",
            mime_type="application/pdf",
        )
        cases = [
            # (status, schema, method, path, payload, authenticated)
            (
                400,
                FIELD_ERRORS,
                "post",
                "/api/correspondents/",
                {
                    "name": "Regex Invalido",
                    "matching_algorithm": MatchingModel.MATCH_REGEX,
                    "match": "[unclosed",
                },
                True,
            ),
            (
                400,
                FIELD_ERRORS,
                "patch",
                f"/api/documents/{doc.id}/",
                {"correspondent": 999999},
                True,
            ),
            (
                401,
                DETAIL_ERROR,
                "patch",
                f"/api/documents/{doc.id}/",
                {"title": "Nao Autorizado"},
                False,
            ),
            (
                401,
                DETAIL_ERROR,
                "post",
                "/api/document_types/",
                {"name": "Contrato"},
                False,
            ),
            (
                404,
                DETAIL_ERROR,
                "patch",
                "/api/documents/999999/",
                {"title": "Inexistente"},
                True,
            ),
            (
                404,
                DETAIL_ERROR,
                "get",
                "/api/document_types/999999/",
                None,
                True,
            ),
        ]
        for expected, schema, method, path, payload, authenticated in cases:
            with self.subTest(status=expected, method=method, path=path):
                self.client.force_authenticate(self.user if authenticated else None)
                response = getattr(self.client, method)(path, payload, format="json")
                self.assertEqual(response.status_code, expected)
                self.assert_schema(schema, response.json())
        doc.refresh_from_db()
        self.assertEqual(doc.title, "Intacto")

    def test_500_unexpected_failure_on_document_patch_does_not_leak_internals(
        self,
    ) -> None:
        doc = Document.objects.create(
            title="Preservado",
            content="dados",
            checksum="lab7-500-patch",
            mime_type="application/pdf",
        )
        self.client.raise_request_exception = False
        with mock.patch(
            "documents.views.DocumentViewSet.perform_update",
            side_effect=RuntimeError("DB_PASSWORD=secret /var/lib/pg/data"),
        ):
            response = self.client.patch(
                f"/api/documents/{doc.id}/",
                {"title": "Falha Induzida"},
                format="json",
            )

        self.assertEqual(response.status_code, status.HTTP_500_INTERNAL_SERVER_ERROR)
        self.assertNotIn(b"secret", response.content)
        self.assertNotIn(b"/var/lib/pg", response.content)
        doc.refresh_from_db()
        self.assertEqual(doc.title, "Preservado")
