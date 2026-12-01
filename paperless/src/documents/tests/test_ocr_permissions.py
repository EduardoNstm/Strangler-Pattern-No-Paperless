"""TEST-03: fast permission boundaries, independent of the remote OCR service."""

from pathlib import Path
from unittest import mock

import pytest
from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from guardian.core import ObjectPermissionChecker
from guardian.shortcuts import get_perms
from guardian.shortcuts import remove_perm
from rest_framework.test import APIClient

from documents.models import Document
from documents.models import PaperlessTask
from documents.permissions import has_perms_owner_aware
from documents.search import get_backend
from documents.signals.handlers import add_to_index
from paperless_testing.factories import UserFactory
from paperless_testing.http import read_streaming_response
from paperless_testing.permissions import grant_global
from paperless_testing.permissions import grant_object

BODY_WORD = "biblioteca"


@pytest.fixture
def identities(db):
    owner, no_upload, viewer = UserFactory.create_batch(3)
    grant_global(owner, "documents.add_document", "documents.view_document")
    grant_global(viewer, "documents.view_document")
    for user, expected in (
        (owner, {"documents.add_document", "documents.view_document"}),
        (no_upload, set()),
        (viewer, {"documents.view_document"}),
    ):
        assert user.is_active
        assert not user.is_superuser
        assert not user.is_staff
        assert not user.groups.exists()
        assert user.get_all_permissions() == expected
    return owner, no_upload, viewer


@pytest.mark.parametrize(
    "acl_enabled,mode",
    [(True, "always"), (True, "workflow_only"), (False, "always")],
)
@pytest.mark.parametrize("identity,expected_status", [(None, 401), (1, 403), (2, 403)])
def test_rejected_upload_has_no_side_effects(
    identities,
    paperless_dirs,
    settings,
    monkeypatch,
    acl_enabled,
    mode,
    identity,
    expected_status,
):
    settings.REMOTE_OCR_MODE = mode
    monkeypatch.setenv("PAPERLESS_OCR_ACL_ENABLED", str(acl_enabled).lower())
    client = APIClient()
    if identity is not None:
        client.force_authenticate(identities[identity])
    # Guards live at the queue and HTTP transport boundaries. A rejected request
    # must never reach either, even if remote processing is globally enabled.
    with (
        mock.patch("documents.views.consume_file.apply_async") as enqueue,
        mock.patch("documents.consumer.ConsumerPlugin.run") as consume,
        mock.patch("httpx.Client.send") as transport,
    ):
        response = client.post(
            "/api/documents/post_document/",
            {"document": SimpleUploadedFile("denied.pdf", b"%PDF-synthetic")},
            format="multipart",
        )
    assert response.status_code == expected_status
    if identity is None:
        assert response["WWW-Authenticate"] == "Token"
    enqueue.assert_not_called()
    consume.assert_not_called()
    transport.assert_not_called()
    assert not PaperlessTask.objects.exists()
    assert not Document.objects.exists()
    assert not list(paperless_dirs.scratch_dir.iterdir())


def test_authorized_upload_passes_owner_to_consumption(identities, paperless_dirs):
    owner, _, _ = identities
    client = APIClient()
    client.force_authenticate(owner)
    fixture = Path(__file__).parent / "samples" / "simple.pdf"
    with mock.patch("documents.views.consume_file.apply_async") as enqueue:
        enqueue.return_value.id = "test03-authorized"
        with fixture.open("rb") as document:
            response = client.post(
                "/api/documents/post_document/",
                {"document": document},
            )
    assert response.status_code == 200
    assert response.data == "test03-authorized"
    enqueue.assert_called_once()
    kwargs = enqueue.call_args.kwargs["kwargs"]
    assert kwargs["overrides"].owner_id == owner.pk
    assert kwargs["input_doc"].original_file.read_bytes() == fixture.read_bytes()
    assert not Document.objects.exists()  # Enqueue only; the E2E runs the real task.


@pytest.fixture
def private_result(identities, sample_doc):
    owner, _, viewer = identities
    # This fixture isolates result authorization; ingestion ownership is tested
    # separately through the API/consumer and the real HTTP/Celery scenario.
    sample_doc.owner = owner
    sample_doc.title = "Private scan"
    sample_doc.original_filename = "private-scan.pdf"
    sample_doc.content = f"Recognized body: {BODY_WORD} documento central"
    sample_doc.save()
    assert BODY_WORD not in sample_doc.title.lower()
    assert BODY_WORD not in sample_doc.original_filename.lower()
    assert has_perms_owner_aware(owner, "view_document", sample_doc)
    assert not has_perms_owner_aware(viewer, "view_document", sample_doc)
    assert get_perms(viewer, sample_doc) == []
    get_backend().add_or_update(sample_doc)
    return sample_doc


# Detail is filtered by PermittedObjectsFilter. File actions deliberately resolve
# the object directly and return HttpResponseForbidden on an ownership denial.
@pytest.mark.parametrize(
    "suffix,denied_status",
    [
        ("", 404),
        ("preview/", 403),
        ("download/?original=true", 403),
        ("download/", 403),
        ("thumb/", 403),
    ],
)
def test_private_result_routes_follow_grant_and_revocation(
    identities,
    private_result,
    suffix,
    denied_status,
):
    owner, _, viewer = identities
    document = private_result
    client = APIClient()
    url = f"/api/documents/{document.pk}/{suffix}"

    def request_as(user, expected):
        # A fresh user and checker discard Django/guardian instance caches.
        fresh = User.objects.get(pk=user.pk)
        client.force_authenticate(fresh)
        response = client.get(url)
        assert response.status_code == expected
        body = (
            read_streaming_response(response)
            if response.streaming
            else response.content
        )
        if expected == 200:
            if not suffix:
                assert response.data["owner"] == owner.pk
                assert BODY_WORD in response.data["content"].lower()
            else:
                path = (
                    document.thumbnail_path
                    if suffix == "thumb/"
                    else document.source_path
                    if "original=true" in suffix
                    else document.archive_path
                )
                assert body == path.read_bytes()
        else:
            for private in (BODY_WORD, document.title, document.original_filename):
                assert private.lower().encode() not in body.lower()

    request_as(owner, 200)
    request_as(viewer, denied_status)
    grant_object(viewer, document, "view_document")
    assert set(get_perms(viewer, document)) == {"view_document"}
    assert ObjectPermissionChecker(User.objects.get(pk=viewer.pk)).has_perm(
        "view_document",
        document,
    )
    request_as(viewer, 200)
    remove_perm("view_document", viewer, document)
    assert not ObjectPermissionChecker(User.objects.get(pk=viewer.pk)).has_perm(
        "view_document",
        document,
    )
    request_as(viewer, denied_status)


@pytest.mark.django_db(transaction=True)
def test_private_result_list_and_body_search_follow_object_permissions(
    identities,
    private_result,
):
    owner, _, viewer = identities
    document = private_result
    client = APIClient()

    def visible(user, *, allowed):
        client.force_authenticate(User.objects.get(pk=user.pk))
        for params in (
            {"id__in": document.pk},
            {"id__in": document.pk, "query": f"content:{BODY_WORD.upper()}"},
        ):
            response = client.get("/api/documents/", params)
            assert response.status_code == 200
            assert [item["id"] for item in response.data["results"]] == (
                [document.pk] if allowed else []
            )
            if allowed:
                assert BODY_WORD in response.data["results"][0]["content"].lower()
            else:
                assert response.data["count"] == 0
                assert response.data.get("all", []) == []
                for private in (BODY_WORD, document.title, document.original_filename):
                    assert private.lower().encode() not in response.content.lower()

    visible(owner, allowed=True)
    visible(viewer, allowed=False)
    grant_object(viewer, document, "view_document")
    # Direct guardian mutations need the same index refresh performed by
    # DocumentViewSet.update after API permission changes.
    add_to_index(sender=Document, document=document)
    visible(viewer, allowed=True)
    remove_perm("view_document", viewer, document)
    add_to_index(sender=Document, document=document)
    visible(viewer, allowed=False)
