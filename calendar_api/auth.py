# calendar_api/auth.py
"""
Авторизация администратора через X-Telegram-Id (совместимо с кнопкой Authorize в Swagger).
"""
from typing import List
from fastapi import HTTPException, Security, status
from fastapi.security import APIKeyHeader

from config import config
from database.database import db

telegram_id_header = APIKeyHeader(
    name="X-Telegram-Id",
    auto_error=False,
    description="Telegram ID администратора",
)


async def is_user_admin(telegram_id: int) -> bool:
    if config.ADMIN_ID and telegram_id == config.ADMIN_ID:
        return True
    row = await db.execute(
        "SELECT 1 FROM calendar_members WHERE telegram_id=? AND role='admin' LIMIT 1",
        (telegram_id,),
        fetchone=True,
    )
    return row is not None


async def is_content_admin(telegram_id: int) -> bool:
    """Доступ к Feed, Market, Content Admins и Excel-экспорту."""
    if config.ADMIN_ID and telegram_id == config.ADMIN_ID:
        return True
    row = await db.execute(
        "SELECT 1 FROM content_admins WHERE telegram_id=? LIMIT 1",
        (telegram_id,),
        fetchone=True,
    )
    return row is not None


async def get_all_content_admin_ids() -> List[int]:
    """Возвращает уникальные Telegram ID всех контент-админов (+ ADMIN_ID)."""
    rows = await db.execute("SELECT telegram_id FROM content_admins", fetchall=True) or []
    ids = {r[0] for r in rows}
    if config.ADMIN_ID:
        ids.add(config.ADMIN_ID)
    return sorted(ids)


def _parse_telegram_id(raw_telegram_id: str | None) -> int:
    if not raw_telegram_id or not raw_telegram_id.strip():
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required: X-Telegram-Id header is missing",
        )
    try:
        return int(raw_telegram_id.strip())
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid X-Telegram-Id header: integer expected",
        )


async def require_admin(raw_telegram_id: str | None = Security(telegram_id_header)) -> int:
    tg_id = _parse_telegram_id(raw_telegram_id)
    if not await is_user_admin(tg_id):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Admin role required",
        )
    return tg_id


async def require_content_admin(raw_telegram_id: str | None = Security(telegram_id_header)) -> int:
    """Проверяет доступ к Feed, Market и Excel-экспорту (ADMIN_ID или таблица content_admins)."""
    tg_id = _parse_telegram_id(raw_telegram_id)
    if not await is_content_admin(tg_id):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Content admin access required (Feed / Market)",
        )
    return tg_id
