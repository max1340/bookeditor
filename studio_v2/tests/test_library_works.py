"""Group works in the library: legacy entries, confirmation, restart, no merge by title alone."""
from pathlib import Path

from test_library_copy_export import StudioService, dispatch, make_epub, service  # noqa: F401
from test_epub_native import _opf


def _epub(path, **kw):
    path.parent.mkdir(parents=True, exist_ok=True)
    return make_epub(path, **kw)


def _entry(service, entry_id, path, **extra):
    base = dict(id=entry_id, title="Forest", author="Rowan Hale", status="done", finalized=True,
                output_path=str(path), source_path=str(path), out_format="epub", pipeline_mode="native_epub")
    service._library.upsert_entry({**base, **extra})


def _library(svc):
    return {e["id"]: e for e in svc.get_library()["library"]}


def test_legacy_identical_files_group_but_title_alone_does_not_merge(service, tmp_path):
    first = _epub(tmp_path / "a" / "Forest.epub")
    twin = tmp_path / "b" / "Forest.epub"
    twin.parent.mkdir()
    twin.write_bytes(first.read_bytes())
    other = _epub(tmp_path / "c" / "Forest.epub", opf=_opf("Another edition"))
    snapshot = {p: p.read_bytes() for p in (first, twin, other)}
    _entry(service, "a", first)
    _entry(service, "b", twin)
    _entry(service, "c", other)
    # Old records carry no work_id: grouping is only an annotation, nothing is written to the index.
    assert all("work_id" not in e for e in service._library.list_entries())
    for svc in (service, StudioService(config_path=tmp_path / "cfg.json", library_data_dir=tmp_path / "data")):
        try:
            lib = _library(svc)
            assert lib["a"]["work_id"] == lib["b"]["work_id"] != lib["c"]["work_id"]
            assert set(lib) == {"a", "b", "c"}  # every file stays reachable
        finally:
            svc.flush_background_writes()
    assert all(p.read_bytes() == data for p, data in snapshot.items())


def test_link_work_requires_a_candidate_and_survives_restart(service, tmp_path):
    first = _epub(tmp_path / "a" / "Forest.epub")
    other = _epub(tmp_path / "c" / "Forest.epub", opf=_opf("Another edition"))
    stranger = _epub(tmp_path / "d" / "Forest.epub", opf=_opf("Unrelated"))
    _entry(service, "a", first)
    _entry(service, "c", other)
    _entry(service, "z", stranger, title="Unrelated", author="Someone Else")
    lib = _library(service)
    assert lib["a"]["work_id"] != lib["c"]["work_id"]
    assert "c" in lib["a"].get("work_candidate_ids", [])

    def link(entry_id, peer):
        return dispatch(service, "POST", f"/api/library/{entry_id}/link-work", {"peer_id": peer})

    # An unrelated book is never linked, and neither does a failed request change anything.
    status, res = link("a", "z")
    assert res.get("ok") is False and res.get("code") == "invalid_candidate"
    assert _library(service)["a"]["work_id"] != _library(service)["z"]["work_id"]
    status, res = link("a", "missing")
    assert res.get("ok") is False

    status, res = link("a", "c")
    assert status == 200 and res.get("library")
    restarted = StudioService(config_path=tmp_path / "cfg.json", library_data_dir=tmp_path / "data")
    try:
        after = _library(restarted)
        assert after["a"]["work_id"] == after["c"]["work_id"] != after["z"]["work_id"]
        assert Path(after["a"]["output_path"]).is_file() and Path(after["c"]["output_path"]).is_file()
    finally:
        restarted.flush_background_writes()
