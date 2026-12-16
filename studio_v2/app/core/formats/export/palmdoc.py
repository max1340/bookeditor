# -*- coding: utf-8 -*-
"""Сжатие PalmDOC (LZ77-вариант из формата Mobipocket) и обратная распаковка.

Формат одной записи (не больше 4096 байт исходного текста):

* ``0x00`` и ``0x09–0x7F`` — байт как есть;
* ``0x01–0x08`` — за ним идут столько же байт как есть;
* ``0x80–0xBF`` — пара байт: 2 бита ``10``, 11 бит расстояния назад (1–2047)
  и 3 бита длины минус 3 (повтор 3–10 байт);
* ``0xC0–0xFF`` — пробел и следующий символ ``(байт ^ 0x80)`` из диапазона 0x40–0x7F.

Модуль чистый, без зависимостей.
"""

from __future__ import annotations

_WINDOW = 2047
_MIN_MATCH = 3
_MAX_MATCH = 10


def _is_plain(b: int) -> bool:
    return b == 0 or 0x09 <= b <= 0x7F


def compress(data: bytes) -> bytes:
    """Сжимает одну запись PalmDOC."""
    data = bytes(data)
    n = len(data)
    out = bytearray()
    i = 0
    while i < n:
        # Повтор из окна: ищем самую длинную подстроку (3–10 байт) в предыдущих 2047 байтах.
        if i >= _MIN_MATCH and n - i >= _MIN_MATCH:
            start = max(0, i - _WINDOW)
            pos = data.rfind(data[i:i + _MIN_MATCH], start, i)
            if pos >= 0:
                length = _MIN_MATCH
                limit = min(_MAX_MATCH, n - i)
                while length < limit:
                    cand = data.rfind(data[i:i + length + 1], start, i)
                    if cand < 0:
                        break
                    pos = cand
                    length += 1
                dist = i - pos
                code = 0x8000 | (dist << 3) | (length - 3)
                out += bytes(((code >> 8) & 0xFF, code & 0xFF))
                i += length
                continue
        b = data[i]
        # Пробел + печатный символ ASCII 0x40–0x7F кодируются одним байтом.
        if b == 0x20 and i + 1 < n and 0x40 <= data[i + 1] <= 0x7F:
            out.append(data[i + 1] ^ 0x80)
            i += 2
            continue
        if _is_plain(b):
            out.append(b)
            i += 1
            continue
        # Серия «неудобных» байт (UTF-8, управляющие 1–8): префикс-счётчик и до 8 байт.
        j = i
        while j < n and j - i < 8 and not _is_plain(data[j]):
            j += 1
        out.append(j - i)
        out += data[i:j]
        i = j
    return bytes(out)


def decompress(data: bytes) -> bytes:
    """Распаковывает одну запись PalmDOC (без хвостовых служебных байтов)."""
    data = bytes(data)
    out = bytearray()
    i = 0
    n = len(data)
    while i < n:
        c = data[i]
        i += 1
        if 1 <= c <= 8:
            out += data[i:i + c]
            i += c
        elif c < 0x80:
            out.append(c)
        elif c >= 0xC0:
            out.append(0x20)
            out.append(c ^ 0x80)
        else:
            if i >= n:
                raise ValueError("Обрыв пары LZ77 в записи PalmDOC")
            pair = (c << 8) | data[i]
            i += 1
            dist = (pair >> 3) & 0x7FF
            length = (pair & 0x07) + 3
            if dist == 0 or dist > len(out):
                raise ValueError("Неверное расстояние LZ77 в записи PalmDOC")
            for _ in range(length):
                out.append(out[-dist])
    return bytes(out)
