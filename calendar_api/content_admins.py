# calendar_api/content_admins.py
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from calendar_api.auth import require_content_admin
from config import config
from database.database import db

router = APIRouter(
    prefix="/admin/content-admins",
    tags=["Content Admins"],
    dependencies=[Depends(require_content_admin)],
    responses={
        401: {"description": "Не передан или некорректен заголовок X-Telegram-Id"},
        403: {"description": "Нет прав контент-админа"},
    },
)


class ContentAdminCreate(BaseModel):
    telegram_id: int = Field(..., description="Telegram ID пользователя")
    note: Optional[str] = Field(default=None, max_length=255, description="Комментарий (кто это)")


@router.get("", summary="Список админов с доступом к Feed, Market и Excel")
async def list_content_admins():
    rows = await db.execute(
        "SELECT telegram_id, note, created_by, created_at FROM content_admins ORDER BY created_at DESC",
        fetchall=True,
    ) or []
    return {
        "super_admin_id": config.ADMIN_ID or None,
        "content_admins": [
            {
                "telegram_id": r[0],
                "note": r[1],
                "created_by": r[2],
                "created_at": r[3],
            }
            for r in rows
        ],
    }


@router.post("", status_code=201, summary="Добавить контент-админа")
async def add_content_admin(
    body: ContentAdminCreate,
    requester_id: int = Depends(require_content_admin),
):
    async with db._tx_lock:
        await db.connection.execute(
            """INSERT INTO content_admins (telegram_id, note, created_by)
               VALUES (?, ?, ?)
               ON CONFLICT(telegram_id) DO UPDATE SET note=COALESCE(excluded.note, content_admins.note)""",
            (body.telegram_id, body.note, requester_id),
        )
        await db.connection.commit()
    return {"telegram_id": body.telegram_id, "note": body.note, "created_by": requester_id}


@router.delete("/{telegram_id}", summary="Удалить контент-админа")
async def remove_content_admin(
    telegram_id: int,
    requester_id: int = Depends(require_content_admin),
):
    if config.ADMIN_ID and telegram_id == config.ADMIN_ID:
        raise HTTPException(status_code=400, detail="Cannot remove global ADMIN_ID")
    if telegram_id == requester_id:
        raise HTTPException(status_code=400, detail="Cannot remove yourself")
    async with db._tx_lock:
        await db.connection.execute("DELETE FROM content_admins WHERE telegram_id=?", (telegram_id,))
        await db.connection.commit()
    return {"deleted": True, "telegram_id": telegram_id}
