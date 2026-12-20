# -*- coding: utf-8 -*-
"""Десктопный запуск Studio v2: Zone.Identifier, локальный сервер, WebView2.

Режимы: обычное окно, ``--browser`` (сервер + системный браузер) и
``--headless-server`` (сервер без браузера, URL в stdout).
"""

from __future__ import annotations

import json
import logging
import os
import sys
import tempfile
import threading
import time
import webbrowser
from pathlib import Path

from .win_style import apply_light_window_style


def _strip_windows_zone_identifier() -> None:
    """Снимает Mark of the Web с .NET DLL до импорта webview/clr/pythonnet.

    DLL, скачанные из браузера внутри ZIP, помечаются Zone.Identifier;
    .NET Framework отказывается загружать такие сборки как удалённые
    (Failed to resolve Python.Runtime.Loader.Initialize). Функция обязана
    вызываться до любых импортов webview/clr и никогда не падавать.
    """
    if sys.platform != "win32" or not getattr(sys, "frozen", False):
        return
    try:
        roots: list[Path] = []
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            roots.append(Path(meipass))
        try:
            roots.append(Path(sys.executable).resolve().parent / "_internal")
        except Exception:
            pass
        seen: set[str] = set()
        for root in roots:
            for sub in ("pythonnet", "clr_loader", "webview"):
                base = root / sub
                if not base.is_dir():
                    continue
                for dll_path in base.rglob("*.dll"):
                    key = str(dll_path).lower()
                    if key in seen:
                        continue
                    seen.add(key)
                    try:
                        os.remove(f"{dll_path}:Zone.Identifier")
                    except (FileNotFoundError, PermissionError, OSError):
                        pass
    except Exception:
        pass


_strip_windows_zone_identifier()


STUDIO_DIR = Path(__file__).resolve().parents[2]
ROOT_DIR = Path(__file__).resolve().parents[3]
for _p in (str(STUDIO_DIR), str(ROOT_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from app.core import diagnostics as diag  # noqa: E402
from app.core.config import APP_VERSION, GITHUB_REPO, get_user_settings_path  # noqa: E402
from app.desktop import updater as ota_updater  # noqa: E402
from app.desktop.bridge import NativeBridge  # noqa: E402
from app.server.app import create_server, get_frontend_dir  # noqa: E402
from app.server.state import StudioService  # noqa: E402


def get_assets_dir() -> Path:
    """Совместимое имя прежней функции: каталог фронтенда."""
    return get_frontend_dir()


def get_icon_path() -> Path | None:
    candidates: list[Path] = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(Path(meipass) / "app_icon.ico")
    candidates.append(ROOT_DIR / "app_icon.ico")
    candidates.append(STUDIO_DIR / "app_icon.ico")
    try:
        candidates.append(Path(sys.executable).resolve().parent / "app_icon.ico")
    except Exception:
        pass
    for cand in candidates:
        if cand.is_file():
            return cand
    return None


def _find_python_runtime_dll() -> Path | None:
    """Ищет упакованный Python.Runtime.dll (frozen-сборка или site-packages)."""
    roots: list[Path] = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        roots.append(Path(meipass))
    try:
        roots.append(Path(sys.executable).resolve().parent / "_internal")
    except Exception:
        pass
    for root in roots:
        direct = root / "pythonnet" / "runtime" / "Python.Runtime.dll"
        if direct.is_file():
            return direct
        for cand in sorted(root.rglob("Python.Runtime.dll")) if root.is_dir() else []:
            return cand
    try:
        import pythonnet

        cand = Path(pythonnet.__file__).resolve().parent / "runtime" / "Python.Runtime.dll"
        if cand.is_file():
            return cand
    except Exception:
        pass
    return None


def _run_smoke_test(report_path: str | None = None) -> int:
    """Короткая проверка загрузки .NET: import clr + webview.platforms.winforms.

    Именно на этом пути падает релиз с Zone.Identifier на DLL из ZIP:
    clr_loader не может разрешить Python.Runtime.Loader.Initialize.
    """
    checks: list[str] = []
    result = {
        "ok": False,
        "frozen": bool(getattr(sys, "frozen", False)),
        "python_version": sys.version.split()[0],
        "checks": checks,
        "error": None,
    }
    try:
        runtime_dll = _find_python_runtime_dll()
        assert runtime_dll is not None, "Python.Runtime.dll не найден в сборке"
        result["python_runtime_dll"] = str(runtime_dll)
        checks.append("python_runtime_dll_found")

        # Остались ли отметки загрузки из интернета (информационно: при наличии
        # .exe.config с loadFromRemoteSources загрузка работает и с ними).
        result["zone_identifier_remaining"] = bool(
            os.path.exists(f"{runtime_dll}:Zone.Identifier")
        )

        import clr  # noqa: F401

        checks.append("clr_import_ok")

        import webview.platforms.winforms  # noqa: F401

        checks.append("winforms_backend_ok")

        result["ok"] = True
        return 0
    except Exception as exc:
        result["error"] = f"{type(exc).__name__}: {exc}"
        return 1
    finally:
        if report_path:
            try:
                Path(report_path).write_text(
                    json.dumps(result, ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )
            except Exception:
                pass


def _run_self_test(report_path: str | None = None) -> int:
    checks: list[str] = []
    result = {
        "ok": False,
        "frozen": bool(getattr(sys, "frozen", False)),
        "webview_ready": False,
        "clr_ready": False,
        "checks": checks,
        "error": None,
    }
    try:
        import webview  # noqa: F401

        result["webview_ready"] = True
        checks.append("webview_import_ok")

        if sys.platform == "win32":
            # Полная загрузка .NET-backend: ловит Zone.Identifier и битую упаковку pythonnet.
            import clr  # noqa: F401
            import webview.platforms.winforms  # noqa: F401

            result["clr_ready"] = True
            checks.append("clr_winforms_ok")

        frontend_dir = get_frontend_dir()
        assert (frontend_dir / "index.html").is_file(), f"missing index.html in {frontend_dir}"
        assert (frontend_dir / "css" / "tokens.css").is_file(), "missing css/tokens.css"
        assert (frontend_dir / "js" / "main.js").is_file(), "missing js/main.js"
        assert (frontend_dir / "js" / "api.js").is_file(), "missing js/api.js"
        checks.append("assets_ok")

        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            cfg_path = tmp_dir / "settings.json"
            bridge = StudioService(config_path=cfg_path)
            # Библиотека — во временной папке: self-test не должен писать в настоящие «Документы».
            st = bridge.save_settings({
                "api_key": "test-key", "timeout": 150, "batch_size": 20,
                "library_dir": str(tmp_dir / "books"),
            })
            assert st["settings"]["timeout"] == 150 and st["settings"]["batch_size"] == 20
            assert json.loads(cfg_path.read_text(encoding="utf-8"))["api_key"] == "test-key"
            checks.append("settings_persist_ok")

            sample_xml = (
                '<?xml version="1.0" encoding="utf-8"?>\n'
                '<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0" '
                'xmlns:l="http://www.w3.org/1999/xlink">\n'
                '  <description><title-info><book-title>Тест v2</book-title></title-info></description>\n'
                '  <body>\n'
                '    <section><title><p>Глава 1</p></title>\n'
                '      <p><p>Вложенный текст</p> и <a l:href="#missing">ссылка</a>.</p>\n'
                '    </section>\n'
                '    <binary id="c.png" content-type="image/png">QUJD</binary>\n'
                '  </body>\n'
                '</FictionBook>\n'
            )
            src = tmp_dir / "probe.fb2"
            src.write_text(sample_xml, encoding="utf-8")
            add_res = bridge.add_paths([str(src)])
            assert add_res["added"] == 1 and add_res["preview"]["validation"]["ok"] is True
            checks.append("bridge_add_preview_ok")

            pf = bridge.preflight_check({"use_ai": True})
            assert pf["ready"] is False and pf["reason"] == "no_model"
            checks.append("preflight_ok")

            bridge.start_processing({"use_ai": False}, force_lxml=True)
            t_end = time.monotonic() + 15.0
            events = []
            done = False
            while time.monotonic() < t_end and not done:
                for ev in bridge.poll_events():
                    events.append(ev)
                    if ev.get("type") == "run_done":
                        done = True
                time.sleep(0.05)
            assert done, "worker did not finish in time"
            assert any(ev.get("type") == "edit" and ev["card"].get("before") for ev in events)
            checks.append("web_bridge_ok")

            item_id = add_res["active_id"]
            meta_res = bridge.apply_metadata(item_id, "Новое Название v2", "Иван", "Иванов")
            assert "Новое Название v2" in meta_res["reader_html"]
            save_res = bridge.save_item_edits(item_id)
            assert save_res["ok"] and "QUJD" in Path(save_res["path"]).read_text(encoding="utf-8")
            checks.append("save_binary_ok")

        result["ok"] = True
        return 0
    except Exception as exc:
        result["error"] = f"{type(exc).__name__}: {exc}"
        return 1
    finally:
        if report_path:
            try:
                Path(report_path).write_text(
                    json.dumps(result, ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )
            except Exception:
                pass

def _iter_drop_file_entries(event) -> list:
    """Достаёт список элементов files из события drag-and-drop любого формата."""
    if event is None:
        return []
    if isinstance(event, dict):
        data_transfer = event.get("dataTransfer") or event.get("data_transfer")
    else:
        data_transfer = getattr(event, "dataTransfer", None) or getattr(event, "data_transfer", None)
    files = None
    if isinstance(data_transfer, dict):
        files = data_transfer.get("files")
    elif data_transfer is not None:
        files = getattr(data_transfer, "files", None)
    if files is None:
        if isinstance(event, dict):
            files = event.get("files") or event.get("paths")
        else:
            files = getattr(event, "files", None) or getattr(event, "paths", None)
    if files is None:
        return []
    if isinstance(files, (str, bytes, os.PathLike)):
        return [files]
    try:
        return list(files)
    except TypeError:
        return []


def _extract_drop_paths(event) -> list[str]:
    """Устойчиво извлекает пути файлов/папок из события drop.

    Поддерживает pywebviewFullPath, path, fullPath, строки и объекты с
    атрибутами; дубликаты отбрасываются с сохранением порядка.
    """
    paths: list[str] = []
    seen: set[str] = set()
    for entry in _iter_drop_file_entries(event):
        raw = None
        if isinstance(entry, (str, os.PathLike)):
            raw = os.fspath(entry)
        elif isinstance(entry, dict):
            for key in ("pywebviewFullPath", "path", "fullPath", "full_path", "filePath"):
                val = entry.get(key)
                if isinstance(val, (str, os.PathLike)) and str(val).strip():
                    raw = os.fspath(val)
                    break
        else:
            for attr in ("pywebviewFullPath", "path", "fullPath", "full_path", "filePath"):
                val = getattr(entry, attr, None)
                if isinstance(val, (str, os.PathLike)) and str(val).strip():
                    raw = os.fspath(val)
                    break
        if not raw:
            continue
        cleaned = str(raw).strip()
        if not cleaned:
            continue
        key = os.path.normcase(cleaned)
        if key in seen:
            continue
        seen.add(key)
        paths.append(cleaned)
    return paths


def _collect_drop_issues(result: dict) -> list[dict]:
    """Собирает issues из результата add_paths для события queue_dropped."""
    issues: list[dict] = []
    existing = result.get("issues")
    if isinstance(existing, list):
        issues.extend(it for it in existing if isinstance(it, dict))
    for key in ("errors", "rejected_items", "skipped_items", "warnings"):
        items = result.get(key)
        if isinstance(items, list):
            issues.extend(it for it in items if isinstance(it, dict))
    return issues


def _make_drop_handler(service, logger=None):
    """Создаёт обработчик события drop для WebView2 DOM."""
    log = logger or logging.getLogger(diag.LOGGER_NAME)

    def handle_drop(event):
        try:
            paths = _extract_drop_paths(event)
        except Exception as exc:
            log.warning("Drag-and-drop: не удалось разобрать событие: %s", exc)
            return
        if not paths:
            log.warning("Drag-and-drop: в событии не найдено путей файлов")
            return
        try:
            res = service.add_paths(paths, source="drop")
        except Exception as exc:
            log.exception("Drag-and-drop: ошибка импорта путей: %s", exc)
            return
        if not isinstance(res, dict):
            log.warning("Drag-and-drop: add_paths вернул неожиданный результат: %r", type(res))
            return
        added = int(res.get("added") or 0)
        if not res.get("ok"):
            log.warning(
                "Drag-and-drop: импорт завершился с ошибкой: %s",
                res.get("message") or res.get("error") or res.get("summary"),
            )
        if added > 0:
            # state.add_paths уже опубликовал queue_dropped — не дублируем.
            return
        payload = dict(res)
        payload["type"] = "queue_dropped"
        payload["issues"] = _collect_drop_issues(res)
        try:
            service._push_event(payload)
        except Exception as exc:
            log.warning("Drag-and-drop: не удалось опубликовать queue_dropped: %s", exc)

    return handle_drop


def _bind_document_drop(win, service, logger=None) -> bool:
    """Подключает обработчик drop к текущему document после DOM.__on_loaded."""
    log = logger or logging.getLogger(diag.LOGGER_NAME)
    try:
        from webview.dom import DOMEventHandler

        doc = win.dom.document
        if getattr(doc, "_fb2_drop_bound", False):
            return True
        handle_drop = _make_drop_handler(service, logger=log)
        doc.events.drop += DOMEventHandler(handle_drop, True, True)
        doc._fb2_drop_bound = True
        return True
    except Exception as exc:
        log.warning("Drag-and-drop: не удалось подключить обработчики: %s", exc)
        return False


def _register_loaded_drop_handler(win, service, logger=None) -> None:
    """Регистрирует привязку drop на win.events.loaded после DOM.__on_loaded.

    Важно: DOM.__init__ подписывается на win.events.loaded и при загрузке
    страницы очищает win.dom._elements = {}. Если привязывать drop до loaded
    (в потоке webview.start), DOM.__on_loaded сотрёт 'document' из _elements,
    и pywebviewEventHandler молча проигнорирует событие drop.
    """
    log = logger or logging.getLogger(diag.LOGGER_NAME)

    def _on_dom_loaded():
        _bind_document_drop(win, service, logger=log)

    win.events.loaded += _on_dom_loaded
    try:
        if win.events.loaded.is_set():
            _bind_document_drop(win, service, logger=log)
    except Exception:
        pass


def _make_service_and_server(port: int = 0):
    """Собрать StudioService и локальный HTTP-сервер на свободном порту."""
    settings_path = get_user_settings_path(legacy_dir=ROOT_DIR)
    service = StudioService(config_path=settings_path)
    server = create_server(service=service, host="127.0.0.1", port=int(port or 0))
    return service, server


def _serve_in_background(server) -> threading.Thread:
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return thread


def _attach_update_shutdown(service, server) -> None:
    """Освобождает HTTP-сокет и сопутствующие ресурсы до запуска Setup.exe."""
    def _shutdown():
        service._stop_event.set()
        service._update_stop_event.set()
        service._cancel_all_lib_sync_timers(flush=True)
        try:
            service._quiesce_writes(timeout=30.0)
            service.close_recovery()
        except Exception:
            pass
        try:
            server.shutdown()
        finally:
            server.server_close()

    service.attach_update_shutdown(_shutdown)


def run_desktop() -> int:
    """Главное окно Studio v2: локальный HTTP-сервер + окно WebView2."""
    import webview

    try:
        diag.setup_file_logging()
        logging.getLogger(diag.LOGGER_NAME).info("Запуск FB2 Repair Studio %s", APP_VERSION)
    except OSError:
        pass

    service, server = _make_service_and_server(port=0)
    _attach_update_shutdown(service, server)
    _serve_in_background(server)
    port = int(server.server_address[1])
    url = f"http://127.0.0.1:{port}/"

    window = webview.create_window(
        "FB2 Repair Studio",
        url=url,
        width=1360,
        height=860,
        min_size=(1040, 680),
        maximized=True,
        background_color="#F8F8F9",
        text_select=True,
    )
    service.attach_native_bridge(NativeBridge(window))
    _register_loaded_drop_handler(window, service, logger=logging.getLogger(diag.LOGGER_NAME))

    writes_flushed = threading.Event()

    def on_closing():
        try:
            ready = service._quiesce_writes(timeout=30.0)
        except Exception:
            logging.exception("Could not flush book changes")
            ready = False
        if not ready:
            from app.core import i18n
            if sys.platform == "win32":
                import ctypes
                ctypes.windll.user32.MessageBoxW(
                    0, i18n.tr("state.draft_write_failed", service._lang()), "FB2 Repair Studio", 0x30)
            return False
        try:
            service._stop_event.set()
            service._update_stop_event.set()
            service.save_settings({})
            try:
                service.run_install_on_exit()
            except Exception:
                pass
            try:
                service.close_recovery()
            except Exception:
                pass
        finally:
            writes_flushed.set()
        try:
            for handler in logging.getLogger(diag.LOGGER_NAME).handlers:
                try:
                    handler.flush()
                except Exception:
                    pass
        except Exception:
            pass

    def on_closed():
        def _exit_after_flush():
            writes_flushed.wait(30.0)  # не убиваем потоки записи на полпути
            os._exit(0)

        t = threading.Timer(1.2, _exit_after_flush)
        t.daemon = True
        t.start()

    def on_loaded(win):
        apply_light_window_style(win)

        # Первая проверка через несколько секунд, дальше — периодически, пока окно открыто.
        service.start_background_update_checks()

    def on_shown():
        apply_light_window_style(window)

    window.events.closing += on_closing
    window.events.closed += on_closed
    try:
        window.events.shown += on_shown
    except Exception:
        pass

    start_kw = {"gui": "edgechromium"}
    ico = get_icon_path()
    if ico is not None:
        start_kw["icon"] = str(ico)
    webview.start(on_loaded, window, **start_kw)
    writes_flushed.wait(30.0)
    for stream in (sys.stdout, sys.stderr):
        if stream is not None:
            try:
                stream.flush()
            except Exception:
                pass
    os._exit(0)
    return 0


def run_web_app() -> int:
    """Совместимое имя прежней точки входа окна."""
    return run_desktop()


def run_browser(port: int = 0, open_browser: bool = True) -> int:
    """Headless-режим: только локальный сервер, UI — в системном браузере."""
    try:
        diag.setup_file_logging()
    except OSError:
        pass
    service, server = _make_service_and_server(port=port)
    _attach_update_shutdown(service, server)
    actual_port = int(server.server_address[1])
    url = f"http://127.0.0.1:{actual_port}/"
    print(url, flush=True)
    service.start_background_update_checks()
    if open_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.shutdown()
        server.server_close()
    return 0


def run_headless_server(port: int = 0) -> int:
    """Только сервер без браузера; URL печатается в stdout."""
    return run_browser(port=port, open_browser=False)


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args and args[0] == "--self-test":
        report = args[1] if len(args) > 1 else None
        return _run_self_test(report)
    if args and args[0] == "--smoke-test":
        report = args[1] if len(args) > 1 else None
        return _run_smoke_test(report)
    # Только обычный запуск: self-test сборки не должен удалять OTA-файлы.
    ota_updater.cleanup_update_temp_dir()
    port = 0
    if "--port" in args:
        idx = args.index("--port")
        if idx + 1 < len(args):
            try:
                port = int(args[idx + 1])
            except ValueError:
                port = 0
    if "--headless-server" in args:
        return run_headless_server(port=port)
    if "--browser" in args:
        return run_browser(port=port, open_browser=True)
    return run_desktop()
