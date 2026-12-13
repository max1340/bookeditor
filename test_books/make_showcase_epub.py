# -*- coding: utf-8 -*-
"""Генератор компактной тестовой книги EPUB (5 страниц/глав) со всеми типами проблем для проверки Studio v2.4."""

from __future__ import annotations

import io
import zipfile
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

OUT_DIR = Path(__file__).resolve().parent
EPUB_PATH = OUT_DIR / "Тест_Сборник_косяков.epub"


def _build_cover_png() -> bytes:
    w, h = 600, 900
    img = Image.new("RGB", (w, h), (248, 248, 249))
    draw = ImageDraw.Draw(img)

    # Строгая монохромная обложка-макет
    draw.rectangle((36, 36, w - 36, h - 36), outline=(24, 24, 27), width=3)
    draw.rectangle((56, 56, w - 56, 260), fill=(24, 24, 27))
    draw.rectangle((56, 286, w - 56, 290), fill=(209, 213, 219))

    try:
        font_lg = ImageFont.truetype(r"C:\Windows\Fonts\arialbd.ttf", 40)
        font_md = ImageFont.truetype(r"C:\Windows\Fonts\arial.ttf", 24)
        font_sm = ImageFont.truetype(r"C:\Windows\Fonts\arial.ttf", 18)
    except Exception:
        font_lg = ImageFont.load_default()
        font_md = font_lg
        font_sm = font_lg

    draw.text((88, 106), "ТЕСТОВАЯ КНИГА", fill=(255, 255, 255), font=font_lg)
    draw.text((88, 166), "Сборник ошибок для проверки", fill=(212, 212, 216), font=font_md)

    bullets = [
        "1. Типографика: тире и кавычки",
        "2. Уверенные правки ИИ",
        "3. Опечатки и спорные места",
        "4. Скрытая глава и OCR-разрывы",
        "5. Ловушки для падежей (Велес)",
    ]
    y = 350
    for line in bullets:
        draw.text((78, y), line, fill=(39, 39, 42), font=font_md)
        y += 58

    draw.rectangle((78, 720, w - 78, 722), fill=(229, 231, 235))
    draw.text((78, 756), "Максим Алексеевич Волков", fill=(24, 24, 27), font=font_md)
    draw.text((78, 796), "FB2 Repair Studio · v2.4", fill=(113, 113, 122), font=font_sm)

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _xhtml(title: str, body_html: str) -> str:
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<!DOCTYPE html PUBLIC "-//W3C//DTD XHTML 1.1//EN" '
        '"http://www.w3.org/TR/xhtml11/DTD/xhtml11.dtd">\n'
        '<html xmlns="http://www.w3.org/1999/xhtml" xml:lang="ru">\n'
        "<head>\n"
        '  <meta http-equiv="Content-Type" content="text/html; charset=utf-8"/>\n'
        f"  <title>{title}</title>\n"
        "</head>\n"
        "<body>\n"
        f"{body_html}\n"
        "</body>\n"
        "</html>\n"
    )


def build_showcase_epub(dest: Path = EPUB_PATH) -> Path:
    ch1 = _xhtml(
        "Глава 1. Типографика и оформление",
        """
  <h1>Глава 1. Типографика и оформление</h1>
  <p>- Осторожнее у входа,   там ещё темно , - тихо предупредил Велес.</p>
  <p>Он посветил на старую таблицу с надписью "Сектор 4" и поправил про\u00adмокший плащ.</p>
  <p>Дверь медленно открылась , и в коридор потянулся густой утренний туман.</p>
  <p>Аппарат фиксировал превышение нормы и тревожно мигал: датчи-\nки снова зашкаливали , хотя всё было настроено по-русски и проверено заранее из-за недавнего сбоя.</p>
  <p>Коридор тянулся метров ... 10 - 12 вперёд  и пах сырым бетоном.</p>
""",
    )

    ch2 = _xhtml(
        "Глава 2. Слитно, раздельно и запятые",
        """
  <h1>Глава 2. Уверенные правки ИИ</h1>
  <p>Напарник напомнил об инструкции, что бы старик неожиданно не передумал на полпути.</p>
  <p>В последствии выяснилось, что сигнал шел из за старой бетонной стены, а ветер тянул из под тяжёлой двери ангара.</p>
  <p>Мы все таки успели до рассвета и незнаю, успеет ли кто-нибудь повторить этот маршрут.</p>
  <p>Снаружи творилось что то странное, но врядли кто нибудь рискнул бы выйти без фонаря.</p>
  <p>Прибор сохранял вид, будучи и внешне и внутри почти целым и чистым.</p>
  <p>Ночью шёл и ветер и дождь и мокрый снег, потому что циклон сдвинулся к востоку.</p>
  <p>Колонна остановилась у моста который давно разрушили весенние паводки.</p>
""",
    )

    ch3 = _xhtml(
        "Глава 3. Опечатки и спорные места",
        """
  <h1>Глава 3. Опечатки и места для проверки</h1>
  <p>На самом краю площадки качался старый фанарь с треснувшим матовым стеклом.</p>
  <p>Во дваре пустой станции уже несколько часов лежал первый сырой снег.</p>
  <p>Командир передал по рации, что отряд пришол на точку ровно сегодян к полудню.</p>
  <p>На столе осталась потёртая крта перехода через северные болота.</p>
  <p>Он остановился подумать, что бы сделать с найденным ржавым ключом.</p>
  <p>Что бы ни случилось до рассвета, Велес приказал оставаться на связи и по этому поводу не спорить.</p>
""",
    )

    ch4 = _xhtml(
        "Разрыв и скрытый заголовок",
        """
  <p>Глава 4. Подземный переход</p>
  <p>Тяжёлая решётка шлюза поддалась не сразу, открывая узкий</p>
  <p>бетонный тоннель с отсыревшими изоляторами вдоль стен.</p>
  <p>Разведчик присел у ящика с приборами и бережно достал потрёпанный блок-</p>
  <p>нот из внутреннего кармана походной куртки.</p>
  <p>Внутри оказалось всего несколько сухих строчек о последней экспедиции прошлого лета.</p>
""",
    )

    ch5 = _xhtml(
        "Глава 5. Ловушки и имена",
        """
  <h1>Глава 5. Защита имён, падежей и стиля</h1>
  <p>Замечание Велес счёл разумным и кивнул дежурному инженеру.</p>
  <p>На замечание Велеса о неизбежности смерти, даже без этих пар, старик не смог дать вразумительного пояснения.</p>
  <p>Эволюция Хакайна продолжалась вопреки расчётам, а Семёном овладела внезапная тревога у границы периметра.</p>
  <p>К Оле подбежал запыхавшийся наблюдатель, пока за спиной Артемида послышался глухой лязг затвора.</p>
  <p>Над Припятью сгущались низкие тучи, а вокруг Монолита воздух заметно дрожал от жара.</p>
  <p>В 1986 году сектор закрыли, прибор показывал 3,14 рентгена, а связь оборвалась ровно в 04:30 утра.</p>
  <p>— Хватит уже торчать у люка! — бросил напарник. — Я отлучусь на минуту: зверь тут зело лют.</p>
  <p>Тишина. Темнота. Только далёкий звон металла в пустой шахте.</p>
""",
    )

    container_xml = (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">\n'
        "  <rootfiles>\n"
        '    <rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/>\n'
        "  </rootfiles>\n"
        "</container>\n"
    )

    content_opf = (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<package xmlns="http://www.idpf.org/2007/opf" unique-identifier="bookid" version="2.0">\n'
        '  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:opf="http://www.idpf.org/2007/opf">\n'
        "    <dc:title>Тест: Сборник ошибок книги</dc:title>\n"
        "    <dc:creator>Максим Алексеевич Волков</dc:creator>\n"
        "    <dc:language>ru</dc:language>\n"
        "    <dc:description>Короткая тестовая книга на 5 страниц для быстрой проверки типографики, корректуры ИИ, OCR-склейки, поиска глав и защиты имён (Велес/Велеса).</dc:description>\n"
        '    <dc:identifier id="bookid">urn:uuid:fb2-studio-showcase-v24</dc:identifier>\n'
        '    <meta name="cover" content="cover-image"/>\n'
        "  </metadata>\n"
        "  <manifest>\n"
        '    <item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>\n'
        '    <item id="cover-image" href="cover.png" media-type="image/png"/>\n'
        '    <item id="ch1" href="ch1.xhtml" media-type="application/xhtml+xml"/>\n'
        '    <item id="ch2" href="ch2.xhtml" media-type="application/xhtml+xml"/>\n'
        '    <item id="ch3" href="ch3.xhtml" media-type="application/xhtml+xml"/>\n'
        '    <item id="ch4" href="ch4.xhtml" media-type="application/xhtml+xml"/>\n'
        '    <item id="ch5" href="ch5.xhtml" media-type="application/xhtml+xml"/>\n'
        "  </manifest>\n"
        '  <spine toc="ncx">\n'
        '    <itemref idref="ch1"/>\n'
        '    <itemref idref="ch2"/>\n'
        '    <itemref idref="ch3"/>\n'
        '    <itemref idref="ch4"/>\n'
        '    <itemref idref="ch5"/>\n'
        "  </spine>\n"
        "</package>\n"
    )

    toc_ncx = (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1">\n'
        '  <head><meta name="dtb:uid" content="urn:uuid:fb2-studio-showcase-v24"/></head>\n'
        "  <docTitle><text>Тест: Сборник ошибок книги</text></docTitle>\n"
        "  <navMap>\n"
        '    <navPoint id="n1" playOrder="1"><navLabel><text>Глава 1. Типографика и битая разметка</text></navLabel><content src="ch1.xhtml"/></navPoint>\n'
        '    <navPoint id="n2" playOrder="2"><navLabel><text>Глава 2. Уверенные правки ИИ</text></navLabel><content src="ch2.xhtml"/></navPoint>\n'
        '    <navPoint id="n3" playOrder="3"><navLabel><text>Глава 3. Опечатки и места для проверки</text></navLabel><content src="ch3.xhtml"/></navPoint>\n'
        '    <navPoint id="n5" playOrder="4"><navLabel><text>Глава 5. Защита имён, падежей и стиля</text></navLabel><content src="ch5.xhtml"/></navPoint>\n'
        "  </navMap>\n"
        "</ncx>\n"
    )

    dest.parent.mkdir(parents=True, exist_ok=True)
    cover_png = _build_cover_png()
    with zipfile.ZipFile(dest, "w") as zf:
        zf.writestr("mimetype", "application/epub+zip", compress_type=zipfile.ZIP_STORED)
        zf.writestr("META-INF/container.xml", container_xml.encode("utf-8"), compress_type=zipfile.ZIP_DEFLATED)
        zf.writestr("OEBPS/content.opf", content_opf.encode("utf-8"), compress_type=zipfile.ZIP_DEFLATED)
        zf.writestr("OEBPS/toc.ncx", toc_ncx.encode("utf-8"), compress_type=zipfile.ZIP_DEFLATED)
        zf.writestr("OEBPS/cover.png", cover_png, compress_type=zipfile.ZIP_DEFLATED)
        zf.writestr("OEBPS/ch1.xhtml", ch1.encode("utf-8"), compress_type=zipfile.ZIP_DEFLATED)
        zf.writestr("OEBPS/ch2.xhtml", ch2.encode("utf-8"), compress_type=zipfile.ZIP_DEFLATED)
        zf.writestr("OEBPS/ch3.xhtml", ch3.encode("utf-8"), compress_type=zipfile.ZIP_DEFLATED)
        zf.writestr("OEBPS/ch4.xhtml", ch4.encode("utf-8"), compress_type=zipfile.ZIP_DEFLATED)
        zf.writestr("OEBPS/ch5.xhtml", ch5.encode("utf-8"), compress_type=zipfile.ZIP_DEFLATED)

    return dest


if __name__ == "__main__":
    p = build_showcase_epub()
    print(f"CREATED: {p} ({p.stat().st_size} bytes)")
