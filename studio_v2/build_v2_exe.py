# -*- coding: utf-8 -*-
"""Сборка FB2RepairStudio_v2.exe (WebView2) в папке studio_v2.

По умолчанию сохраняется прежний локальный ``--onefile``. Для публичного
Windows-релиза GitHub Actions использует ``--onedir``.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

STUDIO_DIR = Path(__file__).resolve().parent
ROOT_DIR = STUDIO_DIR.parent


DEFAULT_EXE_NAME = "FB2RepairStudio_v2"

# .NET Framework по умолчанию отказывается загружать сборки из «недоверенной»
# зоны (Mark of the Web после распаковки скачанного ZIP). Этот манифест рядом
# с EXE разрешает загрузку DLL из pythonnet/clr_loader в любом случае.
DOTNET_EXE_CONFIG = """<?xml version="1.0" encoding="utf-8"?>
<configuration>
  <runtime>
    <loadFromRemoteSources enabled="true"/>
  </runtime>
</configuration>
"""


def write_exe_config(exe_path: Path) -> Path:
    """Пишет <имя_exe>.exe.config рядом с EXE и возвращает его путь."""
    config_path = Path(str(exe_path) + ".config")
    config_path.write_text(DOTNET_EXE_CONFIG, encoding="utf-8")
    return config_path


def _exe_name(argv: list[str]) -> str:
    """Имя итогового файла: --name FB2RepairStudio_v2.3.0 собирает отдельную версию, не трогая прежний EXE."""
    if "--name" in argv:
        idx = argv.index("--name")
        if idx + 1 < len(argv) and argv[idx + 1].strip():
            return argv[idx + 1].strip()
    return DEFAULT_EXE_NAME


def _build_mode(argv: list[str]) -> str:
    return "--onedir" if "--onedir" in argv else "--onefile"


def _build_command(exe_name: str, mode: str = "--onefile") -> list[str]:
    import spellchecker
    en_dictionary = Path(spellchecker.__file__).parent / "resources" / "en.json.gz"
    assets_dir = STUDIO_DIR / "frontend"
    schemas_dir = STUDIO_DIR / "schemas"
    build_dir = STUDIO_DIR / "build" / exe_name
    entry = STUDIO_DIR / "web_ui.py"
    icon = ROOT_DIR / "app_icon.ico"
    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        mode,
        "--windowed",
        "--name",
        exe_name,
        "--distpath",
        str(STUDIO_DIR),
        "--workpath",
        str(build_dir),
        "--specpath",
        str(build_dir),
        "--paths",
        str(STUDIO_DIR),
        "--paths",
        str(ROOT_DIR),
        "--add-data",
        f"{assets_dir};frontend",
        "--add-data",
        f"{schemas_dir};schemas",
        "--add-data",
        f"{ROOT_DIR / 'CHANGELOG.md'};.",
        "--collect-all",
        "webview",
        "--collect-all",
        "pythonnet",
        "--collect-all",
        "clr_loader",
        "--collect-data",
        "certifi",
        "--collect-data",
        "pymorphy3_dicts_ru",
        "--hidden-import",
        "spellchecker",
        "--add-data",
        f"{en_dictionary};spellchecker/resources",
        "--collect-submodules",
        "charset_normalizer",
        "--hidden-import",
        "proofread_guard",
        "--hidden-import",
        "library_store",
        "--hidden-import",
        "ai_providers",
        "--hidden-import",
        "app_meta",
        "--hidden-import",
        "diagnostics",
        "--hidden-import",
        "fb2_schema",
        "--hidden-import",
        "updater",
        "--hidden-import",
        "backend_core",
        "--hidden-import",
        "app.core.config",
        "--hidden-import",
        "app.core.i18n",
        "--hidden-import",
        "app.core.schemas",
        "--hidden-import",
        "app.core.formats.base",
        "--hidden-import",
        "app.core.formats.fb2",
        "--hidden-import",
        "app.core.formats.preview",
        "--hidden-import",
        "app.core.formats.xsd",
        "--hidden-import",
        "app.core.formats.registry",
        "--hidden-import",
        "app.core.formats.output",
        "--hidden-import",
        "app.core.formats.export.package",
        "--hidden-import",
        "app.core.formats.export.images",
        "--hidden-import",
        "app.core.formats.export.fb2_to_xhtml",
        "--hidden-import",
        "app.core.formats.export.epub",
        "--hidden-import",
        "app.core.formats.export.palmdoc",
        "--hidden-import",
        "app.core.formats.export.kf8_index",
        "--hidden-import",
        "app.core.formats.export.azw3",
        "--hidden-import",
        "app.core.languages.base",
        "--hidden-import",
        "app.core.languages.ru",
        "--hidden-import",
        "app.core.languages.en",
        "--hidden-import",
        "app.core.languages.generic",
        "--hidden-import",
        "app.core.pipeline.engine",
        "--hidden-import",
        "app.core.pipeline.checkpoints",
        "--hidden-import",
        "app.core.pipeline.eta",
        "--hidden-import",
        "app.core.providers.catalog",
        "--hidden-import",
        "app.core.library",
        "--hidden-import",
        "app.core.diagnostics",
        "--hidden-import",
        "app.server.app",
        "--hidden-import",
        "app.server.routes",
        "--hidden-import",
        "app.server.state",
        "--hidden-import",
        "app.desktop.launcher",
        "--hidden-import",
        "app.desktop.bridge",
        "--hidden-import",
        "app.desktop.updater",
        "--hidden-import",
        "bottle",
        "--hidden-import",
        "proxy_tools",
        "--hidden-import",
        "lxml._elementpath",
        "--hidden-import",
        "lxml.etree",
        "--hidden-import",
        "lxml.html",
        "--hidden-import",
        "PIL._tkinter_finder",
    ]
    if icon.is_file():
        cmd.extend(["--icon", str(icon)])
    cmd.append(str(entry))
    return cmd


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    exe_name = _exe_name(args)
    mode = _build_mode(args)
    assets_dir = STUDIO_DIR / "frontend"
    schemas_dir = STUDIO_DIR / "schemas"
    build_dir = STUDIO_DIR / "build" / exe_name

    if not (assets_dir / "index.html").is_file() or not (assets_dir / "js" / "main.js").is_file():
        print(f"Не найдены frontend-ассеты: {assets_dir}")
        return 1
    if not (schemas_dir / "FictionBook.xsd").is_file():
        print(f"Не найдена схема FictionBook: {schemas_dir / 'FictionBook.xsd'}")
        return 1

    cmd = _build_command(exe_name, mode)
    print("Запуск PyInstaller:", " ".join(cmd))
    proc = subprocess.run(cmd, check=False)
    if proc.returncode != 0:
        return proc.returncode

    if mode == "--onedir":
        dist_dir = STUDIO_DIR / exe_name
        exe_path = dist_dir / f"{exe_name}.exe"
        if not exe_path.is_file() or not (dist_dir / "_internal").is_dir():
            print("Onedir-сборка не создана!")
            return 1
        config_path = write_exe_config(exe_path)
        if not config_path.is_file():
            print(f"Не создан манифест .NET: {config_path}")
            return 1
        total_size = sum(p.stat().st_size for p in dist_dir.rglob("*") if p.is_file())
        artifact_path = dist_dir
    else:
        exe_path = STUDIO_DIR / f"{exe_name}.exe"
        if not exe_path.is_file():
            print("EXE не создан!")
            return 1
        write_exe_config(exe_path)
        total_size = exe_path.stat().st_size
        artifact_path = exe_path

    if build_dir.is_dir():
        shutil.rmtree(build_dir, ignore_errors=True)

    print(f"Успешно собран: {artifact_path} ({total_size / (1024 * 1024):.1f} МБ)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
