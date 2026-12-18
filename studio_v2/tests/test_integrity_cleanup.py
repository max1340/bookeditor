# -*- coding: utf-8 -*-
"""Уборка лишних файлов после проверки целостности: только подтверждённое свежей проверкой, только в корзину."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

STUDIO_DIR = Path(__file__).resolve().parents[1]
if str(STUDIO_DIR) not in sys.path:
    sys.path.insert(0, str(STUDIO_DIR))

from app.core import integrity_cleanup as ic  # noqa: E402


class IntegrityCleanupTests(unittest.TestCase):
    def _setup(self, root: Path):
        data = root / "data"
        lib = root / "lib"
        (data / "work").mkdir(parents=True)
        (lib / "Автор" / "Книга").mkdir(parents=True)
        known_out = lib / "Автор" / "Книга" / "Книга_fixed.fb2"
        known_out.write_text("x", encoding="utf8")
        stray = lib / "Автор" / "Книга" / "Книга_fixed.epub"
        stray.write_text("y", encoding="utf8")
        (data / "work" / "lib_known.fb2").write_text("w", encoding="utf8")
        orphan = data / "work" / "lib_gone.fb2"
        orphan.write_text("o", encoding="utf8")
        (data / "library.json").write_text(json.dumps({"entries": [
            {"id": "lib_known", "title": "Книга", "author": "Автор", "output_path": str(known_out), "status": "done"},
        ]}, ensure_ascii=False), encoding="utf8")
        return data, lib, known_out, stray, orphan

    def test_only_confirmed_orphans_are_recycled(self):
        with tempfile.TemporaryDirectory() as td:
            data, lib, known_out, stray, orphan = self._setup(Path(td))
            found = {Path(x["path"]).name: x["code"] for x in ic.current_extras(data, lib)}
            self.assertEqual(found.get("lib_gone.fb2"), "orphan_work")
            self.assertEqual(found.get("Книга_fixed.epub"), "orphan_library_file")
            self.assertNotIn("Книга_fixed.fb2", found)
            trashed: list[Path] = []
            res = ic.cleanup(
                data, lib,
                [str(orphan), str(stray), str(known_out), str(data / "library.json")],
                recycle=lambda p: trashed.append(p),
            )
            self.assertEqual({Path(x).name for x in res["moved"]}, {"lib_gone.fb2", "Книга_fixed.epub"})
            self.assertEqual({Path(x).name for x in res["skipped"]}, {"Книга_fixed.fb2", "library.json"})
            self.assertEqual({p.name for p in trashed}, {"lib_gone.fb2", "Книга_fixed.epub"})
            self.assertTrue(known_out.exists())
            self.assertTrue((data / "library.json").exists())

    def test_failure_is_reported_not_raised(self):
        with tempfile.TemporaryDirectory() as td:
            data, lib, _known, _stray, orphan = self._setup(Path(td))

            def boom(_p):
                raise OSError("busy")

            res = ic.cleanup(data, lib, [str(orphan)], recycle=boom)
            self.assertEqual(res["moved"], [])
            self.assertEqual(len(res["errors"]), 1)

    def test_reveal_only_for_listed_paths(self):
        with tempfile.TemporaryDirectory() as td:
            data, lib, known_out, stray, _orphan = self._setup(Path(td))
            self.assertEqual(ic.revealable(data, lib, str(stray)), stray)
            self.assertIsNone(ic.revealable(data, lib, str(known_out)))


if __name__ == "__main__":
    unittest.main()
