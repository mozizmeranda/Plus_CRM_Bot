# calendar_api/market.py
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query

from calendar_api.auth import require_content_admin
from config.feed_market import (
    MarketCategoryCreate,
    MarketCategoryResponse,
    MarketCategoryUpdate,
    MarketCondition,
    MarketItemCreate,
    MarketItemResponse,
    MarketItemsPageResponse,
    MarketItemStatus,
    MarketItemUpdate,
    MarketSort,
    _clean_contact,
)
from database.database import db

ADMIN_RESPONSES = {
    401: {"description": "Не передан или некорректен заголовок X-Telegram-Id"},
    403: {"description": "Недостаточно прав (требуется роль admin)"},
}

public_router = APIRouter(prefix="/market", tags=["Market"])
admin_router = APIRouter(
    prefix="/admin/market",
    tags=["Admin Market"],
    dependencies=[Depends(require_content_admin)],
    responses=ADMIN_RESPONSES,
)


# ─── Public Market ───────────────────────────────────────────────────────────

@public_router.get(
    "/categories",
    response_model=List[MarketCategoryResponse],
    summary="Список активных категорий маркета",
)
async def list_public_categories():
    return await db.list_market_categories(active_only=True)


@public_router.get(
    "/items",
    response_model=MarketItemsPageResponse,
    summary="Каталог товаров (active и reserved)",
)
async def list_public_items(
    category: Optional[str] = Query(default=None, description="Slug категории"),
    condition: Optional[MarketCondition] = Query(default=None, description="Состояние: new | like_new | good | fair"),
    price_min: Optional[float] = Query(default=None, ge=0, description="Минимальная цена"),
    price_max: Optional[float] = Query(default=None, ge=0, description="Максимальная цена"),
    currency: Optional[str] = Query(default=None, description="Валюта (при фильтре/сортировке по цене по умолчанию UZS)"),
    brand: Optional[str] = Query(default=None, description="Бренд"),
    city: Optional[str] = Query(default=None, description="Город"),
    is_trusted_seller: Optional[bool] = Query(default=None, description="Только от доверенных продавцов"),
    q: Optional[str] = Query(default=None, description="Поиск по названию и описанию"),
    sort: MarketSort = Query(default=MarketSort.newest, description="Сортировка: newest | price_asc | price_desc"),
    page: int = Query(default=1, ge=1, description="Номер страницы"),
    page_size: int = Query(default=20, ge=1, le=100, description="Размер страницы (макс. 100)"),
):
    return await db.list_market_items(
        public_only=True,
        category_slug=category,
        condition=condition.value if condition else None,
        price_min=price_min,
        price_max=price_max,
        currency=currency,
        brand=brand,
        city=city,
        is_trusted_seller=is_trusted_seller,
        q=q,
        sort=sort.value,
        page=page,
        page_size=page_size,
    )


@public_router.get(
    "/items/{item_id}",
    response_model=MarketItemResponse,
    summary="Карточка товара",
    responses={404: {"description": "Товар не найден, скрыт или категория неактивна"}},
)
async def get_public_item(item_id: int):
    item = await db.get_market_item(item_id, public_only=True)
    if not item:
        raise HTTPException(status_code=404, detail="Market item not found")
    return item


# ─── Admin Market Categories ─────────────────────────────────────────────────

@admin_router.get(
    "/categories",
    response_model=List[MarketCategoryResponse],
    summary="Все категории маркета (включая неактивные)",
)
async def list_admin_categories():
    return await db.list_market_categories(active_only=False)


@admin_router.post(
    "/categories",
    response_model=MarketCategoryResponse,
    status_code=201,
    summary="Создать категорию",
    responses={409: {"description": "Категория с таким slug уже существует"}},
)
async def create_admin_category(body: MarketCategoryCreate):
    existing = await db.get_market_category_by_slug(body.slug)
    if existing:
        raise HTTPException(status_code=409, detail=f"Category with slug '{body.slug}' already exists")
    return await db.create_market_category(body.model_dump())


@admin_router.patch(
    "/categories/{category_id}",
    response_model=MarketCategoryResponse,
    summary="Обновить категорию",
    responses={404: {"description": "Категория не найдена"}, 409: {"description": "Конфликт slug"}},
)
async def update_admin_category(category_id: int, body: MarketCategoryUpdate):
    data = body.model_dump(exclude_unset=True)
    if "slug" in data and data["slug"] is not None:
        other = await db.get_market_category_by_slug(data["slug"])
        if other and other["id"] != category_id:
            raise HTTPException(status_code=409, detail=f"Category with slug '{data['slug']}' already exists")
    updated = await db.update_market_category(category_id, data)
    if not updated:
        raise HTTPException(status_code=404, detail="Category not found")
    return updated


@admin_router.delete(
    "/categories/{category_id}",
    summary="Удалить категорию",
    responses={
        404: {"description": "Категория не найдена"},
        409: {"description": "К категории привязаны товары — удаление невозможно"},
    },
)
async def delete_admin_category(category_id: int):
    existing = await db.get_market_category(category_id)
    if not existing:
        raise HTTPException(status_code=404, detail="Category not found")
    items_count = await db.count_items_in_category(category_id)
    if items_count > 0:
        raise HTTPException(
            status_code=409,
            detail=f"Cannot delete category '{existing['name']}': {items_count} item(s) belong to it",
        )
    await db.delete_market_category(category_id)
    return {"deleted": True, "id": category_id}


# ─── Admin Market Items ──────────────────────────────────────────────────────

@admin_router.get(
    "/items",
    response_model=MarketItemsPageResponse,
    summary="Список всех товаров (с фильтром по статусу)",
)
async def list_admin_items(
    status: Optional[MarketItemStatus] = Query(default=None, description="Фильтр по статусу"),
    page: int = Query(default=1, ge=1, description="Номер страницы"),
    page_size: int = Query(default=20, ge=1, le=100, description="Размер страницы (макс. 100)"),
):
    return await db.list_market_items(
        public_only=False,
        status_filter=status.value if status else None,
        page=page,
        page_size=page_size,
    )


@admin_router.get(
    "/items/{item_id}",
    response_model=MarketItemResponse,
    summary="Получить товар по ID",
    responses={404: {"description": "Товар не найден"}},
)
async def get_admin_item(item_id: int):
    item = await db.get_market_item(item_id, public_only=False)
    if not item:
        raise HTTPException(status_code=404, detail="Market item not found")
    return item


@admin_router.post(
    "/items",
    response_model=MarketItemResponse,
    status_code=201,
    summary="Создать товар",
    responses={404: {"description": "Категория не найдена"}, 422: {"description": "Ошибка валидации"}},
)
async def create_admin_item(body: MarketItemCreate):
    cat = await db.get_market_category(body.category_id)
    if not cat:
        raise HTTPException(status_code=404, detail="Category not found")
    data = body.model_dump()
    data["condition"] = body.condition.value
    data["status"] = body.status.value
    data["images"] = [str(u) for u in body.images]
    return await db.create_market_item(data)


@admin_router.patch(
    "/items/{item_id}",
    response_model=MarketItemResponse,
    summary="Обновить товар",
    responses={404: {"description": "Товар или категория не найдены"}, 422: {"description": "Ошибка валидации"}},
)
async def update_admin_item(item_id: int, body: MarketItemUpdate):
    existing = await db.get_market_item(item_id, public_only=False)
    if not existing:
        raise HTTPException(status_code=404, detail="Market item not found")

    data = body.model_dump(exclude_unset=True)
    if "category_id" in data:
        cat = await db.get_market_category(data["category_id"])
        if not cat:
            raise HTTPException(status_code=404, detail="Category not found")
    if "condition" in data and data["condition"] is not None:
        data["condition"] = body.condition.value
    if "status" in data and data["status"] is not None:
        data["status"] = body.status.value
    if "currency" in data and data["currency"] is not None:
        data["currency"] = body.currency.strip().upper()
    if "images" in data and data["images"] is not None:
        data["images"] = [str(u) for u in body.images]
    if "seller_phone" in data:
        data["seller_phone"] = _clean_contact(data["seller_phone"])
    if "seller_telegram" in data:
        data["seller_telegram"] = _clean_contact(data["seller_telegram"])

    eff_phone = data["seller_phone"] if "seller_phone" in data else existing["seller_phone"]
    eff_tg = data["seller_telegram"] if "seller_telegram" in data else existing["seller_telegram"]
    if not eff_phone and not eff_tg:
        raise HTTPException(
            status_code=422,
            detail="At least one seller contact (seller_phone or seller_telegram) is required",
        )

    return await db.update_market_item(item_id, data)


@admin_router.delete(
    "/items/{item_id}",
    summary="Удалить товар",
    responses={404: {"description": "Товар не найден"}},
)
async def delete_admin_item(item_id: int):
    deleted = await db.delete_market_item(item_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Market item not found")
    return {"deleted": True, "id": item_id}
