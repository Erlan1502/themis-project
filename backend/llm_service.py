"""
llm_service.py

Сервис интеграции с языковыми моделями:
- Google Gemini API (LLM_MODE="gemini") через официальный OpenAI-совместимый эндпоинт;
- локальная Qwen3.5-4B через llama.cpp / vLLM (LLM_MODE="local_qwen") или иной OpenAI-совместимый провайдер ("cloud");
- детерминированный mock (LLM_MODE="mock") для автономной демонстрации.

v2.1:
- Промпт тьютора строится со стабильным префиксом (правила + RAG-контекст темы, кешируемый на тему):
  llama.cpp переиспользует KV-кэш префикса, и на CPU/iGPU каждый ход обрабатывает только новые токены.
- Тьютор знает стадию диалога (явление → механизмы → границы → углубление) и после минимума
  предлагает завершить диалог, не обрывая его.
- Аудит SOLO: явная рубрика уровней, компактный JSON, проверка числа оценённых ответов, повтор при сбое.
  Цитаты — дословные реплики студента (детерминированно, без генерации моделью).
- Тихая подмена результата при сбое убрана: fallback помечается source="mock" и виден в карточке как DEMO.

v2.2 (удержание темы, подобрано замером на Qwen3.5-4B — scripts/eval_tutor_prompt.py, docs/eval/):
- Якорь занятия в системном промпте: ключевой вопрос урока + 4–6 целевых понятий, правило «не открывать
  соседние темы, мягко возвращать», образцовый ход. Конспект темы ищется по ключевому вопросу.
- Подсказки стадий удерживают одно явление: механизм → цена → граница параметра → контрпример.
- Всё переменное (напоминание темы, стадия, фрагмент лекции по ответу студента) — только в последнем
  сообщении: системный префикс стабилен для темы, KV-кэш llama.cpp переиспользуется.
- Дешёвая проверка реплики: без «?» или длиннее 4 предложений — одна перегенерация (нестриминговый путь);
  в стриме — дописывается короткий уточняющий вопрос.
"""

from typing import List, Dict, Any, Optional, AsyncIterator, Tuple
import json
import re
import asyncio
import logging
import time
from openai import AsyncOpenAI

from backend.config import settings
from backend.models_schemas import (
    TurnSOLOProbabilities,
    AuditExtractionResult,
)
from backend.rag_service import rag_service
from backend.database import resolve_topic_id, get_course

logger = logging.getLogger("themis.llm")

AUDIT_PROMPT_VERSION = "solo-rubric-v2.1"

# Стадии сократического диалога: подсказка тьютору на текущий ход.
# v2.2: все стадии удерживают ОДНО явление урока. Прежняя формулировка хода 3 («перенеси идею на новый случай»)
# уводила модель в соседние темы (например, L1-регуляризацию), «новый аспект темы» на ходах 4+ — туда же.
STAGE_HINTS = {
    1: "МЕХАНИЗМ: отметь одну мысль студента и спроси, как и почему работает механизм явления из темы.",
    2: "ЦЕНА: спроси, чем мы платим за ТОТ ЖЕ метод из темы и что теряем. Другие методы не предлагай.",
    3: ("ГРАНИЦА: спроси, что сломается у ТОГО ЖЕ метода при крайнем значении его параметра "
        "(слишком большом или слишком маленьком). Другие методы не предлагай."),
}
# Фразу о минимуме добавляет код, а не модель: в замере с инструкцией в подсказке стадии
# Qwen3.5-4B выполняла её в 0–50% случаев (docs/eval/).
FINISH_NOTE = "Обязательный минимум выполнен — можешь нажать «Завершить» или продолжить."
STAGE_HINT_FREE = ("ПРОВЕРКА: предложи новый контрпример или мысленный эксперимент для ТОГО ЖЕ явления из темы; "
                   "не повторяй прежние вопросы.")

# Образцовый сократический ход — из другой темы курса, чтобы модель взяла форму, а не содержание
TUTOR_EXEMPLAR = (
    "ОБРАЗЕЦ ХОДА (из другой темы, только для формы):\n"
    "Студент: «StandardScaler просто приводит признаки к одному масштабу.»\n"
    "Тьютор: «Да, он вычитает среднее и делит на стандартное отклонение. А откуда возьмутся это среднее и отклонение, "
    "если обучить scaler на всём датасете ещё до разбиения на train и test?»"
)

SOLO_RUBRIC = (
    "Уровни понимания (оценивай КАЖДЫЙ ответ студента отдельно, ответы тьютора не оцениваются):\n"
    "- Уровень 1 «Факты»: называет термины, определения или пересказывает без объяснения причин.\n"
    "- Уровень 2 «Механизмы»: объясняет, как и почему это работает; причинно связывает два и более понятия.\n"
    "- Уровень 3 «Границы и синтез»: анализирует компромиссы и границы применимости, переносит идею на новый случай, "
    "формулирует гипотезу или исследовательский вопрос.\n"
    "Короткие ответы без содержания («спасибо», «не знаю», «ок») — уровень 1 с вероятностью ~1.0.\n"
    "Для каждого ответа дай вероятности [p1, p2, p3] (сумма = 1)."
)

SOLO_EXAMPLES = (
    "Примеры оценок отдельных ответов (из другой темы):\n"
    "«Градиентный спуск — это метод оптимизации.» -> [0.9, 0.1, 0.0]\n"
    "«Шаг обучения слишком большой, поэтому мы перескакиваем минимум и loss начинает расти.» -> [0.1, 0.8, 0.1]\n"
    "«Adam быстрее сходится, но на малых данных хуже обобщает, чем SGD; я бы проверил это на кривых валидации.» -> [0.0, 0.25, 0.75]"
)


class LLMService:
    def __init__(self):
        self.mode = settings.LLM_MODE
        self.client: Optional[AsyncOpenAI] = None
        self._client_loop = None
        self._circuit_breaker_until: float = 0.0
        self._topic_grounding_cache: Dict[str, str] = {}
        # Имена моделей определены всегда, даже если клиент ещё не инициализирован (mock-режим)
        self.dialog_model = settings.GEMINI_MODEL if self.mode == "gemini" else settings.QWEN_DIALOG_MODEL
        self.audit_model = settings.GEMINI_MODEL if self.mode == "gemini" else settings.QWEN_AUDIT_MODEL
        self._init_client()

    # -----------------------------------------------------------------
    # Инфраструктура
    # -----------------------------------------------------------------
    @property
    def is_local(self) -> bool:
        return self.mode == "local_qwen"

    def _timeouts(self) -> Tuple[float, float]:
        """(диалог, аудит). Локальная модель на CPU/iGPU требует существенно больших таймаутов."""
        if self.is_local:
            return (float(settings.LOCAL_DIALOG_TIMEOUT), float(settings.LOCAL_AUDIT_TIMEOUT))
        return (15.0, 30.0)

    def is_circuit_open(self) -> bool:
        """Проверяет, активен ли предохранитель (Circuit Breaker) после сбоя API."""
        return time.time() < self._circuit_breaker_until

    def trip_circuit(self, duration: float = 60.0):
        """Активирует Circuit Breaker на duration секунд."""
        self._circuit_breaker_until = time.time() + duration
        logger.warning(f"Circuit breaker tripped for {duration} seconds (until {self._circuit_breaker_until})")

    def reset_circuit(self):
        """Сбрасывает Circuit Breaker."""
        self._circuit_breaker_until = 0.0

    def _resolve_course_name(self, topic_id: str, course_name: Optional[str] = None) -> str:
        """Определяет актуальное название курса для системного промпта."""
        if course_name:
            return course_name
        try:
            topic_data = rag_service.get_topic_data(topic_id)
            course_id = topic_data.get("course_id") if topic_data else "prog_ai_2026"
            c_info = get_course(course_id or "prog_ai_2026")
            if c_info and c_info.get("title"):
                return c_info["title"]
        except Exception:
            pass
        return "Программирование для ИИ"

    def _init_client(self):
        dialog_timeout, _ = self._timeouts()
        if self.mode == "gemini":
            key = settings.GEMINI_API_KEY.strip() if settings.GEMINI_API_KEY else ""
            if key and key != "YOUR_GEMINI_API_KEY_HERE":
                try:
                    self.client = AsyncOpenAI(base_url=settings.GEMINI_BASE_URL, api_key=key,
                                              timeout=dialog_timeout, max_retries=0)
                    self.dialog_model = settings.GEMINI_MODEL
                    self.audit_model = settings.GEMINI_MODEL
                    logger.info(f"Initialized Google Gemini LLM client with model: {self.dialog_model}")
                except Exception as e:
                    logger.warning(f"Failed to initialize Gemini client: {e}. Falling back to mock mode.")
                    self.client = None
            else:
                logger.info("GEMINI_API_KEY is not set or placeholder. Running in deterministic mock mode.")
                self.client = None
        elif self.mode in ("local_qwen", "cloud"):
            try:
                self.client = AsyncOpenAI(base_url=settings.QWEN_BASE_URL, api_key=settings.QWEN_API_KEY,
                                          timeout=dialog_timeout, max_retries=0)
                self.dialog_model = settings.QWEN_DIALOG_MODEL
                self.audit_model = settings.QWEN_AUDIT_MODEL
            except Exception as e:
                logger.warning(f"Failed to initialize Qwen client: {e}. Falling back to mock.")
                self.client = None
        else:
            self.client = None

    def get_client(self) -> Optional[AsyncOpenAI]:
        if self.mode == "mock":
            return None
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None
        if self._client_loop != loop or self.client is None:
            self._init_client()
            self._client_loop = loop
        return self.client

    # -----------------------------------------------------------------
    # Промпт тьютора
    # -----------------------------------------------------------------
    @staticmethod
    def _clean(text: str) -> str:
        return re.sub(r"\s+", " ", text or "").strip()

    def _anchor(self, topic_id: str) -> Tuple[str, List[str]]:
        """Якорь занятия: ключевой вопрос урока и 4–6 целевых понятий."""
        resolved = resolve_topic_id(topic_id)
        return rag_service.get_key_question(resolved), rag_service.get_key_concepts(resolved)

    def _concept_regex(self, topic_id: str) -> Optional["re.Pattern"]:
        """
        Основы главных терминов из целевых понятий («ко-адаптация (co-adaptation)» -> ко-адапт|co-adapt).
        Берётся первое слово каждого термина (до «:», через « и », скобки — отдельный термин).
        """
        _, concepts = self._anchor(topic_id)
        stems = set()
        for concept in concepts:
            head = concept.split(":")[0]
            for seg in re.split(r"\(|\)|\s+и\s+|;|,", head):
                words = re.findall(r"[\w-]+", seg.lower().replace("ё", "е"))
                if words and len(words[0]) >= 4:
                    w = words[0]
                    stems.add(re.escape(w[: max(4, len(w) - 3)]))
        return re.compile("|".join(sorted(stems)), re.IGNORECASE) if stems else None

    def _concept_hits(self, topic_id: str, text: str) -> int:
        rx = self._concept_regex(topic_id)
        if rx is None:
            return 1
        body = re.split(r"Ключевые концепты:", text)[0]  # подвал слайда с автотегами не считаем
        return len(rx.findall(body.replace("ё", "е").replace("Ё", "Е")))

    def _topic_grounding(self, topic_id: str) -> str:
        """
        RAG-контекст темы, фиксированный на всю тему (а не на каждую реплику):
        одинаковый префикс промпта позволяет llama.cpp переиспользовать KV-кэш между ходами и студентами.
        v2.2: запрос — ключевой вопрос урока + целевые понятия (а не название недели, которое приносило
        слайды про перцептрон), первым идёт курируемый фрагмент силлабуса по ключевому вопросу.
        """
        resolved = resolve_topic_id(topic_id)
        if resolved in self._topic_grounding_cache:
            return self._topic_grounding_cache[resolved]
        key_question, concepts = self._anchor(resolved)
        query = " ".join([key_question] + concepts)
        chunks: List[Dict[str, Any]] = list(rag_service.get_anchor_notes(resolved, query))
        try:
            slides = rag_service.retrieve_chunks(query, resolved, top_k=settings.TUTOR_GROUNDING_CHUNKS * 4)
            # Только слайды, в показываемой части которых реально есть целевые понятия (>= 2 упоминаний):
            # иначе в конспект попадали «функции потерь», «нейросети требуют много вычислений» и пример CNN,
            # и тьютор спрашивал о них.
            relevant = []
            for s in slides:
                piece = self._clean(s.get("content", ""))[: settings.TUTOR_SLIDE_CHARS]
                if self._concept_hits(resolved, piece) >= settings.TUTOR_MIN_CONCEPT_HITS:
                    relevant.append({**s, "content": piece})
            chunks += relevant[: settings.TUTOR_GROUNDING_CHUNKS]
        except Exception as e:
            logger.warning(f"RAG grounding failed for {resolved}: {e}")
        budget = settings.TUTOR_GROUNDING_CHARS
        parts: List[str] = []
        seen = set()
        for c in chunks:
            text = self._clean(c.get("content", ""))
            if not text or budget <= 0 or text[:80] in seen:
                continue
            seen.add(text[:80])
            piece = text[: min(len(text), budget)]
            parts.append(f"[{c.get('title', 'Лекция')}]: {piece}")
            budget -= len(piece)
        grounding = "\n".join(parts) or "(материалы лекции не найдены — опирайся на ключевой вопрос урока)"
        self._topic_grounding_cache[resolved] = grounding
        return grounding

    def reset_grounding_cache(self):
        self._topic_grounding_cache.clear()

    async def _student_fragment(self, topic_id: str, student_message: str) -> str:
        """
        Один фрагмент лекции по последнему ответу студента (смещённый к понятиям урока, чтобы ответ «про CNN»
        не притягивал слайды про CNN). Идёт в КОНЕЦ последнего сообщения — префикс и KV-кэш не страдают.
        """
        if not settings.TUTOR_STUDENT_FRAGMENT or len(student_message.split()) < 4:
            return ""
        resolved = resolve_topic_id(topic_id)
        _, concepts = self._anchor(resolved)
        query = f"{student_message} {' '.join(concepts[:3])}"
        try:
            chunks = await rag_service.retrieve_chunks_async(query, resolved, top_k=3)
        except Exception as e:
            logger.warning(f"RAG fragment failed for {resolved}: {e}")
            return ""
        grounding = self._topic_grounding(resolved)
        for c in chunks:
            piece = self._clean(c.get("content", ""))[: settings.TUTOR_FRAGMENT_CHARS]
            # Понятия должны быть в той части, которую увидит модель: иначе «Dropout» в коде в конце слайда
            # протаскивал в промпт начало слайда про CNN или стоимость вычислений.
            if (piece and piece[:80] not in grounding
                    and self._concept_hits(resolved, piece) >= settings.TUTOR_MIN_CONCEPT_HITS):
                return piece
        return ""

    def _tutor_system_prompt(self, topic_id: str, course_name: Optional[str] = None) -> str:
        """Системный промпт тьютора. Зависит ТОЛЬКО от темы (и курса): это кешируемый префикс llama.cpp."""
        resolved = resolve_topic_id(topic_id)
        topic = rag_service.get_topic_data(resolved) or {}
        topic_title = topic.get("title", resolved)
        effective_course = self._resolve_course_name(resolved, course_name)
        key_question, concepts = self._anchor(resolved)
        concepts_line = "; ".join(concepts) if concepts else topic_title
        exemplar = f"{TUTOR_EXEMPLAR}\n" if settings.TUTOR_EXEMPLAR else ""
        return (
            f"Ты — сократический тьютор Themis Project, курс «{effective_course}», тема «{topic_title}».\n"
            f"КЛЮЧЕВОЙ ВОПРОС УРОКА: «{key_question}»\n"
            f"ЦЕЛЕВЫЕ ПОНЯТИЯ: {concepts_line}.\n"
            "Правила:\n"
            "1. Цель всего диалога — чтобы студент САМ ответил на ключевой вопрос урока. Каждый твой вопрос "
            "приближает его к этому ответу и касается целевых понятий.\n"
            "2. Соседние темы курса (другие архитектуры и методы, оптимизаторы, скорость и стоимость вычислений, "
            "примеры из других задач) не открывай. Если студент уходит в сторону — одной фразой признай его мысль "
            "и вопросом верни к ключевому вопросу.\n"
            "3. Не давай готовых ответов и не пересказывай лекцию. Задавай ровно ОДИН вопрос; реплика заканчивается знаком «?».\n"
            "4. Отвечай по-русски, доброжелательно, 2–3 коротких предложения, без списков и заголовков.\n"
            "5. Если студент ошибается — мягко укажи, где ошибка, и спроси так, чтобы он нашёл её сам. "
            "Если студент не знает — дай маленькую зацепку из конспекта и задай вопрос попроще по той же теме.\n"
            "6. Не оценивай студента, не упоминай аудит и служебные пометки.\n"
            f"{exemplar}"
            f"КОНСПЕКТ ЛЕКЦИИ:\n{self._topic_grounding(resolved)}"
        )

    def _turn_reminder(self, topic_id: str) -> str:
        key_question, concepts = self._anchor(topic_id)
        core = ", ".join(c.split(" (")[0].split(":")[0] for c in concepts[:4])
        if settings.TUTOR_REMINDER_FULL or not core:
            return f"Тема диалога: {key_question}" + (f" (понятия: {core})" if core else "")
        # Компактно: сам ключевой вопрос уже в системном промпте, здесь — только понятия (~20 токенов вместо ~60)
        return f"Тема диалога: {core} (ключевой вопрос урока)."

    def _build_tutor_messages(
        self,
        topic_id: str,
        turn_number: int,
        student_message: str,
        history: List[Dict[str, str]],
        course_name: Optional[str] = None,
        student_fragment: Optional[str] = None,
    ) -> List[Dict[str, str]]:
        """
        [system: правила + якорь + образец + конспект темы]  — стабилен для темы (KV-кэш llama.cpp)
        [история диалога]                                     — сырые реплики, совпадает между ходами
        [user: ответ студента + служебный блок]               — всё, что меняется от хода к ходу:
              напоминание темы, подсказка стадии, фрагмент лекции по ответу студента.
        """
        resolved = resolve_topic_id(topic_id)
        messages = [{"role": "system", "content": self._tutor_system_prompt(resolved, course_name)}]
        messages.extend(history)
        stage = STAGE_HINTS.get(turn_number, STAGE_HINT_FREE)
        service = [
            f"[Служебно, ход {turn_number}, не цитировать] {self._turn_reminder(resolved)}",
            f"Стадия — {stage}",
        ]
        if student_fragment:
            service.append(f"Фрагмент лекции по ответу студента: {student_fragment}")
        service.append("2–3 предложения, в конце один вопрос.")
        messages.append({"role": "user", "content": f"{student_message}\n\n" + "\n".join(service)})
        return messages

    # -----------------------------------------------------------------
    # Дешёвая проверка реплики тьютора
    # -----------------------------------------------------------------
    @staticmethod
    def _count_sentences(text: str) -> int:
        parts = re.split(r"(?<=[.!?…])\s+", (text or "").strip())
        return len([p for p in parts if len(re.findall(r"\w", p)) >= 2])

    def _reply_needs_retry(self, text: str) -> bool:
        """Нет вопроса или реплика длиннее TUTOR_MAX_SENTENCES предложений."""
        return "?" not in (text or "") or self._count_sentences(text) > settings.TUTOR_MAX_SENTENCES

    @staticmethod
    def _finish_note(turn_number: int, reply_so_far: str) -> str:
        """Фраза «минимум выполнен» на ходе TARGET_TURNS, если модель не сказала этого сама."""
        if turn_number == settings.TARGET_TURNS and "заверш" not in (reply_so_far or "").lower():
            return FINISH_NOTE
        return ""

    def _fallback_question(self, topic_id: str) -> str:
        """Уточняющий вопрос, который дописывается к стриму, если модель забыла спросить."""
        key_question, _ = self._anchor(topic_id)
        q = key_question.rstrip("?").strip()
        return f"Как это связано с ключевым вопросом урока: {q[:1].lower() + q[1:]}?"

    async def generate_socratic_reply(
        self,
        topic_id: str,
        turn_number: int,
        student_message: str,
        history: List[Dict[str, str]],
        course_name: Optional[str] = None,
    ) -> str:
        """Генерация сократической реплики (Слой 2)."""
        client = self.get_client()
        if self.mode == "mock" or client is None or self.is_circuit_open():
            if self.is_circuit_open():
                logger.warning("Circuit breaker active, using fallback")
            return self._mock_socratic_reply(topic_id, turn_number, student_message)

        try:
            fragment = await self._student_fragment(topic_id, student_message)
            messages = self._build_tutor_messages(topic_id, turn_number, student_message, history, course_name,
                                                  student_fragment=fragment)
            dialog_timeout, _ = self._timeouts()

            async def _once() -> str:
                resp = await client.chat.completions.create(
                    model=self.dialog_model,
                    messages=messages,
                    temperature=settings.TUTOR_TEMPERATURE,
                    max_tokens=settings.TUTOR_MAX_TOKENS,
                    timeout=dialog_timeout,
                )
                return (resp.choices[0].message.content or "").strip()

            reply = await _once()
            # Дешёвая проверка: без вопроса или слишком длинно -> одна перегенерация (префикс уже в KV-кэше,
            # повтор стоит только генерации). Берём лучший из двух вариантов.
            if settings.TUTOR_REPLY_CHECK and self._reply_needs_retry(reply):
                logger.info("Tutor reply failed cheap check (no '?' or too long); regenerating once.")
                retry = await _once()
                if not self._reply_needs_retry(retry) or ("?" in retry and "?" not in reply):
                    reply = retry
            if settings.TUTOR_REPLY_CHECK and "?" not in reply:
                reply = f"{reply} {self._fallback_question(topic_id)}".strip()
            note = self._finish_note(turn_number, reply)
            return f"{reply} {note}".strip() if note else reply
        except Exception as e:
            self.trip_circuit(60.0)
            logger.error(f"Error calling live LLM dialog service: {e}. Circuit breaker tripped. Falling back to mock.")
            return self._mock_socratic_reply(topic_id, turn_number, student_message)

    async def generate_socratic_reply_stream(
        self,
        topic_id: str,
        turn_number: int,
        student_message: str,
        history: List[Dict[str, str]],
        course_name: Optional[str] = None,
    ) -> AsyncIterator[str]:
        """
        Потоковая генерация сократической реплики (Слой 2).
        Поддерживает SSE-стриминг токенов (stream=True) и потоковый mock.
        """
        client = self.get_client()
        if self.mode == "mock" or client is None or self.is_circuit_open():
            if self.is_circuit_open():
                logger.warning("Circuit breaker active, using fallback")
            async for chunk in self._mock_socratic_reply_stream(topic_id, turn_number, student_message):
                yield chunk
            return

        yielded_chars: int = 0
        yielded_parts: List[str] = []
        try:
            fragment = await self._student_fragment(topic_id, student_message)
            messages = self._build_tutor_messages(topic_id, turn_number, student_message, history, course_name,
                                                  student_fragment=fragment)
            dialog_timeout, _ = self._timeouts()
            response_stream = await client.chat.completions.create(
                model=self.dialog_model,
                messages=messages,
                temperature=settings.TUTOR_TEMPERATURE,
                max_tokens=settings.TUTOR_MAX_TOKENS,
                stream=True,
                timeout=dialog_timeout,
            )
            async for chunk in response_stream:
                if chunk.choices and chunk.choices[0].delta:
                    delta = chunk.choices[0].delta.content
                    if delta:
                        yielded_chars += len(delta)
                        yielded_parts.append(delta)
                        yield delta
            # Стрим уже показан студенту, перегенерация дала бы двойной вывод. Поэтому проверка — после генерации:
            # если вопроса нет, дописываем короткий уточняющий вопрос к ключевой теме. Длину стрима не правим.
            if settings.TUTOR_REPLY_CHECK and yielded_chars and "?" not in "".join(yielded_parts):
                logger.info("Streamed tutor reply has no question; appending clarifying question.")
                yield " " + self._fallback_question(topic_id)
            note = self._finish_note(turn_number, "".join(yielded_parts)) if yielded_chars else ""
            if note:
                yield " " + note
        except Exception as e:
            self.trip_circuit(60.0)
            logger.error(f"Error calling live LLM dialog stream service: {e}. Circuit breaker tripped.")
            if yielded_chars == 0:
                logger.info("No tokens yielded yet, falling back to mock stream.")
                async for chunk in self._mock_socratic_reply_stream(topic_id, turn_number, student_message):
                    yield chunk
            else:
                logger.warning(f"Stream interrupted after {yielded_chars} chars. Appending break marker.")
                yield " ... [связь прервана]"

    # -----------------------------------------------------------------
    # Аудит SOLO (Слой 3A)
    # -----------------------------------------------------------------
    def _build_audit_messages(self, topic_id: str, dialog_turns: List[Dict[str, str]], course_name: Optional[str]) -> List[Dict[str, str]]:
        glossary = rag_service.get_glossary(topic_id)
        effective_course = self._resolve_course_name(topic_id, course_name)
        turns_text = "\n".join(
            f"Ответ {i + 1} (студент): {t.get('student', '')}\nВопрос тьютора после него: {t.get('system', '')}"
            for i, t in enumerate(dialog_turns)
        )
        n = len(dialog_turns)
        system_prompt = (
            f"Ты — эксперт по оценке понимания студентов, курс «{effective_course}». "
            "Оцени диалог по таксономии SOLO строго по рубрике.\n"
            f"{SOLO_RUBRIC}\n{SOLO_EXAMPLES}\n"
            "Верни ТОЛЬКО JSON без пояснений вида:\n"
            '{"on_topic": true, "turns": [{"n": 1, "p": [p1, p2, p3]}], '
            '"concepts": ["термин из глоссария, который студент сам употребил по смыслу верно"], '
            '"initiative": false, "justification": "1-2 предложения для преподавателя"}\n'
            f"В массиве turns должно быть ровно {n} элементов (n от 1 до {n}).\n"
            "initiative = true, только если студент САМ поставил исследовательский вопрос или гипотезу.\n"
            "on_topic = false, если ответы не относятся к теме или являются спамом.\n"
            f"ГЛОССАРИЙ ТЕМЫ: {', '.join(glossary[:60])}"
        )
        return [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": f"ДИАЛОГ ({n} ответов студента):\n{turns_text}"},
        ]

    @staticmethod
    def _parse_audit_json(content: str, n_turns: int) -> Dict[str, Any]:
        content = content.strip()
        if content.startswith("```"):
            content = re.sub(r"^```(?:json)?\s*", "", content)
            content = re.sub(r"\s*```$", "", content)
        match = re.search(r"\{.*\}", content, re.DOTALL)
        data = json.loads(match.group(0) if match else content)

        raw_turns = data.get("turns") or data.get("turns_probabilities") or []
        turns: List[TurnSOLOProbabilities] = []
        for idx, t in enumerate(raw_turns):
            try:
                n = int(t.get("n", t.get("turn_number", idx + 1)))
                p = t.get("p") or [t.get("p1", 0), t.get("p2", 0), t.get("p3", 0)]
                p = [max(0.0, float(x)) for x in p][:3]
                if len(p) != 3 or sum(p) <= 0 or not (1 <= n <= n_turns):
                    continue
                total = sum(p)
                turns.append(TurnSOLOProbabilities(turn_number=n, p1=p[0] / total, p2=p[1] / total, p3=p[2] / total))
            except Exception:
                continue
        # Одна оценка на ход (последняя побеждает)
        by_turn = {t.turn_number: t for t in turns}
        return {
            "on_topic": bool(data.get("on_topic", True)),
            "turns": [by_turn[k] for k in sorted(by_turn)],
            "concepts": [str(c) for c in (data.get("concepts") or data.get("mastered_concepts") or []) if c],
            "initiative": bool(data.get("initiative", data.get("socratic_initiative", False))),
            "justification": str(data.get("justification") or data.get("pedagogical_justification") or ""),
        }

    async def extract_audit_evidence(
        self,
        topic_id: str,
        dialog_turns: List[Dict[str, str]],
        course_name: Optional[str] = None,
    ) -> AuditExtractionResult:
        """Извлечение доказательств аудита (Слой 3A): рубрика SOLO, проверка полноты, повтор при сбое."""
        client = self.get_client()
        if self.mode == "mock" or client is None or self.is_circuit_open():
            if self.is_circuit_open():
                logger.warning("Circuit breaker active, using fallback")
            return self._mock_audit_extraction(topic_id, dialog_turns)

        n_turns = len(dialog_turns)
        _, audit_timeout = self._timeouts()
        messages = self._build_audit_messages(topic_id, dialog_turns, course_name)
        parsed: Optional[Dict[str, Any]] = None
        last_error: Optional[Exception] = None

        for attempt in range(2):
            try:
                resp = await client.chat.completions.create(
                    model=self.audit_model,
                    messages=messages,
                    response_format={"type": "json_object"},
                    temperature=0.0,
                    max_tokens=settings.AUDIT_MAX_TOKENS,
                    timeout=audit_timeout,
                )
                candidate = self._parse_audit_json(resp.choices[0].message.content or "", n_turns)
                if parsed is None or len(candidate["turns"]) > len(parsed["turns"]):
                    parsed = candidate
                if len(candidate["turns"]) == n_turns:
                    break
                logger.warning(f"Audit returned {len(candidate['turns'])}/{n_turns} turns (attempt {attempt + 1}); retrying.")
            except Exception as e:
                last_error = e
                logger.warning(f"Audit extraction attempt {attempt + 1} failed: {e}")

        if parsed is None or not parsed["turns"]:
            self.trip_circuit(60.0)
            logger.error(f"Live audit extraction failed ({last_error}). Using heuristic fallback marked as mock.")
            return self._mock_audit_extraction(topic_id, dialog_turns)

        from backend.similarity_service import similarity_service
        glossary = rag_service.get_glossary(topic_id)
        full_student_text = " ".join(t.get("student", "") for t in dialog_turns)

        # Концепты нормализуются к терминам глоссария: «ко-адаптация» и «co-adaptation» — один концепт
        verified: List[str] = []
        for c in parsed["concepts"]:
            if not similarity_service.match_concept(c, full_student_text):
                continue
            term = next((g for g in glossary if similarity_service.match_concept(g, c) or similarity_service.match_concept(c, g)), None)
            if term and term not in verified:
                verified.append(term)

        return AuditExtractionResult(
            on_topic=parsed["on_topic"],
            # Цитаты — дословные ответы студента: модель не может «досочинить» доказательства
            student_quotes=[t.get("student", "") for t in dialog_turns if t.get("student")],
            mastered_concepts=verified[:8],
            socratic_initiative=parsed["initiative"],
            pedagogical_justification=parsed["justification"] or "Оценка по рубрике SOLO.",
            turns_probabilities=parsed["turns"],
            source="llm",
            model=self.audit_model,
            prompt_version=AUDIT_PROMPT_VERSION,
        )

    # -----------------------------------------------------------------
    # ДЕТЕРМИНИРОВАННЫЙ MOCK (демо без модели и fallback при сбое)
    # -----------------------------------------------------------------
    def _mock_socratic_reply(self, topic_id: str, turn_number: int, student_message: str) -> str:
        resolved = resolve_topic_id(topic_id)
        if resolved in ("week_09_deep_learning", "topic_05_regularization") or "topic_05" in topic_id:
            canonical = {
                1: ("Отлично подмечено! Ты верно связал ко-адаптацию весов с переобучением. "
                    "А как именно механизм Dropout разрушает эту нежелательную взаимозависимость между нейронами на уровне градиентов?"),
                2: ("Именно так! Случайное зануление заставляет нейроны обучаться устойчивым признакам без опоры на соседей. "
                    "А теперь подумай: есть ли экстремальный предел у этой техники? "
                    "Что произойдет, если мы выкрутим регуляризацию на максимум, например, выключим 80% нейронов?"),
                3: ("Отличная постановка проблемы! Ты затронул фундаментальный компромисс между регуляризацией "
                    "и эффективной емкостью (capacity) сети при p=0.8. Как этот порог зависит от ширины скрытого слоя? "
                    "Обязательный минимум выполнен — можешь завершить диалог или продолжить."),
            }
            if turn_number in canonical:
                return canonical[turn_number]

        topic_info = rag_service.get_topic_data(resolved)
        topic_title = topic_info["title"] if topic_info else "данной теме"
        if turn_number == 1:
            return (f"Интересная мысль по теме «{topic_title}»! "
                    "А какой механизм лежит в основе этого явления? Попробуй объяснить причинно-следственную связь.")
        if turn_number == 2:
            return ("Хорошее углубление в механизмы! Теперь давай посмотрим на цену этого подхода: "
                    "что мы теряем, когда его применяем, и чем за это платим?")
        if turn_number == 3:
            return ("Сильный ход мысли. Обязательный минимум выполнен: можешь завершить диалог или продолжить. "
                    "А что сломается, если довести главный параметр этого подхода до крайнего значения?")
        follow_ups = [
            "Какой контрпример мог бы опровергнуть твоё рассуждение?",
            "Как бы ты экспериментально проверил эту гипотезу на реальных данных?",
            "Представь мысленный эксперимент: что изменится, если убрать этот механизм совсем?",
            "При каком условии твоё объяснение перестало бы быть верным?",
            "Что из сказанного ты считаешь самым спорным и почему?",
        ]
        return follow_ups[(turn_number - 4) % len(follow_ups)]

    async def _mock_socratic_reply_stream(
        self,
        topic_id: str,
        turn_number: int,
        student_message: str
    ) -> AsyncIterator[str]:
        """Потоковая выдача детерминированного сократического ответа частями."""
        reply = self._mock_socratic_reply(topic_id, turn_number, student_message)
        words = reply.split(" ")
        for i, word in enumerate(words):
            chunk = word if i == 0 else " " + word
            yield chunk
            await asyncio.sleep(0.01)

    @staticmethod
    def _heuristic_turn_probabilities(text: str, n_concepts: int) -> Tuple[float, float, float]:
        """
        Грубая детерминированная оценка уровня одного ответа (только для mock/fallback, помечается DEMO):
        маркеры причинности -> уровень 2, маркеры границ/компромиссов/гипотез -> уровень 3.
        """
        low = text.lower()
        words = len(text.split())
        causal = sum(low.count(m) for m in ("потому что", "поэтому", "так как", "из-за", "приводит", "заставляет", "because"))
        boundary = sum(low.count(m) for m in ("если", "компромисс", "границ", "предел", "trade-off", "зависит", "почему бы", "гипотез", "?"))
        if words < 5:
            return (0.95, 0.05, 0.0)
        level2 = min(1.0, 0.25 * causal + 0.1 * n_concepts + (0.2 if words >= 20 else 0.0))
        level3 = min(1.0, 0.25 * boundary + (0.1 if words >= 35 else 0.0))
        p3 = min(0.85, level3 * 0.8)
        p2 = min(1.0 - p3, 0.3 + level2 * 0.5)
        p1 = max(0.0, 1.0 - p2 - p3)
        total = p1 + p2 + p3
        return (round(p1 / total, 3), round(p2 / total, 3), round(p3 / total, 3))

    def _mock_audit_extraction(self, topic_id: str, dialog_turns: List[Dict[str, str]]) -> AuditExtractionResult:
        full_text = " ".join([t.get("student", "") for t in dialog_turns])
        low = full_text.lower()

        # Канонический демо-сценарий Студента К. — только Неделя 9 и только при всех маркерах сценария
        resolved = resolve_topic_id(topic_id)
        if resolved in ("week_09_deep_learning", "topic_05_regularization") and (
            "80%" in full_text and ("underfitting" in low or "емкост" in low)
        ):
            extracted_quotes = [t.get("student", "") for t in dialog_turns if t.get("student")]
            return AuditExtractionResult(
                on_topic=True,
                student_quotes=extracted_quotes,
                mastered_concepts=["co-adaptation", "model capacity", "dropout rate trade-off", "underfitting"],
                socratic_initiative=True,
                pedagogical_justification=(
                    "Студент самостоятельно исследовал поведение гиперпараметра на экстремальных границах, "
                    "связав регуляризацию с потерей емкости сети (underfitting) и шириной слоя."
                ),
                turns_probabilities=[
                    TurnSOLOProbabilities(turn_number=1, p1=0.90, p2=0.10, p3=0.00),
                    TurnSOLOProbabilities(turn_number=2, p1=0.00, p2=0.85, p3=0.15),
                    TurnSOLOProbabilities(turn_number=3, p1=0.00, p2=0.05, p3=0.95),
                ],
                source="mock",
                model="mock",
                prompt_version="demo-canonical",
            )

        # Только термины, реально упомянутые студентом (никакой подстановки glossary[:3])
        glossary = rag_service.get_glossary(topic_id)
        quotes = [t.get("student", "") for t in dialog_turns if t.get("student")]
        from backend.similarity_service import similarity_service
        found_concepts = [c for c in glossary if similarity_service.match_concept(c, full_text)][:8]
        has_substance = len(found_concepts) > 0 or len(full_text.split()) >= 15

        turns = []
        for i, t in enumerate(dialog_turns):
            text = t.get("student", "")
            n_c = sum(1 for c in glossary if similarity_service.match_concept(c, text)) if glossary else 0
            p1, p2, p3 = self._heuristic_turn_probabilities(text, n_c)
            turns.append(TurnSOLOProbabilities(turn_number=i + 1, p1=p1, p2=p2, p3=p3))

        return AuditExtractionResult(
            on_topic=has_substance,
            student_quotes=quotes,
            mastered_concepts=found_concepts,
            socratic_initiative=any("?" in q and len(q.split()) >= 12 for q in quotes),
            pedagogical_justification=(
                f"Эвристическая оценка (DEMO, без языковой модели). Термины темы в ответах: {', '.join(found_concepts)}."
                if found_concepts
                else "Эвристическая оценка (DEMO, без языковой модели). Термины глоссария темы в ответах не найдены."
            ),
            turns_probabilities=turns or [TurnSOLOProbabilities(turn_number=1, p1=1.0, p2=0.0, p3=0.0)],
            source="mock",
            model="heuristic",
            prompt_version="heuristic-v2.1",
        )


llm_service = LLMService()
