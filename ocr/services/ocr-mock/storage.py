"""Private, single-coordinator SQLite storage. Never uses Paperless storage."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import sqlite3
import uuid
from functools import wraps
from observability import METRICS


def measured_storage(phase="persistence"):
    def decorate(method):
        @wraps(method)
        def call(*args, **kwargs):
            try:
                return method(*args, **kwargs)
            except (OSError, sqlite3.Error):
                METRICS.failure(phase)
                raise
        return call
    return decorate


def sync_directory(path: Path) -> None:
    # Windows has no portable directory fsync; os.replace is still atomic.
    if os.name != "nt":
        descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)


class JobStore:
    """One process owns the directory; callers serialize connection access."""

    FILES = {"input", "input.tmp", "archive.pdf", "archive.pdf.tmp"}

    @measured_storage()
    def __init__(self, directory):
        self.root = Path(directory).absolute()
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.files = self.root / "jobs"
        self.files.mkdir(exist_ok=True, mode=0o700)
        for path in (self.root, self.files, self.root / "coordinator.lock", self.root / "jobs.sqlite3"):
            if path.is_symlink():
                raise RuntimeError("OCR storage paths must not be symlinks")
        self.owner = (self.root / "coordinator.lock").open("a+b")
        try:
            if os.name == "nt":
                import msvcrt
                if self.owner.seek(0, os.SEEK_END) == 0:
                    self.owner.write(b"\0")
                    self.owner.flush()
                self.owner.seek(0)
                msvcrt.locking(self.owner.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.owner, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.owner.close()
            raise RuntimeError("OCR data directory already has a coordinator; shared replicas are unsupported") from None
        try:
            self.db = sqlite3.connect(self.root / "jobs.sqlite3", check_same_thread=False)
            self.db.execute("PRAGMA journal_mode=WAL")
            self.db.execute("PRAGMA synchronous=FULL")
            self.db.execute("PRAGMA foreign_keys=ON")
            with self.db:
                self.db.execute("""CREATE TABLE IF NOT EXISTS jobs (
                    operation_id TEXT PRIMARY KEY,
                    idempotency_key TEXT NOT NULL UNIQUE,
                    fingerprint TEXT NOT NULL,
                    metadata TEXT NOT NULL,
                    deleting INTEGER NOT NULL DEFAULT 0 CHECK(deleting IN (0, 1)))""")
            sync_directory(self.root)
        except BaseException:
            if hasattr(self, "db"):
                self.db.close()
            self.owner.close()
            raise

    def path(self, operation_id, name):
        if str(uuid.UUID(operation_id)) != operation_id or name not in self.FILES:
            raise ValueError("Invalid private OCR file reference")
        directory = self.files / operation_id
        path = directory / name
        if directory.is_symlink() or path.is_symlink():
            raise OSError("OCR job files must not be symlinks")
        return path

    @measured_storage()
    def write(self, operation_id, name, source):
        target = self.path(operation_id, name)
        target.parent.mkdir(exist_ok=True, mode=0o700)
        sync_directory(self.files)
        temporary = self.path(operation_id, name + ".tmp")
        digest = hashlib.sha256()
        size = 0
        with temporary.open("wb") as output:
            for chunk in source:
                output.write(chunk)
                digest.update(chunk)
                size += len(chunk)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, target)
        sync_directory(target.parent)
        return {"name": name, "sha256": digest.hexdigest(), "size_bytes": size}

    @measured_storage()
    def verify(self, operation_id, reference):
        path = self.path(operation_id, reference["name"])
        with path.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        if path.stat().st_size != reference["size_bytes"] or digest != reference["sha256"]:
            raise OSError("OCR file integrity check failed")
        return path

    @staticmethod
    def encode(job):
        return json.dumps(job, separators=(",", ":"), sort_keys=True)

    @measured_storage()
    def insert(self, job, key, fingerprint):
        with self.db:
            self.db.execute("INSERT INTO jobs(operation_id,idempotency_key,fingerprint,metadata) VALUES(?,?,?,?)",
                            (job["result"]["operation_id"], key, fingerprint, self.encode(job)))

    @measured_storage()
    def save(self, job):
        with self.db:
            cursor = self.db.execute("UPDATE jobs SET metadata=? WHERE operation_id=? AND deleting=0",
                                     (self.encode(job), job["result"]["operation_id"]))
            if cursor.rowcount != 1:
                raise RuntimeError("OCR job is no longer retained")

    @measured_storage("recovery")
    def load(self):
        jobs, keys = {}, {}
        for operation, key, fingerprint, metadata in self.db.execute(
                "SELECT operation_id,idempotency_key,fingerprint,metadata FROM jobs WHERE deleting=0 ORDER BY rowid"):
            jobs[operation] = json.loads(metadata)
            keys[key] = (fingerprint, operation)
        return jobs, keys

    def remove_files(self, operation_id):
        directory = self.path(operation_id, "input").parent
        if directory.exists():
            # No recursive deletion or metadata-supplied paths. Unknown files
            # leave a tombstone for inspection and retry rather than being erased.
            for name in self.FILES:
                self.path(operation_id, name).unlink(missing_ok=True)
            directory.rmdir()
            sync_directory(self.files)

    @measured_storage()
    def collect(self, operation_id):
        with self.db:
            self.db.execute("UPDATE jobs SET deleting=1 WHERE operation_id=?", (operation_id,))
        self.remove_files(operation_id)
        with self.db:
            self.db.execute("DELETE FROM jobs WHERE operation_id=? AND deleting=1", (operation_id,))

    @measured_storage("recovery")
    def recover_deletions(self):
        for (operation,) in list(self.db.execute("SELECT operation_id FROM jobs WHERE deleting=1")):
            self.collect(operation)
        retained = {row[0] for row in self.db.execute("SELECT operation_id FROM jobs")}
        for path in self.files.iterdir():
            try:
                managed = str(uuid.UUID(path.name)) == path.name
            except ValueError:
                managed = False
            if managed and path.name not in retained:
                self.remove_files(path.name)

    @measured_storage()
    def probe(self):
        """Cheap writeability check; callers serialize access and cache it."""
        import tempfile
        with self.db:
            self.db.execute("UPDATE jobs SET metadata=metadata WHERE 0")
        with tempfile.TemporaryFile(dir=self.root) as stream:
            stream.write(b"ocr-ready")
            stream.flush()
            os.fsync(stream.fileno())

    def close(self):
        self.db.close()
        if os.name == "nt":
            import msvcrt
            self.owner.seek(0)
            msvcrt.locking(self.owner.fileno(), msvcrt.LK_UNLCK, 1)
        self.owner.close()
