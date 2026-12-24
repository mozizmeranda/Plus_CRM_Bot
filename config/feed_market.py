# config/feed_market.py
from datetime import date, datetime
from decimal import Decimal
from enum import Enum
from typing import List, Optional

from pydantic import AnyHttpUrl, BaseModel, ConfigDict, Field, model_validator


# ─── Feed Schemas ────────────────────────────────────────────────────────────

class FeedPostType(str, Enum):
    tournament = "tournament"
    news = "news"
    announcement = "announcement"


class FeedPostCreate(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "title": "Открытый зимний турнир Tashkent Open",
                "text": "Регистрация открыта до 28 декабря. Призовой фонд и сетка по ссылке.",
                "type": "tournament",
                "images": [
                    "https://example.com/images/tournament-cover.jpg",
                    "https://example.com/images/courts.jpg",
                ],
                "event_date": "2026-12-30",
                "location": "Стадион Старт",
                "external_link": "https://example.com/register",
                "is_published": True,
                "is_pinned": False,
            }
        }
    )

    title: Optional[str] = Field(default=None, max_length=200, description="Заголовок (необязательно, до 200 символов)")
    text: str = Field(..., min_length=1, description="Текст поста (обязательно)")
    type: FeedPostType = Field(..., description="Тип поста: tournament | news | announcement")
    images: List[AnyHttpUrl] = Field(..., min_length=1, max_length=10, description="Упорядоченный список URL (1–10)")
    event_date: Optional[date] = Field(default=None, description="Дата события (для турниров)")
    location: Optional[str] = Field(default=None, max_length=255, description="Место проведения")
    external_link: Optional[AnyHttpUrl] = Field(default=None, description="Внешняя ссылка (регистрация, сетка)")
    is_published: bool = Field(default=False, description="Опубликован ли пост")
    is_pinned: bool = Field(default=False, description="Закреплён ли пост наверху")


class FeedPostUpdate(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "title": "Обновлённое расписание турнира",
                "is_published": True,
                "is_pinned": True,
            }
        }
    )

    title: Optional[str] = Field(default=None, max_length=200, description="Заголовок (до 200 символов)")
    text: Optional[str] = Field(default=None, min_length=1, description="Текст поста")
    type: Optional[FeedPostType] = Field(default=None, description="Тип поста")
    images: Optional[List[AnyHttpUrl]] = Field(
        default=None, min_length=1, max_length=10, description="Заменяет весь список изображений (1–10 URL)"
    )
    event_date: Optional[date] = Field(default=None, description="Дата события")
    location: Optional[str] = Field(default=None, max_length=255, description="Место проведения")
    external_link: Optional[AnyHttpUrl] = Field(default=None, description="Внешняя ссылка")
    is_published: Optional[bool] = Field(default=None, description="Опубликован ли пост")
    is_pinned: Optional[bool] = Field(default=None, description="Закреплён ли пост")


class FeedPostResponse(BaseModel):
    id: int
    title: Optional[str]
    text: str
    type: FeedPostType
    images: List[str]
    event_date: Optional[str]
    location: Optional[str]
    external_link: Optional[str]
    is_published: bool
    is_pinned: bool
    created_at: str
    updated_at: str


class FeedPageResponse(BaseModel):
    items: List[FeedPostResponse]
    total: int
    page: int
    page_size: int
    pages: int


# ─── Market Schemas ──────────────────────────────────────────────────────────

class MarketCondition(str, Enum):
    new = "new"
    like_new = "like_new"
    good = "good"
    fair = "fair"


class MarketItemStatus(str, Enum):
    draft = "draft"
    active = "active"
    reserved = "reserved"
    sold = "sold"
    archived = "archived"


class MarketSort(str, Enum):
    newest = "newest"
    price_asc = "price_asc"
    price_desc = "price_desc"


class MarketCategoryCreate(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "name": "Тренажёры и пушки",
                "slug": "ball-machines",
                "sort_order": 9,
                "is_active": True,
            }
        }
    )

    name: str = Field(..., min_length=1, max_length=100, description="Название категории")
    slug: str = Field(..., min_length=1, max_length=100, pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$", description="Уникальный slug (латиница, цифры, дефис)")
    sort_order: int = Field(default=0, description="Порядок сортировки")
    is_active: bool = Field(default=True, description="Активна ли категория")


class MarketCategoryUpdate(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=100)
    slug: Optional[str] = Field(default=None, min_length=1, max_length=100, pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
    sort_order: Optional[int] = None
    is_active: Optional[bool] = None


class MarketCategoryResponse(BaseModel):
    id: int
    name: str
    slug: str
    sort_order: int
    is_active: bool


def _clean_contact(val: Optional[str]) -> Optional[str]:
    if val is None:
        return None
    stripped = val.strip()
    return stripped or None


class MarketItemCreate(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "title": "Ракетка Wilson Blade 98 v8",
                "description": "Вес 305 г, ручка L3, натянуты свежие струны Luxilon ALU Power.",
                "category_id": 1,
                "price": "1800000",
                "currency": "UZS",
                "is_negotiable": True,
                "condition": "like_new",
                "brand": "Wilson",
                "size": "L3",
                "city": "Ташкент",
                "images": [
                    "https://example.com/images/blade-1.jpg",
                    "https://example.com/images/blade-2.jpg",
                ],
                "seller_name": "Азиз",
                "seller_phone": "+998901234567",
                "seller_telegram": "@aziz_tennis",
                "is_trusted_seller": True,
                "status": "active",
            }
        }
    )

    title: str = Field(..., min_length=1, max_length=200, description="Название товара")
    description: str = Field(..., min_length=1, description="Описание товара")
    category_id: int = Field(..., ge=1, description="ID категории")
    price: Decimal = Field(..., ge=0, description="Цена (>= 0)")
    currency: str = Field(default="UZS", min_length=1, max_length=10, description="Валюта (по умолчанию UZS)")
    is_negotiable: bool = Field(default=False, description="Возможен ли торг")
    condition: MarketCondition = Field(..., description="Состояние: new | like_new | good | fair")
    brand: Optional[str] = Field(default=None, max_length=100, description="Бренд")
    size: Optional[str] = Field(default=None, max_length=50, description="Размер")
    city: Optional[str] = Field(default=None, max_length=100, description="Город")
    images: List[AnyHttpUrl] = Field(..., min_length=1, max_length=10, description="Список URL (1–10), первое фото — обложка")
    seller_name: str = Field(..., min_length=1, max_length=120, description="Имя продавца")
    seller_phone: Optional[str] = Field(default=None, max_length=50, description="Телефон продавца")
    seller_telegram: Optional[str] = Field(default=None, max_length=100, description="Telegram продавца")
    is_trusted_seller: bool = Field(default=False, description="Доверенный продавец / проверенный источник")
    status: MarketItemStatus = Field(default=MarketItemStatus.draft, description="Статус: draft | active | reserved | sold | archived")

    @model_validator(mode="after")
    def validate_contact(self) -> "MarketItemCreate":
        self.seller_phone = _clean_contact(self.seller_phone)
        self.seller_telegram = _clean_contact(self.seller_telegram)
        self.currency = self.currency.strip().upper()
        if not self.seller_phone and not self.seller_telegram:
            raise ValueError("At least one seller contact (seller_phone or seller_telegram) is required")
        return self


class MarketItemUpdate(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "price": "1650000",
                "status": "reserved",
            }
        }
    )

    title: Optional[str] = Field(default=None, min_length=1, max_length=200)
    description: Optional[str] = Field(default=None, min_length=1)
    category_id: Optional[int] = Field(default=None, ge=1)
    price: Optional[Decimal] = Field(default=None, ge=0)
    currency: Optional[str] = Field(default=None, min_length=1, max_length=10)
    is_negotiable: Optional[bool] = None
    condition: Optional[MarketCondition] = None
    brand: Optional[str] = Field(default=None, max_length=100)
    size: Optional[str] = Field(default=None, max_length=50)
    city: Optional[str] = Field(default=None, max_length=100)
    images: Optional[List[AnyHttpUrl]] = Field(default=None, min_length=1, max_length=10)
    seller_name: Optional[str] = Field(default=None, min_length=1, max_length=120)
    seller_phone: Optional[str] = Field(default=None, max_length=50)
    seller_telegram: Optional[str] = Field(default=None, max_length=100)
    is_trusted_seller: Optional[bool] = None
    status: Optional[MarketItemStatus] = None


class MarketItemResponse(BaseModel):
    id: int
    title: str
    description: str
    category_id: int
    category: MarketCategoryResponse
    price: float
    currency: str
    is_negotiable: bool
    condition: MarketCondition
    brand: Optional[str]
    size: Optional[str]
    city: Optional[str]
    images: List[str]
    seller_name: str
    seller_phone: Optional[str]
    seller_telegram: Optional[str]
    is_trusted_seller: bool
    status: MarketItemStatus
    created_at: str
    updated_at: str


class MarketItemsPageResponse(BaseModel):
    items: List[MarketItemResponse]
    total: int
    page: int
    page_size: int
    pages: int
