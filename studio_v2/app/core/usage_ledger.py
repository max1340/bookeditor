# -*- coding: utf-8 -*-
"""Журнал расходов на ИИ: дозапись событий, бэкфилл из библиотеки, агрегация для экрана «Расходы».

Чистый Python без webview/HTTP. Файл ``usage_ledger.jsonl`` лежит в ``%APPDATA%\\FB2RepairStudio``;
одна строка JSON на событие (формат v1). Секретов, путей, адресов серверов и текстов ошибок
в журнал не пишется; название книги хранится снимком на момент события.

Источник событий — приросты по каждому запросу к модели (а не итоги по книге): после Resume
итог чекпоинта подмешивается в счётчики движка, и запись итогов дала бы двойной учёт.
"""

from __future__ import annotations

import json
import os
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterable

LEDGER_VERSION = 1
LEDGER_FILENAME = "usage_ledger.jsonl"
BACKFILL_MARKER_ID = "marker:bf1"
BACKFILL_ID_PREFIX = "bf1:"

SOURCE_OWN_KEY = "own_key"
SOURCE_LOCAL = "local"
SOURCE_SUBSCRIPTION = "subscription"  # зарезервировано под будущую встроенную подписку

_STAGE_PREFIXES: tuple[tuple[str, str], ...] = (
    ("метаданные", "metadata"),
    ("главы", "headings"),
    ("ocr", "ocr"),
    ("переносы", "ocr"),
    ("корректура", "proofread"),
    ("проверка прав", "verify"),
    ("ии-арбитр", "arbiter"),
)


def normalize_stage(label: str) -> str:
    """Приводит подпись этапа («Корректура (3/40)») к стабильному ключу."""
    low = str(label or "").strip().lower()
    for prefix, key in _STAGE_PREFIXES:
        if low.startswith(prefix):
            return key
    return "other"


def _now_ms() -> int:
    return int(time.time() * 1000)


def _int(value) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def _cost(value) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    return v if v >= 0 else None


def make_event(
    *,
    event_id: str,
    book_id: str = "",
    book_title: str = "",
    book_sha256: str = "",
    job_id: str = "",
    stage: str = "other",
    provider: str = "",
    model: str = "",
    requests: int = 1,
    tokens_in: int = 0,
    tokens_out: int = 0,
    tokens_cached: int = 0,
    cost_usd: float | None = None,
    cost_exact: bool = False,
    estimated: bool = False,
    source: str = SOURCE_OWN_KEY,
    backfilled: bool = False,
    ts_ms: int | None = None,
    app: str = "",
) -> dict:
    return {
        "v": LEDGER_VERSION,
        "id": str(event_id),
        "kind": "usage",
        "ts": int(ts_ms if ts_ms is not None else _now_ms()),
        "book_id": str(book_id or ""),
        "book_sha256": str(book_sha256 or ""),
        "book_title": str(book_title or "")[:300],
        "job_id": str(job_id or ""),
        "stage": str(stage or "other"),
        "provider": str(provider or ""),
        "model": str(model or ""),
        "requests": _int(requests),
        "tokens_in": _int(tokens_in),
        "tokens_out": _int(tokens_out),
        "tokens_cached": _int(tokens_cached),
        "cost_usd": _cost(cost_usd),  # None = тариф неизвестен (не 0)
        "cost_exact": bool(cost_exact),
        "estimated": bool(estimated),
        "source": source if source in (SOURCE_OWN_KEY, SOURCE_LOCAL, SOURCE_SUBSCRIPTION) else SOURCE_OWN_KEY,
        "backfilled": bool(backfilled),
        "app": str(app or ""),
    }


class UsageLedger:
    """Потокобезопасная дозапись и чтение журнала."""

    def __init__(self, path: Path | str):
        self.path = Path(path)
        self._lock = threading.Lock()
        self._cache: tuple[tuple[int, int], list[dict]] | None = None  # (размер, mtime) -> события

    # -- запись ----------------------------------------------------------------

    def _write_lines_unlocked(self, lines: list[str]) -> None:
        if not lines:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = "".join(line.rstrip("\n") + "\n" for line in lines).encode("utf-8")
        # Если прошлый процесс оборвался посреди строки, начинаем с новой строки,
        # чтобы не склеить новую запись с обрезанной.
        prefix = b""
        try:
            size = self.path.stat().st_size
        except OSError:
            size = 0
        if size > 0:
            with open(self.path, "rb") as fh:
                fh.seek(-1, os.SEEK_END)
                if fh.read(1) != b"\n":
                    prefix = b"\n"
        flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_BINARY", 0)
        fd = os.open(str(self.path), flags, 0o644)
        try:
            os.write(fd, prefix + payload)
            try:
                os.fsync(fd)
            except OSError:
                pass
        finally:
            os.close(fd)

    def append(self, event: dict) -> bool:
        """Дописывает событие. Ошибки диска не пробрасываются: учёт не должен ронять обработку."""
        try:
            with self._lock:
                self._write_lines_unlocked([json.dumps(event, ensure_ascii=False, separators=(",", ":"))])
            return True
        except Exception:
            return False

    # -- чтение ----------------------------------------------------------------

    def read_all(self) -> list[dict]:
        """Читает события; битые строки и дубли по ``id`` пропускаются, маркеры не возвращаются."""
        with self._lock:
            try:
                st = self.path.stat()
                sig = (st.st_size, st.st_mtime_ns)
                if self._cache is not None and self._cache[0] == sig:
                    return list(self._cache[1])
                raw = self.path.read_bytes()
            except OSError:
                return []
        events: list[dict] = []
        seen: set[str] = set()
        for chunk in raw.split(b"\n"):
            chunk = chunk.strip()
            if not chunk:
                continue
            try:
                obj = json.loads(chunk.decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                continue
            if not isinstance(obj, dict) or obj.get("kind") != "usage":
                if isinstance(obj, dict) and obj.get("kind") == "marker":
                    events.append(obj)
                continue
            eid = str(obj.get("id") or "")
            if eid:
                if eid in seen:
                    continue
                seen.add(eid)
            events.append(obj)
        with self._lock:
            self._cache = (sig, events)
        return list(events)

    def read_events(self) -> list[dict]:
        return [e for e in self.read_all() if e.get("kind") == "usage"]

    def has_marker(self, marker_id: str = BACKFILL_MARKER_ID) -> bool:
        return any(e.get("kind") == "marker" and e.get("id") == marker_id for e in self.read_all())

    # -- бэкфилл ---------------------------------------------------------------

    def ensure_backfill(self, entries: Iterable[dict], *, app: str = "") -> int:
        """Единоразово создаёт оценочные события по стоимостям, уже сохранённым в библиотеке.

        Индекс только читается. Маркер пишется в сам журнал, поэтому повторный запуск ничего
        не делает. Книги, по которым уже есть живые события, пропускаются.
        Возвращает число созданных событий (0, если бэкфилл уже выполнялся).
        """
        existing = self.read_all()
        if any(e.get("kind") == "marker" and e.get("id") == BACKFILL_MARKER_ID for e in existing):
            return 0
        live_books = {
            str(e.get("book_id") or "")
            for e in existing
            if e.get("kind") == "usage" and not e.get("backfilled")
        }
        lines: list[str] = []
        created = 0
        for entry in entries or []:
            if not isinstance(entry, dict):
                continue
            entry_id = str(entry.get("id") or "")
            usage = entry.get("ai_usage")
            if not entry_id or entry_id in live_books or not isinstance(usage, dict):
                continue
            p_tok = _int(usage.get("prompt_tokens"))
            c_tok = _int(usage.get("completion_tokens"))
            if p_tok + c_tok <= 0:
                continue
            is_local = bool(usage.get("is_local"))
            when = float(entry.get("finished_at") or entry.get("updated_at") or 0.0)
            ts_ms = int(when * 1000) if when > 0 else _now_ms()
            ev = make_event(
                event_id=BACKFILL_ID_PREFIX + entry_id,
                book_id=entry_id,
                book_title=str(entry.get("title") or ""),
                job_id="",
                stage="total",
                provider=str(usage.get("provider_id") or entry.get("provider_id") or ""),
                model=str(usage.get("model") or entry.get("model") or ""),
                requests=_int(usage.get("requests")),
                tokens_in=p_tok,
                tokens_out=c_tok,
                tokens_cached=_int(usage.get("cached_tokens")),
                cost_usd=0.0 if is_local else usage.get("cost_usd"),
                cost_exact=False,
                estimated=True,
                source=SOURCE_LOCAL if is_local else SOURCE_OWN_KEY,
                backfilled=True,
                ts_ms=ts_ms,
                app=app,
            )
            lines.append(json.dumps(ev, ensure_ascii=False, separators=(",", ":")))
            created += 1
        marker = {"v": LEDGER_VERSION, "kind": "marker", "id": BACKFILL_MARKER_ID, "ts": _now_ms(), "created": created}
        lines.append(json.dumps(marker, ensure_ascii=False, separators=(",", ":")))
        try:
            with self._lock:
                self._write_lines_unlocked(lines)
        except Exception:
            return 0
        return created


# -- агрегация -----------------------------------------------------------------


def local_tz_offset_minutes(now: float | None = None) -> int:
    """Смещение локального часового пояса от UTC в минутах (восточнее UTC — положительное)."""
    try:
        ts = time.time() if now is None else now
        off = datetime.fromtimestamp(ts).astimezone().utcoffset()
        return int(off.total_seconds() // 60) if off else 0
    except Exception:
        return 0


def _local_dt(ts_ms: int, tz_offset_min: int) -> datetime:
    tz = timezone(timedelta(minutes=int(tz_offset_min)))
    return datetime.fromtimestamp(ts_ms / 1000.0, tz)


def _day_start_ms(d: datetime, tz_offset_min: int) -> int:
    tz = timezone(timedelta(minutes=int(tz_offset_min)))
    start = datetime(d.year, d.month, d.day, tzinfo=tz)
    return int(start.timestamp() * 1000)


def _bucket_start(d: datetime, bucket: str) -> datetime:
    if bucket == "week":
        d = d - timedelta(days=d.weekday())
        return datetime(d.year, d.month, d.day, tzinfo=d.tzinfo)
    if bucket == "month":
        return datetime(d.year, d.month, 1, tzinfo=d.tzinfo)
    return datetime(d.year, d.month, d.day, tzinfo=d.tzinfo)


def _bucket_next(d: datetime, bucket: str) -> datetime:
    if bucket == "week":
        return d + timedelta(days=7)
    if bucket == "month":
        return datetime(d.year + (d.month // 12), (d.month % 12) + 1, 1, tzinfo=d.tzinfo)
    return d + timedelta(days=1)


def _empty_totals() -> dict:
    return {
        "cost_usd": 0.0,
        "tokens_in": 0,
        "tokens_out": 0,
        "tokens_cached": 0,
        "requests": 0,
        "unknown_cost_events": 0,
        "estimated_cost_usd": 0.0,
        "events": 0,
    }


def _add(tot: dict, ev: dict) -> None:
    cost = _cost(ev.get("cost_usd"))
    tot["events"] += 1
    tot["tokens_in"] += _int(ev.get("tokens_in"))
    tot["tokens_out"] += _int(ev.get("tokens_out"))
    tot["tokens_cached"] += _int(ev.get("tokens_cached"))
    tot["requests"] += _int(ev.get("requests"))
    if cost is None:
        tot["unknown_cost_events"] += 1
    else:
        tot["cost_usd"] += cost
        if ev.get("backfilled") or ev.get("estimated"):
            tot["estimated_cost_usd"] += cost


def _round_totals(tot: dict) -> dict:
    out = dict(tot)
    out["cost_usd"] = round(out["cost_usd"], 6)
    out["estimated_cost_usd"] = round(out["estimated_cost_usd"], 6)
    return out


def book_cost(events: Iterable[dict], book_id: str) -> dict:
    """Сумма по одной книге: ``{"cost_usd", "unknown_cost_events", "events", "has_estimate"}``."""
    tot = _empty_totals()
    has_est = False
    for ev in events:
        if ev.get("kind", "usage") != "usage" or str(ev.get("book_id") or "") != book_id:
            continue
        _add(tot, ev)
        has_est = has_est or bool(ev.get("backfilled") or ev.get("estimated"))
    out = _round_totals(tot)
    out["has_estimate"] = has_est
    return out


def costs_by_book(events: Iterable[dict]) -> dict[str, dict]:
    """Суммы по всем книгам за один проход: ``{book_id: {"cost_usd", "unknown_cost_events", "has_estimate"}}``."""
    totals: dict[str, dict] = {}
    estimates: dict[str, bool] = {}
    for ev in events:
        if ev.get("kind", "usage") != "usage":
            continue
        bid = str(ev.get("book_id") or "")
        if not bid:
            continue
        _add(totals.setdefault(bid, _empty_totals()), ev)
        if ev.get("backfilled") or ev.get("estimated"):
            estimates[bid] = True
    out: dict[str, dict] = {}
    for bid, tot in totals.items():
        r = _round_totals(tot)
        out[bid] = {
            "cost_usd": r["cost_usd"],
            "unknown_cost_events": r["unknown_cost_events"],
            "has_estimate": estimates.get(bid, False),
        }
    return out


def aggregate(
    events: Iterable[dict],
    *,
    period: str = "30d",
    bucket: str = "auto",
    tz_offset_min: int = 0,
    now_ms: int | None = None,
    book_id: str = "",
) -> dict:
    """Агрегаты для экрана «Расходы».

    ``period``: ``"7d"``, ``"30d"`` или ``"all"``; границы — календарные сутки в часовом поясе
    ``tz_offset_min`` (минуты к востоку от UTC). ``bucket``: ``day``/``week``/``month``/``auto``.
    """
    now = int(now_ms if now_ms is not None else _now_ms())
    now_local = _local_dt(now, tz_offset_min)
    today_start = _bucket_start(now_local, "day")
    usage = [
        e for e in events
        if e.get("kind", "usage") == "usage" and (not book_id or str(e.get("book_id") or "") == book_id)
    ]
    days = {"7d": 7, "30d": 30}.get(period)
    if days:
        since_dt = today_start - timedelta(days=days - 1)
    elif usage:
        first = min(_int(e.get("ts")) for e in usage if _int(e.get("ts")) > 0) if any(_int(e.get("ts")) > 0 for e in usage) else now
        since_dt = _bucket_start(_local_dt(min(first, now), tz_offset_min), "day")
    else:
        since_dt = today_start
    since_ms = _day_start_ms(since_dt, tz_offset_min)
    until_ms = _day_start_ms(today_start + timedelta(days=1), tz_offset_min)
    span_days = max(1, (today_start - since_dt).days + 1)

    if bucket == "auto":
        bucket = "day" if span_days <= 90 else ("week" if span_days <= 730 else "month")
    if bucket not in ("day", "week", "month"):
        bucket = "day"

    in_range = [e for e in usage if since_ms <= _int(e.get("ts")) < until_ms]

    total = _empty_totals()
    by_bucket: dict[int, dict] = {}
    by_book: dict[str, dict] = {}
    by_model: dict[tuple[str, str], dict] = {}
    for ev in in_range:
        _add(total, ev)
        b_dt = _bucket_start(_local_dt(_int(ev.get("ts")), tz_offset_min), bucket)
        b_key = _day_start_ms(b_dt, tz_offset_min)
        _add(by_bucket.setdefault(b_key, _empty_totals()), ev)

        bid = str(ev.get("book_id") or "")
        bk = by_book.setdefault(bid, {**_empty_totals(), "book_id": bid, "title": "", "last_ts": 0, "has_estimate": False})
        _add(bk, ev)
        ts = _int(ev.get("ts"))
        if ts >= bk["last_ts"]:
            bk["last_ts"] = ts
            if ev.get("book_title"):
                bk["title"] = str(ev.get("book_title"))
        bk["has_estimate"] = bk["has_estimate"] or bool(ev.get("backfilled") or ev.get("estimated"))

        mk = (str(ev.get("provider") or ""), str(ev.get("model") or ""))
        md = by_model.setdefault(mk, {**_empty_totals(), "provider": mk[0], "model": mk[1], "has_estimate": False})
        _add(md, ev)
        md["has_estimate"] = md["has_estimate"] or bool(ev.get("backfilled") or ev.get("estimated"))

    series: list[dict] = []
    cur = _bucket_start(since_dt, bucket)
    end_dt = today_start + timedelta(days=1)
    guard = 0
    while cur < end_dt and guard < 5000:
        key = _day_start_ms(cur, tz_offset_min)
        tot = by_bucket.get(key) or _empty_totals()
        series.append({
            "start_ms": key,
            "label": cur.strftime("%Y-%m-%d"),
            "cost_usd": round(tot["cost_usd"], 6),
            "tokens": tot["tokens_in"] + tot["tokens_out"],
            "events": tot["events"],
        })
        cur = _bucket_next(cur, bucket)
        guard += 1

    books = []
    for bk in by_book.values():
        row = _round_totals(bk)
        row["book_id"] = bk["book_id"]
        row["title"] = bk["title"]
        row["last_ts"] = bk["last_ts"]
        row["has_estimate"] = bk["has_estimate"]
        books.append(row)
    books.sort(key=lambda r: (r["cost_usd"], r["last_ts"]), reverse=True)

    models = []
    for md in by_model.values():
        row = _round_totals(md)
        row["provider"] = md["provider"]
        row["model"] = md["model"]
        row["has_estimate"] = md["has_estimate"]
        models.append(row)
    models.sort(key=lambda r: r["cost_usd"], reverse=True)

    return {
        "period": period,
        "bucket": bucket,
        "since_ms": since_ms,
        "until_ms": until_ms,
        "tz_offset_min": int(tz_offset_min),
        "book_id": book_id,
        "total": _round_totals(total),
        "series": series,
        "books": books,
        "models": models,
    }
