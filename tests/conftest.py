"""
Общая конфигурация тестов: изолированная SQLite-база и детерминированный mock-режим LLM.
Тесты не должны изменять рабочую themis_data.db и не должны ходить во внешние API.
Переменные окружения выставляются до импорта backend.*, поэтому conftest грузится первым.
"""
import os
import shutil
import tempfile

_TMP_DIR = tempfile.mkdtemp(prefix="themis_tests_")
os.environ["THEMIS_DB_FILE"] = os.path.join(_TMP_DIR, "themis_test.db")
os.environ["LLM_MODE"] = "mock"
os.environ["TELEGRAM_BOT_TOKEN"] = "dev"
os.environ["GEMINI_API_KEY"] = ""
os.environ["INITIATIVE_BONUS"] = "0.0"
# Большинство тестов проверяют бизнес-логику без токенов; ролевой доступ — в test_access_control.py
os.environ["REQUIRE_AUTH"] = "false"
os.environ["PRELIMINARY_AUDIT"] = "true"


def pytest_sessionfinish(session, exitstatus):
    shutil.rmtree(_TMP_DIR, ignore_errors=True)
