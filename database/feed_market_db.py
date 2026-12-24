# database/feed_market_db.py
import math
from datetime import datetime
from typing import Dict, List, Optional
from zoneinfo import ZoneInfo

tashkent_tz = ZoneInfo("Asia/Tashkent")


def _now_str() -> str:
    return datetime.now(tashkent_tz).strftime("%Y-%m-%d %H:%M:%S")


class FeedMarketDbMixin:
    """Методы БД для разделов Лента (Feed) и Маркет (Market) без N+1 запросов."""

    # ── Feed ─────────────────────────────────────────────────────────────────

    async def _load_feed_images_map(self, post_ids: List[int]) -> Dict[int, List[str]]:
        if not post_ids:
            return {}
        ph = ", ".join("?" * len(post_ids))
        rows = await self.execute(
            f"""SELECT post_id, url
                FROM feed_post_images
                WHERE post_id IN ({ph})
                ORDER BY post_id ASC, sort_order ASC, id ASC""",
            tuple(post_ids),
            fetchall=True,
        ) or []
        img_map: Dict[int, List[str]] = {pid: [] for pid in post_ids}
        for pid, url in rows:
            img_map.setdefault(pid, []).append(url)
        return img_map

    @staticmethod
    def _feed_row_to_dict(r: tuple, images: List[str]) -> dict:
        return {
            "id": r[0],
            "title": r[1],
            "text": r[2],
            "type": r[3],
            "images": images,
            "event_date": r[4],
            "location": r[5],
            "external_link": r[6],
            "is_published": bool(r[7]),
            "is_pinned": bool(r[8]),
            "created_at": r[9],
            "updated_at": r[10],
        }

    async def list_feed_posts(
        self,
        published_only: bool,
        post_type: Optional[str] = None,
        page: int = 1,
        page_size: int = 20,
    ) -> dict:
        where_parts = []
        params: list = []
        if published_only:
            where_parts.append("is_published = 1")
        if post_type:
            where_parts.append("type = ?")
            params.append(post_type)
        where_sql = f"WHERE {' AND '.join(where_parts)}" if where_parts else ""

        count_row = await self.execute(
            f"SELECT COUNT(*) FROM feed_posts {where_sql}",
            tuple(params),
            fetchone=True,
        )
        total = count_row[0] if count_row else 0
        pages = max(1, math.ceil(total / page_size)) if total else 0
        offset = (page - 1) * page_size

        rows = await self.execute(
            f"""SELECT id, title, text, type, event_date, location, external_link,
                       is_published, is_pinned, created_at, updated_at
                FROM feed_posts
                {where_sql}
                ORDER BY is_pinned DESC, created_at DESC, id DESC
                LIMIT ? OFFSET ?""",
            (*params, page_size, offset),
            fetchall=True,
        ) or []

        post_ids = [r[0] for r in rows]
        img_map = await self._load_feed_images_map(post_ids)
        items = [self._feed_row_to_dict(r, img_map.get(r[0], [])) for r in rows]

        return {
            "items": items,
            "total": total,
            "page": page,
            "page_size": page_size,
            "pages": pages,
        }

    async def get_feed_post(self, post_id: int, published_only: bool = False) -> Optional[dict]:
        sql = """SELECT id, title, text, type, event_date, location, external_link,
                        is_published, is_pinned, created_at, updated_at
                 FROM feed_posts WHERE id=?"""
        if published_only:
            sql += " AND is_published = 1"
        row = await self.execute(sql, (post_id,), fetchone=True)
        if not row:
            return None
        img_map = await self._load_feed_images_map([row[0]])
        return self._feed_row_to_dict(row, img_map.get(row[0], []))

    async def create_feed_post(self, data: dict) -> dict:
        now = _now_str()
        async with self._tx_lock:
            await self.connection.execute(
                """INSERT INTO feed_posts
                   (title, text, type, event_date, location, external_link,
                    is_published, is_pinned, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    data.get("title"),
                    data["text"],
                    data["type"],
                    data.get("event_date"),
                    data.get("location"),
                    data.get("external_link"),
                    1 if data.get("is_published") else 0,
                    1 if data.get("is_pinned") else 0,
                    now,
                    now,
                ),
            )
            row = await self.execute("SELECT last_insert_rowid()", fetchone=True)
            post_id = row[0]
            for idx, url in enumerate(data["images"]):
                await self.connection.execute(
                    "INSERT INTO feed_post_images (post_id, url, sort_order) VALUES (?, ?, ?)",
                    (post_id, url, idx),
                )
            await self.connection.commit()
        return await self.get_feed_post(post_id, published_only=False)

    async def update_feed_post(self, post_id: int, data: dict) -> Optional[dict]:
        existing = await self.get_feed_post(post_id, published_only=False)
        if not existing:
            return None

        updates = ["updated_at=?"]
        params: list = [_now_str()]
        for field in ("title", "text", "type", "event_date", "location", "external_link"):
            if field in data:
                updates.append(f"{field}=?")
                params.append(data[field])
        for bool_field in ("is_published", "is_pinned"):
            if bool_field in data and data[bool_field] is not None:
                updates.append(f"{bool_field}=?")
                params.append(1 if data[bool_field] else 0)

        async with self._tx_lock:
            params.append(post_id)
            await self.connection.execute(
                f"UPDATE feed_posts SET {', '.join(updates)} WHERE id=?",
                tuple(params),
            )
            if "images" in data and data["images"] is not None:
                await self.connection.execute("DELETE FROM feed_post_images WHERE post_id=?", (post_id,))
                for idx, url in enumerate(data["images"]):
                    await self.connection.execute(
                        "INSERT INTO feed_post_images (post_id, url, sort_order) VALUES (?, ?, ?)",
                        (post_id, url, idx),
                    )
            await self.connection.commit()
        return await self.get_feed_post(post_id, published_only=False)

    async def delete_feed_post(self, post_id: int) -> bool:
        existing = await self.get_feed_post(post_id, published_only=False)
        if not existing:
            return False
        async with self._tx_lock:
            await self.connection.execute("DELETE FROM feed_posts WHERE id=?", (post_id,))
            await self.connection.commit()
        return True

    # ── Market Categories ────────────────────────────────────────────────────

    @staticmethod
    def _cat_row_to_dict(r: tuple) -> dict:
        return {
            "id": r[0],
            "name": r[1],
            "slug": r[2],
            "sort_order": r[3],
            "is_active": bool(r[4]),
        }

    async def list_market_categories(self, active_only: bool = True) -> List[dict]:
        sql = "SELECT id, name, slug, sort_order, is_active FROM market_categories"
        if active_only:
            sql += " WHERE is_active = 1"
        sql += " ORDER BY sort_order ASC, id ASC"
        rows = await self.execute(sql, fetchall=True) or []
        return [self._cat_row_to_dict(r) for r in rows]

    async def get_market_category(self, category_id: int) -> Optional[dict]:
        row = await self.execute(
            "SELECT id, name, slug, sort_order, is_active FROM market_categories WHERE id=?",
            (category_id,),
            fetchone=True,
        )
        return self._cat_row_to_dict(row) if row else None

    async def get_market_category_by_slug(self, slug: str) -> Optional[dict]:
        row = await self.execute(
            "SELECT id, name, slug, sort_order, is_active FROM market_categories WHERE slug=?",
            (slug,),
            fetchone=True,
        )
        return self._cat_row_to_dict(row) if row else None

    async def create_market_category(self, data: dict) -> dict:
        async with self._tx_lock:
            await self.connection.execute(
                """INSERT INTO market_categories (name, slug, sort_order, is_active)
                   VALUES (?, ?, ?, ?)""",
                (
                    data["name"],
                    data["slug"],
                    data.get("sort_order", 0),
                    1 if data.get("is_active", True) else 0,
                ),
            )
            await self.connection.commit()
            row = await self.execute("SELECT last_insert_rowid()", fetchone=True)
            cat_id = row[0]
        return await self.get_market_category(cat_id)

    async def update_market_category(self, category_id: int, data: dict) -> Optional[dict]:
        existing = await self.get_market_category(category_id)
        if not existing:
            return None
        updates = []
        params = []
        for f in ("name", "slug", "sort_order"):
            if f in data and data[f] is not None:
                updates.append(f"{f}=?")
                params.append(data[f])
        if "is_active" in data and data["is_active"] is not None:
            updates.append("is_active=?")
            params.append(1 if data["is_active"] else 0)
        if updates:
            params.append(category_id)
            async with self._tx_lock:
                await self.connection.execute(
                    f"UPDATE market_categories SET {', '.join(updates)} WHERE id=?",
                    tuple(params),
                )
                await self.connection.commit()
        return await self.get_market_category(category_id)

    async def count_items_in_category(self, category_id: int) -> int:
        row = await self.execute(
            "SELECT COUNT(*) FROM market_items WHERE category_id=?",
            (category_id,),
            fetchone=True,
        )
        return row[0] if row else 0

    async def delete_market_category(self, category_id: int) -> bool:
        async with self._tx_lock:
            await self.connection.execute("DELETE FROM market_categories WHERE id=?", (category_id,))
            await self.connection.commit()
        return True

    # ── Market Items ─────────────────────────────────────────────────────────

    async def _load_market_images_map(self, item_ids: List[int]) -> Dict[int, List[str]]:
        if not item_ids:
            return {}
        ph = ", ".join("?" * len(item_ids))
        rows = await self.execute(
            f"""SELECT item_id, url
                FROM market_item_images
                WHERE item_id IN ({ph})
                ORDER BY item_id ASC, sort_order ASC, id ASC""",
            tuple(item_ids),
            fetchall=True,
        ) or []
        img_map: Dict[int, List[str]] = {iid: [] for iid in item_ids}
        for iid, url in rows:
            img_map.setdefault(iid, []).append(url)
        return img_map

    @staticmethod
    def _market_item_row_to_dict(r: tuple, images: List[str]) -> dict:
        return {
            "id": r[0],
            "title": r[1],
            "description": r[2],
            "category_id": r[3],
            "price": r[4],
            "currency": r[5],
            "is_negotiable": bool(r[6]),
            "condition": r[7],
            "brand": r[8],
            "size": r[9],
            "city": r[10],
            "seller_name": r[11],
            "seller_phone": r[12],
            "seller_telegram": r[13],
            "is_trusted_seller": bool(r[14]),
            "status": r[15],
            "created_at": r[16],
            "updated_at": r[17],
            "category": {
                "id": r[18],
                "name": r[19],
                "slug": r[20],
                "sort_order": r[21],
                "is_active": bool(r[22]),
            },
            "images": images,
        }

    _MARKET_ITEM_SELECT = """
        SELECT i.id, i.title, i.description, i.category_id, i.price, i.currency,
               i.is_negotiable, i.condition, i.brand, i.size, i.city,
               i.seller_name, i.seller_phone, i.seller_telegram, i.is_trusted_seller, i.status,
               i.created_at, i.updated_at,
               c.id, c.name, c.slug, c.sort_order, c.is_active
        FROM market_items i
        JOIN market_categories c ON c.id = i.category_id
    """

    async def list_market_items(
        self,
        public_only: bool,
        status_filter: Optional[str] = None,
        category_slug: Optional[str] = None,
        condition: Optional[str] = None,
        price_min: Optional[float] = None,
        price_max: Optional[float] = None,
        currency: Optional[str] = None,
        brand: Optional[str] = None,
        city: Optional[str] = None,
        is_trusted_seller: Optional[bool] = None,
        q: Optional[str] = None,
        sort: str = "newest",
        page: int = 1,
        page_size: int = 20,
    ) -> dict:
        where_parts = []
        params: list = []

        if public_only:
            where_parts.append("i.status IN ('active', 'reserved')")
            where_parts.append("c.is_active = 1")
        elif status_filter:
            where_parts.append("i.status = ?")
            params.append(status_filter)

        if category_slug:
            where_parts.append("c.slug = ?")
            params.append(category_slug)
        if condition:
            where_parts.append("i.condition = ?")
            params.append(condition)
        if is_trusted_seller is not None:
            where_parts.append("i.is_trusted_seller = ?")
            params.append(1 if is_trusted_seller else 0)

        # Цена и сортировка по цене работают в пределах одной валюты (по умолчанию UZS)
        needs_currency = (
            currency is not None
            or price_min is not None
            or price_max is not None
            or sort in ("price_asc", "price_desc")
        )
        if needs_currency:
            eff_currency = (currency or "UZS").strip().upper()
            where_parts.append("i.currency = ?")
            params.append(eff_currency)

        if price_min is not None:
            where_parts.append("i.price >= ?")
            params.append(price_min)
        if price_max is not None:
            where_parts.append("i.price <= ?")
            params.append(price_max)

        where_sql = f"WHERE {' AND '.join(where_parts)}" if where_parts else ""

        if sort == "price_asc":
            order_sql = "ORDER BY i.price ASC, i.created_at DESC, i.id DESC"
        elif sort == "price_desc":
            order_sql = "ORDER BY i.price DESC, i.created_at DESC, i.id DESC"
        else:
            order_sql = "ORDER BY i.created_at DESC, i.id DESC"

        rows = await self.execute(
            f"{self._MARKET_ITEM_SELECT} {where_sql} {order_sql}",
            tuple(params),
            fetchall=True,
        ) or []

        # Регистронезависимая фильтрация по кириллице/латинице (q, brand, city)
        q_norm = q.strip().casefold() if q else None
        brand_norm = brand.strip().casefold() if brand else None
        city_norm = city.strip().casefold() if city else None

        if q_norm or brand_norm or city_norm:
            filtered = []
            for r in rows:
                if brand_norm and (r[8] or "").strip().casefold() != brand_norm:
                    continue
                if city_norm and (r[10] or "").strip().casefold() != city_norm:
                    continue
                if q_norm:
                    haystack = f"{r[1]} {r[2]}".casefold()
                    if q_norm not in haystack:
                        continue
                filtered.append(r)
            rows = filtered

        total = len(rows)
        pages = max(1, math.ceil(total / page_size)) if total else 0
        offset = (page - 1) * page_size
        page_rows = rows[offset : offset + page_size]

        item_ids = [r[0] for r in page_rows]
        img_map = await self._load_market_images_map(item_ids)
        items = [self._market_item_row_to_dict(r, img_map.get(r[0], [])) for r in page_rows]

        return {
            "items": items,
            "total": total,
            "page": page,
            "page_size": page_size,
            "pages": pages,
        }

    async def get_market_item(self, item_id: int, public_only: bool = False) -> Optional[dict]:
        sql = f"{self._MARKET_ITEM_SELECT} WHERE i.id = ?"
        if public_only:
            sql += " AND i.status IN ('active', 'reserved', 'sold') AND c.is_active = 1"
        row = await self.execute(sql, (item_id,), fetchone=True)
        if not row:
            return None
        img_map = await self._load_market_images_map([row[0]])
        return self._market_item_row_to_dict(row, img_map.get(row[0], []))

    async def create_market_item(self, data: dict) -> dict:
        now = _now_str()
        async with self._tx_lock:
            await self.connection.execute(
                """INSERT INTO market_items
                   (title, description, category_id, price, currency, is_negotiable, condition,
                    brand, size, city, seller_name, seller_phone, seller_telegram, is_trusted_seller,
                    status, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    data["title"],
                    data["description"],
                    data["category_id"],
                    float(data["price"]),
                    data["currency"],
                    1 if data.get("is_negotiable") else 0,
                    data["condition"],
                    data.get("brand"),
                    data.get("size"),
                    data.get("city"),
                    data["seller_name"],
                    data.get("seller_phone"),
                    data.get("seller_telegram"),
                    1 if data.get("is_trusted_seller") else 0,
                    data["status"],
                    now,
                    now,
                ),
            )
            row = await self.execute("SELECT last_insert_rowid()", fetchone=True)
            item_id = row[0]
            for idx, url in enumerate(data["images"]):
                await self.connection.execute(
                    "INSERT INTO market_item_images (item_id, url, sort_order) VALUES (?, ?, ?)",
                    (item_id, url, idx),
                )
            await self.connection.commit()
        return await self.get_market_item(item_id, public_only=False)

    async def update_market_item(self, item_id: int, data: dict) -> Optional[dict]:
        existing = await self.get_market_item(item_id, public_only=False)
        if not existing:
            return None

        updates = ["updated_at=?"]
        params: list = [_now_str()]
        for f in (
            "title", "description", "category_id", "currency", "condition",
            "brand", "size", "city", "seller_name", "seller_phone", "seller_telegram", "status",
        ):
            if f in data:
                updates.append(f"{f}=?")
                params.append(data[f])
        if "price" in data and data["price"] is not None:
            updates.append("price=?")
            params.append(float(data["price"]))
        if "is_negotiable" in data and data["is_negotiable"] is not None:
            updates.append("is_negotiable=?")
            params.append(1 if data["is_negotiable"] else 0)
        if "is_trusted_seller" in data and data["is_trusted_seller"] is not None:
            updates.append("is_trusted_seller=?")
            params.append(1 if data["is_trusted_seller"] else 0)

        async with self._tx_lock:
            params.append(item_id)
            await self.connection.execute(
                f"UPDATE market_items SET {', '.join(updates)} WHERE id=?",
                tuple(params),
            )
            if "images" in data and data["images"] is not None:
                await self.connection.execute("DELETE FROM market_item_images WHERE item_id=?", (item_id,))
                for idx, url in enumerate(data["images"]):
                    await self.connection.execute(
                        "INSERT INTO market_item_images (item_id, url, sort_order) VALUES (?, ?, ?)",
                        (item_id, url, idx),
                    )
            await self.connection.commit()
        return await self.get_market_item(item_id, public_only=False)

    async def delete_market_item(self, item_id: int) -> bool:
        existing = await self.get_market_item(item_id, public_only=False)
        if not existing:
            return False
        async with self._tx_lock:
            await self.connection.execute("DELETE FROM market_items WHERE id=?", (item_id,))
            await self.connection.commit()
        return True
