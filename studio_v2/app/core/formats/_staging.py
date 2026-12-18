"""Временные файлы в каталоге назначения, с отдельным именем для каждой записи."""

import hashlib
import os
import tempfile
import threading
import time
from collections.abc import Callable
from contextlib import contextmanager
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


# -- Наблюдатель замен (этап 18 плана 2.16) ------------------------------------------
# Сервис на время операции подписывается на замены файлов в текущем потоке: перед каждой
# заменой наблюдатель получает путь, хеш прежнего файла и хеш нового содержимого — по ним
# журнал намерений узнаёт, что именно собирались заменить, ДО необратимого шага.
_watch_tls = threading.local()


@contextmanager
def watch_replacements(observer: Callable[[Path, str, str, int], None]):
    """Подписывает ``observer(dst, before_sha, after_sha, size)`` на замены в этом потоке."""
    stack = getattr(_watch_tls, "stack", None)
    if stack is None:
        stack = _watch_tls.stack = []
    stack.append(observer)
    try:
        yield
    finally:
        stack.pop()


def _plain(path: Path | str) -> Path:
    raw = os.fspath(path)
    if raw.startswith("\\\\?\\UNC\\"):
        raw = "\\\\" + raw[8:]
    elif raw.startswith("\\\\?\\"):
        raw = raw[4:]
    return Path(raw)


def _sha256_of(path: Path | str) -> str:
    h = hashlib.sha256()
    try:
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(1024 * 1024), b""):
                h.update(chunk)
    except FileNotFoundError:
        return ""
    return h.hexdigest()


def notify_replace(src: Path | str, dst: Path | str) -> None:
    """Сообщает наблюдателю, что ``src`` сейчас заменит ``dst``. Без подписки ничего не делает."""
    stack = getattr(_watch_tls, "stack", None)
    if not stack:
        return
    after = _sha256_of(src)
    try:
        size = int(os.stat(src).st_size)
    except OSError:
        size = 0
    stack[-1](_plain(dst), _sha256_of(dst), after, size)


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


def publish_adjacent_version(part: Path, target: Path) -> Path:
    """Publish a validated sibling file, even when concurrent books share the same stem."""
    from ..durable import crash_point

    crash_point("version.before_publish")
    for number in range(1, 10001):
        candidate = target if number == 1 else target.with_stem(f"{target.stem} ({number})")
        try:
            notify_replace(part, candidate)
            if os.name == "nt":
                os.rename(part, win_long_path(candidate))
            else:
                os.link(part, candidate)
            crash_point("version.after_publish")
            return candidate
        except FileExistsError:
            continue
    raise FileExistsError(target)


# Ограниченный набор блокировок: не храним пути всех прочитанных книг.
_file_locks = tuple(threading.RLock() for _ in range(64))


def book_file_lock(path: Path | str):
    raw = os.fspath(path)
    if raw.startswith("\\\\?\\UNC\\"):
        raw = "\\\\" + raw[8:]
    elif raw.startswith("\\\\?\\"):
        raw = raw[4:]
    key = os.path.normcase(os.path.abspath(raw))
    return _file_locks[hash(key) % len(_file_locks)]


def replace_with_retry(src: Path | str, dst: Path | str, *, attempts: int = 8, delay: float = 0.1,
                       check: Callable[[], bool] | None = None, track: bool = True) -> bool:
    """``os.replace`` с короткими повторами при ``PermissionError``.

    На Windows файл на миг блокируют антивирус, индексатор или чужое чтение (WinError 5/32):
    Перед каждой попыткой проверяем цель под той же блокировкой, что и чтение аудита.
    False означает, что цель изменилась. ``track=False`` — служебная запись (индекс, сессии):
    наблюдатель замен о ней не узнаёт.
    """
    for n in range(max(1, attempts)):
        try:
            with book_file_lock(dst):
                if check is not None and not check():
                    return False
                if track:
                    notify_replace(src, dst)
                os.replace(src, dst)
                return True
        except PermissionError:
            if n + 1 >= attempts:
                raise
            time.sleep(delay * (n + 1))
