"""Корзина полки. Каждая запись хранится отдельно, книги в Документах не перемещаются."""
from __future__ import annotations

import json
import os
import re
import shutil
import time
import uuid
from pathlib import Path

from . import durable
from .formats._staging import discard_part, new_part


class RestoreConflict(Exception):
    """В библиотеке уже есть новая версия записи или её рабочей копии."""


class LibraryTrash:
    def __init__(self, store):
        self.store = store
        self.root = store.data_dir / "trash"

    def _folder(self, token: str) -> Path:
        if not re.fullmatch("[a-f0-9]{32}", token):
            raise ValueError("Invalid trash id")
        path = self.root / token
        if path.resolve().parent != self.root.resolve() or path.is_symlink() or getattr(path, "is_junction", lambda: False)():
            raise ValueError("Invalid trash directory")
        return path

    def _paths(self, eid):
        if not isinstance(eid, str) or not re.fullmatch(r"[\w.-]+", eid) or eid in (".", ".."):
            raise ValueError("Invalid book id")
        return {
            "session": self.store.sessions_dir / (eid + ".json.gz"),
            "work": self.store.work_copy_path(eid),
            "draft": self.store.draft_copy_path(eid),
            "baseline": self.store.baseline_path(eid),
        }

    def snapshot(self, entry: dict) -> Path:
        """До удаления оригиналов проверяем все копии и атомарно публикуем описание."""
        folder = self._folder(uuid.uuid4().hex)
        folder.mkdir(parents=True)
        try:
            hashes = {}
            for name, path in self._paths(entry["id"]).items():
                if path.is_symlink():
                    raise OSError("Linked cache file")
                try:
                    path.stat()
                except FileNotFoundError:
                    continue
                hashes[name] = durable.copy_verified(path, folder / name)
            record = {"entry": entry, "hashes": hashes, "removed_ms": int(time.time() * 1000)}
            durable.write_bytes(folder / "record.json", json.dumps(record, ensure_ascii=False).encode())
            return folder
        except Exception:
            shutil.rmtree(folder, ignore_errors=True)
            raise

    def remove_from_index(self, removed, remaining):
        """При нехватке места вся полка остаётся на месте."""
        created = []
        try:
            for entry in removed:
                created.append(self.snapshot(entry))
            self.store._write_index_unlocked(remaining)
        except Exception:
            for folder in created:
                shutil.rmtree(folder, ignore_errors=True)
            raise

    def _read(self, token):
        folder = self._folder(token)
        record = json.loads((folder / "record.json").read_text(encoding="utf-8"))
        if not isinstance(record, dict) or not isinstance(record.get("entry"), dict) or not isinstance(record.get("hashes"), dict):
            raise ValueError("Invalid trash record")
        return record

    def list_items(self):
        items = []
        with self.store._lock:
            for folder in self.root.glob("*"):
                if not re.fullmatch("[a-f0-9]{32}", folder.name):
                    continue
                try:
                    record = self._read(folder.name)
                    entry = record["entry"]
                    items.append({"token": folder.name, "title": entry.get("title"), "author": entry.get("author"),
                                  "removed_ms": int(record["removed_ms"]), "format": entry.get("out_format")})
                except (KeyError, ValueError, TypeError, OSError):
                    items.append({"token": folder.name, "damaged": True, "removed_ms": 0})
        return sorted(items, key=lambda it: it["removed_ms"], reverse=True)

    def restore(self, token):
        with self.store._lock:
            folder = self._folder(token)
            record = self._read(token)
            entry = record["entry"]
            paths = self._paths(entry.get("id"))
            entries = self.store._read_index_unlocked()
            if any(e["id"] == entry["id"] for e in entries):
                raise RestoreConflict()
            hashes = record["hashes"]
            if hashes.keys() - paths.keys():
                raise ValueError("Unknown cache file")
            created = []
            try:
                for name, target in paths.items():
                    if os.path.lexists(target):
                        if target.is_symlink() or name not in hashes or durable.sha256_file(target) != hashes[name]:
                            raise RestoreConflict()
                        continue
                    if name not in hashes:
                        continue
                    # Публикуем проверенную копию без замены существующего файла.
                    # После прерывания операции одинаковые копии принимаются при повторе.
                    part = new_part(target)
                    try:
                        durable.copy_verified(folder / name, part, expected_sha=hashes[name])
                        if os.name == "nt":
                            part.rename(target)
                        else:
                            os.link(part, target)
                        created.append(target)
                    finally:
                        discard_part(part)
                self.store._write_index_unlocked([entry, *entries])
            except Exception:
                for path in created:
                    path.unlink(missing_ok=True)
                raise
            shutil.rmtree(folder, ignore_errors=True)
            return entry["id"]

    def discard(self, token):
        with self.store._lock:
            shutil.rmtree(self._folder(token))
