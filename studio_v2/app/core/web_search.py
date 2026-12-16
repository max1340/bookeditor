"""Простой веб-поиск для сверки авторов книг (DuckDuckGo Lite, без ключей и сторонних библиотек).

Чистый Python: только ``urllib``. При любой сетевой ошибке или блокировке возвращает пустой
список — вызывающий код обязан работать и без интернета. Результаты кэшируются на время сеанса,
запросы идут не чаще одного в секунду, чтобы поиск не посчитал приложение ботом.
"""

from __future__ import annotations

import html
import os
import re
import threading
import time
import urllib.parse
import urllib.request

_ENDPOINT = "https://lite.duckduckgo.com/lite/"
_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/124.0 Safari/537.36"
)
_MIN_INTERVAL = 1.0
_CACHE_MAX = 256

_LINK_RE = re.compile(r"<a\b[^>]*class=['\"]result-link['\"][^>]*>(.*?)</a>", re.S | re.I)
_HREF_RE = re.compile(r"href=['\"]([^'\"]+)['\"]", re.I)
_SNIPPET_RE = re.compile(r"<td\b[^>]*class=['\"]result-snippet['\"][^>]*>(.*?)</td>", re.S | re.I)
_TAG_RE = re.compile(r"<[^>]+>")
_SPACES_RE = re.compile(r"\s+")

_BLOCK_SECONDS = 180.0  # DuckDuckGo отвечает 202 и страницей-проверкой, если запросов слишком много

_lock = threading.Lock()
_last_request = 0.0
_blocked_until = 0.0
_cache: dict[str, list[dict]] = {}


def is_blocked() -> bool:
    """Поиск временно отказал (проверка на бота): запросы не посылаются, пока не пройдёт пауза."""
    return time.monotonic() < _blocked_until


def _clean(raw: str) -> str:
    return _SPACES_RE.sub(" ", html.unescape(_TAG_RE.sub("", raw or ""))).strip()


def _real_url(href: str) -> str:
    """Ссылка DuckDuckGo вида ``//duckduckgo.com/l/?uddg=<url>`` -> настоящий адрес."""
    href = html.unescape(href or "")
    if "uddg=" in href:
        query = urllib.parse.urlparse(href).query
        target = urllib.parse.parse_qs(query).get("uddg")
        if target:
            return target[0]
    return href


def parse_results(page: str, limit: int = 8) -> list[dict]:
    """Разбирает страницу DuckDuckGo Lite в ``[{"title", "snippet", "url"}]``."""
    links = list(_LINK_RE.finditer(page or ""))
    snippets = [_clean(m.group(1)) for m in _SNIPPET_RE.finditer(page or "")]
    out: list[dict] = []
    for i, m in enumerate(links):
        title = _clean(m.group(1))
        if not title:
            continue
        href_m = _HREF_RE.search(m.group(0))
        out.append(
            {
                "title": title,
                "snippet": snippets[i] if i < len(snippets) else "",
                "url": _real_url(href_m.group(1)) if href_m else "",
            }
        )
        if len(out) >= limit:
            break
    return out


def search_web(query: str, *, timeout: float = 8.0, limit: int = 8) -> list[dict]:
    """Ищет ``query`` в интернете; ``[]``, если сети нет или поиск отказал."""
    q = _SPACES_RE.sub(" ", str(query or "")).strip()[:200]
    if len(q) < 3 or os.environ.get("FB2_STUDIO_NO_WEB"):  # переменная нужна тестам: сеть им недоступна
        return []
    with _lock:
        cached = _cache.get(q)
        if cached is not None:
            return [dict(r) for r in cached[:limit]]
        global _last_request, _blocked_until
        if is_blocked():
            return []
        wait = _MIN_INTERVAL - (time.monotonic() - _last_request)
        if wait > 0:
            time.sleep(wait)
        try:
            data = urllib.parse.urlencode({"q": q, "kl": "ru-ru"}).encode("utf-8")
            req = urllib.request.Request(
                _ENDPOINT,
                data=data,
                headers={
                    "User-Agent": _USER_AGENT,
                    "Content-Type": "application/x-www-form-urlencoded",
                    "Referer": "https://lite.duckduckgo.com/",
                    "Accept-Language": "ru,en;q=0.8",
                },
            )
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                status = getattr(resp, "status", 200)
                page = resp.read().decode("utf-8", errors="replace")
            results = parse_results(page, limit=limit)
            if not results and status == 202:
                _blocked_until = time.monotonic() + _BLOCK_SECONDS
        except Exception:
            results = []
        finally:
            _last_request = time.monotonic()
        if results:  # неудачи не кэшируем: следующая попытка может сработать
            if len(_cache) >= _CACHE_MAX:
                _cache.clear()
            _cache[q] = results
        return [dict(r) for r in results]
