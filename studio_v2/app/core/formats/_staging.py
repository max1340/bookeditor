"""Временные файлы в каталоге назначения, с отдельным именем для каждой записи."""

import gc
import os
import tempfile
import time
from pathlib import Path


def win_long_path(path: Path | str) -> Path:
    """На Windows добавляет префикс ``\\\\?\\`` для путей длиной от 240 символов."""
    p = Path(path)
    if os.name != "nt":
        return p
    s = str(p)
    if s.startswith("\\\\?\\"):
        return p
    try:
        abs_s = os.path.abspath(s)
    except (OSError, ValueError):
        return p
    if len(abs_s) < 240:
        return p
    if abs_s.startswith("\\\\"):
        return Path("\\\\?\\UNC\\" + abs_s.lstrip("\\"))
    return Path("\\\\?\\" + abs_s)


def new_part(target: Path) -> Path:
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=target.parent, prefix=".studio-", suffix=".part")
    os.close(fd)  # Windows требует закрытый дескриптор при замене.
    return Path(name)


def discard_part(part: Path | None) -> None:
    if part is not None:
        try:
            part.unlink(missing_ok=True)
        except OSError:
            pass


def replace_with_retry(src: Path | str, dst: Path | str, *, attempts: int = 8, delay: float = 0.1) -> None:
    """``os.replace`` с короткими повторами при ``PermissionError``.

    На Windows файл на миг блокируют антивирус, индексатор или чужое чтение (WinError 5/32):
    замена, которая через долю секунды проходит, не должна ронять сохранение книги.
    """
    for n in range(max(1, attempts)):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if n + 1 >= attempts:
                raise
            gc.collect()  # забытый (не закрытый) дескриптор ZipFile освобождается только сборщиком мусора
            time.sleep(delay * (n + 1))
