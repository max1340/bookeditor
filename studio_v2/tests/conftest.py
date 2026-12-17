# -*- coding: utf-8 -*-
"""Тесты не ходят в интернет: веб-поиск авторов отключается переменной окружения."""

import os

os.environ.setdefault("FB2_STUDIO_NO_WEB", "1")
# Тесты ждут русские строки по умолчанию независимо от языка системы (раннер CI — английский).
os.environ.setdefault("FB2_STUDIO_UI_LANG", "ru")
# Фоновый аудит очереди не стреляет по таймеру в тестах, которые его не проверяют (test_metadata_batch_audit включает его сам).
os.environ.setdefault("FB2_STUDIO_NO_AUTO_AUDIT", "1")
