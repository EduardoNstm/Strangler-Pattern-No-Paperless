"""Injected failures at the database/filesystem/event boundaries."""

import shutil
from pathlib import Path
from unittest import mock

import pytest
from django.db import transaction

from documents.consumer import ConsumerError
from documents.file_install import FileInstall
from documents.models import Document
from documents.models import SearchSyncState
from documents.tests.test_consumer import DummyParser
from documents.tests.test_consumer import fake_magic_from_file
from documents.tests.utils import GetConsumerMixin

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("failure", ["source", "thumbnail", "archive", "finished"])
def test_failed_install_retains_input_and_publishes_nothing(
    failure,
    settings,
    paperless_dirs,
    django_capture_on_commit_callbacks,
):
    settings.SEARCH_EXTERNAL_INDEXING_ENABLED = True
    # Exercise the archive copy too; auto policy can skip this born-digital
    # sample when native PDF text extraction is available on Linux.
    harness = GetConsumerMixin()
    harness.dirs = paperless_dirs
    sample = Path(__file__).parent / "samples/documents/originals/0000001.pdf"
    incoming = paperless_dirs.scratch_dir / "incoming.pdf"
    shutil.copyfile(sample, incoming)
    original_write = FileInstall.write
    count = 0

    def write(instance, source, target):
        nonlocal count
        count += 1
        if failure == {1: "source", 2: "thumbnail", 3: "archive"}.get(count):
            raise OSError("injected file failure")
        return original_write(instance, source, target)

    with (
        mock.patch("documents.consumer.get_parser_registry") as registry,
        mock.patch("documents.consumer.should_produce_archive", return_value=True),
        mock.patch("documents.consumer.magic.from_file", fake_magic_from_file),
        mock.patch(
            "documents.search.remote.sync.publish_document_search_sync",
        ) as publish,
        mock.patch.object(FileInstall, "write", write),
        mock.patch(
            "documents.consumer.document_consumption_finished.send",
            side_effect=RuntimeError("injected handler failure")
            if failure == "finished"
            else None,
        ),
    ):
        registry.return_value.get_parser_for_file.return_value = DummyParser
        with (
            django_capture_on_commit_callbacks(execute=True),
            pytest.raises(ConsumerError),
            harness.get_consumer(incoming) as consumer,
        ):
            consumer.run()
        assert incoming.is_file()
        assert not Document.objects.exists()
        assert not SearchSyncState.objects.exists()
        publish.assert_not_called()
    for folder in (
        settings.ORIGINALS_DIR,
        settings.ARCHIVE_DIR,
        settings.THUMBNAIL_DIR,
    ):
        assert not [path for path in folder.rglob("*") if path.is_file()]


def test_staging_never_overwrites_existing_canonical_file(tmp_path):
    source, destination = tmp_path / "source", tmp_path / "target"
    source.write_text("new")
    destination.write_text("existing")
    with pytest.raises(FileExistsError), FileInstall() as installation:
        installation.write(source, destination)
    assert destination.read_text() == "existing"


@pytest.mark.parametrize("collision", [1, 2, 3])
def test_consumer_rollback_keeps_unowned_canonical_collision(
    collision,
    settings,
    paperless_dirs,
    django_capture_on_commit_callbacks,
):
    settings.SEARCH_EXTERNAL_INDEXING_ENABLED = True
    harness = GetConsumerMixin()
    harness.dirs = paperless_dirs
    incoming = paperless_dirs.scratch_dir / "collision.pdf"
    sample = Path(__file__).parent / "samples/documents/originals/0000001.pdf"
    shutil.copyfile(sample, incoming)
    original = incoming.read_bytes()
    original_write, calls, protected = FileInstall.write, [], []

    def racing_write(installation, source, destination):
        calls.append(destination)
        if len(calls) == collision:
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(b"existing committed document")
            protected.append(destination)
        return original_write(installation, source, destination)

    with (
        mock.patch("documents.consumer.get_parser_registry") as registry,
        mock.patch("documents.consumer.should_produce_archive", return_value=True),
        mock.patch("documents.consumer.magic.from_file", fake_magic_from_file),
        mock.patch(
            "documents.search.remote.sync.publish_document_search_sync",
        ) as publish,
        mock.patch.object(FileInstall, "write", racing_write),
    ):
        registry.return_value.get_parser_for_file.return_value = DummyParser
        with (
            django_capture_on_commit_callbacks(execute=True),
            pytest.raises(ConsumerError),
            harness.get_consumer(incoming) as consumer,
        ):
            consumer.run()
        publish.assert_not_called()
    assert not Document.objects.exists()
    assert not SearchSyncState.objects.exists()
    assert incoming.read_bytes() == original
    assert protected[0].read_bytes() == b"existing committed document"
    retained = [
        path
        for folder in (
            settings.ORIGINALS_DIR,
            settings.ARCHIVE_DIR,
            settings.THUMBNAIL_DIR,
        )
        for path in folder.rglob("*")
        if path.is_file()
    ]
    assert retained == protected


def test_racing_canonical_writer_is_neither_overwritten_nor_compensated(tmp_path):
    source, destination = tmp_path / "source", tmp_path / "target"
    source.write_bytes(b"incoming")
    from documents.file_install import install_no_replace

    def race(staging, target):
        destination.write_bytes(b"other committed writer")
        return install_no_replace(staging, target)

    with (
        mock.patch("documents.file_install.install_no_replace", side_effect=race),
        pytest.raises(FileExistsError),
        FileInstall() as installation,
    ):
        installation.write(source, destination)
    assert destination.read_bytes() == b"other committed writer"
    assert sorted(path.name for path in tmp_path.iterdir()) == ["source", "target"]


def test_preregistered_paths_and_document_do_not_grant_file_ownership(tmp_path):
    from types import SimpleNamespace

    source, destination = tmp_path / "source", tmp_path / "target"
    source.write_bytes(b"incoming")
    destination.write_bytes(b"committed document")
    with pytest.raises(FileExistsError), FileInstall() as installation:
        installation.paths.add(destination)
        installation.document = SimpleNamespace(
            source_path=destination,
            archive_path=None,
            thumbnail_path=None,
        )
        installation.write(source, destination)
    assert destination.read_bytes() == b"committed document"


def test_rollback_preserves_a_replacement_owned_by_another_writer(tmp_path):
    source, destination = tmp_path / "source", tmp_path / "target"
    source.write_bytes(b"incoming")
    with pytest.raises(RuntimeError), FileInstall() as installation:
        installation.write(source, destination)
        replacement = tmp_path / "replacement"
        replacement.write_bytes(b"other writer")
        replacement.replace(destination)
        raise RuntimeError("injected rollback")
    assert destination.read_bytes() == b"other writer"


def test_rollback_follows_owned_inode_after_document_rename(tmp_path):
    from types import SimpleNamespace

    source, original, renamed = (tmp_path / name for name in ("source", "old", "new"))
    source.write_bytes(b"incoming")
    with pytest.raises(RuntimeError), FileInstall() as installation:
        installation.write(source, original)
        original.replace(renamed)
        installation.document = SimpleNamespace(
            source_path=renamed,
            archive_path=None,
            thumbnail_path=None,
        )
        raise RuntimeError("injected rollback after rename")
    assert not renamed.exists()
    assert source.read_bytes() == b"incoming"


def test_failed_replacement_staging_preserves_original(tmp_path):
    destination = tmp_path / "target"
    destination.write_bytes(b"original")
    with pytest.raises(FileNotFoundError), FileInstall() as installation:
        installation.replace(tmp_path / "missing-input", destination)
    assert destination.read_bytes() == b"original"
    assert list(tmp_path.iterdir()) == [destination]


@pytest.mark.parametrize("step", [1, 2])
def test_replacement_rollback_restores_previous_files(tmp_path, step):
    source = tmp_path / "new"
    source.write_bytes(b"new")
    first, second = tmp_path / "archive", tmp_path / "thumbnail"
    first.write_bytes(b"old archive")
    second.write_bytes(b"old thumbnail")
    with pytest.raises(RuntimeError), FileInstall() as install:
        install.replace(source, first)
        if step == 2:
            install.replace(source, second)
        raise RuntimeError("injected database rollback")
    assert first.read_bytes() == b"old archive"
    assert second.read_bytes() == b"old thumbnail"
    assert sorted(path.name for path in tmp_path.iterdir()) == [
        "archive",
        "new",
        "thumbnail",
    ]


def test_trash_rollback_preserves_canonical_files_and_index(
    settings,
    paperless_dirs,
    django_capture_on_commit_callbacks,
):
    from documents.search.legacy import remove_from_index_after_commit
    from documents.tasks import empty_trash
    from paperless_testing.factories import DocumentFactory

    settings.SEARCH_EXTERNAL_INDEXING_ENABLED = False
    document = DocumentFactory(filename="rollback.pdf", mime_type="application/pdf")
    document.source_path.write_bytes(b"original")
    document.delete()
    document_id = document.pk
    with (
        mock.patch("documents.search.get_backend") as backend,
        django_capture_on_commit_callbacks(execute=True),
        pytest.raises(RuntimeError),
        transaction.atomic(),
    ):
        empty_trash([document_id])
        remove_from_index_after_commit([document_id])
        assert document.source_path.read_bytes() == b"original"
        raise RuntimeError("injected rollback after database deletion")
    assert Document.deleted_objects.filter(pk=document_id).exists()
    assert document.source_path.read_bytes() == b"original"
    backend.assert_not_called()


def test_legacy_removal_runs_after_commit_and_obeys_disabled_writes(
    settings,
    django_capture_on_commit_callbacks,
):
    from documents.models import SearchLegacyIndexState
    from documents.search.legacy import remove_from_index_after_commit

    with mock.patch("documents.search.get_backend") as backend:
        with django_capture_on_commit_callbacks(execute=True):
            remove_from_index_after_commit([123])
            backend.assert_not_called()
        backend.return_value.remove.assert_called_once_with(123)
        backend.reset_mock()
        settings.SEARCH_LEGACY_INDEX_WRITES_ENABLED = False
        with django_capture_on_commit_callbacks(execute=True):
            remove_from_index_after_commit([123])
        backend.assert_not_called()
    assert SearchLegacyIndexState.objects.get(pk=1).stale


def test_document_mutation_without_either_index_writer_blocks_rollback(settings):
    from documents.models import SearchLegacyIndexState
    from documents.search.cutover import ensure_legacy_ready
    from documents.search.remote.documents import ExternalSearchAPIError
    from paperless_testing.factories import DocumentFactory

    settings.SEARCH_EXTERNAL_INDEXING_ENABLED = False
    settings.SEARCH_LEGACY_INDEX_WRITES_ENABLED = False
    DocumentFactory()
    assert SearchLegacyIndexState.objects.get(pk=1).stale
    settings.SEARCH_LEGACY_INDEX_WRITES_ENABLED = True
    with pytest.raises(ExternalSearchAPIError):
        ensure_legacy_ready()
