"""
eval_tutor_report.py — сводная таблица по нескольким прогонам scripts/eval_tutor_prompt.py.

    python scripts/eval_tutor_report.py docs/eval/tutor_eval_2026-11-23_baseline.json docs/eval/tutor_eval_...json

Печатает Markdown-таблицу метрик (колонка на прогон). Для прогонов без retry «сырые» метрики равны итоговым.
"""
import json
import sys
from pathlib import Path

ROWS = [
    ("llm_on_topic_pct", "По теме — судья Qwen, %"),
    ("kw_on_topic_pct", "По теме — словарь понятий, %"),
    ("both_on_topic_pct", "По теме — оба метода, %"),
    ("has_question_pct", "Есть вопрос («?»), %"),
    ("one_question_pct", "Ровно один «?», %"),
    ("raw_has_question_pct", "Есть вопрос до проверки/повтора, %"),
    ("le4_sentences_pct", "≤ 4 предложений, %"),
    ("mean_sentences", "Среднее число предложений"),
    ("turn3_finish_hint_pct", "Ход 3: упомянуто «Завершить», %"),
    ("leak_pct", "Утечка служебного текста, %"),
    ("retries", "Перегенераций (из n)"),
    ("mean_latency_s", "Латентность хода, среднее, с"),
    ("median_latency_s", "Латентность хода, медиана, с"),
    ("max_latency_s", "Латентность хода, максимум, с"),
    ("mean_prompt_tokens", "Новых токенов промпта за ход"),
    ("mean_cache_tokens", "Токенов из KV-кэша (cache_n)"),
    ("mean_predicted_tokens", "Сгенерировано токенов"),
]


def main(paths):
    runs = [json.loads(Path(p).read_text(encoding="utf-8")) for p in paths]
    head = "| Метрика | " + " | ".join(f"{r['label']} (t={r['temperature']})" for r in runs) + " |"
    print(head)
    print("|---|" + "---|" * len(runs))
    for key, title in ROWS:
        vals = []
        for r in runs:
            s = r["summary"]
            v = s.get(key)
            if v is None and key.startswith("raw_"):
                v = s.get(key[4:])
            if key == "retries" and v is not None:
                v = f"{v} / {s['n']}"
            vals.append("—" if v is None else str(v))
        print(f"| {title} | " + " | ".join(vals) + " |")
    print(f"| Холодный первый вызов, с | " + " | ".join(str(r.get("cold_latency_s")) for r in runs) + " |")


if __name__ == "__main__":
    main(sys.argv[1:])
