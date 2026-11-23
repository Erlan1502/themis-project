"""
config.py

Конфигурация Themis Project (v2.0) на базе Pydantic Settings.
Поддерживает чтение из переменных окружения и .env файла.
"""

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    APP_NAME: str = "Themis Project"
    VERSION: str = "2.0.0"

    # Режим работы LLM: "gemini" | "mock" | "local_qwen" | "cloud"
    LLM_MODE: str = "gemini"

    # Google Gemini API
    GEMINI_API_KEY: str = ""
    GEMINI_BASE_URL: str = "https://generativelanguage.googleapis.com/v1beta/openai/"
    GEMINI_MODEL: str = "gemini-2.5-flash"

    # Настройки окна доступа к сократическому боту (45 минут по регламенту)
    SCHEDULE_FORCE_OPEN: bool = True
    SCHEDULE_WINDOW_MINUTES: int = 45

    # Ролевая авторизация API (False — только для юнит-тестов и локальной отладки)
    REQUIRE_AUTH: bool = True

    # Настройки для подключения к реальным Qwen3.5 инстансам (vLLM / llama-server / OpenAI API)
    QWEN_BASE_URL: str = "http://localhost:8000/v1"
    QWEN_API_KEY: str = "empty"
    QWEN_DIALOG_MODEL: str = "Qwen/Qwen3.5-4B"
    QWEN_AUDIT_MODEL: str = "Qwen/Qwen3.5-27B"

    # Локальная модель (llama.cpp на CPU/iGPU): таймауты и компактность промптов
    LOCAL_DIALOG_TIMEOUT: int = 180
    LOCAL_AUDIT_TIMEOUT: int = 600
    TUTOR_GROUNDING_CHUNKS: int = 3
    TUTOR_GROUNDING_CHARS: int = 1500       # ~400 токенов RAG-контекста темы в стабильном префиксе
    TUTOR_MAX_TOKENS: int = 220
    # Сократический тьютор (подобрано замером на Qwen3.5-4B, см. docs/eval/)
    TUTOR_TEMPERATURE: float = 0.4          # было 0.7: при 0.7 вопросы чаще уплывали от ключевой темы
    TUTOR_EXEMPLAR: bool = True             # образцовый сократический ход в системном промпте
    # +1 фрагмент лекции по ответу студента (в конце последнего сообщения, префикс не ломает).
    # Выключено: +0.7 с на ход (эмбеддинг BGE-M3 на CPU), на лекции 9 после фильтра понятий не находит ни одного
    # подходящего слайда, а без фильтра приносил слайды про CNN / стоимость вычислений (см. docs/eval/).
    TUTOR_STUDENT_FRAGMENT: bool = False
    TUTOR_FRAGMENT_CHARS: int = 300
    TUTOR_SLIDE_CHARS: int = 500            # не больше стольких символов одного слайда в конспекте темы
    TUTOR_MIN_CONCEPT_HITS: int = 2         # слайд идёт в конспект, только если в нём >= N упоминаний целевых понятий
    TUTOR_REMINDER_FULL: bool = False       # True: в напоминании каждого хода полный текст ключевого вопроса (+~40 токенов)
    TUTOR_REPLY_CHECK: bool = True         # дешёвая проверка реплики: есть «?» и не длиннее TUTOR_MAX_SENTENCES
    TUTOR_MAX_SENTENCES: int = 4
    AUDIT_MAX_TOKENS: int = 700
    # Предварительный аудит на 3-м ответе (для дашборда до завершения диалога).
    # Для локальной модели на слабом железе выключите: он занимает единственный слот модели ~1 мин.
    PRELIMINARY_AUDIT: bool = True

    # Telegram Bot & TMA settings (Шаг 6)
    TELEGRAM_BOT_TOKEN: str = "dev"
    TELEGRAM_BOT_USERNAME: str = "ThemisExamBot"
    PUBLIC_URL: str = "http://localhost:8000"

    # Параметры ThemisMathEngine
    TARGET_TURNS: int = 3
    DENSITY_ALPHA: float = 3.5
    DENSITY_FLOOR: float = 0.75
    INITIATIVE_BONUS: float = 0.0          # v2.1: инициатива — флаг в карточке, а не баллы
    SIGMA_MIN: float = 4.0
    PRIOR_WEIGHT_N: int = 10
    USE_BAYESIAN_SHRINKAGE: bool = False
    # v2.1: «устойчивый потолок» — веса лучшей и второй по глубине реплики
    CEILING_WEIGHT_BEST: float = 0.75
    CEILING_WEIGHT_SECOND: float = 0.25
    CONCEPT_TARGET: int = 4                # Сколько подтверждённых концептов дают K_cov = 1.0
    MIN_COHORT_N: int = 8                  # Минимум завершённых сессий для z-зон

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore"
    )


settings = Settings()

