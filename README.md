# Themis Project v2.0

> **Inclusive Academic Discrepancy Audit & Socratic Scaffolding Engine**
> Инклюзивная система диагностического аудита академической недооцененности (Undergrading) и сократического скаффолдинга.

---

## 🎯 Ключевые принципы системы

1. **Принцип «Цифрового пандуса» (Universal Design for Learning / Optional Affordance):**
   - Участие в сократическом диалоге добровольно.
   - Студенты, выбравшие очный ответ или решившие не пользоваться ботом (`OPTED_OUT`), сохраняют свою очную оценку без изменений.

2. **Некредитный диагностический статус (Non-Credit Diagnostic Signal):**
   - Индекс глубины ИИ ($S_{\text{depth}}$) не является зачетным баллом и не идет в ведомость автоматически.
   - Его роль — выявить скрытую недооценку знаний (Undergrading) и предоставить преподавателю доказательную аналитическую карточку (цитаты, концепты, вероятности SOLO).

3. **Односторонняя положительная ректификация (Zero Downward Penalty):**
   - $\Delta_i^+ = \max(0.0, S_{\text{depth}, i} - G_{\text{prof}, i})$.
   - Занижение оценки преподавателя категорически исключено ($G_{\text{prof}} \ge S_{\text{depth}} \implies \Delta_i^+ = 0.0$, статус `NORMAL`).

---

## 🚀 Быстрый старт

### 1. Установка зависимостей
```bash
pip install -r requirements.txt
```

### 2. Запуск приложения (FastAPI + Frontend)
```bash
python -m uvicorn backend.main:app --host 0.0.0.0 --port 8000 --reload
```
Интерфейс доступен в браузере по адресу: [http://localhost:8000](http://localhost:8000)

### 3. Запуск юнит- и интеграционных тестов
```bash
python -m pytest tests/ -v
```

---

## 📁 Структура проекта

```
themis-project/
├── requirements.txt
├── .env.example
├── README.md
├── backend/
│   ├── __init__.py
│   ├── config.py             # Настройки приложения (Pydantic BaseSettings)
│   ├── models_schemas.py     # Pydantic v2 схемы (Evidence-First JSON и API контракты)
│   ├── math_engine.py        # Детерминированное психометрическое ядро ThemisMathEngine
│   ├── rag_service.py        # RAG-сервис по материалам занятия 05 (Dropout & Regularization)
│   ├── llm_service.py        # Qwen3.5 LLM клиент + детерминированный Demo Mock fallback
│   ├── seed_data.py          # Каноническая когорта из 20 студентов (prog_ai_2026)
│   └── main.py               # FastAPI приложение и эндпоинты
├── frontend/
│   └── index.html            # SPA: Student Socratic Ramp + Professor Audit Console (Tailwind + Chart.js)
└── tests/
    └── test_themis_engine.py # Полный набор тестов психометрического ядра и API
```

---

## 🔬 Математика v2.1 (см. `REVIEW_2026-11-23.md`, раздел 2.3)

- **Глубина ответа:** $s_t = 100\sqrt{(\mathbb{E}[D^2]_t - 1)/8}$, $\mathbb{E}[D^2]_t = p_1 + 4p_2 + 9p_3$.
- **Устойчивый потолок:** $S_{	ext{SOLO}} = 0.75\,s_{(1)} + 0.25\,s_{(2)}$ — два лучших ответа, порядок ответов не важен; ответы со вставкой из буфера в потолок не входят.
- **Охват понятий:** $K_{	ext{cov}} = 0.75 + 0.25\min(1, n_{	ext{concepts}}/4)$ — не зависит от длины текста.
- **Выборка:** $C_{	ext{sample}} = \min(1, N/3)$; итог $S_{	ext{depth}} = S_{	ext{SOLO}} \cdot K_{	ext{cov}} \cdot C_{	ext{sample}}$.
- **Монотонность:** оценки ответов замораживаются, понятия накапливаются — новый ответ не может понизить $S_{	ext{depth}}$.
- **Когорта:** $\Delta^+ = \max(0, S_{	ext{depth}} - G_{	ext{prof}}^{	ext{исх}})$, робастный $Z^+$ по медиане/MAD ($\sigma_{\min} = 4$); база — исходная очная оценка (решение преподавателя её не сдвигает). При $N < 8$ завершённых диалогов зоны предварительные (только по $\Delta^+$, без фиолетовой).
- **Студент К.:** $s = [19.4, 68.5, 98.4]$, потолок $= 0.75 \cdot 98.4 + 0.25 \cdot 68.5 = 90.9$, $G_{	ext{prof}} = 70 \Rightarrow \Delta^+ = 20.9$; когорта: медиана $2.5$, MAD $3.8$, $\sigma_{	ext{rob}} = 5.63 \Rightarrow Z^+ = 3.27$ (`HIGH_DISCREPANCY`).

## 🖥️ Локальная модель (Qwen3.5-4B, без API)

1. Запустите `..\local_llm\start_qwen.cmd` (llama.cpp, Vulkan на встроенной GPU, порт 8081).
2. В `.env`: `LLM_MODE=local_qwen`, `QWEN_BASE_URL=http://127.0.0.1:8081/v1`, `QWEN_DIALOG_MODEL=qwen3.5-4b`, `QWEN_AUDIT_MODEL=qwen3.5-4b`, `PRELIMINARY_AUDIT=false`.
3. Ориентир на Ryzen 5 3500U: ответ тьютора ~25–40 с (стриминг), финальный аудит ~1–1.5 мин. Одновременно комфортно обслуживается один студент.
4. Промпт тьютора держит ключевой вопрос урока: якорь (ключевой вопрос + `key_concepts` темы), стадии «механизм → цена → граница → контрпример», `TUTOR_TEMPERATURE=0.4`. Замер на живой модели: `python scripts/eval_tutor_prompt.py --label <имя> --retry` (с копией базы в `THEMIS_DB_FILE`); отчёт до/после — `docs/eval/tutor_prompt_report_2026-11-23.md`.
