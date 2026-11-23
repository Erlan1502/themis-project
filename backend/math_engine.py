"""
math_engine.py

Детерминированное психометрическое и статистическое ядро системы Themis Project (v2.1).

Изменения v2.1 (см. REVIEW_2026-11-23.md, раздел 2.3):
1. Агрегация SOLO по «устойчивому потолку»: взвешенное среднее двух ЛУЧШИХ реплик
   (по умолчанию 0.75 / 0.25) вместо позиционной свёртки. Порядок реплик больше не важен,
   разогревочный ответ не штрафует, слабый финал («спасибо, понял») не обнуляет результат.
2. Оценки реплик замораживаются: при повторном аудите ранее оценённые реплики не переоцениваются
   (merge_frozen_extraction), концепты накапливаются объединением.
3. K_cov — охват подтверждённых концептов (накопительный), вместо плотности на токен,
   которая штрафовала длинные диалоги.
4. Монотонность: новая реплика не может уменьшить S_depth (top-k не убывает, охват не убывает,
   C_sample не убывает).
5. Когорта: базой сравнения служит исходная очная оценка (g_prof_original), которую решение
   преподавателя не перезаписывает; при малой выборке (N < min_cohort_n) z-зоны не строятся —
   выдаётся предварительный сигнал только по абсолютной Δ⁺ и не выше AUDIT_TRIGGER.
"""

from typing import List, Dict, Optional, Tuple, Any, Iterable
import math
import numpy as np

from backend.models_schemas import TurnSOLOProbabilities, StudentAuditRecord, AuditExtractionResult


# Квадратичные веса уровней SOLO (используются в E[D^2] каждой реплики)
LEVEL_WEIGHTS = np.array([1.0, 4.0, 9.0])


def turn_depth_score(p: Tuple[float, float, float]) -> float:
    """
    Калиброванная глубина одной реплики:
    s = 100 * sqrt((E[D^2] - 1) / 8), где E[D^2] = p1 + 4*p2 + 9*p3 ∈ [1, 9].
    Чистый уровень 1 -> 0, чистый уровень 2 -> 61.2, чистый уровень 3 -> 100.
    """
    e_d2 = float(np.dot(np.asarray(p, dtype=float), LEVEL_WEIGHTS))
    return 100.0 * math.sqrt(max(0.0, (e_d2 - 1.0) / 8.0))


class ThemisMathEngine:
    """Детерминированный вычислитель диагностических метрик Themis Project."""

    def __init__(
        self,
        target_turns: int = 3,
        density_alpha: float = 3.5,          # устарело в v2.1, оставлено для совместимости конфигурации
        density_floor: float = 0.75,
        initiative_bonus: float = 0.0,       # v2.1: инициатива — флаг в карточке, не баллы
        sigma_min: float = 4.0,
        prior_weight_n: int = 10,
        use_bayesian_shrinkage: bool = False,
        ceiling_weights: Iterable[float] = (0.75, 0.25),
        concept_target: int = 4,
        min_cohort_n: int = 8,
    ):
        self.target_turns = target_turns
        self.density_alpha = density_alpha
        self.density_floor = density_floor
        self.initiative_bonus = initiative_bonus
        self.sigma_min = sigma_min
        self.prior_weight_n = prior_weight_n
        self.use_bayesian_shrinkage = use_bayesian_shrinkage
        w = [float(x) for x in ceiling_weights if float(x) > 0]
        if not w:
            w = [1.0]
        total = sum(w)
        self.ceiling_weights = [x / total for x in w]
        self.concept_target = max(1, int(concept_target))
        self.min_cohort_n = max(1, int(min_cohort_n))

    # -----------------------------------------------------------------
    # 1. Индивидуальная глубина
    # -----------------------------------------------------------------
    def compute_ceiling(
        self,
        turns: List[TurnSOLOProbabilities],
        excluded_turns: Optional[Iterable[int]] = None,
    ) -> Dict[str, Any]:
        """
        «Устойчивый потолок»: реплики ранжируются по собственной глубине s_t,
        итог — взвешенное среднее k лучших (k = len(ceiling_weights)).
        Если валидных реплик меньше k, веса перенормируются на доступные.

        excluded_turns — номера реплик, не допускаемых в потолок (например, вставка из буфера);
        они не повышают результат, но и не участвуют в ранжировании.
        """
        excluded = set(excluded_turns or [])
        scored = []
        for t in turns:
            if t.turn_number in excluded:
                continue
            p = t.normalized_tuple()
            scored.append((turn_depth_score(p), t.turn_number, p))

        if not scored:
            return {
                "s_solo": 0.0,
                "top_turns": [],
                "agg_probabilities": (1.0, 0.0, 0.0),
                "e_d_squared": 1.0,
                "turn_scores": [],
            }

        # Стабильная сортировка: при равенстве глубины выигрывает более ранняя реплика
        ranked = sorted(scored, key=lambda x: (-x[0], x[1]))
        k = min(len(self.ceiling_weights), len(ranked))
        weights = np.array(self.ceiling_weights[:k], dtype=float)
        weights /= weights.sum()
        top = ranked[:k]

        s_solo = float(sum(w * s for w, (s, _, _) in zip(weights, top)))
        p_matrix = np.array([p for (_, _, p) in top], dtype=float)
        p_agg = weights @ p_matrix
        p_agg = p_agg / max(1e-9, p_agg.sum())

        return {
            "s_solo": s_solo,
            "top_turns": [n for (_, n, _) in top],
            "agg_probabilities": tuple(round(float(x), 3) for x in p_agg),
            "e_d_squared": float(np.dot(p_agg, LEVEL_WEIGHTS)),
            "turn_scores": [
                {"turn_number": n, "score": round(s, 1), "p": [round(x, 3) for x in p]}
                for (s, n, p) in sorted(scored, key=lambda x: x[1])
            ],
        }

    def aggregate_turn_probabilities(
        self, turns: List[TurnSOLOProbabilities]
    ) -> Tuple[float, float, float]:
        """Совместимость: вероятности, усреднённые по репликам «потолка»."""
        if not turns:
            return (1.0, 0.0, 0.0)
        agg = self.compute_ceiling(turns)["agg_probabilities"]
        return (float(agg[0]), float(agg[1]), float(agg[2]))

    def coverage_factor(self, n_concepts: int) -> float:
        """K_cov = floor + (1 - floor) * min(1, n / target). Не зависит от длины текста."""
        share = min(1.0, max(0, n_concepts) / float(self.concept_target))
        return self.density_floor + (1.0 - self.density_floor) * share

    def sample_factor(self, turns_count: int) -> float:
        """C_sample = min(1, N / target_turns). N = 2 достижимо только при истечении таймера урока."""
        return min(1.0, turns_count / float(self.target_turns))

    def validate_mastered_concepts(
        self,
        concepts: List[str],
        glossary: List[str],
        student_text: str = "",
    ) -> List[str]:
        """
        Детерминированная валидация освоенных концептов:
        пересечение извлеченных понятий с глоссарием лекции и текстом реплик студента.
        """
        if not concepts:
            return []
        if not glossary:
            return concepts

        from backend.similarity_service import similarity_service

        valid_concepts: List[str] = []
        for c in concepts:
            in_glossary = any(
                similarity_service.match_concept(g, c) or similarity_service.match_concept(c, g)
                for g in glossary
            )
            in_text = True
            if student_text:
                in_text = similarity_service.match_concept(c, student_text)

            if in_glossary and in_text and c not in valid_concepts:
                valid_concepts.append(c)

        return valid_concepts

    @staticmethod
    def merge_frozen_extraction(
        previous: Optional[AuditExtractionResult],
        fresh: AuditExtractionResult,
    ) -> AuditExtractionResult:
        """
        Заморозка оценок реплик между повторными аудитами одной сессии:
        - реплики, уже оценённые ранее, сохраняют прежние вероятности SOLO;
        - новые реплики берутся из свежего извлечения;
        - концепты и цитаты накапливаются объединением, инициатива — логическим ИЛИ.
        Это гарантирует, что продолжение диалога не может понизить уже показанный уровень.
        """
        if previous is None:
            return fresh

        frozen = {t.turn_number: t for t in previous.turns_probabilities}
        for t in fresh.turns_probabilities:
            if t.turn_number not in frozen:
                frozen[t.turn_number] = t

        def _union(a: List[str], b: List[str]) -> List[str]:
            out: List[str] = []
            for x in list(a) + list(b):
                if x and x not in out:
                    out.append(x)
            return out

        return AuditExtractionResult(
            on_topic=bool(previous.on_topic or fresh.on_topic),
            student_quotes=_union(previous.student_quotes, fresh.student_quotes),
            mastered_concepts=_union(previous.mastered_concepts, fresh.mastered_concepts),
            socratic_initiative=bool(previous.socratic_initiative or fresh.socratic_initiative),
            pedagogical_justification=fresh.pedagogical_justification or previous.pedagogical_justification,
            turns_probabilities=[frozen[k] for k in sorted(frozen)],
            # Если хотя бы часть оценок получена не моделью — карточка помечается как DEMO
            source=fresh.source if previous.source == fresh.source else "mock",
            model=fresh.model or previous.model,
            prompt_version=fresh.prompt_version or previous.prompt_version,
        )

    def compute_individual_depth(self, record: StudentAuditRecord) -> StudentAuditRecord:
        """
        Этап 3A: диагностический индекс S_depth = S_SOLO · K_cov · C_sample.
        Если студент не пользовался ботом или зашел случайно (N_turns < 2),
        диагностический сигнал не формируется, очная оценка преподавателя неприкосновенна.
        """
        if (
            record.session_status != "COMPLETED"
            or record.turns_count < 2
            or record.extraction is None
            or not record.extraction.on_topic
        ):
            record.ai_depth_score = None
            record.zone = "NO_SIGNAL"
            return record

        # Валидация mastered_concepts пересечением с lecture_glossary темы
        topic_id = getattr(record, "topic_id", None)
        if topic_id and record.extraction.mastered_concepts:
            from backend.rag_service import rag_service
            glossary = rag_service.get_glossary(topic_id)
            if glossary:
                student_text = " ".join(record.extraction.student_quotes) if record.extraction.student_quotes else ""
                # Безусловное присваивание очищает галлюцинированные концепты вне глоссария
                record.extraction.mastered_concepts = self.validate_mastered_concepts(
                    concepts=record.extraction.mastered_concepts,
                    glossary=glossary,
                    student_text=student_text,
                )

        # 1. Устойчивый потолок SOLO по лучшим репликам
        ceiling = self.compute_ceiling(
            record.extraction.turns_probabilities,
            excluded_turns=getattr(record, "paste_turns", None),
        )
        record.agg_probabilities = ceiling["agg_probabilities"]
        record.e_d_squared = round(ceiling["e_d_squared"], 2)
        record.turn_scores = ceiling["turn_scores"]
        record.ceiling_turns = ceiling["top_turns"]

        init_bonus = self.initiative_bonus if record.extraction.socratic_initiative else 0.0
        record.s_solo = round(min(100.0, ceiling["s_solo"] + init_bonus), 1)

        # 2. Охват концептов (накопительный, не штрафует развёрнутые ответы)
        record.k_density = round(self.coverage_factor(len(record.extraction.mastered_concepts)), 3)

        # 3. Достаточность выборки
        record.c_sample = round(self.sample_factor(record.turns_count), 2)

        # 4. Итоговый индекс
        record.ai_depth_score = round(record.s_solo * record.k_density * record.c_sample, 1)
        return record

    # -----------------------------------------------------------------
    # 2. Когорта
    # -----------------------------------------------------------------
    @staticmethod
    def baseline_grade(record: StudentAuditRecord) -> Optional[float]:
        """Исходная очная оценка: решение преподавателя не сдвигает базу сравнения когорты."""
        original = getattr(record, "g_prof_original", None)
        return original if original is not None else record.in_class_grade

    def compute_cohort_discrepancy(
        self, records: List[StudentAuditRecord]
    ) -> Dict[str, Any]:
        """
        Этап 3B: односторонняя положительная ректификация Δ⁺ и робастный Z-score по группе.

        Правило Themis Project: если оценка преподавателя выше (S_depth <= G_prof),
        занижение НЕ рассматривается (rectified_delta = 0.0, статус NORMAL).
        """
        valid_raw_deltas: List[float] = []

        for r in records:
            if r.ai_depth_score is None and r.extraction is not None and r.session_status == "COMPLETED" and r.turns_count >= 2:
                self.compute_individual_depth(r)

            g_base = self.baseline_grade(r)
            if r.ai_depth_score is not None and g_base is not None and r.session_status == "COMPLETED":
                raw_d = round(r.ai_depth_score - g_base, 1)
                r.raw_delta = raw_d
                r.rectified_delta = round(max(0.0, raw_d), 1)
                valid_raw_deltas.append(raw_d)
            else:
                r.raw_delta = None
                r.rectified_delta = 0.0

        n_valid = len(valid_raw_deltas)
        preliminary = n_valid < self.min_cohort_n

        if not valid_raw_deltas:
            for r in records:
                r.zone = "NO_SIGNAL"
                r.z_score = 0.0
            return {
                "median_delta": 0.0,
                "raw_median_delta": 0.0,
                "mu_eff": 0.0,
                "mad": 0.0,
                "robust_sigma": self.sigma_min,
                "sigma_thresholds": {
                    "plus_1_sigma": round(self.sigma_min, 2),
                    "plus_2_sigma": round(2.0 * self.sigma_min, 2),
                    "plus_3_sigma": round(3.0 * self.sigma_min, 2),
                },
                "alerts_count": {"green": 0, "yellow": 0, "red": 0, "purple": 0},
                "n_valid": 0,
                "min_cohort_n": self.min_cohort_n,
                "preliminary": True,
            }

        arr = np.array(valid_raw_deltas, dtype=float)
        raw_median = float(np.median(arr))
        mad = float(np.median(np.abs(arr - raw_median)))

        if self.use_bayesian_shrinkage:
            center_median = (n_valid / (n_valid + self.prior_weight_n)) * raw_median
        else:
            center_median = raw_median

        mu_eff = max(0.0, center_median)
        robust_sigma = max(self.sigma_min, 1.4826 * mad)

        alerts_count = {"green": 0, "yellow": 0, "red": 0, "purple": 0}

        for r in records:
            if r.raw_delta is None or r.session_status in ("OPTED_OUT", "INCOMPLETE_IGNORED", "AUDITING"):
                r.zone = "NO_SIGNAL"
                r.z_score = 0.0
                continue

            if r.rectified_delta <= 0.0:
                r.z_score = 0.0
                r.zone = "NORMAL"
                alerts_count["green"] += 1
                continue

            z_val = (r.rectified_delta - mu_eff) / robust_sigma
            r.z_score = round(z_val, 2)

            if preliminary:
                # Малая выборка: медиана и MAD неустойчивы (при N=1 z всегда 0).
                # Предварительный сигнал строится только по абсолютной Δ⁺, без фиолетовой зоны.
                if r.rectified_delta >= 15.0:
                    r.zone = "AUDIT_TRIGGER"
                    alerts_count["red"] += 1
                elif r.rectified_delta >= 10.0:
                    r.zone = "WATCHLIST"
                    alerts_count["yellow"] += 1
                else:
                    r.zone = "NORMAL"
                    alerts_count["green"] += 1
                continue

            if r.z_score >= 3.0 and r.rectified_delta >= 20.0:
                r.zone = "HIGH_DISCREPANCY"
                alerts_count["purple"] += 1
            elif r.z_score >= 2.0 and r.rectified_delta >= 15.0:
                r.zone = "AUDIT_TRIGGER"
                alerts_count["red"] += 1
            elif r.z_score >= 1.0 and r.rectified_delta >= 10.0:
                r.zone = "WATCHLIST"
                alerts_count["yellow"] += 1
            else:
                r.zone = "NORMAL"
                alerts_count["green"] += 1

        return {
            "median_delta": round(center_median, 2),
            "raw_median_delta": round(raw_median, 2),
            "mu_eff": round(mu_eff, 2),
            "mad": round(mad, 2),
            "robust_sigma": round(robust_sigma, 2),
            "sigma_thresholds": {
                "plus_1_sigma": round(mu_eff + 1.0 * robust_sigma, 2),
                "plus_2_sigma": round(mu_eff + 2.0 * robust_sigma, 2),
                "plus_3_sigma": round(mu_eff + 3.0 * robust_sigma, 2),
            },
            "alerts_count": alerts_count,
            "n_valid": n_valid,
            "min_cohort_n": self.min_cohort_n,
            "preliminary": preliminary,
        }
