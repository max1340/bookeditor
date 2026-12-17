# -*- coding: utf-8 -*-
"""Тесты не ходят в интернет: веб-поиск авторов отключается переменной окружения."""

import os

os.environ.setdefault("FB2_STUDIO_NO_WEB", "1")
# Тесты ждут русские строки по умолчанию независимо от языка системы (раннер CI — английский).
os.environ.setdefault("FB2_STUDIO_UI_LANG", "ru")
