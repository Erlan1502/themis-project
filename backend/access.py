"""
access.py

Ролевая авторизация API Themis Project (v2.1).

Источники личности вызывающего:
1. Веб-сессия: заголовок `Authorization: Bearer themis_sess_...` или query `?token=` (для EventSource).
2. Telegram Mini App: подписанный initData (`Authorization: tma ...`, `X-Telegram-Init-Data`, `?init_data=`).

Флаг settings.REQUIRE_AUTH:
- True (по умолчанию): эндпоинты преподавателя требуют роль teacher, студенческие — владельца сессии.
- False: проверки отключены (юнит-тесты, локальная отладка).
"""

from typing import Any, Dict, Optional

from fastapi import HTTPException, Request

from backend.config import settings
from backend.database import get_auth_session


def _bearer_token(request: Request) -> str:
    auth = request.headers.get("Authorization", "")
    parts = auth.split(maxsplit=1)
    if len(parts) == 2 and parts[0].lower() == "bearer" and "hash=" not in parts[1]:
        return parts[1].strip()
    return request.query_params.get("token", "").strip()


def _has_tma_credentials(request: Request) -> bool:
    auth = request.headers.get("Authorization", "")
    return (
        auth.lower().startswith("tma ")
        or "hash=" in auth
        or bool(request.headers.get("X-Telegram-Init-Data"))
        or bool(request.query_params.get("init_data"))
    )


async def get_caller(request: Request) -> Optional[Dict[str, Any]]:
    """Возвращает {'role', 'student_id', 'via'} или None для анонимного запроса."""
    token = _bearer_token(request)
    if token:
        sess = get_auth_session(token)
        if sess:
            return {"role": sess.get("role", "student"), "student_id": sess.get("student_id"), "via": "web"}

    if _has_tma_credentials(request):
        from backend.tma_auth import resolve_student_context
        student_id = await resolve_student_context(request)  # 401 при невалидной подписи
        return {"role": "student", "student_id": student_id, "via": "tma"}

    return None


async def require_teacher(request: Request) -> Optional[Dict[str, Any]]:
    """FastAPI-зависимость: доступ только преподавателю."""
    if not settings.REQUIRE_AUTH:
        return None
    caller = await get_caller(request)
    if caller is None:
        raise HTTPException(status_code=401, detail="Требуется вход преподавателя.")
    if caller["role"] != "teacher":
        raise HTTPException(status_code=403, detail="Доступно только преподавателю.")
    return caller


async def require_student_access(request: Request, student_id: Optional[str]) -> Optional[Dict[str, Any]]:
    """Доступ к данным студента: сам студент или преподаватель."""
    if not settings.REQUIRE_AUTH:
        return None
    caller = await get_caller(request)
    if caller is None:
        raise HTTPException(status_code=401, detail="Требуется вход.")
    if caller["role"] == "teacher":
        return caller
    if not student_id or caller.get("student_id") != student_id:
        raise HTTPException(status_code=403, detail="Нет доступа к данным другого студента.")
    return caller
