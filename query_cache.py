"""Keep active sessions and manually exported files out of cache cleanup."""
import re
from pathlib import Path
from PySide6.QtCore import QLockFile

SESSION = re.compile(r"\d{8}_\d{6}_\d{6}")
BATCH = re.compile(r"[a-f0-9]{32}")
PAGE = re.compile(r"[a-f0-9]{32}\.(?:html(?:\.crdownload)?|ready)")


def _directory(path):
    return not path.is_symlink() and not getattr(path, "is_junction", lambda: False)() and path.is_dir()


def _empty(path):
    if not any(path.iterdir()):
        path.rmdir()


def _clean(session):
    for kind in session.iterdir():
        if kind.name not in ("招標", "公開徵求") or not _directory(kind):
            continue
        for batch in kind.iterdir():
            if not BATCH.fullmatch(batch.name) or not _directory(batch):
                continue
            for folder in batch.iterdir():
                if not folder.name.isdecimal() or not _directory(folder):
                    continue
                for page in folder.iterdir():
                    if PAGE.fullmatch(page.name) and not page.is_symlink() and page.is_file():
                        page.unlink()
                _empty(folder)
            manifest = batch / "queries.json"
            if not manifest.is_symlink() and manifest.is_file():
                manifest.unlink()
            _empty(batch)
        _empty(kind)


def _lock(session):
    lock = QLockFile(str(session / ".active.lock"))
    lock.setStaleLockTime(0)
    return lock


class QueryCache:
    def __init__(self, session: Path):
        self.session = session
        self.root = session.parent
        self.root.mkdir(exist_ok=True)
        if not _directory(self.root):
            raise OSError("標案彙整資料夾不可為連結")
        self.lock = _lock(session)
        session.mkdir()
        if not self.lock.tryLock(0):
            raise OSError("無法鎖定查詢暫存資料夾")
        self.sweep()

    def sweep(self):
        for old in self.root.iterdir():
            if old == self.session or not SESSION.fullmatch(old.name) or not _directory(old):
                continue
            lock = _lock(old)
            if not lock.tryLock(0):
                continue
            try:
                _clean(old)
            except OSError:
                # Files still in use will be retried on the next run.
                continue
            finally:
                lock.unlock()
            try:
                _empty(old)
            except OSError:
                pass

    def close(self):
        if not self.lock.isLocked():
            return
        try:
            if _directory(self.root) and _directory(self.session):
                _clean(self.session)
                self.sweep()
        finally:
            self.lock.unlock()
        if _directory(self.root) and _directory(self.session):
            _empty(self.session)
