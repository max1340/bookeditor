"""Временные файлы в каталоге назначения, с отдельным именем для каждой записи."""

import os
import tempfile
from pathlib import Path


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
