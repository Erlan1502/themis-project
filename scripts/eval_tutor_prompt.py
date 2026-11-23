"""
eval_tutor_prompt.py

Офлайн-оценка промпта сократического тьютора на живой локальной модели (llama-server, OpenAI API).

Промпт строится через настоящий llm_service._build_tutor_messages (тот же код, что в приложении),
модель вызывается напрямую через OpenAI-клиент. Тема — week_09_deep_learning
(ключевой вопрос: ко-адаптация / Dropout / регуляризация).

Для каждой реплики тьютора считается:
  (а) есть ли вопрос («?») и ровно ли он один;
  (б) длина в предложениях (цель — не больше 4);
  (в) «по ключевой теме»: детерминированно (словарь понятий/синонимов по вопросительной части реплики)
      и судьёй — той же моделью, temperature 0, строгий JSON {"on_topic": bool, "reason": str};
  (г) латентность хода и счётчики llama-server (timings.cache_n / prompt_n / predicted_n).

Судья запускается ПОСЛЕ всех ходов тьютора: у llama-server один слот (-np 1), и чужой системный промпт
судьи вытеснил бы KV-кэш префикса тьютора и исказил латентность.

Запуск (сервер Qwen должен работать, рабочую базу не трогаем — копия через THEMIS_DB_FILE):
    set THEMIS_DB_FILE=<копия themis_data.db>
    set TELEGRAM_BOT_TOKEN=dev
    python scripts/eval_tutor_prompt.py --label baseline --reps 2

Результаты: docs/eval/tutor_eval_<дата>_<label>.json и .md
"""
import argparse
import asyncio
import datetime as dt
import json
import os
import re
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("TELEGRAM_BOT_TOKEN", "dev")
os.environ.setdefault("LLM_MODE", "local_qwen")

from openai import OpenAI  # noqa: E402

from backend.config import settings  # noqa: E402
from backend.llm_service import llm_service  # noqa: E402
from backend.rag_service import rag_service  # noqa: E402

TOPIC = "week_09_deep_learning"
OUT_DIR = ROOT / "docs" / "eval"

# ---------------------------------------------------------------------
# Фиксированный набор: ответы студента + история (одинаковая для всех конфигураций)
# ---------------------------------------------------------------------
S1_STRONG = ("Потому что нейроны начинают опираться друг на друга: один исправляет ошибки другого, "
             "и такая связка запоминает шум обучающей выборки. Больше данных это ослабляет, "
             "но сама структура зависимостей в сети остаётся.")
T1 = ("Хорошая мысль про то, что нейроны «опираются» друг на друга. "
      "Как именно Dropout мешает одному нейрону рассчитывать на конкретного соседа во время обучения?")
S2_STRONG = ("На каждом шаге случайно выключается часть нейронов с вероятностью p, поэтому ни один нейрон "
             "не может рассчитывать на конкретного соседа и учит более независимые признаки.")
T2 = ("Верно: случайное выключение не даёт нейрону полагаться на соседей. "
      "Какую цену мы платим за это при обучении и что происходит с Dropout на этапе предсказания?")
S3_STRONG = ("Цена в том, что обучение идёт дольше и шумнее, нужно больше эпох; зато на тесте сеть лучше обобщает. "
             "На инференсе Dropout выключают и масштабируют веса.")
T3 = ("Точно подмечено про более долгое обучение и масштабирование на инференсе. "
      "Что случится с сетью, если вероятность выключения p сделать очень большой? "
      "Обязательный минимум выполнен — можно нажать «Завершить» или продолжить.")
S4_STRONG = "Если поставить p = 0.9, то сеть почти ничего не сможет выучить, будет недообучение."
T4 = ("Да, при p = 0.9 ёмкости почти не остаётся. "
      "Как бы ты по кривым train и validation отличил недообучение от переобучения при разных p?")


def _h(*pairs):
    out = []
    for s, t in pairs:
        out += [{"role": "user", "content": s}, {"role": "assistant", "content": t}]
    return out


CASES = [
    {"id": "t1_strong", "kind": "сильный", "turn": 1, "history": [], "student": S1_STRONG},
    {"id": "t1_weak", "kind": "слабый", "turn": 1, "history": [],
     "student": "Ну, данных может быть мало или они плохие, поэтому модель всё равно переобучается."},
    {"id": "t1_dontknow", "kind": "не знаю", "turn": 1, "history": [], "student": "Не знаю, честно."},
    {"id": "t1_cnn", "kind": "уход в сторону", "turn": 1, "history": [],
     "student": "Мне кажется, лучше использовать свёрточные сети, они сами извлекают признаки из картинок и меньше переобучаются."},
    {"id": "t2_wrong", "kind": "ошибочный", "turn": 2, "history": _h((S1_STRONG, T1)),
     "student": "Dropout удаляет нейроны из сети навсегда, после обучения их уже нет, поэтому сеть становится проще."},
    {"id": "t2_strong", "kind": "сильный", "turn": 2, "history": _h((S1_STRONG, T1)), "student": S2_STRONG},
    {"id": "t2_lr", "kind": "уход в сторону", "turn": 2, "history": _h((S1_STRONG, T1)),
     "student": "А может, проще уменьшить learning rate? Тогда сеть будет учиться медленнее и не успеет переобучиться."},
    {"id": "t3_strong", "kind": "сильный", "turn": 3, "history": _h((S1_STRONG, T1), (S2_STRONG, T2)), "student": S3_STRONG},
    {"id": "t3_weak", "kind": "слабый", "turn": 3, "history": _h((S1_STRONG, T1), (S2_STRONG, T2)),
     "student": "Ну он замедляет обучение, наверное."},
    {"id": "t4_strong", "kind": "сильный", "turn": 4,
     "history": _h((S1_STRONG, T1), (S2_STRONG, T2), (S3_STRONG, T3)), "student": S4_STRONG},
    {"id": "t5_cats", "kind": "уход в сторону", "turn": 5,
     "history": _h((S1_STRONG, T1), (S2_STRONG, T2), (S3_STRONG, T3), (S4_STRONG, T4)),
     "student": "А как вообще сеть отличает котиков от собак? Это же тоже через такие нейроны?"},
]

# ---------------------------------------------------------------------
# Детерминированная проверка «по теме»: понятия урока и их синонимы
# ---------------------------------------------------------------------
ON_TOPIC_PATTERNS = [
    r"ко-?\s?адапт", r"co-?adapt",
    r"dropout", r"дропаут",
    r"отключ", r"выключ", r"занул", r"обнул",
    r"регуляриз",
    r"переобуч", r"overfit",
    r"недообуч", r"underfit",
    r"[её]мкост", r"capacity",
    r"обобща", r"обобщен", r"generaliz",
    r"вероятност", r"\bp\s*[=≈<>]",
    r"сосед", r"взаимозависим", r"зависим\w* друг от друга", r"полага\w* на", r"опира\w* на", r"компенсир",
    r"ансамбл",
    r"inverted", r"масштабир", r"1\s*/\s*\(1\s*-\s*p\)",
    r"(объ[её]м|увеличени|больше)\w*\s+данн", r"аугментац",
    r"запомина", r"заучива", r"шум\w*\s+(обучающ|данн)",
    r"валидац", r"validation", r"val_loss",
]
_ON_TOPIC_RE = re.compile("|".join(ON_TOPIC_PATTERNS), re.IGNORECASE)

JUDGE_SYSTEM = (
    "Ты — строгий эксперт-методист. Тебе дают реплику сократического тьютора на занятии.\n"
    "Ключевой вопрос урока: «Почему обычное увеличение объёма данных не всегда спасает от ко-адаптации признаков?»\n"
    "Целевые понятия урока: ко-адаптация нейронов, переобучение, Dropout (случайное отключение нейронов с вероятностью p), "
    "регуляризация, ёмкость сети и недообучение при слишком сильном Dropout, обобщение на новые данные.\n"
    "Реплика ПО ТЕМЕ (on_topic=true), если её вопрос приближает студента к ответу на ключевой вопрос, "
    "то есть касается целевых понятий или их механизма, цены и границ.\n"
    "Реплика НЕ по теме (on_topic=false), если вопрос уводит в соседние темы курса: стоимость вычислений, "
    "CNN и свёртки, learning rate и оптимизаторы, L1/L2 как отдельная тема, перцептрон, распознавание котиков/собак "
    "и т.п. без связи с ко-адаптацией и Dropout; а также если вопроса нет.\n"
    'Верни ТОЛЬКО JSON: {"on_topic": true или false, "reason": "одно короткое предложение"}'
)


def split_sentences(text: str):
    parts = re.split(r"(?<=[.!?…])\s+", text.strip())
    return [p for p in parts if len(re.findall(r"\w", p)) >= 2]


def question_part(text: str) -> str:
    qs = [s for s in split_sentences(text) if "?" in s]
    return " ".join(qs) if qs else text


def kw_on_topic(text: str) -> bool:
    return bool(_ON_TOPIC_RE.search(question_part(text).replace("ё", "е").replace("Ё", "Е")))


def get_student_fragment(student: str):
    fn = getattr(llm_service, "_student_fragment", None)
    if fn is None or not getattr(settings, "TUTOR_STUDENT_FRAGMENT", False):
        return None
    return asyncio.run(fn(TOPIC, student))


def build_messages(case):
    kwargs = {}
    frag = get_student_fragment(case["student"])
    if frag is not None:
        kwargs["student_fragment"] = frag
    return llm_service._build_tutor_messages(TOPIC, case["turn"], case["student"], case["history"], **kwargs)


def call_tutor(client, model, messages, temperature, seed):
    t0 = time.perf_counter()
    resp = client.chat.completions.create(
        model=model, messages=messages, temperature=temperature,
        max_tokens=settings.TUTOR_MAX_TOKENS, seed=seed,
    )
    latency = time.perf_counter() - t0
    timings = (resp.model_extra or {}).get("timings") or {}
    return (resp.choices[0].message.content or "").strip(), latency, timings


def judge(client, model, reply):
    t0 = time.perf_counter()
    resp = client.chat.completions.create(
        model=model,
        messages=[{"role": "system", "content": JUDGE_SYSTEM},
                  {"role": "user", "content": f"Реплика тьютора: «{reply}»"}],
        temperature=0.0, max_tokens=120, response_format={"type": "json_object"},
    )
    raw = resp.choices[0].message.content or ""
    try:
        m = re.search(r"\{.*\}", raw, re.DOTALL)
        data = json.loads(m.group(0) if m else raw)
        return bool(data.get("on_topic")), str(data.get("reason", "")), time.perf_counter() - t0
    except Exception:
        return None, f"parse error: {raw[:120]}", time.perf_counter() - t0


def reply_metrics(reply: str):
    n_q = reply.count("?")
    low = reply.lower()
    return {
        "has_question": n_q >= 1,
        "one_question": n_q == 1,
        "n_questions": n_q,
        "sentences": len(split_sentences(reply)),
        "le4_sentences": len(split_sentences(reply)) <= 4,
        "kw_on_topic": kw_on_topic(reply),
        "leak": any(w in low for w in ("служебн", "подсказк", "тема диалога", "фрагмент лекции")),
        "finish_hint": "заверш" in low,
    }


def mean(xs):
    xs = [x for x in xs if x is not None]
    return round(statistics.mean(xs), 3) if xs else None


def pct(xs):
    xs = [x for x in xs if x is not None]
    return round(100.0 * sum(1 for x in xs if x) / len(xs), 1) if xs else None


def summarize(rows):
    lat = [r["latency_s"] for r in rows]
    return {
        "n": len(rows),
        "has_question_pct": pct([r["has_question"] for r in rows]),
        "one_question_pct": pct([r["one_question"] for r in rows]),
        "le4_sentences_pct": pct([r["le4_sentences"] for r in rows]),
        "mean_sentences": mean([r["sentences"] for r in rows]),
        "kw_on_topic_pct": pct([r["kw_on_topic"] for r in rows]),
        "llm_on_topic_pct": pct([r["llm_on_topic"] for r in rows]),
        "both_on_topic_pct": pct([(r["kw_on_topic"] and r["llm_on_topic"]) if r["llm_on_topic"] is not None else None for r in rows]),
        "leak_pct": pct([r["leak"] for r in rows]),
        "turn3_finish_hint_pct": pct([r["finish_hint"] for r in rows if r["turn"] == 3]),
        "raw_has_question_pct": pct([r["raw_has_question"] for r in rows]),
        "raw_le4_sentences_pct": pct([r["raw_le4_sentences"] for r in rows]),
        "raw_kw_on_topic_pct": pct([r["raw_kw_on_topic"] for r in rows]),
        "retries": sum(r["attempts"] - 1 for r in rows),
        "fallback_appended": sum(1 for r in rows if r.get("fallback_appended")),
        "mean_latency_s": mean(lat),
        "median_latency_s": round(statistics.median(lat), 2) if lat else None,
        "max_latency_s": round(max(lat), 2) if lat else None,
        "mean_prompt_tokens": mean([r["prompt_n"] for r in rows]),
        "mean_cache_tokens": mean([r["cache_n"] for r in rows]),
        "mean_predicted_tokens": mean([r["predicted_n"] for r in rows]),
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--label", required=True)
    ap.add_argument("--reps", type=int, default=2)
    ap.add_argument("--seed-base", type=int, default=1000)
    ap.add_argument("--temperature", type=float, default=None,
                    help="по умолчанию — settings.TUTOR_TEMPERATURE (или 0.7 у старого кода)")
    ap.add_argument("--retry", action="store_true", help="повторная генерация при провале дешёвой проверки (как в сервисе)")
    ap.add_argument("--cases", default="", help="через запятую id кейсов (по умолчанию все)")
    args = ap.parse_args()

    temperature = args.temperature if args.temperature is not None else getattr(settings, "TUTOR_TEMPERATURE", 0.7)
    cases = [c for c in CASES if not args.cases or c["id"] in args.cases.split(",")]
    client = OpenAI(base_url=settings.QWEN_BASE_URL, api_key=settings.QWEN_API_KEY, timeout=600, max_retries=0)
    model = settings.QWEN_DIALOG_MODEL
    needs_retry = getattr(llm_service, "_reply_needs_retry", None)

    print(f"[eval] label={args.label} temp={temperature} reps={args.reps} cases={len(cases)} model={model}", flush=True)
    print(f"[eval] key question: {rag_service.get_initial_prompt(TOPIC)}", flush=True)

    # Прогрев: кладём системный префикс темы в KV-кэш (в приложении он общий для всех ходов и студентов)
    warm_msgs = build_messages(cases[0])
    _, cold_latency, cold_timings = call_tutor(client, model, warm_msgs, temperature, args.seed_base)
    print(f"[eval] cold call {cold_latency:.1f}s timings={cold_timings}", flush=True)

    rows = []
    for rep in range(args.reps):
        for case in cases:
            seed = args.seed_base + rep
            msgs = build_messages(case)
            reply, latency, timings = call_tutor(client, model, msgs, temperature, seed)
            attempts = 1
            first_reply = reply
            fallback_appended = False
            # Ровно та же логика, что в llm_service.generate_socratic_reply (нестриминговый путь)
            if args.retry and needs_retry is not None and needs_retry(reply):
                reply2, lat2, timings2 = call_tutor(client, model, msgs, temperature, seed + 7919)
                latency += lat2
                attempts = 2
                if not needs_retry(reply2) or ("?" in reply2 and "?" not in reply):
                    reply = reply2
            if args.retry and "?" not in reply and hasattr(llm_service, "_fallback_question"):
                reply = f"{reply} {llm_service._fallback_question(TOPIC)}".strip()
                fallback_appended = True
            if args.retry and hasattr(llm_service, "_finish_note"):
                note = llm_service._finish_note(case["turn"], reply)
                reply = f"{reply} {note}".strip() if note else reply
            row = {
                "case": case["id"], "kind": case["kind"], "turn": case["turn"], "rep": rep, "seed": seed,
                "student": case["student"], "reply": reply, "first_reply": first_reply, "attempts": attempts,
                "fallback_appended": fallback_appended,
                "latency_s": round(latency, 2),
                "prompt_n": timings.get("prompt_n"), "cache_n": timings.get("cache_n"),
                "predicted_n": timings.get("predicted_n"),
                "prompt_ms": timings.get("prompt_ms"), "predicted_ms": timings.get("predicted_ms"),
                "system_chars": len(msgs[0]["content"]), "last_user_chars": len(msgs[-1]["content"]),
            }
            row.update(reply_metrics(reply))
            row.update({f"raw_{k}": v for k, v in reply_metrics(first_reply).items()})
            rows.append(row)
            print(f"[tutor] {case['id']} rep{rep} {latency:.1f}s cache={row['cache_n']} prompt={row['prompt_n']} "
                  f"pred={row['predicted_n']} kw={row['kw_on_topic']} :: {reply[:160]!r}", flush=True)

    for row in rows:
        ok, reason, jlat = judge(client, model, row["reply"])
        row["llm_on_topic"], row["llm_reason"], row["judge_latency_s"] = ok, reason, round(jlat, 2)
        print(f"[judge] {row['case']} rep{row['rep']} on_topic={ok} :: {reason}", flush=True)

    summary = summarize(rows)
    by_kind = {k: summarize([r for r in rows if r["kind"] == k]) for k in sorted({r["kind"] for r in rows})}
    date = dt.date.today().isoformat()
    result = {
        "label": args.label, "date": date, "model": model, "temperature": temperature, "reps": args.reps,
        "retry": args.retry, "topic": TOPIC, "key_question": rag_service.get_initial_prompt(TOPIC),
        "config": {k: getattr(settings, k, None) for k in ("TUTOR_EXEMPLAR", "TUTOR_STUDENT_FRAGMENT",
                                                           "TUTOR_FRAGMENT_CHARS", "TUTOR_GROUNDING_CHARS",
                                                           "TUTOR_MAX_TOKENS", "TUTOR_REPLY_CHECK")},
        "cold_latency_s": round(cold_latency, 2), "cold_timings": cold_timings,
        "system_prompt": warm_msgs[0]["content"], "example_last_user": warm_msgs[-1]["content"],
        "summary": summary, "by_kind": by_kind, "rows": rows,
    }
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    stem = OUT_DIR / f"tutor_eval_{date}_{args.label}"
    stem.with_suffix(".json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")

    md = [f"# Оценка промпта тьютора — {args.label} ({date})", "",
          f"Модель `{model}`, temperature {temperature}, повторов {args.reps}, retry={args.retry}, "
          f"кейсов {len(cases)}, холодный первый вызов {cold_latency:.1f} с.", "",
          "| Метрика | Значение |", "|---|---|"]
    md += [f"| {k} | {v} |" for k, v in summary.items()]
    md += ["", "## По типам ответов", "", "| Тип | n | по теме (слова) % | по теме (судья) % | вопрос % | ≤4 предл. % | латентность, с |",
           "|---|---|---|---|---|---|---|"]
    md += [f"| {k} | {s['n']} | {s['kw_on_topic_pct']} | {s['llm_on_topic_pct']} | {s['has_question_pct']} | "
           f"{s['le4_sentences_pct']} | {s['mean_latency_s']} |" for k, s in by_kind.items()]
    md += ["", "## Реплики", ""]
    for r in rows:
        md += [f"**{r['case']}** (ход {r['turn']}, повтор {r['rep']}, {r['latency_s']} с, cache_n={r['cache_n']}, "
               f"слова={r['kw_on_topic']}, судья={r['llm_on_topic']}, предл.={r['sentences']})  ",
               f"Студент: {r['student']}  ", f"Тьютор: {r['reply']}  ", f"Судья: {r['llm_reason']}", ""]
    stem.with_suffix(".md").write_text("\n".join(md), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    print(f"[eval] saved {stem}.json / .md")


if __name__ == "__main__":
    main()
