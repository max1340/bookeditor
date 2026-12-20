# -*- coding: utf-8 -*-
"""Этап E мультиформатности: экспорт FB2 → AZW3 (KF8).

(а) собственный разбор записей файла, независимый от кода писателя: PalmDB, PalmDOC,
    MOBI, EXTH, текстовые записи, FDST, индексы SKEL/FRAG/NCX/GUIDE; скелеты и фрагменты
    собираются обратно ровно в те XHTML-файлы, которые построил писатель;
(б) проверка Calibre (``ebook-meta``, ``ebook-convert``), если он установлен;
(в) сквозной путь через движок и библиотеку — в конце файла.
"""

from __future__ import annotations

import base64
import io
import random
import re
import shutil
import struct
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest
from lxml import etree

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.core.formats import output as fmt_output  # noqa: E402
from app.core.formats.export import azw3 as azw3_mod  # noqa: E402
from app.core.formats.export import palmdoc  # noqa: E402
from app.core.formats.export.azw3 import build_kf8, export_azw3, validate_azw3  # noqa: E402
from app.core.formats.export.fb2_to_xhtml import fb2_to_package  # noqa: E402
from app.core.formats.export.kf8_index import decint, encint  # noqa: E402

from test_epub_export import FIXED, _minimal, _rich_fb2, _words_of_main_body  # noqa: E402

NULL = 0xFFFFFFFF


# ---------------------------------------------------------------------------
# Собственный минимальный разбор AZW3 (без кода писателя)
# ---------------------------------------------------------------------------


def _vwi(data: bytes, pos: int) -> tuple[int, int]:
    val = 0
    while True:
        b = data[pos]
        pos += 1
        val = (val << 7) | (b & 0x7F)
        if b & 0x80:
            return val, pos


def _lz77_unpack(data: bytes) -> bytes:
    out = bytearray()
    i = 0
    while i < len(data):
        c = data[i]
        i += 1
        if 1 <= c <= 8:
            out += data[i:i + c]
            i += c
        elif c <= 0x7F:
            out.append(c)
        elif c >= 0xC0:
            out += bytes((0x20, c ^ 0x80))
        else:
            pair = (c << 8) | data[i]
            i += 1
            dist, length = (pair >> 3) & 0x7FF, (pair & 7) + 3
            for _ in range(length):
                out.append(out[-dist])
    return bytes(out)


def _index(records: list[bytes], first: int) -> tuple[list[tuple[str, dict[int, list[int]]]], dict[int, str]]:
    head = records[first]
    assert head[:4] == b"INDX" and struct.unpack_from(">L", head, 4)[0] == 192
    nrec, encoding = struct.unpack_from(">LL", head, 24)
    assert encoding == 65001
    total = struct.unpack_from(">L", head, 36)[0]
    ncncx = struct.unpack_from(">L", head, 52)[0]
    tagx = struct.unpack_from(">L", head, 180)[0]
    assert head[tagx:tagx + 4] == b"TAGX"
    tlen, cbc = struct.unpack_from(">LL", head, tagx + 4)
    assert cbc == 1
    tags = [tuple(head[p:p + 4]) for p in range(tagx + 12, tagx + tlen, 4)]
    assert tags[-1] == (0, 0, 0, 1)
    entries = []
    for r in range(nrec):
        rec = records[first + 1 + r]
        assert rec[:4] == b"INDX"
        idxt, cnt = struct.unpack_from(">LL", rec, 20)
        assert rec[idxt:idxt + 4] == b"IDXT" and idxt % 4 == 0
        for k in range(cnt):
            off = struct.unpack_from(">H", rec, idxt + 4 + 2 * k)[0]
            ln = rec[off]
            label = rec[off + 1:off + 1 + ln].decode("ascii")
            p = off + 1 + ln
            cb = rec[p]
            p += 1
            vals: dict[int, list[int]] = {}
            for num, vpe, mask, end in tags:
                if end:
                    continue
                shift = (mask & -mask).bit_length() - 1
                times = (cb & mask) >> shift
                lst = []
                for _ in range(times * vpe):
                    v, p = _vwi(rec, p)
                    lst.append(v)
                if lst:
                    vals[num] = lst
            entries.append((label, vals))
    assert len(entries) == total
    strings: dict[int, str] = {}
    for c in range(ncncx):
        rec = records[first + 1 + nrec + c]
        p = 0
        while p < len(rec) and rec[p:].strip(b"\0"):
            start = p
            ln, p = _vwi(rec, p)
            strings[c * 0x10000 + start] = rec[p:p + ln].decode("utf-8")
            p += ln
    return entries, strings


def _parse(data: bytes) -> dict:
    assert data[60:68] == b"BOOKMOBI"
    n = struct.unpack_from(">H", data, 76)[0]
    assert struct.unpack_from(">L", data, 68)[0] == 2 * n - 1
    offs = [struct.unpack_from(">LL", data, 78 + 8 * i) for i in range(n)]
    assert [u for _o, u in offs] == [2 * i for i in range(n)]
    assert offs[0][0] == 78 + 8 * n + 2
    starts = [o for o, _u in offs] + [len(data)]
    records = [data[starts[i]:starts[i + 1]] for i in range(n)]
    r0 = records[0]
    comp, text_len, ntext, rsize, enc = struct.unpack_from(">HxxLHHH", r0, 0)
    assert r0[16:20] == b"MOBI"
    hlen, btype, encoding, _uid, version = struct.unpack_from(">LLLLL", r0, 20)
    first_non_text, title_off, title_len, lang = struct.unpack_from(">LLLL", r0, 80)
    min_version, first_res = struct.unpack_from(">LL", r0, 104)
    exth_flags = struct.unpack_from(">L", r0, 128)[0]
    fdst, fdst_count, fcis, fcis_n, flis, flis_n = struct.unpack_from(">LLLLLL", r0, 192)
    extra, ncx, chunk, skel, datp, guide = struct.unpack_from(">LLLLLL", r0, 240)
    exth: dict[int, list[bytes]] = {}
    p = 16 + hlen
    assert r0[p:p + 4] == b"EXTH"
    elen, ecount = struct.unpack_from(">LL", r0, p + 4)
    q = p + 12
    for _ in range(ecount):
        code, ln = struct.unpack_from(">LL", r0, q)
        exth.setdefault(code, []).append(r0[q + 8:q + ln])
        q += ln
    assert q == p + elen
    assert title_off == p + elen + (-elen % 4)

    text = bytearray()
    raw_chunks = []
    for i in range(1, ntext + 1):
        rec = records[i]
        size = len(rec)
        assert extra & ~1 == 0           # пишем только хвост многобайтового символа
        nover = rec[-1] & 3
        overlap = rec[size - 1 - nover:size - 1]
        body = rec[:size - 1 - nover]
        piece = _lz77_unpack(body) if comp == 2 else body
        raw_chunks.append((piece, overlap))
        text += piece
    assert len(text) == text_len

    fd = records[fdst]
    assert fd[:4] == b"FDST" and struct.unpack_from(">L", fd, 4)[0] == 12
    nsec = struct.unpack_from(">L", fd, 8)[0]
    secs = [struct.unpack_from(">LL", fd, 12 + 8 * k) for k in range(nsec)]
    flows = [bytes(text[s:e]) for s, e in secs]

    skels, _ = _index(records, skel)
    frags, frag_str = _index(records, chunk)
    flow0 = flows[0]
    parts, part_starts = [], []
    fp = 0
    for label, v in skels:
        cnt = v[1][0]
        assert v[1] == [cnt, cnt]
        start, ln = v[6][0], v[6][1]
        assert v[6] == [start, ln, start, ln]
        sk = flow0[start:start + ln]
        base = start + ln
        for _ in range(cnt):
            fl, fv = frags[fp]
            ins = int(fl)
            flen = fv[6][1]
            loc = ins - start
            sk = sk[:loc] + flow0[base:base + flen] + sk[loc:]
            base += flen
            fp += 1
        parts.append(sk)
        part_starts.append(start)
    return {
        "records": records, "comp": comp, "text_len": text_len, "ntext": ntext, "rsize": rsize, "enc": enc,
        "hlen": hlen, "type": btype, "encoding": encoding, "version": version, "min_version": min_version,
        "first_non_text": first_non_text, "title": r0[title_off:title_off + title_len].decode("utf-8"),
        "lang": lang, "first_res": first_res, "exth_flags": exth_flags, "exth": exth,
        "fdst": fdst, "fdst_count": fdst_count, "fcis": fcis, "flis": flis, "extra": extra,
        "ncx": ncx, "chunk": chunk, "skel": skel, "datp": datp, "guide": guide,
        "text": bytes(text), "raw_chunks": raw_chunks, "flows": flows, "skels": skels,
        "frags": frags, "frag_str": frag_str, "parts": parts, "part_starts": part_starts,
    }


def _exth_int(book: dict, code: int) -> int:
    return struct.unpack(">L", book["exth"][code][0])[0]


def _target_tag(book: dict, fid: int, off: int) -> tuple[int, bytes]:
    """Номер файла и тег, на который указывает пара (фрагмент, смещение)."""
    ins = int(book["frags"][fid][0]) + off
    fno = book["frags"][fid][1][3][0]
    part = book["parts"][fno]
    local = ins - book["part_starts"][fno]
    assert part[local:local + 1] == b"<"
    return fno, part[local:part.index(b">", local) + 1]


def _b32(s: bytes) -> int:
    return int(s, 32)


# ---------------------------------------------------------------------------
# Фикстуры
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def rich(tmp_path_factory):
    out = tmp_path_factory.mktemp("azw3") / "rich.azw3"
    res = export_azw3(_rich_fb2(), out, modified=FIXED)
    assert res.ok, res.errors or res.message
    pkg = fb2_to_package(_rich_fb2(), modified=FIXED)
    kf8 = build_kf8(pkg)
    data = out.read_bytes()
    assert data == kf8.data
    return out, res, _parse(data), kf8, pkg


def _big_fb2(chapters: int = 6, paras: int = 25, seed: int = 7) -> str:
    rnd = random.Random(seed)
    words = "мама мыла раму ёлка шумела Über naïve café тихо над рекой стояла луна и пел соловей".split()
    secs = []
    for c in range(chapters):
        inner = []
        for s in range(3):
            ps = "".join(
                "<p>" + " ".join(rnd.choice(words) for _ in range(40)) + ".</p>" for _ in range(paras)
            )
            inner.append(f'<section id="c{c}s{s}"><title><p>Часть {c}.{s}</p></title>{ps}</section>')
        secs.append(
            f'<section id="c{c}"><title><p>Глава {c}</p></title><p>Вступление {c}. '
            f'<a l:href="#c{(c + 1) % chapters}s1">дальше</a></p>{"".join(inner)}</section>'
        )
    return (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0" xmlns:l="http://www.w3.org/1999/xlink">'
        '<description><title-info><author><last-name>Длинный</last-name></author>'
        '<book-title>Большая книга</book-title><lang>ru</lang></title-info></description>'
        f'<body>{"".join(secs)}</body></FictionBook>'
    )


# ---------------------------------------------------------------------------
# (а) Заголовки, EXTH, текст, потоки
# ---------------------------------------------------------------------------


def test_palmdb_mobi_headers(rich):
    _out, _res, b, kf8, _pkg = rich
    assert b["comp"] == 2 and b["rsize"] == 4096 and b["enc"] == 0
    assert b["hlen"] == 264 and b["type"] == 2 and b["encoding"] == 65001
    assert b["version"] == 8 and b["min_version"] == 8
    assert b["exth_flags"] & 0x40
    assert b["lang"] == 25                                  # русский
    assert b["title"] == "Маяк & «Архимед»"
    assert b["datp"] == NULL
    assert b["first_non_text"] == b["chunk"]                # сразу после текста (и выравнивания)
    assert b["records"][b["flis"]][:4] == b"FLIS"
    assert b["records"][b["fcis"]][:4] == b"FCIS"
    assert struct.unpack_from(">L", b["records"][b["fcis"]], 20)[0] == b["text_len"]
    assert b["records"][-1] == b"\xe9\x8e\r\n"
    assert b["fdst_count"] == len(b["flows"]) == 2


def test_exth_metadata(rich):
    _out, _res, b, kf8, _pkg = rich
    ex = b["exth"]
    assert ex[100] == ["Мария Ивановна Бухта".encode()]
    assert ex[503] == ["Маяк & «Архимед»".encode()]
    assert ex[101] == ["Издатель".encode()]
    assert ex[103][0].decode().startswith("Книга про маяк.")
    assert ex[106] == [b"2020-05-17T00:00:00+00:00"]
    assert ex[524] == [b"ru"] and ex[501] == [b"EBOK"]
    assert re.fullmatch(rb"[0-9a-f\-]{36}", ex[113][0])
    nres = _exth_int(b, 125)
    cover, thumb = _exth_int(b, 201), _exth_int(b, 202)
    assert 0 <= cover < nres and 0 <= thumb < nres and cover != thumb
    assert ex[129] == [f"kindle:embed:{azw3_mod.to_base32(cover + 1, 4)}".encode()]
    first = b["first_res"]
    cover_data = b["records"][first + cover]
    assert cover_data[:3] == b"\xff\xd8\xff"               # обложка в JPEG
    from PIL import Image

    with Image.open(io.BytesIO(b["records"][first + thumb])) as im:
        assert im.format == "JPEG" and im.size[0] <= 180 and im.size[1] <= 240


def test_text_records_and_multibyte_tail():
    pkg = fb2_to_package(_big_fb2(chapters=3), modified=FIXED)
    b = _parse(build_kf8(pkg).data)
    chunks = b["raw_chunks"]
    assert len(chunks) > 3
    assert all(len(c) == 4096 for c, _o in chunks[:-1]) and len(chunks[-1][0]) <= 4096
    seen_overlap = False
    for i, (c, overlap) in enumerate(chunks):
        if overlap:
            seen_overlap = True
            nxt = chunks[i + 1][0]
            assert nxt.startswith(overlap)                   # недостающие байты символа из следующей записи
            k = 0
            while (c[k] & 0xC0) == 0x80:                     # хвост символа из предыдущей записи
                k += 1
            (c[k:] + overlap).decode("utf-8", "strict")      # символ на границе цельный
    assert seen_overlap
    b["text"].decode("utf-8")


def test_flows_css_and_fdst(rich):
    _out, _res, b, kf8, _pkg = rich
    flow0, css = b["flows"]
    assert css == kf8.css
    assert b"text-indent" in css and b"aside.note" not in css and b"div.note" in css
    assert all(p.startswith(b"<?xml") for p in b["parts"])
    assert len(flow0) == sum(len(d) for d in kf8.documents)


def test_skeletons_and_fragments_rebuild_documents(rich):
    _out, _res, b, kf8, _pkg = rich
    assert b["parts"] == kf8.documents
    assert kf8.kinds == ["annotation", "text", "text", "text", "notes", "toc"]   # без страницы обложки
    for label, v in b["frags"]:
        sel = b["frag_str"][v[2][0]]
        m = re.fullmatch(r"[PS]-//\*\[@aid='([0-9A-V]+)'\]", sel)
        assert m, sel
        assert f'aid="{m.group(1)}"'.encode() in b["parts"][v[3][0]]
    seqs = [v[4][0] for _l, v in b["frags"]]
    assert seqs == list(range(len(seqs)))
    for part in b["parts"]:
        root = etree.fromstring(part)
        assert etree.QName(root).localname == "html"


def test_large_chapters_are_cut_into_fragments(monkeypatch):
    monkeypatch.setattr(azw3_mod, "CHUNK_SIZE", 1500)
    pkg = fb2_to_package(_big_fb2(chapters=3, paras=6), modified=FIXED)
    first = next(c for c in pkg.chapters if c.kind == "text")
    first.body_html += "\n<p>Хвост главы.</p>"              # абзац после большого раздела
    kf8 = build_kf8(pkg)
    b = _parse(kf8.data)
    assert b["parts"] == kf8.documents
    per_file: dict[int, int] = {}
    for _l, v in b["frags"]:
        per_file[v[3][0]] = per_file.get(v[3][0], 0) + 1
        assert v[6][1] <= 1500 or b"<p" in b["parts"][v[3][0]]
    assert max(per_file.values()) > 3
    sels = [b["frag_str"][v[2][0]] for _l, v in b["frags"]]
    assert any(s.startswith("S-") for s in sels)            # после «разрезанного» раздела
    # начало фрагмента внутри файла (geometry[0]) — накопленная длина предыдущих фрагментов
    for fno in per_file:
        rows = [v[6] for _l, v in b["frags"] if v[3][0] == fno]
        acc = 0
        for start, ln in rows:
            assert start == acc
            acc += ln
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        p = Path(tmp) / "big.azw3"
        p.write_bytes(kf8.data)
        check = validate_azw3(p)
        assert check.ok, check.errors


def test_internal_links_point_at_targets(rich):
    _out, _res, b, kf8, _pkg = rich
    found = {}
    for part in b["parts"]:
        for m in re.finditer(rb'href="kindle:pos:fid:([0-9A-V]{4}):off:([0-9A-V]{10})"[^>]*>([^<]*)<', part):
            _fno, tag = _target_tag(b, _b32(m.group(1)), _b32(m.group(2)))
            found[m.group(3).decode()] = tag
    assert b'id="n1"' in found["[1]"] and b'id="n2"' in found["[2]"]
    assert b'id="chap2"' in found["вторую главу"]
    assert b'href="https://example.org/?a=1&amp;b=2"' in b"".join(b["parts"])


def test_ncx_index(rich):
    _out, _res, b, kf8, _pkg = rich
    entries, strings = _index(b["records"], b["ncx"])
    rows = [(lab, strings[v[3][0]], v[4][0], v.get(21, [None])[0], v.get(22), v.get(23), v[6], v[1][0], v[2][0])
            for lab, v in entries]
    titles = [r[1] for r in rows]
    assert titles == ["Аннотация", "ГЛАВА ПЕРВАЯ", "ГЛАВА ВТОРАЯ", "Примечания", "Часть первая", "Подраздел"]
    assert [r[0] for r in rows] == ["00", "01", "02", "03", "04", "05"]
    depths = [r[2] for r in rows]
    assert depths == sorted(depths) == [0, 0, 0, 0, 1, 2]
    assert rows[4][3] == 2 and rows[5][3] == 4               # родители
    assert rows[2][4] == [4] and rows[2][5] == [4] and rows[4][4] == [5]
    flow0 = b["flows"][0]
    for _lab, title, _d, _p, _fc, _lc, posfid, offset, length in rows:
        fno, tag = _target_tag(b, posfid[0], posfid[1])
        assert 0 <= offset < len(flow0) and length > 0 and offset + length <= len(flow0)
        if title == "Часть первая":
            assert b'id="_' in tag                           # кириллический id стал безопасным
        if title in ("ГЛАВА ПЕРВАЯ", "Аннотация"):
            assert tag.startswith(b"<div") or tag.startswith(b"<body")
        # смещение в tag 1 совпадает с позицией pos_fid, если цель во фрагменте
        ins = int(b["frags"][posfid[0]][0])
        assert offset <= ins + posfid[1]


def test_guide_and_start_offset(rich):
    _out, _res, b, kf8, _pkg = rich
    entries, strings = _index(b["records"], b["guide"])
    guide = {lab: (strings[v[1][0]], v[6]) for lab, v in entries}
    assert set(guide) == {"text", "toc"}
    fno, tag = _target_tag(b, *guide["text"][1])
    assert fno == 1                                          # первая глава основного текста
    start = _exth_int(b, 116)
    assert b["part_starts"][1] <= start < b["part_starts"][2]
    assert b["parts"][1][start - b["part_starts"][1]:].startswith(b"<body")
    fno_toc, _ = _target_tag(b, *guide["toc"][1])
    assert kf8.kinds[fno_toc] == "toc"


def test_images_embedded_and_converted(rich):
    _out, res, b, kf8, _pkg = rich
    first = b["first_res"]
    nres = _exth_int(b, 125)
    embeds = set()
    for part in b["parts"]:
        for m in re.finditer(rb'src="kindle:embed:([0-9A-V]{4})\?mime=(image/[a-z]+)"', part):
            idx = _b32(m.group(1))
            assert 1 <= idx <= nres
            data = b["records"][first + idx - 1]
            mime = m.group(2).decode()
            assert {"image/png": b"\x89PNG", "image/jpeg": b"\xff\xd8\xff", "image/gif": b"GIF8"}[mime] == data[:len(
                {"image/png": b"\x89PNG", "image/jpeg": b"\xff\xd8\xff", "image/gif": b"GIF8"}[mime])]
            embeds.add(idx)
    assert len(embeds) == 2                                  # pic.png и WebP → JPEG/PNG
    assert not any(b"webp" in p for p in b["parts"])
    assert any("broken" in w for w in res.warnings)


def test_kindle_cleanup_of_markup(rich):
    _out, _res, b, _kf8, _pkg = rich
    joined = b"".join(b["parts"])
    assert b"xmlns:epub" not in joined and b"epub:" not in joined
    assert b"<section" not in joined and b"<aside" not in joined
    assert b'<div class="note" id="n1"' in joined
    assert b"kindle:flow:0001?mime=text/css" in joined
    assert b"<div/>" not in joined and b"<p/>" not in joined     # у непустых тегов явное закрытие


def test_scripts_and_styles_are_removed(tmp_path):
    pkg = fb2_to_package(_minimal("<section><p>Текст.</p></section>"), modified=FIXED)
    ch = next(c for c in pkg.chapters if c.kind == "text")
    ch.body_html = ('<script>alert(1)</script><p onclick="x()">Один</p><style>p{}</style>'
                    '<p>Два <img src="http://evil/x.png"/>хвост</p>')
    kf8 = build_kf8(pkg)
    doc = kf8.documents[kf8.kinds.index("text")]
    assert b"script" not in doc and b"onclick" not in doc and b"<style" not in doc
    assert b"evil" not in doc and "Два хвост".encode() in doc


def test_text_is_preserved_in_order(rich):
    _out, _res, b, kf8, _pkg = rich
    words: list[str] = []
    for kind, part in zip(kf8.kinds, b["parts"]):
        if kind == "text":
            body = etree.fromstring(part).find("{http://www.w3.org/1999/xhtml}body")
            words.extend(" ".join(body.itertext()).split())
    assert words == _words_of_main_body(_rich_fb2())


def test_export_is_deterministic(tmp_path):
    a, c = tmp_path / "a.azw3", tmp_path / "c.azw3"
    assert export_azw3(_rich_fb2(), a, modified=FIXED).ok
    assert export_azw3(_rich_fb2(), c, modified=FIXED).ok
    assert a.read_bytes() == c.read_bytes()


def test_book_without_cover_and_images(tmp_path):
    xml = ('<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0">'
           "<body><p>Просто текст.</p><p>Ещё абзац.</p></body></FictionBook>")
    out = tmp_path / "x.azw3"
    res = export_azw3(xml, out, fallback_title="Имя файла", modified=FIXED)
    assert res.ok, res.errors
    b = _parse(out.read_bytes())
    assert b["title"] == "Имя файла"
    assert b["first_res"] == NULL and 201 not in b["exth"] and 129 not in b["exth"]
    assert _exth_int(b, 125) == 0
    assert "Просто текст." in b["parts"][0].decode()


def test_large_image_is_downscaled(monkeypatch):
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (3600, 200), "blue").save(buf, format="PNG")
    png = base64.b64encode(buf.getvalue()).decode()
    xml = _minimal('<section><p>Текст</p><image l:href="#big"/></section>').replace(
        "</FictionBook>", f'<binary id="big" content-type="image/png">{png}</binary></FictionBook>'
    )
    kf8 = build_kf8(fb2_to_package(xml, modified=FIXED))
    with Image.open(io.BytesIO(kf8.resources[0])) as im:
        assert max(im.size) <= azw3_mod.FIT_SIDE


def test_palmdoc_roundtrip():
    rnd = random.Random(3)
    samples = [
        b"",
        b"a",
        b"  A B c\x00\x01\x08\x09\x7f\x80\xff",
        ("Привет, мир! " * 300).encode("utf-8")[:4096],
        bytes(rnd.randrange(256) for _ in range(4096)),
        b"abcabcabcabcabcabc" * 200,
        b" " * 4096,
    ]
    for s in samples:
        packed = palmdoc.compress(s)
        assert palmdoc.decompress(packed) == s
        assert _lz77_unpack(packed) == s                     # и независимым распаковщиком


def test_varint_roundtrip():
    for v in (0, 1, 127, 128, 383, 16383, 16384, 2 ** 28 + 5):
        raw = encint(v)
        assert raw[-1] & 0x80 and all(not (x & 0x80) for x in raw[:-1])
        assert decint(raw, 0) == (v, len(raw))
    assert encint(383) == b"\x02\xff"


# -- самопроверка ловит поломки ---------------------------------------------------------


def test_validate_detects_corruption(rich, tmp_path):
    out, _res, b, _kf8, _pkg = rich
    assert validate_azw3(out).ok
    data = bytearray(out.read_bytes())
    # ломаем длину текста в заголовке PalmDOC
    rec0 = struct.unpack_from(">L", data, 78)[0]
    bad = bytearray(data)
    struct.pack_into(">L", bad, rec0 + 4, b["text_len"] + 5)
    p = tmp_path / "bad.azw3"
    p.write_bytes(bytes(bad))
    assert not validate_azw3(p).ok
    p.write_bytes(bytes(data[:2000]))
    assert not validate_azw3(p).ok
    p.write_bytes(b"not a book")
    assert not validate_azw3(p).ok


def test_failed_self_check_removes_file(tmp_path, monkeypatch):
    from app.core.formats.base import ValidationResult

    monkeypatch.setattr(azw3_mod, "validate_azw3", lambda path: ValidationResult(False, ("сломано",)))
    out = tmp_path / "x.azw3"
    res = export_azw3(_rich_fb2(), out, modified=FIXED)
    assert not res.ok and res.errors == ("сломано",)
    assert not out.exists() and not list(tmp_path.glob("*.tmp"))


def test_not_fb2_fails_cleanly(tmp_path):
    res = export_azw3("<html><body/></html>", tmp_path / "x.azw3")
    assert not res.ok and "AZW3" in res.message


# ---------------------------------------------------------------------------
# (б) Внешняя проверка Calibre (если установлен)
# ---------------------------------------------------------------------------


def _calibre_tool(name: str) -> str | None:
    found = shutil.which(name)
    if found:
        return found
    cand = Path(r"C:\Program Files\Calibre2") / f"{name}.exe"
    return str(cand) if cand.is_file() else None


def _run(args: list[str], timeout: int = 300) -> subprocess.CompletedProcess:
    return subprocess.run(args, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)


@pytest.mark.skipif(_calibre_tool("ebook-meta") is None, reason="Calibre не установлен")
def test_calibre_reads_metadata_and_cover(rich, tmp_path):
    out, *_ = rich
    proc = _run([_calibre_tool("ebook-meta"), str(out), f"--get-cover={tmp_path / 'cover.jpg'}"])
    assert proc.returncode == 0, proc.stderr
    assert "Маяк & «Архимед»" in proc.stdout
    assert "Мария Ивановна Бухта" in proc.stdout
    assert "Издатель" in proc.stdout and "rus" in proc.stdout
    assert (tmp_path / "cover.jpg").is_file() and (tmp_path / "cover.jpg").stat().st_size > 0


@pytest.mark.skipif(_calibre_tool("ebook-convert") is None, reason="Calibre не установлен")
def test_calibre_converts_azw3_to_epub(rich, tmp_path):
    out, *_ = rich
    epub = tmp_path / "back.epub"
    proc = _run([_calibre_tool("ebook-convert"), str(out), str(epub)])
    assert proc.returncode == 0, proc.stderr[-800:]
    words: list[str] = []
    with zipfile.ZipFile(epub) as zf:
        names = zf.namelist()
        opf_name = next(n for n in names if n.endswith(".opf"))
        opf = etree.fromstring(zf.read(opf_name))
        ns = {"o": "http://www.idpf.org/2007/opf", "dc": "http://purl.org/dc/elements/1.1/"}
        assert opf.findtext(".//dc:title", namespaces=ns) == "Маяк & «Архимед»"
        assert opf.findtext(".//dc:creator", namespaces=ns) == "Мария Ивановна Бухта"
        assert opf.findtext(".//dc:language", namespaces=ns) == "ru"
        items = {it.get("id"): it.get("href") for it in opf.iterfind(".//o:manifest/o:item", ns)}
        base = opf_name.rpartition("/")[0]
        for ref in opf.iterfind(".//o:spine/o:itemref", ns):
            href = items[ref.get("idref")]
            doc = etree.fromstring(zf.read(f"{base}/{href}" if base else href), etree.HTMLParser())
            body = doc.find(".//body")
            words.extend(" ".join(body.itertext()).split())
        ncx = next(n for n in names if n.endswith(".ncx"))
        toc = re.findall(r"<text>(.*?)</text>", zf.read(ncx).decode("utf-8"))
    src = " ".join(_words_of_main_body(_rich_fb2()))
    assert src in " ".join(words)                            # весь основной текст по порядку
    assert "Первое примечание." in " ".join(words)
    for t in ("Аннотация", "ГЛАВА ПЕРВАЯ", "ГЛАВА ВТОРАЯ", "Часть первая", "Подраздел", "Примечания"):
        assert t in toc, t
    assert any(n.startswith("images/") or "/images/" in n for n in names)


# ---------------------------------------------------------------------------
# (в) Сквозной путь: движок, сохранение, библиотека
# ---------------------------------------------------------------------------

from test_multiformat_pipeline import FB2_TEXT, _out, _queue_done, _run as _run_engine  # noqa: E402


@pytest.fixture()
def book(tmp_path):
    src = tmp_path / "Зона.fb2"
    src.write_text(FB2_TEXT, encoding="utf-8")
    return src


def test_azw3_is_available(monkeypatch):
    assert fmt_output.AZW3_ENABLED is False
    assert fmt_output.available_formats() == ("fb2", "epub")
    assert fmt_output.effective_format("AZW3") == "fb2"
    monkeypatch.setitem(fmt_output._EXPORTERS, "azw3", export_azw3)
    assert fmt_output.available_formats() == ("fb2", "epub", "azw3")
    assert fmt_output.effective_format("AZW3") == "azw3"
    assert [f["id"] for f in fmt_output.describe_available()][-1] == "azw3"


def test_engine_library_azw3_with_work_copy(book, tmp_path, monkeypatch):
    monkeypatch.setitem(fmt_output._EXPORTERS, "azw3", export_azw3)
    stats, _ = _run_engine(book, tmp_path, output_format="azw3")
    assert stats["status"] == "done", stats
    out = Path(stats["fixed_path"])
    assert out.name == "Зона дремлет_fixed.azw3" and out.is_file() and (tmp_path / "lib") in out.parents
    assert validate_azw3(out).ok
    assert stats["out_format"] == "azw3"
    assert Path(stats["work_path"]).is_file()
    assert book.read_text(encoding="utf-8") == FB2_TEXT
    b = _parse(out.read_bytes())
    assert b["title"] == "Зона дремлет" and b["exth"][100] == ["Иван Петров".encode()]
    assert "Первая строка книги &amp; текст." in b"".join(b["parts"]).decode()


def test_engine_library_mode_azw3(book, tmp_path, monkeypatch):
    monkeypatch.setitem(fmt_output._EXPORTERS, "azw3", export_azw3)
    lib = tmp_path / "lib"
    stats, _ = _run_engine(book, tmp_path, output_format="azw3", library_dir=lib)
    assert stats["status"] == "done", stats
    out = Path(stats["fixed_path"])
    assert out.suffix == ".azw3" and lib in out.parents and validate_azw3(out).ok


@pytest.fixture()
def bridge(tmp_path):
    import web_ui as wu

    b = wu.WebBridge(config_path=tmp_path / "cfg.json", library_data_dir=tmp_path / "lib")
    b._settings = b._store.save({"library_dir": str(tmp_path / "books"), "metadata_review_on_save": "off"})
    return b


def test_service_convert_library_entry_to_azw3_and_back(bridge, tmp_path, monkeypatch):
    monkeypatch.setitem(fmt_output._EXPORTERS, "azw3", export_azw3)
    item_id, item, _src = _queue_done(bridge, tmp_path)
    assert bridge.save_item_edits(item_id, None)["ok"]
    eid = item["library_id"]
    fb2_out = _out(bridge, item)
    r = bridge.convert_library_entry(eid, "azw3")
    assert r["ok"] and r["changed"], r
    azw = fb2_out.with_suffix(".azw3")
    assert azw.is_file() and validate_azw3(azw).ok and not fb2_out.exists()
    entry = bridge._library.get_entry(eid)
    assert entry["out_format"] == "azw3" and Path(entry["work_path"]).is_file()
    # открытие из библиотеки и переход в EPUB идут через рабочий FB2
    r2 = bridge.convert_library_entry(eid, "epub")
    assert r2["ok"] and r2["changed"], r2
    assert fb2_out.with_suffix(".epub").is_file() and not azw.exists()


def test_service_item_can_choose_azw3(bridge, tmp_path, monkeypatch):
    monkeypatch.setitem(fmt_output._EXPORTERS, "azw3", export_azw3)
    item_id, _item, _src = _queue_done(bridge, tmp_path)
    r = bridge.set_item_output_format(item_id, "azw3")
    assert r["ok"] and r["changed"] == [item_id]
    res = bridge.save_item_edits(item_id, None)
    assert res["ok"] and Path(res["path"]).suffix == ".azw3"
    assert "azw3" in [f["id"] for f in bridge.get_initial_state()["output_formats"]]
