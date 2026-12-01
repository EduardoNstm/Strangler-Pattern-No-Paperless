"""Lab 7 - Frontend <-> Backend: the SPA surfaces not covered by the first round.

Saved views, custom fields, document notes, pagination links and storage paths,
with the status codes the frontend branches on (200, 201, 204, 400, 401, 404,
500) and the payload schema it binds to: fields, Python types and formats.
"""

from __future__ import annotations

import datetime
from unittest import mock

from django.test import override_settings
from rest_framework import status
from rest_framework.test import APITestCase

from documents.models import CustomField
from documents.models import SavedView
from documents.models import StoragePath
from documents.views import StoragePathViewSet
from paperless_testing.dirs import DirectoriesMixin
from paperless_testing.factories import DocumentFactory
from paperless_testing.factories import UserFactory

SAVED_VIEW_FIELD_TYPES: dict[str, type | tuple[type, ...]] = {
    "id": int,
    "name": str,
    "sort_field": str,
    "sort_reverse": bool,
    "filter_rules": list,
    "owner": (int, type(None)),
    "user_can_change": bool,
}

STORAGE_PATH_FIELD_TYPES: dict[str, type | tuple[type, ...]] = {
    "id": int,
    "slug": str,
    "name": str,
    "path": str,
    "match": str,
    "matching_algorithm": int,
    "is_insensitive": bool,
    "owner": (int, type(None)),
    "user_can_change": bool,
}

NOTE_USER_FIELD_TYPES: dict[str, type | tuple[type, ...]] = {
    "id": int,
    "username": str,
    "first_name": str,
    "last_name": str,
}


class TestApiFrontendContractExtra(DirectoriesMixin, APITestCase):
    DOCUMENTS = "/api/documents/"
    SAVED_VIEWS = "/api/saved_views/"
    CUSTOM_FIELDS = "/api/custom_fields/"
    STORAGE_PATHS = "/api/storage_paths/"

    def setUp(self) -> None:
        super().setUp()
        self.user = UserFactory(username="spa", superuser=True)
        self.client.force_authenticate(user=self.user)

    def assertFieldTypes(self, payload, expected, label) -> None:
        for field, kinds in expected.items():
            self.assertIn(field, payload, f"{label}: campo {field} ausente")
            self.assertIsInstance(
                payload[field],
                kinds,
                f"{label}: campo {field} com tipo inesperado",
            )

    def test_saved_view_lifecycle_returns_201_then_200_then_204(self) -> None:
        creation = self.client.post(
            self.SAVED_VIEWS,
            {
                "name": "Notas fiscais",
                "show_on_dashboard": True,
                "show_in_sidebar": True,
                "sort_field": "created",
                "sort_reverse": True,
                "filter_rules": [{"rule_type": 0, "value": "fiscal"}],
            },
            format="json",
        )

        self.assertEqual(creation.status_code, status.HTTP_201_CREATED)
        created = creation.json()
        self.assertFieldTypes(created, SAVED_VIEW_FIELD_TYPES, "visao salva")
        self.assertEqual(created["name"], "Notas fiscais")
        self.assertEqual(created["owner"], self.user.id)
        rule = created["filter_rules"][0]
        self.assertIsInstance(rule["rule_type"], int)
        self.assertEqual(rule["value"], "fiscal")

        listing = self.client.get(self.SAVED_VIEWS, format="json")

        self.assertEqual(listing.status_code, status.HTTP_200_OK)
        envelope = listing.json()
        self.assertEqual(sorted(envelope), ["count", "next", "previous", "results"])
        self.assertEqual(envelope["count"], 1)
        self.assertFieldTypes(
            envelope["results"][0],
            SAVED_VIEW_FIELD_TYPES,
            "visao salva listada",
        )

        detail = f"{self.SAVED_VIEWS}{created['id']}/"
        removal = self.client.delete(detail, format="json")

        self.assertEqual(removal.status_code, status.HTTP_204_NO_CONTENT)
        self.assertEqual(removal.content, b"")
        self.assertFalse(SavedView.objects.filter(pk=created["id"]).exists())

        missing = self.client.get(detail, format="json")

        self.assertEqual(missing.status_code, status.HTTP_404_NOT_FOUND)
        self.assertIsInstance(missing.json().get("detail"), str)

    def test_invalid_payloads_return_400_in_flat_and_nested_shapes(self) -> None:
        flat = self.client.post(
            self.CUSTOM_FIELDS,
            {"name": "Valor pago", "data_type": "inexistente"},
            format="json",
        )

        self.assertEqual(flat.status_code, status.HTTP_400_BAD_REQUEST)
        flat_errors = flat.json()
        self.assertIn("data_type", flat_errors)
        self.assertIsInstance(flat_errors["data_type"], list)
        self.assertTrue(all(isinstance(m, str) for m in flat_errors["data_type"]))
        self.assertEqual(CustomField.objects.count(), 0)

        nested = self.client.post(
            self.SAVED_VIEWS,
            {
                "name": "Regra invalida",
                "show_on_dashboard": False,
                "show_in_sidebar": False,
                "sort_field": "created",
                "sort_reverse": False,
                "filter_rules": [{"rule_type": 9999, "value": "x"}],
            },
            format="json",
        )

        self.assertEqual(nested.status_code, status.HTTP_400_BAD_REQUEST)
        nested_errors = nested.json()
        self.assertIn("filter_rules", nested_errors)
        by_index = nested_errors["filter_rules"]
        self.assertIsInstance(by_index, dict)
        self.assertIn("0", by_index)
        self.assertIn("rule_type", by_index["0"])
        self.assertIsInstance(by_index["0"]["rule_type"], list)
        self.assertTrue(all(isinstance(m, str) for m in by_index["0"]["rule_type"]))
        self.assertEqual(SavedView.objects.count(), 0)

    def test_document_notes_return_200_with_the_note_schema(self) -> None:
        document = DocumentFactory(title="Contrato assinado")
        endpoint = f"{self.DOCUMENTS}{document.id}/notes/"

        creation = self.client.post(endpoint, {"note": "conferido"}, format="json")

        self.assertEqual(creation.status_code, status.HTTP_200_OK)
        self.assertIsInstance(creation.json(), list)

        listing = self.client.get(endpoint, format="json")

        self.assertEqual(listing.status_code, status.HTTP_200_OK)
        notes = listing.json()
        self.assertIsInstance(notes, list)
        self.assertEqual(len(notes), 1)
        note = notes[0]
        self.assertIsInstance(note["id"], int)
        self.assertEqual(note["note"], "conferido")
        created_at = datetime.datetime.fromisoformat(
            note["created"].replace("Z", "+00:00"),
        )
        self.assertIsNotNone(created_at.tzinfo, "nota: created sem fuso horario")
        self.assertFieldTypes(note["user"], NOTE_USER_FIELD_TYPES, "autor da nota")
        self.assertEqual(note["user"]["id"], self.user.id)

        missing = self.client.get(
            f"{self.DOCUMENTS}{document.id + 9999}/notes/",
            format="json",
        )

        self.assertEqual(missing.status_code, status.HTTP_404_NOT_FOUND)
        self.assertIsInstance(missing.json().get("detail"), str)

    def test_pagination_links_return_200_and_page_out_of_range_returns_404(
        self,
    ) -> None:
        for index in range(4):
            DocumentFactory(title=f"Documento {index}")

        first = self.client.get(f"{self.DOCUMENTS}?page_size=2&page=1", format="json")

        self.assertEqual(first.status_code, status.HTTP_200_OK)
        first_page = first.json()
        self.assertEqual(first_page["count"], 4)
        self.assertEqual(len(first_page["results"]), 2)
        self.assertIsInstance(first_page["next"], str)
        self.assertIn("page=2", first_page["next"])
        self.assertIsNone(first_page["previous"])

        second = self.client.get(f"{self.DOCUMENTS}?page_size=2&page=2", format="json")

        self.assertEqual(second.status_code, status.HTTP_200_OK)
        second_page = second.json()
        self.assertEqual(second_page["count"], 4)
        self.assertEqual(len(second_page["results"]), 2)
        self.assertIsNone(second_page["next"])
        self.assertIsInstance(second_page["previous"], str)

        listed = [doc["id"] for doc in first_page["results"]]
        listed += [doc["id"] for doc in second_page["results"]]
        self.assertEqual(len(set(listed)), 4)

        out_of_range = self.client.get(
            f"{self.DOCUMENTS}?page_size=2&page=99",
            format="json",
        )

        self.assertEqual(out_of_range.status_code, status.HTTP_404_NOT_FOUND)
        self.assertIsInstance(out_of_range.json().get("detail"), str)

    @override_settings(DEBUG=False)
    def test_storage_paths_return_201_then_401_anonymous_and_500_on_failure(
        self,
    ) -> None:
        creation = self.client.post(
            self.STORAGE_PATHS,
            {"name": "Fiscais", "path": "fiscais/{{title}}"},
            format="json",
        )

        self.assertEqual(creation.status_code, status.HTTP_201_CREATED)
        created = creation.json()
        self.assertFieldTypes(created, STORAGE_PATH_FIELD_TYPES, "caminho")
        self.assertEqual(created["path"], "fiscais/{{title}}")
        self.assertTrue(StoragePath.objects.filter(pk=created["id"]).exists())

        self.client.force_authenticate(user=None)
        anonymous = self.client.post(
            self.STORAGE_PATHS,
            {"name": "Outro", "path": "outro/{{title}}"},
            format="json",
        )

        self.assertEqual(anonymous.status_code, status.HTTP_401_UNAUTHORIZED)
        self.assertIsInstance(anonymous.json().get("detail"), str)
        self.assertIn("WWW-Authenticate", anonymous)
        self.assertEqual(StoragePath.objects.count(), 1)

        self.client.force_authenticate(user=self.user)
        internal = "detalhe-interno-do-backend-que-nao-pode-vazar"
        self.client.raise_request_exception = False

        with mock.patch.object(
            StoragePathViewSet,
            "get_queryset",
            side_effect=RuntimeError(internal),
        ) as broken:
            failure = self.client.get(self.STORAGE_PATHS, format="json")

        self.assertEqual(broken.call_count, 1)
        self.assertEqual(failure.status_code, status.HTTP_500_INTERNAL_SERVER_ERROR)
        body = failure.content.decode(errors="replace")
        self.assertNotIn(internal, body)
        self.assertNotIn("Traceback", body)
        self.assertNotIn("RuntimeError", body)
