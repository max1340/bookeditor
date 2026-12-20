# -*- coding: utf-8 -*-
"""Тесты не ходят в интернет: веб-поиск авторов отключается переменной окружения."""

import atexit
import os
import shutil
import tempfile

os.environ.setdefault("FB2_STUDIO_NO_WEB", "1")
# Тесты ждут русские строки по умолчанию независимо от языка системы (раннер CI — английский).
os.environ.setdefault("FB2_STUDIO_UI_LANG", "ru")
# Фоновый аудит очереди не стреляет по таймеру в тестах, которые его не проверяют (test_metadata_batch_audit включает его сам).
os.environ.setdefault("FB2_STUDIO_NO_AUTO_AUDIT", "1")

# Тесты не трогают реальные %APPDATA%\FB2RepairStudio и ~/Documents/FB2 Repair Library.
# Подмена идёт на уровне модуля, ДО импорта app.*: DEFAULT_SETTINGS_V2["library_dir"] вычисляется при импорте
# по профилю пользователя, и фикстура с подменой сработала бы слишком поздно.
_TMP_PROFILE = tempfile.mkdtemp(prefix="fb2_studio_tests_")
_SAVED_ENV = {name: os.environ.get(name) for name in ("APPDATA", "LOCALAPPDATA", "USERPROFILE", "HOME")}
for _name in _SAVED_ENV:
    os.environ[_name] = _TMP_PROFILE


def _restore_profile() -> None:
    for name, value in _SAVED_ENV.items():
        if value is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = value
    shutil.rmtree(_TMP_PROFILE, ignore_errors=True)


atexit.register(_restore_profile)
