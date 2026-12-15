# -*- coding: utf-8 -*-
"""Съёмка ключевых экранов FB2 Repair Studio v2 для визуальной сверки «до/после».

Запуск из корня репозитория:
    pip install playwright && python -m playwright install chromium
    python plans/ui_audit_2026-12-15/capture_screens.py --out plans/ui_audit_2026-12-15/after

Скрипт сам:
  * создаёт временные APPDATA/HOME (данные пользователя не трогаются);
  * генерирует тестовые книги (маленькую, большую, битую, pdf, пустой txt);
  * поднимает `studio_v2/web_ui.py --headless-server`;
  * проходит по экранам и сохраняет PNG с теми же именами, что в папке before/.
Модалка обновления рисуется на фикстурах через mergeUpdateInfo() из js/updater.js.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

from playwright.async_api import async_playwright

ROOT = Path(__file__).resolve().parents[2]
LINES = [
    "- Ты куда идешь? - спросил он.",
    '"Вот так история", подумал Иван.',
    "Он  пришел   домой в 10 часов...",
    "Мы шли по дороге,которая вела к морю.",
    "Это был — пожалуй — лучший день в его жизни.",
    'Сказал он:"Нет".',
    "Вдалеке шумел ли- с, и река текла медленно.",
    "В 1999-2005 гг. они жили в Москве.",
    "Ну что ж ,пора.",
]


def fb2(title: str, first: str, last: str, sections: list[str]) -> str:
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0"><description><title-info>'
        f"<genre>prose</genre><author><first-name>{first}</first-name><last-name>{last}</last-name></author>"
        f"<book-title>{title}</book-title><lang>ru</lang></title-info><document-info><author><nickname>t</nickname>"
        "</author><date>2026</date><id>1</id><version>1.0</version></document-info></description>"
        f"<body>{''.join(sections)}</body></FictionBook>"
    )


def make_books(d: Path) -> dict:
    small = [
        f"<section><title><p>Глава {n}</p></title>"
        + "".join(f"<p>{LINES[i % len(LINES)]}</p>" for i in range(60))
        + "</section>"
        for n in ("первая", "вторая")
    ]
    big = [
        f"<section><title><p>Глава {s + 1}</p></title>"
        + "".join(f"<p>{LINES[(i + s) % len(LINES)]} Абзац {i}.</p>" for i in range(500))
        + "</section>"
        for s in range(60)
    ]
    files = {
        "small": d / "severny_veter.fb2",
        "big": d / "dolgaya_doroga.fb2",
        "broken": d / "broken.fb2",
        "pdf": d / "scan.pdf",
        "empty": d / "empty.txt",
    }
    files["small"].write_text(fb2("Северный ветер", "Анна", "Морозова", small), encoding="utf-8")
    files["big"].write_text(fb2("Долгая дорога", "Илья", "Громов", big), encoding="utf-8")
    files["broken"].write_text("<FictionBook><body><p>oops</body>", encoding="utf-8")
    files["pdf"].write_bytes(b"%PDF-1.4 fake")
    files["empty"].write_text("", encoding="utf-8")
    return {k: str(v) for k, v in files.items()}


def start_server(tmp: Path) -> tuple[subprocess.Popen, str]:
    env = dict(os.environ)
    env["APPDATA"] = str(tmp / "appdata")
    env["HOME"] = env["USERPROFILE"] = str(tmp / "home")
    (tmp / "appdata").mkdir()
    (tmp / "home" / "Documents").mkdir(parents=True)
    proc = subprocess.Popen(
        [sys.executable, str(ROOT / "studio_v2" / "web_ui.py"), "--headless-server"],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=env,
        encoding="utf-8", errors="replace",
    )
    deadline = time.time() + 60
    while time.time() < deadline:
        line = proc.stdout.readline()
        m = re.search(r"http://127\.0\.0\.1:\d+/", line or "")
        if m:
            # Дальше вывод сервера надо вычитывать, иначе на большой книге буфер канала
            # переполнится и сервер встанет на записи в лог.
            threading.Thread(target=lambda: [None for _ in proc.stdout], daemon=True).start()
            return proc, m.group(0)
    proc.kill()
    raise RuntimeError("Сервер не напечатал URL за 60 с")


UPDATE_BASE = {
    "current_version": "2.5.4", "latest_version": "2.6.0", "update_available": True, "is_frozen": True,
    "asset": {"browser_download_url": "x", "name": "Setup.exe"}, "release_url": "https://example.invalid",
    "release_notes": "## Что нового\n- Быстрее импорт папок\n- Исправлены даты в библиотеке\n\n## Исправления\n- Не залипает индикатор загрузки",
}
UPDATE_STATES = {
    "19a_update_available": {"phase": "available"},
    "19b_update_downloading": {"phase": "downloading", "progress_pct": 42, "downloaded_bytes": 15800000, "total_bytes": 37600000},
    "19c_update_verifying": {"phase": "preparing"},
    "19d_update_ready": {"phase": "ready", "ready_to_install": True},
    # Ответ бэкенда после аудита: человеческий текст + код + шаг; технический текст — в detail.
    "19e_update_error_raw_message": {
        "phase": "error",
        "code": "update_package_corrupt",
        "failed_step": "verify",
        "error": "Скачанный пакет обновления повреждён.",
        "message": "Скачанный пакет обновления повреждён. Файл удалён. Нажмите «Повторить» — он скачается заново.",
        "hint": "Файл удалён. Нажмите «Повторить» — он скачается заново.",
        "detail": "Файл Setup.exe не является исполняемым файлом Windows (нет сигнатуры MZ)",
    },
}


async def run(out: Path, width: int, height: int, narrow: bool = False) -> None:
    out.mkdir(parents=True, exist_ok=True)
    # ignore_cleanup_errors: на Windows лог сервера может быть ещё занят процессом.
    with tempfile.TemporaryDirectory(prefix="fb2ui_", ignore_cleanup_errors=True) as t:
        tmp = Path(t)
        (tmp / "books").mkdir()
        books = make_books(tmp / "books")
        proc, url = start_server(tmp)
        try:
            async with async_playwright() as p:
                browser = await p.chromium.launch()
                pg = await browser.new_page(viewport={"width": width, "height": height})
                errors: list[str] = []
                checks: list[str] = []
                pg.on("pageerror", lambda e: errors.append(str(e)))
                pg.on("console", lambda m: errors.append(f"console.{m.type}: {m.text}") if m.type in ("error", "warning") else None)

                async def shot(name: str, el: str | None = None) -> None:
                    target = pg.locator(el).first if el else pg
                    await target.screenshot(path=str(out / f"{name}.png"))
                    print("  ✓", name)

                async def click(sel: str, wait: int = 600) -> None:
                    try:
                        await pg.click(sel, timeout=5000)
                    except Exception as exc:  # noqa: BLE001 — съёмка продолжается
                        print("  ! не нажалось:", sel, str(exc).splitlines()[0])
                    await pg.wait_for_timeout(wait)

                async def card(text: str, wait: int = 800) -> None:
                    loc = pg.locator(".q-card", has_text=text).first
                    try:
                        await loc.scroll_into_view_if_needed(timeout=5000)
                        await loc.click(timeout=5000)
                    except Exception as exc:  # noqa: BLE001
                        print("  ! карточка не найдена:", text, str(exc).splitlines()[0])
                    await pg.wait_for_timeout(wait)

                async def wait_idle(timeout_ms: int = 240000) -> None:
                    # Обработка завершена: «Остановить» снова неактивна (большая книга идёт долго).
                    try:
                        await pg.wait_for_function(
                            "() => { const b = document.getElementById('btn-stop'); return b && b.disabled; }",
                            timeout=timeout_ms, polling=500,
                        )
                    except Exception as exc:  # noqa: BLE001
                        print("  ! обработка не завершилась:", str(exc).splitlines()[0])
                        pending = await pg.evaluate(
                            "async () => { const r = await (await fetch('/api/events/poll')).json();"
                            " return (r.events||[]).map(e=>e.type).join(','); }"
                        )
                        print("    необработанные события на сервере:", pending[:300] or "—")
                        snap = await pg.evaluate(
                            "async () => { const s = (await import('/js/state.js')).state;"
                            " return JSON.stringify({running: s.running, lastPct: s.lastPct, pollRate: s.pollRate,"
                            " runItemId: s.runItemId, activeId: s.activeId, keys: Object.keys(s).filter(k=>/poll|event|sse/i.test(k))}); }"
                        )
                        print("    состояние страницы:", snap[:400])
                        for logf in (tmp / "appdata").rglob("*.log"):
                            tail = logf.read_text(encoding="utf-8", errors="replace").splitlines()[-25:]
                            print("    журнал", logf.name, "\n      " + "\n      ".join(tail))

                async def add(paths: list[str]) -> dict:
                    # Тот же путь, что у drag&drop: add-paths + штатный отчёт об импорте.
                    return await pg.evaluate(
                        """async (paths) => {
                          const r = await (await fetch('/api/books/add-paths', {method:'POST',
                            headers:{'Content-Type':'application/json'}, body: JSON.stringify({paths})})).json();
                          const m = await import('/js/main.js');
                          if (m.showImportReport) m.showImportReport(r);
                          return r.summary;
                        }""",
                        paths,
                    )

                await pg.goto(url)
                await pg.wait_for_timeout(1500)

                if narrow:
                    # Узкое окно: только экраны, чья компоновка зависит от ширины
                    # (как в before/: 24_* и 25_*), плюс список правок — без повторов полного прохода.
                    await add([books["small"]])
                    await pg.evaluate("document.getElementById('import-report')?.remove()")
                    await pg.reload()
                    await pg.wait_for_timeout(1500)
                    await click("[data-preset=typo]", 200)
                    await click("#btn-run", 800)
                    await wait_idle()
                    await pg.wait_for_timeout(800)
                    await click("#btn-res-review", 1200)
                    await shot("26_review_list_1040")
                    await click("#btn-open-library", 1200)
                    await shot("25_library_1040")
                    await click("#btn-open-library", 500)
                    await click("#btn-clear-queue", 600)
                    if await pg.is_visible("#btn-confirm-clear-ok"):
                        await click("#btn-confirm-clear-ok", 1200)
                    await pg.wait_for_timeout(800)
                    await shot("24_empty_queue_library_1040")
                    if errors:
                        (out / "_page_errors.txt").write_text("\n".join(errors), encoding="utf-8")
                    await browser.close()
                    return

                await shot("01_start_empty")

                await add([books["small"], books["broken"], books["pdf"], books["empty"]])
                await pg.reload()
                await pg.wait_for_timeout(1500)
                await add([books["pdf"], books["empty"]])
                await pg.wait_for_timeout(400)
                await shot("02_queue_after_import")
                await click("#import-report summary", 300)
                await shot("20_import_report_details", "#import-report")
                await pg.evaluate("document.getElementById('import-report')?.remove()")

                await click("#btn-toggle-custom-tasks", 400)
                await shot("04_sidebar_customize_open", "#sidebar")
                await click("#btn-toggle-custom-tasks", 300)

                await click("[data-preset=fast]", 200)
                await click("#btn-run", 1200)
                await shot("05_preflight_no_model")
                await click("#btn-pf-cancel", 400)

                # Большая книга — чтобы поймать экран активной обработки.
                await add([books["big"]])
                await pg.reload()  # очередь перерисовывается штатно после перезагрузки
                await pg.wait_for_timeout(1500)
                await card("Долгая дорога")
                await pg.wait_for_timeout(800)
                await click("[data-preset=typo]", 200)
                await click("#btn-run", 1500)
                await shot("06_processing_active")
                await pg.wait_for_timeout(2500)
                await click("#proc-tab-live", 800)  # второй кадр — вкладка «Правки по ходу», а не повтор «Хода работы»
                await shot("06b_processing_saving")
                await wait_idle(60000)

                await card("Северный ветер")
                await click("#btn-run", 800)
                await wait_idle()
                await pg.wait_for_timeout(800)
                await shot("07_result_done")
                subline_before = await pg.text_content("#res-subline")
                await click("#btn-res-review", 1200)
                await shot("08b_review_list")
                await click("[data-tab=reader]", 1000)
                await shot("09_in_text_compare")
                await click("#btn-more-menu", 300)
                await shot("10_more_menu", "#more-menu-popover")  # только меню: полный кадр почти совпадал с 09
                await click("#more-menu-popover >> text=Код книги", 1000)
                await shot("11_xml_view")
                await click("#btn-back-to-review", 400)
                await click("#btn-more-menu", 300)
                await click("#more-menu-popover >> text=Журнал работы", 800)
                await shot("12_log_view")
                await click("#btn-back-to-review", 400)
                await click("#btn-book-stats", 800)
                await shot("13_book_stats_modal")
                await click("#btn-book-stats-ok", 300)

                # Перезагрузка страницы на готовой книге (сценарий 07b/08a).
                await pg.reload()
                await pg.wait_for_timeout(1800)
                # Полный кадр совпадал бы с 07 — это и есть проверка A6. Сверяем текстом, без дубля PNG.
                subline_after = await pg.text_content("#res-subline")
                same = (subline_before or "").strip() == (subline_after or "").strip()
                checks.append(f"07b после перезагрузки подзаголовок {'совпадает' if same else 'ОТЛИЧАЕТСЯ'}: {subline_after!r}")

                await click("#btn-open-library", 1200)
                await shot("14_library")
                await click("#btn-open-library", 500)
                await click("#btn-clear-queue", 600)
                await shot("15_confirm_clear")
                await click("#btn-confirm-clear-cancel", 300)
                await click("#btn-open-guide", 700)
                await shot("16_guide")
                await click("#btn-close-guide", 300)

                await click("#btn-open-settings", 800)
                for tab in ("providers", "proofread", "dictionary", "library", "advanced"):
                    await click(f"[data-settings-tab={tab}]", 500)
                    await shot(f"17_settings_{tab}")
                await click("[data-settings-tab=providers]", 300)
                await click("#btn-test-conn", 6000)
                await shot("18b_test_conn_result", "#modal-settings .modal-card")
                await click("#btn-cancel-settings", 400)

                for name, extra in UPDATE_STATES.items():
                    await pg.evaluate(
                        """async (info) => { const m = await import('/js/updater.js');
                           m.mergeUpdateInfo(info); m.openUpdateModal(null, {}); }""",
                        {**UPDATE_BASE, **extra},
                    )
                    await pg.wait_for_timeout(500)
                    await shot(name, "#modal-update .modal-card")
                await pg.evaluate("(async()=>{const m=await import('/js/updater.js'); m.closeUpdateModal(true)})()")

                await card("broken")
                await click("#btn-run", 800)
                await wait_idle()
                await pg.wait_for_timeout(800)
                await shot("22_broken_file_after_run")

                # Падение локального сервера.
                proc.kill()
                await pg.wait_for_timeout(1500)
                await card("Северный ветер", 2500)
                await shot("23_server_down_click")
                toasts_before = await pg.locator("#toast-stack .toast").count()
                await click("#btn-run", 1500)
                # Только новое уведомление: остальной экран тот же, что в 23.
                if await pg.locator("#toast-stack .toast").count() > toasts_before:
                    await shot("23b_server_down_run", "#toast-stack .toast >> nth=-1")
                else:
                    checks.append("23b: запуск без сервера не добавил уведомлений — причину показывает плашка «Нет связи» (кадр 23)")

                if errors:
                    (out / "_page_errors.txt").write_text("\n".join(errors), encoding="utf-8")
                if checks:
                    (out / "_checks.txt").write_text("\n".join(checks), encoding="utf-8")
                    print("\n".join(checks))
                await browser.close()
        finally:
            if proc.poll() is None:
                proc.kill()
            proc.wait()


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out", default=str(Path(__file__).parent / "after"))
    ap.add_argument("--width", type=int, default=1360)
    ap.add_argument("--height", type=int, default=860)
    ap.add_argument("--narrow", action="store_true", help="Только экраны, зависящие от ширины (24/25/26_*_1040)")
    a = ap.parse_args()
    asyncio.run(run(Path(a.out), a.width, a.height, a.narrow))


if __name__ == "__main__":
    main()
