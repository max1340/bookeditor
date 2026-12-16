# -*- coding: utf-8 -*-
"""Индексные записи INDX формата KF8 (SKEL, FRAG, NCX, GUIDE): запись и разбор.

Устройство индекса (сверено со спецификацией MOBI/KF8 на MobileRead Wiki, с разбором
KindleUnpack и с дампом ``calibre-debug --inspect-mobi`` файлов, собранных Calibre):

* запись-заголовок: 192 байта ``INDX`` + таблица ``TAGX`` (описание тегов) + «геометрия»
  (для каждой записи с данными — последняя метка и число статей) + ``IDXT`` со смещениями
  этой геометрии;
* записи с данными: 192 байта ``INDX`` + статьи + ``IDXT`` со смещениями статей;
* статья: длина метки (1 байт), метка (ASCII), управляющий байт (сколько раз встречается
  каждый тег) и значения тегов в прямом varint (7 бит на байт, старший бит у последнего);
* строки (заголовки оглавления, селекторы фрагментов) лежат в отдельных записях CNCX:
  varint-длина + UTF-8; смещение строки = номер записи CNCX * 0x10000 + смещение в ней.

Модуль чистый, без зависимостей.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass

INDX_HEADER_LEN = 192
NULL_INDEX = 0xFFFFFFFF
# Запись PalmDB не должна выходить за 64 КБ; запас как у kindlegen.
_RECORD_LIMIT = 0x10000 - INDX_HEADER_LEN - 1048
_CNCX_LIMIT = 0x10000 - 1024
_CNCX_MAX_STRING = 500


@dataclass(frozen=True)
class TagDef:
    """Описание тега в TAGX: имя, номер, значений на вхождение, маска в управляющем байте."""

    name: str
    number: int
    values_per_entry: int
    mask: int


# ---------------------------------------------------------------------------
# varint
# ---------------------------------------------------------------------------


def encint(value: int) -> bytes:
    """Прямой varint KF8: старшие группы по 7 бит первыми, у последнего байта бит 0x80."""
    if value < 0:
        raise ValueError("Отрицательное значение в индексе KF8")
    groups = [value & 0x7F]
    value >>= 7
    while value:
        groups.append(value & 0x7F)
        value >>= 7
    groups.reverse()
    groups[-1] |= 0x80
    return bytes(groups)


def decint(data: bytes, pos: int) -> tuple[int, int]:
    """Читает прямой varint с позиции ``pos``; возвращает (значение, новая позиция)."""
    value = 0
    while True:
        b = data[pos]
        pos += 1
        value = (value << 7) | (b & 0x7F)
        if b & 0x80:
            return value, pos


def align4(data: bytes) -> bytes:
    pad = (-len(data)) % 4
    return data + b"\0" * pad


def _mask_shift(mask: int) -> int:
    shift = 0
    while not (mask >> shift) & 1:
        shift += 1
    return shift


# ---------------------------------------------------------------------------
# CNCX
# ---------------------------------------------------------------------------


class CNCX:
    """Таблица строк индекса. ``offset(s)`` — смещение строки для значения тега."""

    def __init__(self, strings) -> None:
        self._offsets: dict[str, int] = {}
        self.records: list[bytes] = []
        buf = bytearray()
        rec_no = 0
        for s in strings:
            if s in self._offsets:
                continue
            raw_s = s[:_CNCX_MAX_STRING].encode("utf-8")
            raw = encint(len(raw_s)) + raw_s
            if buf and len(buf) + len(raw) > _CNCX_LIMIT:
                self.records.append(align4(bytes(buf)))
                buf = bytearray()
                rec_no += 1
            self._offsets[s] = rec_no * 0x10000 + len(buf)
            buf += raw
        if buf:
            self.records.append(align4(bytes(buf)))

    def offset(self, s: str) -> int:
        return self._offsets[s]


# ---------------------------------------------------------------------------
# Запись индекса
# ---------------------------------------------------------------------------


def _header(*, kind: int, idxt_offset: int, count: int, encoding: int, total: int,
            ncncx: int, tagx_offset: int) -> bytes:
    h = bytearray(INDX_HEADER_LEN)
    h[0:4] = b"INDX"
    struct.pack_into(">L", h, 4, INDX_HEADER_LEN)
    if kind == 0:   # запись-заголовок
        struct.pack_into(">LL", h, 12, 0, 2)
    else:           # запись с данными
        struct.pack_into(">LL", h, 12, 1, 0)
    struct.pack_into(">LLLLL", h, 20, idxt_offset, count, encoding, NULL_INDEX, total)
    struct.pack_into(">L", h, 52, ncncx)
    struct.pack_into(">L", h, 180, tagx_offset)
    return bytes(h)


def _tagx(tags: tuple[TagDef, ...]) -> bytes:
    body = bytearray()
    for t in tags:
        body += bytes((t.number, t.values_per_entry, t.mask, 0))
    body += bytes((0, 0, 0, 1))  # конец таблицы управляющего байта
    return b"TAGX" + struct.pack(">LL", 12 + len(body), 1) + bytes(body)


def _entry_bytes(label: str, values: dict[str, list[int]], tags: tuple[TagDef, ...]) -> bytes:
    lab = label.encode("ascii")
    if not 0 < len(lab) < 256:
        raise ValueError("Недопустимая метка статьи индекса")
    control = 0
    payload = bytearray()
    for t in tags:
        vals = values.get(t.name)
        if not vals:
            continue
        if len(vals) % t.values_per_entry:
            raise ValueError(f"Неверное число значений тега {t.name}")
        times = len(vals) // t.values_per_entry
        shift = _mask_shift(t.mask)
        if (times << shift) & ~t.mask:
            raise ValueError(f"Тег {t.name} встречается слишком часто")
        control |= times << shift
        for v in vals:
            payload += encint(int(v))
    return bytes((len(lab),)) + lab + bytes((control,)) + bytes(payload)


def build_index(entries: list[tuple[str, dict[str, list[int]]]], tags: tuple[TagDef, ...],
                cncx: CNCX | None = None) -> list[bytes]:
    """Собирает записи индекса: [заголовок, данные…, CNCX…]. ``entries`` — (метка, значения)."""
    if not entries:
        raise ValueError("Пустой индекс KF8")
    blocks: list[list[bytes]] = [[]]
    sizes = [0]
    last_labels: list[str] = [""]
    for label, values in entries:
        raw = _entry_bytes(label, values, tags)
        # 2 байта на смещение в IDXT + 4 на сигнатуру и выравнивание
        need = sizes[-1] + len(raw) + 2 * (len(blocks[-1]) + 1) + 8
        if blocks[-1] and need > _RECORD_LIMIT:
            blocks.append([])
            sizes.append(0)
            last_labels.append("")
        blocks[-1].append(raw)
        sizes[-1] += len(raw)
        last_labels[-1] = label

    data_records: list[bytes] = []
    for block in blocks:
        offsets = []
        body = bytearray()
        for raw in block:
            offsets.append(INDX_HEADER_LEN + len(body))
            body += raw
        body_b = align4(bytes(body))
        idxt_offset = INDX_HEADER_LEN + len(body_b)
        idxt = align4(b"IDXT" + b"".join(struct.pack(">H", o) for o in offsets))
        head = _header(kind=1, idxt_offset=idxt_offset, count=len(block), encoding=NULL_INDEX,
                       total=0, ncncx=0, tagx_offset=0)
        data_records.append(head + body_b + idxt)

    tagx = _tagx(tags)
    geometry = bytearray()
    geo_offsets = []
    for block, label in zip(blocks, last_labels):
        geo_offsets.append(INDX_HEADER_LEN + len(tagx) + len(geometry))
        lab = label.encode("ascii")
        geometry += bytes((len(lab),)) + lab + struct.pack(">H", len(block))
    geo_b = align4(tagx + bytes(geometry))
    idxt_offset = INDX_HEADER_LEN + len(geo_b)
    idxt = align4(b"IDXT" + b"".join(struct.pack(">H", o) for o in geo_offsets))
    ncncx = len(cncx.records) if cncx is not None else 0
    head = _header(kind=0, idxt_offset=idxt_offset, count=len(data_records), encoding=65001,
                   total=len(entries), ncncx=ncncx, tagx_offset=INDX_HEADER_LEN)
    records = [head + geo_b + idxt] + data_records
    if cncx is not None:
        records.extend(cncx.records)
    return records


# ---------------------------------------------------------------------------
# Разбор индекса (для самопроверки)
# ---------------------------------------------------------------------------


def parse_index(records: list[bytes], first: int) -> tuple[list[tuple[str, dict[int, list[int]]]], dict[int, str]]:
    """Читает индекс с записи ``first``: статьи (метка, {номер тега: значения}) и строки CNCX."""
    head = records[first]
    if head[:4] != b"INDX":
        raise ValueError("Нет сигнатуры INDX")
    count = struct.unpack_from(">L", head, 24)[0]
    ncncx = struct.unpack_from(">L", head, 52)[0]
    tagx_off = struct.unpack_from(">L", head, 180)[0]
    if head[tagx_off:tagx_off + 4] != b"TAGX":
        raise ValueError("Нет таблицы TAGX")
    tagx_len, cb_count = struct.unpack_from(">LL", head, tagx_off + 4)
    tags: list[tuple[int, int, int, int]] = []
    p = tagx_off + 12
    while p < tagx_off + tagx_len:
        tags.append(tuple(head[p:p + 4]))  # type: ignore[arg-type]
        p += 4
    entries: list[tuple[str, dict[int, list[int]]]] = []
    for r in range(count):
        rec = records[first + 1 + r]
        if rec[:4] != b"INDX":
            raise ValueError("Нет сигнатуры INDX в записи с данными")
        idxt = struct.unpack_from(">L", rec, 20)[0]
        n = struct.unpack_from(">L", rec, 24)[0]
        if rec[idxt:idxt + 4] != b"IDXT":
            raise ValueError("Нет таблицы IDXT")
        offs = [struct.unpack_from(">H", rec, idxt + 4 + 2 * k)[0] for k in range(n)]
        for k, off in enumerate(offs):
            end = offs[k + 1] if k + 1 < n else idxt
            ln = rec[off]
            label = rec[off + 1:off + 1 + ln].decode("ascii")
            pos = off + 1 + ln
            controls = rec[pos:pos + cb_count]
            pos += cb_count
            values: dict[int, list[int]] = {}
            ci = 0
            for number, vpe, mask, end_flag in tags:
                if end_flag == 1:
                    ci += 1
                    continue
                cb = controls[ci]
                times = (cb & mask) >> _mask_shift(mask)
                if not times:
                    continue
                vals = []
                for _ in range(times * vpe):
                    v, pos = decint(rec, pos)
                    vals.append(v)
                values[number] = vals
            if pos > end:
                raise ValueError("Статья индекса выходит за свои границы")
            entries.append((label, values))
    strings: dict[int, str] = {}
    for c in range(ncncx):
        rec = records[first + 1 + count + c]
        pos = 0
        while pos < len(rec) and rec[pos:].strip(b"\0"):
            start = pos
            ln, pos = decint(rec, pos)
            strings[c * 0x10000 + start] = rec[pos:pos + ln].decode("utf-8")
            pos += ln
            if not rec[pos:].strip(b"\0"):
                break
    return entries, strings
