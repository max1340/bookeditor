# -*- coding: utf-8 -*-
"""Тесты не ходят в интернет: веб-поиск авторов отключается переменной окружения."""

import os
import shutil
import tempfile

import pytest

os.environ.setdefault("FB2_STUDIO_NO_WEB", "1")
# Тесты ждут русские строки по умолчанию независимо от языка системы (раннер CI — английский).
os.environ.setdefault("FB2_STUDIO_UI_LANG", "ru")
# Фоновый аудит очереди не стреляет по таймеру в тестах, которые его не проверяют (test_metadata_batch_audit включает его сам).
os.environ.setdefault("FB2_STUDIO_NO_AUTO_AUDIT", "1")


@pytest.fixture(scope="session", autouse=True)
def _isolated_user_dirs():
    """Тесты не трогают реальные %APPDATA%\\FB2RepairStudio и ~/Documents/FB2 Repair Library."""
    tmp = tempfile.mkdtemp(prefix="fb2_studio_tests_")
    names = ("APPDATA", "LOCALAPPDATA", "USERPROFILE", "HOME")
    saved = {name: os.environ.get(name) for name in names}
    for name in names:
        os.environ[name] = tmp
    try:
        yield
    finally:
        for name, value in saved.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value
        shutil.rmtree(tmp, ignore_errors=True)
