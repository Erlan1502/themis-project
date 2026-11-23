"""
Построение промпта сократического тьютора (v2.2, удержание ключевой темы).

Проверяется без живой модели:
- якорь занятия (ключевой вопрос + целевые понятия) есть в системном промпте;
- системный префикс не зависит от номера хода, ответа студента и истории (кэш префикса llama.cpp);
- подсказка стадии, напоминание темы и RAG-фрагмент — только в последнем пользовательском сообщении;
- дешёвая проверка реплики: перегенерация в нестриминговом пути, уточняющий вопрос в стриме.
"""
import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest

from backend.config import settings
from backend.llm_service import llm_service, STAGE_HINTS, STAGE_HINT_FREE, FINISH_NOTE
from backend.rag_service import rag_service

TOPIC = "week_09_deep_learning"
FIXED_CHUNKS = [
    {"id": "slide_1", "title": "Слайд про переобучение", "content": "Dropout снижает переобучение глубокой сети."},
    {"id": "slide_2", "title": "Слайд про стоимость", "content": "Нейросети требуют много вычислений и GPU."},
]


@pytest.fixture(autouse=True)
def offline_rag(monkeypatch):
    """RAG без ChromaDB/BGE-M3: фиксированный слайд, кэш конспекта сбрасывается."""
    monkeypatch.setattr(rag_service, "retrieve_chunks", lambda *a, **k: list(FIXED_CHUNKS))
    llm_service.reset_grounding_cache()
    yield
    llm_service.reset_grounding_cache()


def _history(n_turns):
    out = []
    for i in range(n_turns):
        out += [{"role": "user", "content": f"ответ студента {i + 1}"},
                {"role": "assistant", "content": f"вопрос тьютора {i + 1}?"}]
    return out


def test_anchor_in_system_prompt():
    messages = llm_service._build_tutor_messages(TOPIC, 1, "Нейроны опираются друг на друга.", [])
    system = messages[0]["content"]
    assert messages[0]["role"] == "system"
    assert "КЛЮЧЕВОЙ ВОПРОС УРОКА" in system
    assert "ко-адаптации" in system  # ключевой вопрос урока недели 9
    assert "ЦЕЛЕВЫЕ ПОНЯТИЯ" in system
    for concept in rag_service.get_key_concepts(TOPIC):
        assert concept in system
    assert "Привет" not in rag_service.get_key_question(TOPIC)
    # Курируемый фрагмент силлабуса про Dropout идёт в конспект, даже если слайды о другом
    assert "Dropout" in system and "Слайд про переобучение" in system
    # Слайд без целевых понятий (источник дрейфа «стоимость вычислений») в конспект не попадает
    assert "Слайд про стоимость" not in system


def test_system_prefix_independent_of_turn_and_answer():
    systems = set()
    for turn, student, hist in [
        (1, "Не знаю.", _history(0)),
        (2, "Dropout выключает нейроны навсегда.", _history(1)),
        (3, "Цена — более долгое обучение.", _history(2)),
        (5, "А как сеть отличает котиков от собак?", _history(4)),
    ]:
        msgs = llm_service._build_tutor_messages(TOPIC, turn, student, hist, student_fragment=f"фрагмент {turn}")
        systems.add(msgs[0]["content"])
        # История идёт как есть, между системным и последним сообщением
        assert msgs[1:-1] == hist
    assert len(systems) == 1


def test_stage_reminder_and_fragment_only_in_last_message():
    msgs = llm_service._build_tutor_messages(
        TOPIC, 3, "Цена — более долгое обучение.", _history(2), student_fragment="ФРАГМЕНТ-ПО-ОТВЕТУ"
    )
    system, last = msgs[0]["content"], msgs[-1]
    assert last["role"] == "user"
    assert last["content"].startswith("Цена — более долгое обучение.")
    assert STAGE_HINTS[3] in last["content"]
    assert "Тема диалога:" in last["content"]
    assert "ФРАГМЕНТ-ПО-ОТВЕТУ" in last["content"]
    for marker in (STAGE_HINTS[3], "Тема диалога:", "ФРАГМЕНТ-ПО-ОТВЕТУ", "ход 3"):
        assert marker not in system
    # Ход 3 удерживает тот же метод (без «переноса на новый случай»); фразу о минимуме добавляет код
    assert "перенес" not in STAGE_HINTS[3].lower() and "ТОГО ЖЕ" in STAGE_HINTS[3]
    assert "Завершить" in FINISH_NOTE
    assert llm_service._finish_note(settings.TARGET_TURNS, "Что будет при p = 0.95?") == FINISH_NOTE
    assert llm_service._finish_note(settings.TARGET_TURNS, "Можно завершить. Что будет при p = 0.95?") == ""
    assert llm_service._finish_note(settings.TARGET_TURNS + 1, "Что будет?") == ""
    # Ходы 4+ — свободная стадия
    free = llm_service._build_tutor_messages(TOPIC, 6, "ещё мысль", _history(5))
    assert STAGE_HINT_FREE in free[-1]["content"]


def test_key_concepts_filter_code_junk(monkeypatch):
    fake = {"glossary": ["array", "astype", "batch_size", "activation function", "activation functions",
                         "co-adaptation", "dropout", "regularization", "underfitting", "model capacity", "perceptron"]}
    monkeypatch.setattr(rag_service, "get_topic_data", lambda *a, **k: fake)
    concepts = rag_service.get_key_concepts("week_99_custom")
    assert "array" not in concepts and "astype" not in concepts and "batch_size" not in concepts
    assert concepts[0] == "activation function" and "activation functions" not in concepts
    assert 4 <= len(concepts) <= 6


def test_reply_cheap_check():
    assert llm_service._reply_needs_retry("Хорошая мысль. Без вопроса.")
    assert llm_service._reply_needs_retry("Раз. Два. Три. Четыре. Пять — а почему?")
    assert not llm_service._reply_needs_retry("Верно подмечено. Почему Dropout мешает ко-адаптации?")


def _with_client(client, coro_factory):
    original = (llm_service.client, llm_service.mode)
    try:
        llm_service.mode = "cloud"
        llm_service.reset_circuit()

        async def run():
            llm_service._client_loop = asyncio.get_running_loop()
            llm_service.client = client
            return await coro_factory()

        return asyncio.run(run())
    finally:
        llm_service.client, llm_service.mode = original
        llm_service.reset_circuit()


def _completion(text):
    resp = MagicMock()
    resp.choices = [MagicMock()]
    resp.choices[0].message.content = text
    return resp


def test_non_stream_regenerates_once_without_question(monkeypatch):
    monkeypatch.setattr(settings, "TUTOR_STUDENT_FRAGMENT", False)
    client = MagicMock()
    client.chat.completions.create = AsyncMock(side_effect=[
        _completion("Хорошо подмечено, нейроны действительно зависят друг от друга."),
        _completion("Хорошо подмечено. Как Dropout мешает нейрону полагаться на соседа?"),
    ])
    reply = _with_client(client, lambda: llm_service.generate_socratic_reply(TOPIC, 1, "Нейроны зависят.", []))
    assert reply.endswith("?")
    assert client.chat.completions.create.await_count == 2
    kwargs = client.chat.completions.create.await_args.kwargs
    assert kwargs["temperature"] == settings.TUTOR_TEMPERATURE


def test_stream_appends_question_instead_of_regenerating(monkeypatch):
    monkeypatch.setattr(settings, "TUTOR_STUDENT_FRAGMENT", False)

    async def stream(_text):
        for word in _text.split(" "):
            chunk = MagicMock()
            chunk.choices = [MagicMock()]
            chunk.choices[0].delta.content = word + " "
            yield chunk

    async def collect():
        return "".join([c async for c in llm_service.generate_socratic_reply_stream(TOPIC, 1, "Нейроны зависят.", [])])

    client = MagicMock()
    client.chat.completions.create = AsyncMock(return_value=stream("Нейроны действительно зависят друг от друга."))
    out = _with_client(client, collect)
    assert out.strip().endswith("?") and "ключевым вопросом урока" in out
    assert client.chat.completions.create.await_count == 1  # без двойного вывода

    client.chat.completions.create = AsyncMock(return_value=stream("Почему Dropout мешает ко-адаптации?"))
    out2 = _with_client(client, collect)
    assert "ключевым вопросом урока" not in out2
