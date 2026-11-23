"""
test_themis_engine.py

Pytest suite для детерминированного психометрического ядра ThemisMathEngine v2.1.
Проверяет продуктовые инварианты (монотонность по числу реплик, «устойчивый потолок»,
неизменность базы когорты), канонические значения и краевые случаи.
"""

import math
import random

import pytest
from backend.models_schemas import TurnSOLOProbabilities, AuditExtractionResult, StudentAuditRecord
from backend.math_engine import ThemisMathEngine, turn_depth_score


STRONG = (0.0, 0.1, 0.9)
MID = (0.1, 0.8, 0.1)
WEAK = (0.9, 0.1, 0.0)


@pytest.fixture
def engine():
    return ThemisMathEngine()


def _turns(probs):
    return [TurnSOLOProbabilities(turn_number=i + 1, p1=p[0], p2=p[1], p3=p[2]) for i, p in enumerate(probs)]


def _record(probs, concepts=("co-adaptation", "model capacity", "dropout rate trade-off", "underfitting"),
            grade=70.0, paste_turns=None, topic_id="test_topic_without_glossary"):
    ext = AuditExtractionResult(
        on_topic=True,
        student_quotes=["цитата"],
        mastered_concepts=list(concepts),
        socratic_initiative=False,
        pedagogical_justification="тест",
        turns_probabilities=_turns(probs),
    )
    return StudentAuditRecord(
        student_id="s",
        topic_id=topic_id,
        in_class_grade=grade,
        session_status="COMPLETED",
        turns_count=len(probs),
        total_tokens=60 * len(probs),
        extraction=ext,
        paste_turns=list(paste_turns or []),
    )


# ---------------------------------------------------------------------
# Глубина одной реплики и «устойчивый потолок»
# ---------------------------------------------------------------------

def test_turn_depth_calibration():
    assert turn_depth_score((1.0, 0.0, 0.0)) == 0.0
    assert round(turn_depth_score((0.0, 1.0, 0.0)), 1) == 61.2
    assert turn_depth_score((0.0, 0.0, 1.0)) == 100.0


def test_student_k_depth_score(engine):
    """
    Студент К.: лучшие реплики — 3-я (98.4) и 2-я (68.5).
    S_SOLO = 0.75·98.4 + 0.25·68.5 = 90.9; K_cov = 1.0 (4 концепта); C_sample = 1.0.
    """
    rec = _record([(0.90, 0.10, 0.00), (0.00, 0.85, 0.15), (0.00, 0.05, 0.95)])
    engine.compute_individual_depth(rec)
    assert rec.ceiling_turns == [3, 2]
    assert rec.s_solo == 90.9
    assert rec.k_density == 1.0
    assert rec.c_sample == 1.0
    assert rec.ai_depth_score == 90.9


def test_weak_final_answer_does_not_collapse_score(engine):
    """«Спасибо, понял» в конце не обнуляет показанный уровень (было 52.0 в v2.0)."""
    strong_only = _record([STRONG] * 8)
    with_weak_final = _record([STRONG] * 8 + [WEAK])
    engine.compute_individual_depth(strong_only)
    engine.compute_individual_depth(with_weak_final)
    assert with_weak_final.ai_depth_score == strong_only.ai_depth_score
    assert with_weak_final.ai_depth_score > 95.0


def test_order_invariance(engine):
    """Порядок реплик не важен: важен показанный уровень, а не позиция."""
    a = _record([MID, STRONG, WEAK, MID])
    b = _record([WEAK, MID, MID, STRONG])
    engine.compute_individual_depth(a)
    engine.compute_individual_depth(b)
    assert a.ai_depth_score == b.ai_depth_score


def test_single_spike_needs_confirmation(engine):
    """Один сильный ответ поднимает балл, но два сильных — выше (устойчивость потолка)."""
    one = _record([MID] * 8 + [STRONG])
    two = _record([MID] * 7 + [STRONG, STRONG])
    all_mid = _record([MID] * 9)
    for r in (one, two, all_mid):
        engine.compute_individual_depth(r)
    assert all_mid.ai_depth_score < one.ai_depth_score < two.ai_depth_score


def test_monotonic_in_number_of_turns(engine):
    """Главный продуктовый инвариант: новая реплика никогда не понижает S_depth."""
    rng = random.Random(2026)
    for _ in range(300):
        probs = []
        prev = -1.0
        for n in range(1, 10):
            raw = [rng.random() for _ in range(3)]
            total = sum(raw)
            probs.append(tuple(x / total for x in raw))
            if n < 2:
                continue
            rec = _record(probs, concepts=["c1", "c2"])
            engine.compute_individual_depth(rec)
            assert rec.ai_depth_score >= prev
            prev = rec.ai_depth_score


def test_monotonic_with_accumulated_concepts(engine):
    """С накоплением концептов (merge) монотонность строгая для любой последовательности."""
    rng = random.Random(7)
    for _ in range(200):
        ext = None
        prev = -1.0
        for n in range(1, 10):
            raw = [rng.random() for _ in range(3)]
            total = sum(raw)
            new_turn = TurnSOLOProbabilities(turn_number=n, p1=raw[0] / total, p2=raw[1] / total, p3=raw[2] / total)
            fresh = AuditExtractionResult(
                on_topic=True, student_quotes=[f"q{n}"],
                mastered_concepts=[f"c{rng.randint(0, 6)}"] if rng.random() < 0.6 else [],
                pedagogical_justification="", turns_probabilities=[new_turn],
            )
            ext = engine.merge_frozen_extraction(ext, fresh)
            if n < 2:
                continue
            rec = StudentAuditRecord(student_id="s", topic_id="test_topic_without_glossary", in_class_grade=70.0,
                                     session_status="COMPLETED", turns_count=n, extraction=ext.model_copy(deep=True))
            engine.compute_individual_depth(rec)
            assert rec.ai_depth_score >= prev
            prev = rec.ai_depth_score


def test_long_dialog_not_penalized_by_length(engine):
    """K_cov не зависит от числа токенов: длинный развёрнутый диалог не штрафуется (было 0.75 в v2.0)."""
    short = _record([STRONG] * 3)
    long = _record([STRONG] * 9)
    long.total_tokens = 2000
    engine.compute_individual_depth(short)
    engine.compute_individual_depth(long)
    assert long.k_density == short.k_density == 1.0
    assert long.ai_depth_score == short.ai_depth_score


def test_coverage_factor(engine):
    assert engine.coverage_factor(0) == 0.75
    assert engine.coverage_factor(2) == 0.875
    assert engine.coverage_factor(4) == 1.0
    assert engine.coverage_factor(10) == 1.0


def test_paste_turn_excluded_from_ceiling(engine):
    """Реплика со вставкой из буфера не может сформировать потолок."""
    clean = _record([MID, MID, MID])
    pasted = _record([MID, MID, STRONG], paste_turns=[3])
    engine.compute_individual_depth(clean)
    engine.compute_individual_depth(pasted)
    assert 3 not in pasted.ceiling_turns
    assert pasted.ai_depth_score == clean.ai_depth_score


def test_two_turns_on_timer_expiry(engine):
    """2 реплики (таймер урока истёк) — сигнал с пониженной уверенностью C_sample = 0.67."""
    rec = _record([STRONG, STRONG])
    engine.compute_individual_depth(rec)
    assert rec.c_sample == 0.67
    assert rec.ai_depth_score == round(rec.s_solo * rec.k_density * 0.67, 1)


def test_merge_frozen_extraction_keeps_scored_turns(engine):
    old = AuditExtractionResult(
        on_topic=True, student_quotes=["a"], mastered_concepts=["dropout"],
        pedagogical_justification="old", turns_probabilities=_turns([STRONG, MID, MID]),
    )
    fresh = AuditExtractionResult(
        on_topic=True, student_quotes=["b"], mastered_concepts=["underfitting"],
        pedagogical_justification="new", turns_probabilities=_turns([WEAK, WEAK, WEAK, STRONG]),
    )
    merged = engine.merge_frozen_extraction(old, fresh)
    by_turn = {t.turn_number: (t.p1, t.p2, t.p3) for t in merged.turns_probabilities}
    assert by_turn[1] == STRONG  # переоценка реплики 1 вниз проигнорирована
    assert by_turn[4] == STRONG  # новая реплика добавлена
    assert merged.mastered_concepts == ["dropout", "underfitting"]
    assert merged.student_quotes == ["a", "b"]


# ---------------------------------------------------------------------
# Шлюз валидности
# ---------------------------------------------------------------------

def test_session_validity_gate(engine):
    r0 = StudentAuditRecord(student_id="stud_opt_out", in_class_grade=85.0, session_status="OPTED_OUT", turns_count=0)
    engine.compute_individual_depth(r0)
    assert r0.ai_depth_score is None and r0.zone == "NO_SIGNAL"

    r1 = StudentAuditRecord(student_id="stud_incomplete", in_class_grade=88.0, session_status="INCOMPLETE_IGNORED", turns_count=1)
    engine.compute_individual_depth(r1)
    assert r1.ai_depth_score is None and r1.zone == "NO_SIGNAL"

    ext_off = AuditExtractionResult(
        on_topic=False, student_quotes=[], mastered_concepts=[],
        pedagogical_justification="Спам или оффтопик",
        turns_probabilities=[TurnSOLOProbabilities(turn_number=1, p1=1.0, p2=0.0, p3=0.0)],
    )
    r_off = StudentAuditRecord(student_id="stud_spam", in_class_grade=75.0, session_status="COMPLETED", turns_count=3, extraction=ext_off)
    engine.compute_individual_depth(r_off)
    assert r_off.ai_depth_score is None and r_off.zone == "NO_SIGNAL"


def test_hallucinated_concepts_cleared(engine):
    """Концепты вне глоссария темы безусловно сбрасываются; охват падает до пола 0.75."""
    ext = AuditExtractionResult(
        on_topic=True,
        student_quotes=["Я говорил об общей теории относительности и квантовой гравитации."],
        mastered_concepts=["general_relativity", "quantum_gravity"],
        pedagogical_justification="Галлюцинированные термины вне темы.",
        turns_probabilities=_turns([(0.8, 0.2, 0.0), (0.5, 0.5, 0.0), (0.3, 0.7, 0.0)]),
    )
    record = StudentAuditRecord(
        student_id="stud_hallucinated", course_id="prog_ai_2026", topic_id="week_09_deep_learning",
        in_class_grade=75.0, session_status="COMPLETED", turns_count=3, total_tokens=150, extraction=ext,
    )
    engine.compute_individual_depth(record)
    assert record.extraction.mastered_concepts == []
    assert record.k_density == engine.density_floor


# ---------------------------------------------------------------------
# Когорта
# ---------------------------------------------------------------------

def _completed(sid, grade, depth):
    return StudentAuditRecord(student_id=sid, in_class_grade=grade, session_status="COMPLETED",
                              turns_count=3, ai_depth_score=depth)


def test_positive_only_rectification(engine):
    records = [_completed("stud_high_prof", 95.0, 60.0), _completed("stud_equal", 80.0, 80.0)]
    engine.compute_cohort_discrepancy(records)
    for r in records:
        assert r.rectified_delta == 0.0
        assert r.z_score == 0.0
        assert r.zone == "NORMAL"


def test_zero_division_protection(engine):
    records = [_completed(f"stud_{i}", 80.0, 80.0) for i in range(5)]
    summary = engine.compute_cohort_discrepancy(records)
    assert summary["mad"] == 0.0
    assert summary["robust_sigma"] == engine.sigma_min


def test_canonical_cohort_distribution(engine):
    """
    Каноническая когорта (12 завершённых сессий):
    median = 2.5, MAD = 3.8, σ_rob = 5.63; Студент К. (Δ⁺ = 23.5) — HIGH_DISCREPANCY, z = 3.73.
    """
    raw_deltas = [-3.2, -1.5, -1.3, 0.4, 1.1, 2.0, 3.0, 4.2, 6.3, 11.0, 13.2, 23.5]
    records = []
    for i, d in enumerate(raw_deltas):
        sid = "stud_aai_042" if i == 11 else f"stud_{i+1:03d}"
        prof = 70.0 if i == 11 else (70.0 + (i * 2))
        records.append(_completed(sid, prof, round(prof + d, 1)))

    summary = engine.compute_cohort_discrepancy(records)
    assert summary["preliminary"] is False
    assert summary["median_delta"] == 2.5
    assert summary["mad"] == 3.8
    assert summary["robust_sigma"] == 5.63
    assert summary["sigma_thresholds"]["plus_1_sigma"] == 8.13
    assert summary["sigma_thresholds"]["plus_2_sigma"] == 13.77
    assert summary["sigma_thresholds"]["plus_3_sigma"] == 19.40
    assert summary["alerts_count"] == {"green": 9, "yellow": 2, "red": 0, "purple": 1}

    stud_k = next(r for r in records if r.student_id == "stud_aai_042")
    assert stud_k.rectified_delta == 23.5
    assert stud_k.z_score == 3.73
    assert stud_k.zone == "HIGH_DISCREPANCY"


def test_negative_median_effective_center(engine):
    records = [
        _completed("s1", 90.0, 75.0), _completed("s2", 88.0, 76.0), _completed("s3", 85.0, 75.0),
        _completed("s4", 82.0, 74.0), _completed("s_noise", 80.0, 80.5),
    ]
    summary = engine.compute_cohort_discrepancy(records)
    assert summary["raw_median_delta"] < 0.0
    assert summary["mu_eff"] == 0.0
    assert all(v > 0.0 for v in summary["sigma_thresholds"].values())
    s_noise = next(r for r in records if r.student_id == "s_noise")
    assert s_noise.rectified_delta == 0.5
    assert s_noise.zone == "NORMAL"


def test_first_finisher_can_be_flagged(engine):
    """
    v2.0: при одной записи z ≡ 0, и Δ⁺ = +45 давала NORMAL.
    v2.1: при N < min_cohort_n — предварительный сигнал по абсолютной Δ⁺ (без фиолетовой зоны).
    """
    r = _completed("first", 50.0, 95.0)
    summary = engine.compute_cohort_discrepancy([r])
    assert summary["preliminary"] is True
    assert r.zone == "AUDIT_TRIGGER"

    mild = _completed("mild", 70.0, 81.0)
    engine.compute_cohort_discrepancy([mild])
    assert mild.zone == "WATCHLIST"


def test_teacher_decision_does_not_shift_other_zones(engine):
    """Принятая ректификация меняет in_class_grade, но не базу когорты (g_prof_original)."""
    raw_deltas = [-3.2, -1.5, -1.3, 0.4, 1.1, 2.0, 3.0, 4.2, 6.3, 11.0, 13.2, 23.5]
    records = [_completed(f"s{i}", 70.0, round(70.0 + d, 1)) for i, d in enumerate(raw_deltas)]
    engine.compute_cohort_discrepancy(records)
    zones_before = {r.student_id: r.zone for r in records}

    top = records[-1]
    top.g_prof_original = top.in_class_grade
    top.in_class_grade = top.ai_depth_score  # преподаватель принял ректификацию
    engine.compute_cohort_discrepancy(records)
    assert {r.student_id: r.zone for r in records} == zones_before


def test_canonical_seed_invariance_and_recompute():
    """
    Сид когорты: повторный расчёт не меняет S_depth; распределение дельт фиксировано
    (median = 2.5, MAD = 3.8, σ_rob = 5.63) независимо от версии формулы S_depth.
    """
    from backend.seed_data import get_canonical_seed_records, get_canonical_benchmark_stud_k
    seed_records = get_canonical_seed_records()
    completed = [r for r in seed_records if r.session_status == "COMPLETED"]
    assert len(completed) == 11

    engine = ThemisMathEngine()
    for r in completed:
        ai_before = r.ai_depth_score
        engine.compute_individual_depth(r)
        assert r.ai_depth_score == ai_before

    stud_k = get_canonical_benchmark_stud_k()
    assert stud_k.ai_depth_score == 90.9
    summary = engine.compute_cohort_discrepancy(completed + [stud_k])

    assert summary["median_delta"] == 2.5
    assert summary["mad"] == 3.8
    assert summary["robust_sigma"] == 5.63
    assert summary["alerts_count"]["yellow"] == 2
    assert summary["alerts_count"]["purple"] == 1
    assert stud_k.zone == "HIGH_DISCREPANCY"
