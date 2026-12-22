# -*- coding: utf-8 -*-
"""Бета-версия для Android: ключ подписи, сборка с проверкой и публикация на GitHub.

    python android/tools/release.py --make-key   один раз: создать ключ подписи
    python android/tools/release.py              собрать и проверить APK (ничего не публикует)
    python android/tools/release.py --publish    то же и выложить релиз android-vX.Y.Z

Номер версии берётся из android/app/build.gradle.kts, описание — из android/RELEASE_NOTES.md.
Настольный scripts/release.py здесь не подходит: его тег vX.Y.Z запускает сборку для Windows,
а «последним» релизом должен оставаться Windows — по нему обновляется настольная программа.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import re
import secrets
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

ANDROID = Path(__file__).resolve().parents[1]
ROOT = ANDROID.parent
REPO = "max1340/bookeditor"
APP_ID = "io.github.max1340.fb2repair"
SIGNING = Path(os.environ.get("FB2REPAIR_SIGNING") or Path.home() / "fb2repair-signing")
OUT = ANDROID / "app" / "build" / "release"
NOTES = ANDROID / "RELEASE_NOTES.md"


class ReleaseError(Exception):
    pass


def run(cmd: list, *, env: dict | None = None, cwd: Path = ROOT) -> str:
    res = subprocess.run([str(c) for c in cmd], cwd=cwd, env={**os.environ, **(env or {})},
                         capture_output=True, text=True, encoding="utf-8", errors="replace")
    if res.returncode:
        tail = "\n".join((res.stdout + res.stderr).strip().splitlines()[-25:])
        raise ReleaseError(f"{Path(str(cmd[0])).name} завершился с кодом {res.returncode}:\n{tail}")
    return res.stdout


def make_key() -> None:
    """Создаёт ключ один раз. Пароль случайный, на экран не выводится."""
    store = SIGNING / "release.jks"
    props = SIGNING / "keystore.properties"
    if store.exists() or props.exists():
        raise ReleaseError(f"Ключ уже есть: {SIGNING}. Новый не создаю: с ним приложение нельзя обновить.")
    java = os.environ.get("JAVA_HOME")
    keytool = shutil.which("keytool") or (str(Path(java) / "bin" / "keytool") if java else "")
    if not keytool:
        raise ReleaseError("Не найден keytool из JDK 17.")
    SIGNING.mkdir(parents=True, exist_ok=True)
    password = secrets.token_urlsafe(32)
    # Пароль передаём через окружение: аргументы команды видны другим программам.
    run([keytool, "-genkeypair", "-keystore", store, "-storetype", "PKCS12", "-alias", "release",
         "-keyalg", "RSA", "-keysize", "4096", "-validity", "18250", "-dname", "CN=FB2 Repair Studio",
         "-storepass:env", "FB2_STORE_PASS", "-keypass:env", "FB2_STORE_PASS"], env={"FB2_STORE_PASS": password})
    props.write_text(f"storeFile=release.jks\nstorePassword={password}\nkeyAlias=release\nkeyPassword={password}\n",
                     encoding="utf-8")
    print(f"Ключ подписи создан: {SIGNING}\nСохраните копию этой папки: без неё приложение нельзя обновить.")


def app_version() -> str:
    m = re.search(r'gradleProperty\("appVersion"\)\.getOrElse\("(\d+\.\d+\.\d+)"\)',
                  (ANDROID / "app" / "build.gradle.kts").read_text(encoding="utf-8"))
    if not m:
        raise ReleaseError("Не нашёл номер версии в android/app/build.gradle.kts.")
    return m[1]


def build_tool(name: str) -> str:
    sdk = os.environ.get("ANDROID_HOME")
    found = sorted(Path(sdk, "build-tools").glob(f"*/{name}*")) if sdk else []
    found = [p for p in found if p.suffix in ("", ".exe", ".bat")]
    if not found:
        raise ReleaseError(f"Не найден {name}: проверьте ANDROID_HOME.")
    return str(found[-1])


def build(version: str) -> Path:
    if not (SIGNING / "keystore.properties").exists():
        raise ReleaseError("Нет ключа подписи. Сначала: python android/tools/release.py --make-key")
    gradlew = ANDROID / ("gradlew.bat" if os.name == "nt" else "gradlew")
    run([gradlew, "-p", ANDROID, ":app:assembleRelease", ":app:testDebugUnitTest", "-Pabis=arm64-v8a", "--console=plain"])
    apk = ANDROID / "app" / "build" / "outputs" / "apk" / "release" / "app-release.apk"
    if not apk.exists():
        raise ReleaseError(f"Нет подписанного APK: {apk}")
    OUT.mkdir(parents=True, exist_ok=True)
    target = OUT / f"FB2-Repair-Studio-Android-v{version}.apk"
    shutil.copyfile(apk, target)
    return target


def check(apk: Path, version: str) -> None:
    """То, что нельзя исправить после публикации: подпись, номер, отладка, лишние файлы."""
    badging = run([build_tool("aapt2"), "dump", "badging", apk])
    head = badging.splitlines()[0]
    if f"name='{APP_ID}'" not in head or f"versionName='{version}'" not in head:
        raise ReleaseError(f"В APK не то приложение или версия: {head}")
    if "application-debuggable" in badging:
        raise ReleaseError("APK отладочный, публиковать нельзя.")
    signer = run([build_tool("apksigner"), "verify", "--print-certs", apk])
    if "CN=FB2 Repair Studio" not in signer:
        raise ReleaseError(f"APK подписан не тем ключом:\n{signer}")
    with zipfile.ZipFile(apk) as z:
        names = z.namelist()
    if {n.split("/")[1] for n in names if n.startswith("lib/")} != {"arm64-v8a"}:
        raise ReleaseError("В APK должны быть библиотеки только для arm64-v8a.")
    leaked = [n for n in names if n.endswith((".jks", ".keystore", "keystore.properties", "local.properties"))]
    if leaked:
        raise ReleaseError(f"В APK попали лишние файлы: {leaked}")


def publish(apk: Path, sums: Path, version: str) -> None:
    tag = f"android-v{version}"
    dirty = run(["git", "status", "--porcelain", "--", "android", "studio_v2/app", "studio_v2/schemas"]).strip()
    if dirty:
        raise ReleaseError(f"Есть незакоммиченные изменения, релиз не совпадёт с исходниками:\n{dirty}")
    head = run(["git", "rev-parse", "HEAD"]).strip()
    if not run(["git", "branch", "-r", "--contains", head]).strip():
        raise ReleaseError("Последний коммит ещё не отправлен на GitHub.")
    if run(["git", "ls-remote", "--tags", "origin", tag]).strip():
        raise ReleaseError(f"Тег {tag} уже есть на GitHub. Поднимите номер версии.")
    # Предварительный релиз и --latest=false: иначе программа для Windows примет его за своё обновление.
    print(run(["gh", "release", "create", tag, apk, sums, "--repo", REPO, "--target", head, "--prerelease",
               "--latest=false", "--title", f"FB2 Repair Studio для Android {version} (бета)", "--notes-file", NOTES]).strip())


def main() -> int:
    parser = argparse.ArgumentParser(description="Сборка и выпуск бета-версии для Android.")
    parser.add_argument("--make-key", action="store_true", help="создать ключ подписи")
    parser.add_argument("--publish", action="store_true", help="после проверки выложить релиз на GitHub")
    args = parser.parse_args()
    try:
        if args.make_key:
            make_key()
            return 0
        version = app_version()
        apk = build(version)
        check(apk, version)
        digest = hashlib.sha256(apk.read_bytes()).hexdigest()
        sums = OUT / "sha256sums.txt"
        sums.write_text(f"{digest}  {apk.name}\n", encoding="ascii")
        print(f"Готово: {apk}\n{apk.stat().st_size / 1024 / 1024:.0f} МБ, SHA-256 {digest}")
        if args.publish:
            publish(apk, sums, version)
    except ReleaseError as e:
        print(f"Ошибка: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    raise SystemExit(main())
