"""Private staging and idempotent compensation for newly consumed files."""

import os
import shutil
import stat
from pathlib import Path
from uuid import uuid4


def install_no_replace(staging, target):
    if os.name == "nt":
        # Windows rename is atomic and refuses an existing destination. It also
        # works where creating hard links requires extra filesystem privileges.
        staging.rename(target)
    else:
        os.link(staging, target)


class FileInstall:
    def __init__(self):
        self.paths = set()
        self.document = None
        self.backups = {}
        self._owned = {}
        self._original = {}

    @staticmethod
    def _identity(path):
        try:
            entry = Path(path).stat(follow_symlinks=False)
        except FileNotFoundError:
            return None
        return (entry.st_dev, entry.st_ino) if stat.S_ISREG(entry.st_mode) else None

    def _remember(self, path, identity=None):
        path = Path(path)
        self.paths.add(path)
        self._owned[path] = identity or self._identity(path)

    def _unlink_owned(self, path):
        path = Path(path)
        identity = self._owned.get(path)
        if identity is not None and self._identity(path) == identity:
            path.unlink(missing_ok=True)

    def __enter__(self):
        return self

    def write(self, source, target):
        target = Path(target)
        if target.exists():
            raise FileExistsError("Refusing to overwrite a canonical document file.")
        staging = target.with_name("." + target.name + "." + uuid4().hex + ".part")
        try:
            with Path(source).open("rb") as incoming, staging.open("xb") as output:
                self._remember(staging)
                staging.chmod(0o600)
                shutil.copyfileobj(incoming, output)
                output.flush()
                os.fsync(output.fileno())
            # A second ingest must not be overwritten between exists() and
            # installation. Both paths are on the same filesystem; link creates
            # the final name atomically and fails if another writer owns it.
            try:
                install_no_replace(staging, target)
            finally:
                if self._identity(target) == self._owned[staging]:
                    self._remember(target, self._owned[staging])
        finally:
            self._unlink_owned(staging)

    def replace(self, source, target):
        target = Path(target)
        if target.exists() and target not in self.backups:
            self._original[target] = self._identity(target)
            backup = target.with_name("." + target.name + "." + uuid4().hex + ".backup")
            try:
                with target.open("rb") as incoming, backup.open("xb") as output:
                    self._remember(backup)
                    backup.chmod(0o600)
                    shutil.copyfileobj(incoming, output)
                    output.flush()
                    os.fsync(output.fileno())
                self.backups[target] = backup
            except BaseException:
                self._unlink_owned(backup)
                raise
        temporary = target.with_name("." + target.name + "." + uuid4().hex + ".part")
        with Path(source).open("rb") as incoming, temporary.open("xb") as output:
            self._remember(temporary)
            temporary.chmod(0o600)
            shutil.copyfileobj(incoming, output)
            output.flush()
            os.fsync(output.fileno())
        try:
            temporary.replace(target)
        finally:
            if self._identity(target) == self._owned[temporary]:
                self._remember(target, self._owned[temporary])

    def __exit__(self, kind, value, traceback):
        if kind is not None:
            if self.document is not None:
                identities = set(self._owned.values()) - {None}
                for path in (
                    self.document.source_path,
                    self.document.archive_path,
                    self.document.thumbnail_path,
                ):
                    # Post-save hooks can rename an installed file. A path alone
                    # is not ownership: compensate only the inode we created.
                    if path and (identity := self._identity(path)) in identities:
                        self._remember(path, identity)
            backups = set(self.backups.values())
            for path in self._owned.keys() - backups:
                self._unlink_owned(path)
            for target, backup in self.backups.items():
                if (
                    target not in self._owned
                    and self._identity(target) == self._original[target]
                ):
                    self._unlink_owned(backup)
                    continue
                if target.exists():
                    raise FileExistsError(
                        "Rollback target changed; the private backup was preserved.",
                    )
                backup.replace(target)
        else:
            for backup in self.backups.values():
                self._unlink_owned(backup)
        return False
