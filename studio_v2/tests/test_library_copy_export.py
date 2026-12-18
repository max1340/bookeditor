"""Экспорт готовой книги. Только временные профили и синтетические книги."""
import base64
import io
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from lxml import etree
from PIL import Image

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE)]

from app.core.formats import output, xsd
from app.core.formats.export.epub import validate_epub
from app.core.formats.fb2 import F, L_HREF
from app.server.routes import dispatch
from app.server.state import StudioService
from test_epub_native import CH1, _opf, _png, make_epub
from test_epub_native_pipeline import _process


@pytest.fixture
def service(tmp_path):
    instance = StudioService(config_path=tmp_path / "cfg.json", library_data_dir=tmp_path / "data")
    yield instance
    instance.flush_background_writes()


def _register(service, path, **extra):
    entry = dict(id="copy-test", status="done", finalized=True, output_path=str(path),
                 pipeline_mode="native_epub" if path.suffix == ".epub" else "fb2_pipeline")
    service._library.upsert_entry({**entry, **extra})
    return entry["id"]


def _export(service, entry_id, path, fmt="fb2"):
    status, res = dispatch(service, "POST", f"/api/library/{entry_id}/export-copy",
                           {"format": fmt, "path": str(path)})
    assert status == 200, res
    return res


def test_final_native_epub_after_edit_preserves_book_and_library(service, tmp_path, monkeypatch):
    pic = io.BytesIO()
    Image.new("RGB", (9, 7), "red").save(pic, format="PNG")
    opf = _opf(extra='<meta name="calibre:series" content="Круг"/><meta name="calibre:series_index" content="2.0"/>'
                     '<dc:description>Аннотация.</dc:description>').replace(
        "</manifest>", '<item id="pic" href="img/a%20b.png" media-type="image/png"/></manifest>')
    src = make_epub(tmp_path / "original.epub", opf=opf, extra={"OEBPS/img/a b.png": pic.getvalue()},
                    ch1=CH1.replace("</body>", '<p>До <img src="../img/a%20b.png"/> после.</p>'
                                    '<figure><img src="../img/a%20b.png"/></figure></body>'))
    iid, item = _process(service, src)
    eid = item["library_id"]
    item["editor_xml"] = item["editor_xml"].replace("Обычный абзац.", "Сохранённая правка.")
    saved = service.save_item_edits(iid, None, "sidecar")
    assert saved["ok"], saved
    service.flush_background_writes()
    assert service.convert_library_entry(eid, "fb2")["code"] == "native_epub"
    service._library.work_copy_path(eid).write_bytes(b"not the book")
    service._library.draft_copy_path(eid).write_bytes(b"unrelated draft")
    monkeypatch.setattr(service, "start_processing", lambda *a: pytest.fail("No reprocessing"))
    before = {f: f.read_bytes() for f in tmp_path.rglob("*") if f.is_file()}
    target = tmp_path / "copy.fb2"
    result = _export(service, eid, target)
    assert result["ok"] and not result["warnings"], result
    assert {f: f.read_bytes() for f in tmp_path.rglob("*") if f.is_file() and f != target} == before
    tree = etree.parse(str(target))
    xsd.load_schema().assertValid(tree)
    root = tree.getroot()
    text = "".join(root.find(F + "body").itertext())
    assert "Сохранённая правка." in text and "Обычный абзац." not in text
    assert text.index("Глава первая") < text.index("Глава вторая")
    assert "Примечание автора." in text and "после." in text
    assert "urn:fb2repair:native" not in target.read_text("utf-8")
    ti = root.find(".//" + F + "title-info")
    assert ti.findtext(F + "book-title") == "Тестовая книга"
    assert ti.findtext(F + "lang") == "ru" and ti.findtext(".//" + F + "last-name") == "Петров"
    assert "Аннотация." in "".join(ti.itertext())
    assert ti.find(F + "sequence").attrib == {"name": "Круг", "number": "2"}
    binaries = {"#" + b.get("id"): base64.b64decode(b.text) for b in root.findall(F + "binary")}
    assert len(binaries) == 2
    assert binaries[ti.find(".//" + F + "image").get(L_HREF)] != pic.getvalue()
    assert [binaries[i.get(L_HREF)] for i in root.find(F + "body").iter(F + "image")] == [pic.getvalue()] * 2


def test_final_fb2_uses_saved_file_and_not_work(service, tmp_path):
    saved = tmp_path / "final.fb2"
    assert output.export_final_copy(make_epub(tmp_path / "book.epub"), saved).ok
    eid = _register(service, saved)
    work = service._library.work_copy_path(eid)
    work.parent.mkdir(exist_ok=True)
    work.write_bytes(saved.read_bytes())
    saved.write_text(saved.read_text("utf-8").replace("Обычный абзац.", "Новая версия."), encoding="utf-8")
    target = tmp_path / "copy.epub"
    assert _export(service, eid, target, "epub")["ok"]
    assert validate_epub(target).ok
    with zipfile.ZipFile(target) as z:
        content = b"".join(z.read(n) for n in z.namelist() if n.endswith(".xhtml"))
    assert "Новая версия.".encode() in content and "Обычный абзац.".encode() not in content


def test_inline_image_missing_resource_and_fractional_series(service, tmp_path):
    inline = base64.b64encode(_png()).decode()
    opf = _opf(extra='<meta property="belongs-to-collection" id="s">Ветер</meta>'
                     '<meta refines="#s" property="collection-type">series</meta>'
                     '<meta refines="#s" property="group-position">2.5</meta>')
    src = make_epub(tmp_path / "illustrated.epub", opf=opf,
                    ch1=f'<html><body><h2>Вступление</h2><p><img src="data:image/png;base64,{inline}"/>'
                        '<img src="https://example.invalid/missing.png" alt="Пейзаж"/></p></body></html>')
    target = tmp_path / "illustrated.fb2"
    result = _export(service, _register(service, src), target)
    assert result["ok"] and set(result["warnings"]) == {"image", "series"}, result
    root = etree.parse(str(target))
    xsd.load_schema().assertValid(root)
    assert root.find(".//" + F + "sequence").attrib == {"name": "Ветер"}
    assert root.find(".//" + F + "body//" + F + "image") is not None
    assert "Пейзаж" in "".join(root.getroot().itertext())


def test_incomplete_spine_and_service_files_are_rejected(service, tmp_path):
    opf = _opf().replace('idref="c2"', 'idref="missing"')
    src = make_epub(tmp_path / "missing.epub", opf=opf)
    target = tmp_path / "copy.fb2"
    eid = _register(service, src)
    assert _export(service, eid, target)["code"] == "failed"
    baseline = service._library.baseline_path(eid)
    baseline.parent.mkdir(exist_ok=True)
    _register(service, make_epub(baseline))
    assert _export(service, eid, target)["code"] == "missing"
    assert not target.exists()


def test_cancel_pick_and_collision(service, tmp_path, monkeypatch):
    src = make_epub(tmp_path / "final.epub")
    eid = _register(service, src)
    settings = dict(service._settings)
    service.attach_native_bridge(SimpleNamespace(pick_folder=lambda: None))
    assert dispatch(service, "POST", "/api/library/pick-export-folder")[1]["cancelled"]
    service.attach_native_bridge(SimpleNamespace(pick_folder=lambda: [str(tmp_path)]))
    assert dispatch(service, "POST", "/api/library/pick-export-folder")[1]["folder"] == str(tmp_path)
    assert service._settings == settings and _export(service, eid, "")["cancelled"]
    target = tmp_path / "other.fb2"
    target.write_bytes(b"existing")
    assert _export(service, eid, target)["code"] == "exists"
    assert target.read_bytes() == b"existing"
    new = tmp_path / "new.fb2"
    publish = "rename" if os.name == "nt" else "link"
    real = getattr(os, publish)

    def race(src, dst, *args, **kwargs):
        if Path(dst).name == new.name:
            new.write_bytes(b"created during export")
        return real(src, dst, *args, **kwargs)

    monkeypatch.setattr(os, publish, race)
    assert _export(service, eid, new)["code"] == "exists"
    assert new.read_bytes() == b"created during export"
    assert not list(tmp_path.glob("*.part"))


@pytest.mark.parametrize("fields", [{"finalized": False}, {"unsaved": True}, {"status": "stopped"}])
def test_unfinished(service, tmp_path, fields):
    eid = _register(service, make_epub(tmp_path / "final.epub"), **fields)
    assert _export(service, eid, tmp_path / "copy.fb2")["code"] == "not_ready"


def test_guards_and_validation_failure(service, tmp_path, monkeypatch):
    src = tmp_path / "final.epub"
    eid = _register(service, src, source_path=str(make_epub(tmp_path / "input.epub")))
    target = tmp_path / "copy.fb2"
    assert _export(service, eid, target)["code"] == "missing"
    src.write_bytes(b"broken archive")
    assert _export(service, eid, target)["code"] == "failed"
    make_epub(src)
    assert _export(service, eid, src, "epub")["code"] == "format"
    assert _export(service, eid, target, "azw3")["code"] == "format"
    for bad in ("copy.fb2", src, tmp_path / "missing" / "copy.fb2", service._library.data_dir / "bad.fb2"):
        assert _export(service, eid, bad)["code"] == "destination"
    monkeypatch.setattr(xsd, "validate_or_fix_xml", lambda *a, **kw: (False, "", ("bad",), False, []))
    assert not _export(service, eid, target)["ok"]
    assert not target.exists() and not list(tmp_path.glob("*.part")) and not list(tmp_path.glob("*invalid*"))


@pytest.mark.skipif(not shutil.which("node"), reason="Node required for frontend tests")
def test_export_menu_js():
    subprocess.run(["node", str(HERE / "library_copy_export.mjs")], check=True, timeout=20)
