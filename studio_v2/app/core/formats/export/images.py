# -*- coding: utf-8 -*-
"""Подготовка картинок для читалок: проверка, перекодирование редких форматов."""

from __future__ import annotations

import io

_KEEP = {"JPEG": ("image/jpeg", "jpg"), "PNG": ("image/png", "png"), "GIF": ("image/gif", "gif")}


def normalize_image(data: bytes) -> tuple[bytes, str, str] | None:
    """Возвращает ``(байты, media_type, расширение)`` либо ``None``, если картинка не читается.

    JPEG, PNG и GIF остаются как есть (кроме CMYK-JPEG, который читалки не показывают).
    WebP, BMP, TIFF и прочее, что умеет Pillow, перекодируется в PNG (с прозрачностью
    или палитрой) либо в JPEG. SVG и битые данные отбрасываются.
    """
    if not data:
        return None
    try:
        from PIL import Image
    except Exception:  # Pillow обязателен (requirements.txt), но экспорт не должен падать без него
        return _sniff_without_pillow(data)

    try:
        with Image.open(io.BytesIO(data)) as im:
            fmt = str(im.format or "").upper()
            mode = im.mode
            im.verify()
        # verify() закрывает поток: для перекодирования открываем заново
        if fmt in _KEEP and not (fmt == "JPEG" and mode in ("CMYK", "YCCK")):
            media, ext = _KEEP[fmt]
            return data, media, ext
        with Image.open(io.BytesIO(data)) as im2:
            im2.load()
            if fmt == "JPEG" or mode in ("CMYK", "YCCK"):
                return _encode(im2.convert("RGB"), "JPEG")
            if im2.mode in ("RGBA", "LA", "P", "PA") or "transparency" in im2.info:
                return _encode(im2.convert("RGBA"), "PNG")
            return _encode(im2.convert("RGB"), "JPEG" if fmt in ("WEBP", "BMP", "TIFF") else "PNG")
    except Exception:
        return None


def _encode(im, fmt: str) -> tuple[bytes, str, str]:
    buf = io.BytesIO()
    if fmt == "JPEG":
        im.save(buf, format="JPEG", quality=88, optimize=True)
        return buf.getvalue(), "image/jpeg", "jpg"
    im.save(buf, format="PNG", optimize=True)
    return buf.getvalue(), "image/png", "png"


def _sniff_without_pillow(data: bytes) -> tuple[bytes, str, str] | None:
    if data[:3] == b"\xff\xd8\xff":
        return data, "image/jpeg", "jpg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return data, "image/png", "png"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return data, "image/gif", "gif"
    return None
