"""Единое определение языка книги по ограниченному образцу текста для всех форматов очереди."""
import zipfile

import pytest

from app.core.languages.sample import sample_book_language

RU = "Это была тёмная ночь, и он долго смотрел в окно на пустую улицу, не зная что сказать. " * 20
EN = "It was the best of times and the worst of times, and he was not sure that she had heard it. " * 20


def _w(path, data):
    path.write_bytes(data if isinstance(data, bytes) else data.encode("utf-8"))
    return path


@pytest.mark.parametrize("text,code", [(RU, "ru"), (EN, "en")])
def test_html_txt_rtf_docx_epub(tmp_path, text, code):
    assert sample_book_language(_w(tmp_path / "a.html", f"<html><head><title>x</title></head><body><p>{text}</p></body></html>"), "import") == code
    assert sample_book_language(_w(tmp_path / "a.txt", text), "import") == code
    assert sample_book_language(_w(tmp_path / "b.txt", text.encode("cp1251", "replace")), "import") == code
    rtf = "{\\rtf1\\ansi " + "".join(f"\\u{ord(c)}?" if ord(c) > 127 else c for c in text) + "}"
    assert sample_book_language(_w(tmp_path / "a.rtf", rtf), "import") == code
    docx = tmp_path / "a.docx"
    with zipfile.ZipFile(docx, "w") as zf:
        zf.writestr("word/document.xml", f"<w:document><w:body><w:p><w:r><w:t>{text}</w:t></w:r></w:p></w:body></w:document>")
    assert sample_book_language(docx, "docx") == code
    epub = tmp_path / "a.epub"
    with zipfile.ZipFile(epub, "w") as zf:
        zf.writestr("OEBPS/nav.xhtml", "<html><body><p>Contents</p></body></html>")
        zf.writestr("OEBPS/ch1.xhtml", f"<html><body><p>{text}</p></body></html>")
    assert sample_book_language(epub, "epub") == code


def test_unknown_and_broken_give_empty(tmp_path):
    assert sample_book_language(_w(tmp_path / "n.txt", "12345 67890"), "import") == ""
    assert sample_book_language(_w(tmp_path / "bad.docx", b"not a zip"), "docx") == ""
    assert sample_book_language(tmp_path / "missing.txt", "import") == ""


def test_queue_detects_language_for_html_and_txt(tmp_path):
    import web_ui as wu

    bridge = wu.WebBridge(config_path=tmp_path / "cfg.json", library_data_dir=tmp_path / "lib")
    ru = _w(tmp_path / "ru.txt", RU)
    en = _w(tmp_path / "en.html", f"<html><body><p>{EN}</p></body></html>")
    q = bridge.add_paths([str(ru), str(en)])["queue"]
    by = {x["name"]: x for x in q}
    assert by["ru.txt"]["language"] == "ru" and by["ru.txt"]["language_profile"] == "ru"
    assert by["en.html"]["language"] == "en" and by["en.html"]["language_profile"] == "en"
