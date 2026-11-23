"""
test_access_control.py

v2.1: ролевая авторизация API и жизненный цикл сессии (завершение, серверный таймер урока).
"""

import time

import pytest
from fastapi.testclient import TestClient

from backend.config import settings
from backend.main import app, reset_database, db_sessions, db_records


@pytest.fixture(autouse=True)
def fresh_state():
    reset_database(load_from_db_if_exists=False)
    yield


@pytest.fixture
def client():
    return TestClient(app)


@pytest.fixture
def auth_on(monkeypatch):
    monkeypatch.setattr(settings, "REQUIRE_AUTH", True)


def _login(client, username, password):
    resp = client.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert resp.status_code == 200, resp.text
    return resp.json()


def _bearer(token):
    return {"Authorization": f"Bearer {token}"}


# ---------------------------------------------------------------------
# Ролевой доступ
# ---------------------------------------------------------------------

def test_teacher_endpoints_reject_anonymous(client, auth_on):
    resp = client.post("/api/v1/audit/decision", json={
        "student_id": "stud_aai_042", "action": "ACCEPT_RECTIFICATION", "new_grade": 100,
    })
    assert resp.status_code == 401
    assert client.get("/api/v1/students").status_code == 401
    assert client.get("/api/v1/audit/dashboard").status_code == 401
    assert client.post("/api/v1/demo/reset").status_code == 401


def test_teacher_endpoints_reject_student(client, auth_on):
    stud = _login(client, "stud_02", "themis2026")
    headers = _bearer(stud["token"])
    assert client.get("/api/v1/audit/dashboard", headers=headers).status_code == 403
    assert client.get("/api/v1/students", headers=headers).status_code == 403
    assert client.post("/api/v1/student/stud_aai_001/reset", headers=headers).status_code == 403


def test_teacher_can_use_console(client, auth_on):
    teacher = _login(client, "teacher", "themis_prof_2026")
    headers = _bearer(teacher["token"])
    assert client.get("/api/v1/audit/dashboard", headers=headers).status_code == 200
    assert client.get("/api/v1/students", headers=headers).status_code == 200


def test_student_cannot_open_foreign_session(client, auth_on):
    stud = _login(client, "stud_02", "themis2026")  # stud_aai_001
    headers = _bearer(stud["token"])
    own = client.get(f"/api/v1/session/active/{stud['student_id']}", headers=headers)
    assert own.status_code == 200
    foreign = client.get("/api/v1/session/active/stud_aai_042", headers=headers)
    assert foreign.status_code == 403
    start_foreign = client.post("/api/v1/session/start", headers=headers, json={
        "student_id": "stud_aai_042", "course_id": "prog_ai_2026", "topic_id": "week_09_deep_learning",
    })
    assert start_foreign.status_code == 403


# ---------------------------------------------------------------------
# Жизненный цикл сессии
# ---------------------------------------------------------------------

MSGS = [
    "Переобучение возникает, когда сеть запоминает шум выборки и ко-адаптация нейронов растёт.",
    "Dropout случайно выключает нейроны, поэтому сеть не может полагаться на конкретные связи.",
    "Если выключать 80% нейронов, эффективная емкость падает и начинается underfitting.",
    "Для широких слоёв можно ставить больший dropout, а для узких меньший, чтобы сохранить емкость.",
]


def _start(client, sid="stud_aai_003"):
    resp = client.post("/api/v1/session/start", json={
        "student_id": sid, "course_id": "prog_ai_2026", "topic_id": "week_09_deep_learning", "force_open": True,
    })
    assert resp.status_code == 200
    return resp.json()


def test_finish_requires_minimum_turns(client):
    sess = _start(client)
    client.post("/api/v1/dialog/turn", json={"session_id": sess["session_id"], "student_message": MSGS[0]})
    resp = client.post("/api/v1/session/finish", json={"session_id": sess["session_id"]})
    assert resp.status_code == 400


def test_result_hidden_until_finish_and_dialog_closed_after(client):
    sess = _start(client)
    sid = sess["session_id"]
    for m in MSGS:
        r = client.post("/api/v1/dialog/turn", json={"session_id": sid, "student_message": m})
        assert r.status_code == 200

    active = client.get("/api/v1/session/active/stud_aai_003").json()
    assert active["status"] == "MIN_REACHED"
    assert active["result"] is None  # до завершения результат студенту не показывается

    fin = client.post("/api/v1/session/finish", json={"session_id": sid})
    assert fin.status_code == 200
    body = fin.json()
    assert body["status"] == "FINALIZED"
    assert body["result"] is not None
    assert body["result"]["ai_depth_score"] is not None

    after = client.get("/api/v1/session/active/stud_aai_003").json()
    assert after["finalized"] is True
    assert after["result"] is not None

    closed = client.post("/api/v1/dialog/turn", json={"session_id": sid, "student_message": "Ещё одна мысль про dropout"})
    assert closed.status_code == 409


def test_server_timer_closes_dialog(client):
    sess = _start(client)
    sid = sess["session_id"]
    for m in MSGS[:2]:
        client.post("/api/v1/dialog/turn", json={"session_id": sid, "student_message": m})
    # Сдвигаем старт сессии за пределы окна урока
    db_sessions[sid]["started_at"] = time.time() - settings.SCHEDULE_WINDOW_MINUTES * 60 - 5
    resp = client.post("/api/v1/dialog/turn", json={"session_id": sid, "student_message": MSGS[2]})
    assert resp.status_code == 409
    assert "истекло" in resp.json()["detail"]


def test_extra_turns_do_not_lower_final_score(client):
    """Ответы после минимума и финальный аудит не понижают S_depth предварительного аудита."""
    sess = _start(client)
    sid = sess["session_id"]
    for m in MSGS[:3]:
        client.post("/api/v1/dialog/turn", json={"session_id": sid, "student_message": m})
    rec = db_records.get_record("stud_aai_003", "prog_ai_2026", "week_09_deep_learning")
    preliminary = rec.ai_depth_score
    assert preliminary is not None

    for m in ["Спасибо, понял.", MSGS[3]]:
        client.post("/api/v1/dialog/turn", json={"session_id": sid, "student_message": m})
    fin = client.post("/api/v1/session/finish", json={"session_id": sid}).json()
    assert fin["result"]["ai_depth_score"] >= preliminary
