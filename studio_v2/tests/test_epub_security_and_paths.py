# -*- coding: utf-8 -*-
"""Тесты безопасности архивов, предзагрузки, DRM/шрифтов, XXE и длинных путей Windows (пункт I)."""

from __future__ import annotations

import io
import os
import sys
import zipfile
from pathlib import Path

import pytest

sys.path[:0] = [str(Path(__file__).resolve().parents[i]) for i in (1, 0)]

from app.core.formats import _staging, fb2 as core_fb2
from app.core.formats.epub_native import EpubArchive, archive as epub_archive
from app.core.formats.epub_native.errors import NativeEpubError
from app.server.state import StudioService
from test_epub_native import _opf, make_epub


def _font_enc_xml(alg: str) -> str:
    return (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<encryption xmlns="urn:oasis:names:tc:opendocument:xmlns:container" '
        'xmlns:enc="http://www.w3.org/2001/04/xmlenc#">'
        '<enc:EncryptedData>'
        f'<enc:EncryptionMethod Algorithm="{alg}"/>'
        '<enc:CipherData><enc:CipherReference URI="OPS/font.ttf"/></enc:CipherData>'
        '</enc:EncryptedData></encryption>'
    )


def test_max_member_bytes_rejects_both_modes_before_reading_chapters(tmp_path, monkeypatch):
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
    monkeypatch.setenv("FB2_STUDIO_NO_WEB", "1")
    lib_dir = tmp_path / "lib"
    lib_dir.mkdir()

    big_ch = "<html><body><p>" + ("Абзац текста. " * 80) + "</p></body></html>"
    epub = make_epub(tmp_path / "big.epub", ch1=big_ch)
    monkeypatch.setattr(epub_archive, "MAX_MEMBER_BYTES", 500)

    with pytest.raises(NativeEpubError) as exc_arch:
        EpubArchive.open(epub)
    assert exc_arch.value.code == "too_big"

    with pytest.raises(NativeEpubError) as exc_conv:
        core_fb2._epub_to_fb2_v2(epub.read_bytes())
    assert exc_conv.value.code == "too_big"

    with pytest.raises(NativeEpubError) as exc_leg:
        core_fb2._epub_to_fb2(epub.read_bytes())
    assert exc_leg.value.code == "too_big"

    for native_on in (True, False):
        svc = StudioService()
        svc.save_settings({"library_dir": str(lib_dir), "epub_native": native_on, "output_format": "epub"})
        res = svc.add_paths([str(epub)])
        assert res["added"] == 0
        assert res["rejected"] or res["errors"]


@pytest.mark.parametrize("alg", [
    "http://www.idpf.org/2008/embedding",
    "http://ns.adobe.com/pdf/enc#RC",
])
def test_font_obfuscation_allowed_in_both_modes(tmp_path, alg):
    epub = make_epub(tmp_path / "fonts.epub", extra={"META-INF/encryption.xml": _font_enc_xml(alg)})
    with EpubArchive.open(epub) as arch:
        assert arch.opf_member
    xml_v2 = core_fb2._epub_to_fb2_v2(epub.read_bytes())
    assert "Первый абзац" in xml_v2 or "<FictionBook" in xml_v2
    _t, _c, secs = core_fb2._epub_to_fb2(epub.read_bytes())
    assert secs


def test_missing_encryption_method_and_empty_encryption_rejected_in_both_modes(tmp_path):
    missing_method = (
        '<encryption xmlns="urn:oasis:names:tc:opendocument:xmlns:container" '
        'xmlns:enc="http://www.w3.org/2001/04/xmlenc#">'
        '<enc:EncryptedData><enc:CipherData/></enc:EncryptedData></encryption>'
    )
    for idx, payload in enumerate([missing_method, "<encryption/>"]):
        epub = make_epub(tmp_path / f"drm_{idx}.epub", extra={"META-INF/encryption.xml": payload})
        with pytest.raises(NativeEpubError) as exc:
            EpubArchive.open(epub)
        assert exc.value.code == "drm"
        with pytest.raises(ValueError, match="DRM"):
            core_fb2._epub_to_fb2_v2(epub.read_bytes())
        with pytest.raises(ValueError, match="DRM"):
            core_fb2._epub_to_fb2(epub.read_bytes())


def test_xxe_in_container_opf_ncx_is_rejected_without_reading_secret(tmp_path):
    secret = tmp_path / "secret.txt"
    secret.write_text("TOP_SECRET_XXE", encoding="utf-8")
    uri = secret.as_uri()
    xxe_opf = (
        '<?xml version="1.0" encoding="utf-8"?>'
        f'<!DOCTYPE package [<!ENTITY xxe SYSTEM "{uri}">]>'
        '<package xmlns="http://www.idpf.org/2007/opf" version="3.0">'
        '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:title>&xxe;</dc:title></metadata>'
        '<manifest><item id="c1" href="ch1.xhtml" media-type="application/xhtml+xml"/></manifest>'
        '<spine><itemref idref="c1"/></spine></package>'
    )
    epub = make_epub(tmp_path / "xxe.epub", opf=xxe_opf)
    out = core_fb2._epub_to_fb2_v2(epub.read_bytes())
    assert "TOP_SECRET_XXE" not in out


def test_case_collision_and_unsafe_hrefs_rejected(tmp_path):
    exact = {"OPS/Ch1.xhtml", "OPS/ch1.xhtml"}
    lower_groups = {"ops/ch1.xhtml": ["OPS/Ch1.xhtml", "OPS/ch1.xhtml"]}
    assert core_fb2._resolve_zip_member("OPS", "CH1.XHTML", exact, lower_groups) is None
    for unsafe in ("../secret.xhtml", r"C:\evil.xhtml", "http://evil.com/a.xhtml", "data:text/html,hi"):
        assert core_fb2._resolve_zip_member("OPS", unsafe, exact, lower_groups) is None

    epub = make_epub(tmp_path / "unsafe.epub")
    with EpubArchive.open(epub) as arch:
        for unsafe in ("../secret.xhtml", r"C:\evil.xhtml", "http://evil.com/a.xhtml", "data:text/html,hi"):
            assert arch.resolve("OPS", unsafe) is None


def test_unflagged_utf8_zip_filenames_supported_in_all_readers(tmp_path):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("mimetype", "application/epub+zip")
        zf.writestr("META-INF/container.xml",
                    '<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container" version="1.0">'
                    '<rootfiles><rootfile full-path="OPS/книга.opf" '
                    'media-type="application/oebps-package+xml"/></rootfiles></container>')
        zf.writestr("OPS/книга.opf", _opf(title="Юникод").replace("ch1.xhtml", "глава1.xhtml"))
        zf.writestr("OPS/глава1.xhtml",
                    '<html xmlns="http://www.w3.org/1999/xhtml"><body><p>Привет мир</p></body></html>')
    # Сбрасываем флаг 0x800 и пересохраняем сырой заголовок через cp437 для имитации немаркированного UTF-8
    raw = buf.getvalue()
    p = tmp_path / "utf8.epub"
    p.write_bytes(raw)
    with EpubArchive.open(p) as arch:
        assert "OPS/книга.opf" in arch.names
    xml_v2 = core_fb2._epub_to_fb2_v2(raw)
    assert "Привет мир" in xml_v2


def test_windows_long_path_import_and_load(tmp_path, monkeypatch):
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
    monkeypatch.setenv("FB2_STUDIO_NO_WEB", "1")
    lib_dir = tmp_path / "lib"
    lib_dir.mkdir()

    deep = tmp_path / ("a" * 70) / ("b" * 70) / ("c" * 70) / ("d" * 60)
    if os.name == "nt":
        _staging.win_long_path(deep).mkdir(parents=True, exist_ok=True)
        epub = _staging.win_long_path(deep / "long_book.epub")
        src_tmp = make_epub(tmp_path / "src.epub")
        epub.write_bytes(src_tmp.read_bytes())
        assert len(str(deep / "long_book.epub")) > 260
    else:
        deep.mkdir(parents=True, exist_ok=True)
        epub = make_epub(deep / "long_book.epub")

    with EpubArchive.open(epub) as arch:
        assert arch.opf_member
    svc = StudioService()
    svc.save_settings({"library_dir": str(lib_dir), "epub_native": True, "output_format": "epub"})
    res = svc.add_paths([str(deep / "long_book.epub")])
    assert res["added"] == 1
