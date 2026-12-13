# -*- coding: utf-8 -*-
"""Генератор тестовых файлов: выдуманный рассказ «Маяк Архимеда» в разных форматах.

Каждый файл несёт свой набор косяков (битые теги, кодировки, OCR-разрывы и т.п.).
Запуск:  python tests/make_fixtures.py [каталог_вывода]
"""
import sys
import zipfile
from pathlib import Path

OUT_DEFAULT = Path(__file__).resolve().parent.parent / "test_books"

# ---------------------------------------------------------------------------
# Выдуманный рассказ (общий для всех форматов — проверяем точность конверсии)
# ---------------------------------------------------------------------------

CH1 = "ГЛАВА ПЕРВАЯ"
CH2 = "ГЛАВА ВТОРАЯ"
P1_1 = ("Маяк Архимеда стоял на самом краю скалы, и море под ним дышало ровно, "
        "как спящий кот.")
P1_2 = ("Смотритель знал: если ночью из тумана доносится низкое гудение — плывёт "
        "кифозит. Кит, который вместо песен напевает старые морские шанти.")
P1_3 = ("В ту ночь гудение было ближе обычного. Архимед взял фонарь и кружку кофе, "
        "чтобы не остыл, и вышел на винтовую лестницу.")
SPLIT_SRC = ("Смотритель поднял фонарь<br/>и поставил на стол кружку кофе,\n\n"
             "а потом вышел на винтовую лестницу.")  # для проверки разбиения <br/>/\n\n
P2_1 = ("Кит лежал у подножия скалы, чёрный и огромный, как затонувшая гора. "
        "Он пел о портовых кранах Лиссабона и о девушке с медными серёжками.")
P2_2 = ("Архимед слушал, пока не заболела шея. Потом он принёс кофе, поставил кружку "
        "на перила и сказал киту, что тот фальшивит.")
P2_3 = ("Кифозит замолчал на минуту, а потом запел чище — так, что даже чайки притихли. "
        "С тех пор маяк светил для него отдельно: один огонь для кораблей, другой — для кита.")

COVER_B64 = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="

FB2_NS = 'xmlns="http://www.gribuser.ru/xml/fictionbook/2.0" xmlns:l="http://www.w3.org/1999/xlink"'


# ---------------------------------------------------------------------------
# 1) Битый FB2 в windows-1251: управляющий символ, вложенные <p>, <br/>+\n\n,
#    три empty-line подряд, битая и валидная ссылки, binary-обложка, сноска
#    без абзаца, бесхозный текст после </title>.
# ---------------------------------------------------------------------------

def broken_cp1251_fb2() -> bytes:
    text = (
        '<?xml version="1.0" encoding="windows-1251"?>\n'
        f'<FictionBook {FB2_NS}>\n'
        ' <description><title-info>'
        '<book-title></book-title>'
        '<author><first-name></first-name><last-name></last-name></author>'
        '</title-info></description>\n'
        ' <body>\n'
        f'  <binary id="cover" content-type="image/png">{COVER_B64}</binary>\n'
        '  <section id="c1">\n'
        f'   <title><p>{CH1}\x01</p></title>\n'          # управляющий символ в заголовке
        f'   <p><p>{P1_2} А тут появляется <strong>важное слово</strong>.</p></p>\n'  # вложенные <p> + инлайн
        f'   <p>{SPLIT_SRC}</p>\n'                       # <br/> и пустая строка внутри одного <p>
        '   <empty-line/><empty-line/><empty-line/>\n'   # три подряд — схлопнуть в один
        '  </section>\n'
        '  <section id="c2">\n'
        f'   <title><p>{CH2}</p></title>{P2_1} хвостовой бесхозный текст.'
        f'<p>{P2_2}</p>\n'                               # сирота после </title>
        '   <note>текст сноски без абзаца</note>\n'      # сноска без <p>
        '   <p>Послесловие: <a l:href="#nope">якорь битой ссылки</a> и возврат '
        '<a l:href="#c1">к главе первой</a>.</p>\n'      # битая + валидная ссылка
        '  </section>\n'
        ' </body>\n'
        '</FictionBook>'
    )
    return text.encode("windows-1251")


# ---------------------------------------------------------------------------
# 2) FB2 в koi8-r с OCR-разрывами строк и «скрытыми» заголовками среди абзацев.
# ---------------------------------------------------------------------------

def broken_koi8_ocr_fb2() -> bytes:
    text = (
        '<?xml version="1.0" encoding="koi8-r"?>\n'
        f'<FictionBook {FB2_NS}>\n'
        ' <description><title-info><book-title/><author/></title-info></description>\n'
        ' <body>\n'
        # OCR-разрывы: конец со строчной/запятой + начало со строчной
        f'  <p>Маяк Архимеда стоял на самом краю скалы,</p>\n'
        f'  <p>и море под ним дышало ровно, как спящий кот.</p>\n'
        f'  <p>Смотритель знал: если ночью из тумана</p>\n'
        f'  <p>доносится низкое гудение, плывёт кифозит.</p>\n'
        # скрытый заголовок обычным абзацем (кандидат для ИИ-детекции)
        f'  <p>{CH2}</p>\n'
        f'  <p>Кит лежал у подножия скалы, чёрный и огромный.</p>\n'
        f'  <p>Архимед слушал, пока не заболела шея. Потом он принёс кофе,</p>\n'
        f'  <p>поставил кружку на перила и сказал киту, что тот фальшивит.</p>\n'
        ' </body>\n'
        '</FictionBook>'
    )
    return text.encode("koi8-r")


# ---------------------------------------------------------------------------
# 3) Чистый валидный FB2 (UTF-8) — файл «до» и после обработки должен совпадать
#    по смыслу: ноль ложных правок, валидные ссылки сохранены.
# ---------------------------------------------------------------------------

def clean_utf8_fb2() -> bytes:
    text = (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        f'<FictionBook {FB2_NS}>\n'
        ' <description><title-info>'
        '<book-title>Маяк Архимеда</book-title>'
        '<author><first-name>Мария</first-name><last-name>Бухта</last-name></author>'
        '<annotation><p>Рассказ о смотрителе маяка и поющем ките.</p></annotation>'
        '</title-info></description>\n'
        ' <body>\n'
        f'  <section id="c1"><title><p>{CH1}</p></title>\n'
        f'   <p>{P1_1}</p>\n   <p>{P1_2}</p>\n   <p>{P1_3}</p>\n'
        '  </section>\n'
        f'  <section id="c2"><title><p>{CH2}</p></title>\n'
        f'   <p>{P2_1} См. также <a l:href="#c1">главу первую</a>.</p>\n'
        f'   <p>{P2_2}</p>\n   <p>{P2_3}</p>\n'
        '  </section>\n'
        ' </body>\n'
        '</FictionBook>'
    )
    return text.encode("utf-8")


# ---------------------------------------------------------------------------
# 4) Простой TXT: заголовки — короткие строки, абзацы через пустые строки.
# ---------------------------------------------------------------------------

def story_txt() -> str:
    return (
        f"{CH1}\n\n{P1_1}\n\n{P1_2}\n\n{P1_3}\n\n"
        f"{CH2}\n\n{P2_1}\n\n{P2_2}\n\n{P2_3}\n"
    )


# ---------------------------------------------------------------------------
# 5) HTML: <title>, h1-главы, мусорные script/style, пустой <p>, битый якорь,
#    текст между тегами (после </a>), обёртка <div>.
# ---------------------------------------------------------------------------

def story_html() -> str:
    return f"""<!DOCTYPE html>
<html lang="ru">
<head>
<meta charset="utf-8"/>
<title>Маяк Архимеда</title>
<style>body {{ color:#333; font-family:serif; }}</style>
<script>alert("мусорный скрипт");</script>
</head>
<body>
<h1>{CH1}</h1>
<p>{P1_1}</p>
<div><p>{P1_2}</p></div>
<p></p>
<p>{P1_3} <a href="#nope">битый якорь</a> хвостовой текст после ссылки.</p>
<h1>{CH2}</h1>
<p>{P2_1}</p>
<blockquote><p>{P2_2}</p></blockquote>
<p>{P2_3}</p>
</body>
</html>
"""


# ---------------------------------------------------------------------------
# 6) DOCX без python-docx: минимальный OOXML-zip, стили Heading1 для глав.
# ---------------------------------------------------------------------------

def _w_p(text: str, style: str | None = None) -> str:
    ppr = f'<w:pPr><w:pStyle w:val="{style}"/></w:pPr>' if style else ""
    return (f'<w:p>{ppr}<w:r><w:t xml:space="preserve">{text}</w:t></w:r></w:p>')


def story_docx() -> bytes:
    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-'
        'officedocument.wordprocessingml.document.main+xml"/></Types>')
    rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/'
        'relationships/officeDocument" Target="word/document.xml"/></Relationships>')
    body_paras = (
        _w_p(CH1, "Heading1") + _w_p(P1_1) + _w_p(P1_2) + _w_p(P1_3) +
        _w_p(CH2, "Heading1") + _w_p(P2_1) + _w_p(P2_2) + _w_p(P2_3))
    document = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f'<w:body>{body_paras}</w:body></w:document>')

    import io
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types)
        zf.writestr("_rels/.rels", rels)
        zf.writestr("word/document.xml", document)
    return buf.getvalue()


# ---------------------------------------------------------------------------
# 7) EPUB: mimetype (stored), container.xml, OPF с метаданными и spine, две главы.
# ---------------------------------------------------------------------------

def story_epub() -> bytes:
    container = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container" version="1.0">'
        '<rootfiles><rootfile full-path="OEBPS/content.opf" '
        'media-type="application/oebps-package+xml"/></rootfiles></container>')
    opf = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<package xmlns="http://www.idpf.org/2007/opf" version="2.0" unique-identifier="bid">'
        '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
        '<dc:title>Маяк Архимеда</dc:title>'
        '<dc:creator>Мария Бухта</dc:creator>'
        '<dc:language>ru</dc:language></metadata>'
        '<manifest>'
        '<item id="c1" href="chapter1.xhtml" media-type="application/xhtml+xml"/>'
        '<item id="c2" href="chapter2.xhtml" media-type="application/xhtml+xml"/>'
        '</manifest>'
        '<spine><itemref idref="c1"/><itemref idref="c2"/></spine></package>')

    def chapter(title: str, *paras: str) -> str:
        ps = "".join(f"<p>{t}</p>" for t in paras)
        return (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<html xmlns="http://www.w3.org/1999/xhtml"><head>'
            f'<title>{title}</title></head><body>'
            f'<h1>{CH1 if title == CH1 else CH2}</h1>{ps}'
            '</body></html>')

    ch1 = chapter(CH1, P1_1, P1_2, P1_3)
    ch2 = chapter(CH2, P2_1, P2_2, P2_3)

    import io
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("mimetype", "application/epub+zip", compress_type=zipfile.ZIP_STORED)
        zf.writestr("META-INF/container.xml", container)
        zf.writestr("OEBPS/content.opf", opf)
        zf.writestr("OEBPS/chapter1.xhtml", ch1)
        zf.writestr("OEBPS/chapter2.xhtml", ch2)
    return buf.getvalue()


# ---------------------------------------------------------------------------
# 8) RTF: кириллица hex-escape'ами cp1251, абзацы через \par.
# ---------------------------------------------------------------------------

def _rtf_hex(s: str) -> str:
    return "".join(f"\\'{b:02x}" for b in s.encode("cp1251"))


def story_rtf() -> bytes:
    parts = [CH1, P1_1, P1_2, CH2, P2_1, P2_3]
    body = "\\par\\par ".join(_rtf_hex(p) for p in parts)
    rtf = ("{\\rtf1\\ansi\\ansicpg1251\\deff0\n"
           "\\pard\\fs24 " + body + "\\par }")
    return rtf.encode("latin-1", errors="replace")


# ---------------------------------------------------------------------------

def make_all(out_dir: Path) -> dict[str, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    files = {
        "broken_cp1251.fb2": broken_cp1251_fb2(),
        "broken_koi8_ocr.fb2": broken_koi8_ocr_fb2(),
        "clean_utf8.fb2": clean_utf8_fb2(),
        "story.txt": story_txt().encode("utf-8"),
        "story.html": story_html().encode("utf-8"),
        "docx_story.docx": story_docx(),
        "epub_story.epub": story_epub(),
        "rtf_story.rtf": story_rtf(),
    }
    paths = {}
    for name, data in files.items():
        p = out_dir / name
        p.write_bytes(data)
        paths[name] = p
        print(f"  создан {p} ({len(data)} байт)")
    return paths


if __name__ == "__main__":
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else OUT_DEFAULT
    print(f"Генерация тестовых книг в: {target}")
    make_all(target)
    print("ГОТОВО")