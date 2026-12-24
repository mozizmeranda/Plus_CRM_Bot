# calendar_api/feed.py
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query

from calendar_api.auth import require_content_admin
from config.feed_market import (
    FeedPageResponse,
    FeedPostCreate,
    FeedPostResponse,
    FeedPostType,
    FeedPostUpdate,
)
from database.database import db

ADMIN_RESPONSES = {
    401: {"description": "Не передан или некорректен заголовок X-Telegram-Id"},
    403: {"description": "Недостаточно прав (требуется роль admin)"},
}

public_router = APIRouter(prefix="/feed", tags=["Feed"])
admin_router = APIRouter(
    prefix="/admin/feed",
    tags=["Admin Feed"],
    dependencies=[Depends(require_content_admin)],
    responses=ADMIN_RESPONSES,
)


@public_router.get(
    "",
    response_model=FeedPageResponse,
    summary="Лента опубликованных постов",
)
async def list_public_feed(
    type: Optional[FeedPostType] = Query(default=None, description="Фильтр по типу: tournament | news | announcement"),
    page: int = Query(default=1, ge=1, description="Номер страницы"),
    page_size: int = Query(default=20, ge=1, le=100, description="Размер страницы (макс. 100)"),
):
    """Возвращает опубликованные посты: сначала закреплённые, затем новые."""
    return await db.list_feed_posts(
        published_only=True,
        post_type=type.value if type else None,
        page=page,
        page_size=page_size,
    )


@public_router.get(
    "/{post_id}",
    response_model=FeedPostResponse,
    summary="Получить опубликованный пост",
    responses={404: {"description": "Пост не найден или не опубликован"}},
)
async def get_public_feed_post(post_id: int):
    post = await db.get_feed_post(post_id, published_only=True)
    if not post:
        raise HTTPException(status_code=404, detail="Feed post not found")
    return post


@admin_router.get(
    "",
    response_model=FeedPageResponse,
    summary="Список всех постов (включая черновики)",
)
async def list_admin_feed(
    type: Optional[FeedPostType] = Query(default=None, description="Фильтр по типу"),
    page: int = Query(default=1, ge=1, description="Номер страницы"),
    page_size: int = Query(default=20, ge=1, le=100, description="Размер страницы (макс. 100)"),
):
    return await db.list_feed_posts(
        published_only=False,
        post_type=type.value if type else None,
        page=page,
        page_size=page_size,
    )


@admin_router.get(
    "/{post_id}",
    response_model=FeedPostResponse,
    summary="Получить любой пост по ID",
    responses={404: {"description": "Пост не найден"}},
)
async def get_admin_feed_post(post_id: int):
    post = await db.get_feed_post(post_id, published_only=False)
    if not post:
        raise HTTPException(status_code=404, detail="Feed post not found")
    return post


@admin_router.post(
    "",
    response_model=FeedPostResponse,
    status_code=201,
    summary="Создать пост в ленте",
    responses={422: {"description": "Ошибка валидации полей или URL"}},
)
async def create_admin_feed_post(body: FeedPostCreate):
    data = body.model_dump()
    data["type"] = body.type.value
    data["images"] = [str(u) for u in body.images]
    data["event_date"] = body.event_date.isoformat() if body.event_date else None
    data["external_link"] = str(body.external_link) if body.external_link else None
    return await db.create_feed_post(data)


@admin_router.patch(
    "/{post_id}",
    response_model=FeedPostResponse,
    summary="Обновить пост в ленте",
    responses={404: {"description": "Пост не найден"}, 422: {"description": "Ошибка валидации"}},
)
async def update_admin_feed_post(post_id: int, body: FeedPostUpdate):
    data = body.model_dump(exclude_unset=True)
    if "type" in data and data["type"] is not None:
        data["type"] = body.type.value
    if "images" in data and data["images"] is not None:
        data["images"] = [str(u) for u in body.images]
    if "event_date" in data and data["event_date"] is not None:
        data["event_date"] = body.event_date.isoformat()
    if "external_link" in data and data["external_link"] is not None:
        data["external_link"] = str(body.external_link)

    updated = await db.update_feed_post(post_id, data)
    if not updated:
        raise HTTPException(status_code=404, detail="Feed post not found")
    return updated


@admin_router.delete(
    "/{post_id}",
    summary="Удалить пост",
    responses={404: {"description": "Пост не найден"}},
)
async def delete_admin_feed_post(post_id: int):
    deleted = await db.delete_feed_post(post_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Feed post not found")
    return {"deleted": True, "id": post_id}
