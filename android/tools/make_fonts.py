# -*- coding: utf-8 -*-
"""Собирает TTF для Android из шрифтов настольного интерфейса (studio_v2/frontend/fonts).

В интерфейсе Manrope лежит двумя вариативными woff2: латиница и кириллица. Android не читает woff2
и не подбирает глифы из двух файлов одного семейства, поэтому для каждого веса делаем общий TTF.

Запуск: python android/tools/make_fonts.py  (нужны fonttools и Node.js либо пакет brotli)
"""

import io
import subprocess
import sys
import tempfile
import types
from pathlib import Path

try:
    import brotli  # noqa: F401
except ImportError:
    # fontTools нужен только brotli.decompress, а он есть в самом Node.js.
    def _decompress(data: bytes) -> bytes:
        js = ("const z=require('zlib');const c=[];process.stdin.on('data',d=>c.push(d))"
              ".on('end',()=>process.stdout.write(z.brotliDecompressSync(Buffer.concat(c))))")
        return subprocess.run(["node", "-e", js], input=data, capture_output=True, check=True).stdout

    _stub = types.ModuleType("brotli")
    _stub.decompress = _decompress
    _stub.error = RuntimeError
    sys.modules["brotli"] = _stub

from fontTools.merge import Merger
from fontTools.ttLib import TTFont
from fontTools.varLib.instancer import instantiateVariableFont

REPO = Path(__file__).resolve().parents[2]
SRC = REPO / "studio_v2" / "frontend" / "fonts"
OUT = REPO / "android" / "app" / "src" / "main" / "res" / "font"
WEIGHTS = {"regular": 400, "medium": 500, "semibold": 600, "bold": 700}


def static_ttf(name: str, weight: int, folder: Path) -> Path:
    font = TTFont(io.BytesIO((SRC / name).read_bytes()))
    font.flavor = None
    font = instantiateVariableFont(font, {"wght": weight})
    path = folder / f"{Path(name).stem}-{weight}.ttf"
    font.save(path)
    return path


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        for style, weight in WEIGHTS.items():
            parts = [static_ttf(f"manrope-{s}.woff2", weight, Path(tmp)) for s in ("latin", "cyrillic")]
            merged = Merger().merge([str(p) for p in parts])
            merged["OS/2"].usWeightClass = weight
            target = OUT / f"manrope_{style}.ttf"
            merged.save(target)
            cmap = merged.getBestCmap()
            missing = [c for c in "Аяёй«»—–…№AZaz09$%&" if ord(c) not in cmap]
            print(target.name, target.stat().st_size, "глифов:", len(cmap), "нет:", missing or "-")


if __name__ == "__main__":
    main()
