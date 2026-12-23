# calendar_api/auth.py
"""
Авторизация администратора через X-Telegram-Id (совместимо с кнопкой Authorize в Swagger).
"""
from fastapi import HTTPException, Security, status
from fastapi.security import APIKeyHeader

from config import config
from database.database import db

telegram_id_header = APIKeyHeader(
    name="X-Telegram-Id",
    auto_error=False,
    description="Telegram ID администратора (например, из config.ADMIN_ID или calendar_members с role='admin')",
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


async def require_admin(raw_telegram_id: str | None = Security(telegram_id_header)) -> int:
    """
    Проверяет заголовок X-Telegram-Id и роль администратора:
    - 401: заголовок отсутствует или не является целым числом
    - 403: пользователь не имеет роли admin
    """
    if not raw_telegram_id or not raw_telegram_id.strip():
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required: X-Telegram-Id header is missing",
        )
    try:
        tg_id = int(raw_telegram_id.strip())
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid X-Telegram-Id header: integer expected",
        )

    if not await is_user_admin(tg_id):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Admin role required",
        )
    return tg_id
