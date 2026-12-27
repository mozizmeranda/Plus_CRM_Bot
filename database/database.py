# database.py
import aiosqlite
import os
from typing import Optional, List, Tuple, Any
import asyncio
import logging
from datetime import datetime, timedelta
from functools import wraps
import traceback
from utils import notify_admin
from config.config import courts,  TIME_SLOTS, build_time_slots, start_h, end_h, step
from datetime import date as date_type
from zoneinfo import ZoneInfo
from calendar_api.grid_utils import _build_cancelled_pairs, _build_grid
from database.crm_db import CRMDbMixin, run_crm_migrations
from database.feed_market_db import FeedMarketDbMixin
from database.finance_db import FinanceDbMixin
from database.migrations import run_migrations

logger = logging.getLogger(__name__)
tashkent_tz = ZoneInfo("Asia/Tashkent")

# За сколько часов до начала игры бронь ещё можно перенести
RESCHEDULE_MIN_HOURS = 6


def slot_start_tashkent(date_str: str, time_slot: str) -> datetime:
    """'2026-11-10', '14:00-15:00' -> datetime начала слота в часовом поясе Ташкента."""
    start_str = time_slot.split("-")[0]
    naive = datetime.strptime(f"{date_str} {start_str}", "%Y-%m-%d %H:%M")
    return naive.replace(tzinfo=tashkent_tz)


def serialized_transaction(func):
    """Декоратор, который гарантирует, что методы изменения данных

    выполняются строго по очереди (100% защита от гонок данных).
    """
    @wraps(func)
    async def wrapper(self, *args, **kwargs):
        async with self._tx_lock:
            return await func(self, *args, **kwargs)
    return wrapper


class Database(CRMDbMixin, FeedMarketDbMixin, FinanceDbMixin):

    def __init__(self, db_name: str = "users.db"):
        self.path_to_db = os.path.join(os.path.dirname(__file__), db_name)
        self.connection: aiosqlite.Connection
        self._tx_lock = asyncio.Lock()

    async def connect(self):
        """Открывает одно глобальное соединение"""
        self.connection = await aiosqlite.connect(self.path_to_db)
        await self.connection.execute("PRAGMA foreign_keys = ON;")
        await self.connection.execute("PRAGMA busy_timeout = 5000;")
        await run_crm_migrations(self.connection)
        await run_migrations(self.connection)
        await self.create_promo_tables()

    async def close(self):
        """Закрывает соединение"""
        if self.connection:
            await self.connection.close()

    async def execute(
            self,
            sql: str,
            parameters: Optional[tuple] = None,
            fetchone: bool = False,
            fetchall: bool = False,
            commit: bool = False
    ) -> Any:
        if not parameters:
            parameters = tuple()

        if not self.connection:
            raise RuntimeError("База данных не инициализирована! Вызовите db.connect() в lifespan.")

        async with self.connection.execute(sql, parameters) as cursor:
            data = None
            if fetchone:
                data = await cursor.fetchone()
            elif fetchall:
                data = await cursor.fetchall()

            if commit:
                await self.connection.commit()

            return data

    @serialized_transaction
    async def insert_into(self, id: int, name: str, username: str, number: str, language: str):
        sql = "INSERT OR IGNORE INTO users (id, name, username, number, language, OfferOk) VALUES (?, ?, ?, ?, ?, ?)"
        params = (id, name, username, number, language, 1)
        await self.execute(sql, parameters=params, commit=True)

    async def get_user_data_by_id(self, id: int) -> Optional[Tuple[str, str]]:
        sql = "SELECT number, username FROM users WHERE id=?"
        params = (id,)
        return await self.execute(sql, parameters=params, fetchone=True)

    async def get_number_by_id(self, id: int) -> Optional[str]:
        sql = "SELECT number FROM users WHERE id=?"
        params = (id,)
        result = await self.execute(sql, parameters=params, fetchone=True)
        return result[0] if result else None

    async def get_all_users(self) -> List[Tuple[int]]:
        sql = "SELECT id FROM users"
        return await self.execute(sql, fetchall=True)

    @serialized_transaction
    async def delete_booking(self, order_id: str) -> bool:
        sql = """
        DELETE FROM bookings 
        WHERE order_id = ?
        """
        params = (order_id, )
        await self.execute(sql, parameters=params, commit=True)
        return True

    async def check_access_for_reschedule(self, telegram_id: int, booking_id: str, old_slots: List[str]) -> int:
        """
        Проверяет, можно ли переносить указанные слоты брони.

        Возвращает:
             1 — можно переносить
             0 — бронь не найдена / принадлежит другому пользователю
            -1 — внутренняя ошибка
            -2 — до начала одного из переносимых слотов меньше RESCHEDULE_MIN_HOURS часов
            -3 — среди old_slots есть слот, которого нет в брони

        Ограничение по времени проверяется только для переносимых слотов:
        остальные слоты брони остаются на месте и не влияют на результат.

        Даты в БД хранятся по Ташкенту, поэтому и "сейчас" берём по Ташкенту
        (время сервера — немецкое, на него опираться нельзя).
        """
        sql = "SELECT booking_date, time_slot FROM bookings WHERE telegram_id = ? AND booking_id = ?"
        try:
            rows = await self.execute(sql, (telegram_id, booking_id), fetchall=True)
            if not rows:
                return 0

            date_by_slot = {slot: date_str for date_str, slot in rows}
            if any(slot not in date_by_slot for slot in old_slots):
                return -3

            earliest_start = min(slot_start_tashkent(date_by_slot[slot], slot) for slot in old_slots)
            if earliest_start - datetime.now(tashkent_tz) < timedelta(hours=RESCHEDULE_MIN_HOURS):
                return -2

            return 1
        except Exception:
            logger.exception("check_access_for_reschedule failed: booking_id=%s", booking_id)
            return -1

    async def get_lang(self, tg_id: int) -> Optional[str]:
        sql = "SELECT language FROM users WHERE id=?"
        params = (tg_id,)
        result = await self.execute(sql, parameters=params, fetchone=True)
        return result[0] if result else None

    async def get_by_booking_id(self, booking_id: str) -> List[tuple]:
        sql = "SELECT * FROM pending_bookings WHERE booking_id=?"
        params = (booking_id,)
        return await self.execute(sql, parameters=params, fetchall=True)

    @serialized_transaction
    async def kill_from_pending_bookings(self, booking_id: str):
        sql = "DELETE FROM pending_bookings WHERE booking_id=?"
        params = (booking_id,)
        await self.execute(sql, parameters=params, commit=True)

    async def get_all_bookings(self, telegram_id: int) -> List[tuple]:
        # БЕЗОПАСНО: Исправили интерполяцию строк f"{}" на безопасные параметры ?
        sql = "SELECT * FROM bookings WHERE telegram_id=?"
        params = (telegram_id,)
        return await self.execute(sql, parameters=params, fetchall=True)

    @serialized_transaction
    async def update_user_profile(self, telegram_id: int, name: Optional[str] = None, number: Optional[str] = None):
        updates = []
        params = []
        if name is not None:
            updates.append("name=?")
            params.append(name)
        if number is not None:
            updates.append("number=?")
            params.append(number)
            
        if not updates:
            return
            
        sql = f"UPDATE users SET {', '.join(updates)} WHERE id=?"
        params.append(telegram_id)
        await self.execute(sql, parameters=tuple(params), commit=True)

    async def get_full_profile(self, telegram_id: int):
        profile_sql = "SELECT name, number, COALESCE(hot_slots_notify, 1) FROM users WHERE id=?"

        bookings_sql = """
            SELECT
                location,
                booking_date,
                time_slot,
                booking_id
            FROM bookings
            WHERE telegram_id = ?
            AND datetime(
                booking_date || ' ' ||
                substr(time_slot, 7, 5)
            ) > datetime('now', 'localtime')
            ORDER BY booking_date, time_slot
        """

        profile = await self.execute(
            profile_sql,
            parameters=(telegram_id,),
            fetchone=True
        )

        if not profile:
            return None

        bookings = await self.execute(
            bookings_sql,
            parameters=(telegram_id,),
            fetchall=True
        )

        return {
            "profile": profile,
            "future_bookings": bookings
        }



    async def pendings(self, location: str, day: str, time_slot: str) -> int:
        sql = "SELECT COUNT(*) FROM pending_table WHERE location=? AND booking_date=? AND time_slot=? AND expires_at > ?"
        params = (location, day, time_slot, datetime.now().strftime('%Y-%m-%d %H:%M:%S'))
        data = await self.execute(sql, parameters=params, fetchone=True)

        sql2 = "SELECT COUNT(*) FROM pending_bookings WHERE location=? AND booking_date=? AND time_slots=?"
        params2 = (location, day, time_slot)
        data2 = await self.execute(sql2, parameters=params2, fetchone=True)

        # Защита от None на случай пустых таблиц
        count1 = data[0] if data else 0
        count2 = data2[0] if data2 else 0
        return count1 + count2

    async def get_user_language(self, user_id: int) -> Optional[str]:
        sql = "SELECT language FROM users WHERE id = ?"
        result = await self.execute(sql, (user_id,), fetchone=True)
        return result[0] if result else None

    async def get_price(self, location: str, time_slot: str) -> Optional[int]:
        sql = "SELECT price FROM price WHERE location = ? AND time_slot = ?"
        result = await self.execute(sql, (location, time_slot), fetchone=True)
        return result if result else None

    async def get_prices_by_location(self, location: str):
        sql = "SELECT * FROM price WHERE location = ?"
        result = await self.execute(sql, (location,), fetchall=True)
        return result if result else None

    @serialized_transaction
    async def update_price(self, location: str, time_slot: str, new_price: int):
        sql = """
           UPDATE price
           SET price = ?
           WHERE location = ? AND time_slot = ?
           """
        await self.execute(sql, (new_price, location, time_slot), commit=True)

    @serialized_transaction
    async def update_user_language(self, user_id: int, new_language: str):
        sql = """
           UPDATE users
           SET language = ?
           WHERE id = ?
           """
        await self.execute(sql, (new_language, user_id), commit=True)

    @serialized_transaction
    async def delete_user_by_id(self, user_id: int) -> bool:
        sql = "DELETE FROM users WHERE id=?"
        params = (user_id,)
        await self.execute(sql, parameters=params, commit=True)
        return True

    async def get_prices_bulk(self, location: str, time_slots: list) -> list:
        if not time_slots:
            return []
        placeholders = ', '.join(['?'] * len(time_slots))
        sql = f"SELECT price FROM price WHERE location = ? AND time_slot IN ({placeholders})"
        params = (location, *time_slots)
        results = await self.execute(sql, params, fetchall=True)
        return [r[0] for r in results] if results else []

    async def get_calendar_card(self, location: str, language: Optional[str] = None) -> Optional[dict]:
        """Возвращает номер карты и имя получателя на языке пользователя для данной локации."""
        sql = "SELECT number, name_ru, name_en, name_uz, name_uz_cyr FROM calendar_cards WHERE location = ?"
        row = await self.execute(sql, (location,), fetchone=True)
        if not row:
            return None

        number, name_ru, name_en, name_uz, name_uz_cyr = row
        names_by_lang = {
            "ru": name_ru,
            "en": name_en,
            "uz": name_uz,
            "uz-cyr": name_uz_cyr,
            "uz_cyr": name_uz_cyr,
        }
        card_name = names_by_lang.get(language or "ru") or name_ru
        return {"number": number, "name": card_name}

    @staticmethod
    def _slot_to_datetimes(date_str: str, slot_time: str) -> Optional[Tuple[str, str]]:
        """Та же логика, что в telegram_bot/admin.py: 'HH:MM-HH:MM' -> (start_dt, end_dt)."""
        parts = slot_time.split("-")
        if len(parts) != 2:
            return None
        start_str, end_str = parts
        if end_str == "00:00":
            dt_obj = datetime.strptime(date_str, "%Y-%m-%d") + timedelta(days=1)
            end_dt = f"{dt_obj.strftime('%Y-%m-%d')} 00:00:00"
        else:
            end_dt = f"{date_str} {end_str}:00"
        return f"{date_str} {start_str}:00", end_dt

    async def _slot_occupancy(self, location: str, booking_date: str, time_slot: str) -> Tuple[int, int]:
        """
        Возвращает (занято, вместимость). НЕ коммитит и НЕ берёт lock —
        вызывать только внутри открытой транзакции из @serialized_transaction метода.
        Ошибки пробрасываются наружу (чтобы вызывающий откатил транзакцию),
        а не глотаются — иначе занятость будет занижена.
        """
        calendar_row = await self.execute(
            "SELECT max_events_per_hour FROM calendars WHERE id=?", (location,), fetchone=True
        )
        max_capacity = calendar_row[0] if calendar_row else courts.get(location, 1)

        now = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        r = await self.execute(
            """SELECT COUNT(*) FROM pending_table
               WHERE location=? AND booking_date=? AND time_slot=? AND expires_at > ?""",
            (location, booking_date, time_slot, now), fetchone=True,
        )
        n_pending_table = r[0] if r else 0

        r = await self.execute(
            "SELECT COUNT(*) FROM pending_bookings WHERE location=? AND booking_date=? AND time_slots=?",
            (location, booking_date, time_slot), fetchone=True,
        )
        n_pending_bookings = r[0] if r else 0

        dts = self._slot_to_datetimes(booking_date, time_slot)
        if not dts:
            raise ValueError(f"Bad time_slot: {time_slot}")
        start_dt, end_dt = dts

        r = await self.execute(
            """SELECT COUNT(*) FROM single_events
               WHERE calendar_id=? AND start_datetime < ? AND end_datetime > ? AND status='confirmed'""",
            (location, end_dt, start_dt), fetchone=True,
        )
        n_single = r[0] if r else 0

        n_recurring = 0
        weekday = datetime.strptime(booking_date, "%Y-%m-%d").weekday()
        recurring_rows = await self.execute(
            """SELECT id, start_time, end_time FROM recurring_events
               WHERE calendar_id=? AND day_of_week=?
                 AND (start_date IS NULL OR start_date <= ?)""",
            (location, weekday, booking_date), fetchall=True,
        )
        if recurring_rows:
            cancelled_rows = await self.execute(
                """SELECT recurring_event_id FROM single_events
                   WHERE calendar_id=? AND start_datetime < ? AND end_datetime > ?
                     AND status='cancelled' AND recurring_event_id IS NOT NULL""",
                (location, end_dt, start_dt), fetchall=True,
            )
            cancelled_ids = {c[0] for c in cancelled_rows} if cancelled_rows else set()
            next_day = (datetime.strptime(booking_date, "%Y-%m-%d") + timedelta(days=1)).strftime("%Y-%m-%d")
            for re_id, r_start, r_end in recurring_rows:
                if re_id in cancelled_ids:
                    continue
                r_start = r_start if len(r_start) == 8 else f"{r_start}:00"
                r_end = r_end if len(r_end) == 8 else f"{r_end}:00"
                re_start_dt = f"{booking_date} {r_start}"
                re_end_dt = f"{next_day} 00:00:00" if r_end == "00:00:00" else f"{booking_date} {r_end}"
                if re_start_dt < end_dt and re_end_dt > start_dt:
                    n_recurring += 1

        return n_pending_table + n_pending_bookings + n_single + n_recurring, max_capacity

    @serialized_transaction
    async def create_pending_multi(
        self,
        temporary_order_id: str,
        location: str,
        booking_date: str,
        time_slots: List[str],
        telegram_id: int,
        expires_at: str,
    ) -> dict:
        """
        Всё-или-ничего: либо созданы холды на ВСЕ слоты, либо ни одного.
        Возвращает {"ok": True} или {"ok": False, "reason": "occupied", "slot": ...}.
        Любая другая ошибка -> rollback + исключение.
        """
        conn = self.connection
        try:
            await conn.execute("BEGIN IMMEDIATE")
            for slot in time_slots:
                occupied, capacity = await self._slot_occupancy(location, booking_date, slot)
                if occupied >= capacity:
                    await conn.rollback()
                    return {"ok": False, "reason": "occupied", "slot": slot}
                await conn.execute(
                    """INSERT INTO pending_table
                           (temporary_order_id, location, booking_date, time_slot, telegram_id, expires_at)
                       VALUES (?, ?, ?, ?, ?, ?)""",
                    (temporary_order_id, location, booking_date, slot, telegram_id, expires_at),
                )
            await conn.commit()
            return {"ok": True}
        except Exception:
            await conn.rollback()
            logger.exception("create_pending_multi failed: order_id=%s", temporary_order_id)
            raise

    @serialized_transaction
    async def confirm_pending_booking(self, order_id: str, title: str) -> dict:
        """
        Только для PlayOn 
        Атомарно: pending_table -> single_events + bookings, затем удаление холдов.
        Идемпотентно: повторный вызов вернёт {"status": "already"}.
        Возвращает {"status": "created" | "already" | "not_found"}.
        """
        conn = self.connection
        try:
            await conn.execute("BEGIN IMMEDIATE")

            async with conn.execute("SELECT 1 FROM bookings WHERE booking_id=? LIMIT 1", (order_id,)) as cur:
                if await cur.fetchone():
                    await conn.rollback()
                    return {"status": "already"}

            async with conn.execute(
                "SELECT location, booking_date, time_slot FROM pending_table WHERE temporary_order_id=?",
                (order_id,),
            ) as cur:
                holds = await cur.fetchall()
            if not holds:
                await conn.rollback()
                return {"status": "not_found"}

            total_price = 0
            confirmed_slots: List[str] = []
            booked_location = None
            booked_date = None
            for rec in holds:
                location = rec[0]
                date_str = rec[1]
                slot_time = rec[2]
                booked_location = location
                booked_date = date_str
                confirmed_slots.append(slot_time)

                dts = self._slot_to_datetimes(date_str, slot_time)
                event_id = None
                if dts:
                    cursor = await conn.execute(
                        """INSERT INTO single_events
                               (calendar_id, created_by, title, start_datetime, end_datetime, status)
                           VALUES (?, NULL, ?, ?, ?, 'confirmed')""",
                        (location, title, dts[0], dts[1]),
                    )
                    event_id = cursor.lastrowid

                eff = await self._effective_slot_price(location, date_str, slot_time)
                price = eff["effective_price"] if eff else 0
                total_price += price

                await conn.execute(
                    """INSERT INTO bookings
                           (telegram_id, location, booking_date, time_slot, screenshot_path, price, booking_id, calendar_id)
                       VALUES (?, ?, ?, ?, '', ?, ?, ?)""",
                    (0, location, date_str, slot_time, price, order_id, event_id),
                )

            await conn.execute("DELETE FROM pending_table WHERE temporary_order_id=?", (order_id,))
            await conn.commit()
            return {
                "status": "created",
                "location": booked_location,
                "booking_date": booked_date,
                "slots": confirmed_slots,
                "total_price": total_price,
            }
        except Exception:
            await conn.rollback()
            logger.exception("confirm_pending_booking failed: order_id=%s", order_id)
            raise

    @serialized_transaction
    async def create_pending(
        self,
        slot_quantity: int,
        temporary_order_id: str,
        location: str,
        booking_date: str,
        time_slot: str,
        telegram_id: int,
        expires_at: str,
    ):
        """
        Атомарно создаёт временный холд (запись в pending_table).

        Защита от race conditions:
          - asyncio.Lock (через @serialized_transaction) — только 1 запрос одновременно
          - BEGIN IMMEDIATE — write-lock на уровне SQLite

        Проверяет 3 источника занятости:
          1. pending_table    — активные холды
          2. pending_bookings — старые pending-брони
          3. single_events    — подтверждённые брони из календаря

        slot_quantity принимается от клиента для каждого конкретного слота, 
        но ограничивается сверху значением из конфига (защита от подделки).

        Возвращает True если холд создан, 0 если слот занят, 0 при ошибке.
        """

        calendar_id = location
        calendar_row = await self.execute("SELECT max_events_per_hour FROM calendars WHERE id=?", (calendar_id,), fetchone=True)
        max_capacity = calendar_row[0] if calendar_row else courts.get(location, 1)

        try:
            await self.connection.execute("BEGIN IMMEDIATE")

            # 1. Активные холды в pending_table
            res_table = await self.execute(
                """
                SELECT COUNT(*) FROM pending_table
                WHERE location = ? AND booking_date = ? AND time_slot = ? AND expires_at > ?
                """,
                (location, booking_date, time_slot, datetime.now().strftime('%Y-%m-%d %H:%M:%S')),
                fetchone=True,
            )
            n_pending_table = res_table[0] if res_table else 0

            # 2. pending_bookings (старый механизм)
            res_bookings = await self.execute(
                "SELECT COUNT(*) FROM pending_bookings WHERE location = ? AND booking_date = ? AND time_slots = ?",
                (location, booking_date, time_slot),
                fetchone=True,
            )
            n_pending_bookings = res_bookings[0] if res_bookings else 0

            # 3. Подтверждённые брони из календаря (single_events + recurring_events) — источник правды
            n_single_events = 0
            n_recurring_events = 0
            if calendar_id is not None:
                # Слот формата "HH:MM-HH:MM" → парсим start/end
                parts = time_slot.split("-")
                start_str = parts[0]
                end_str = parts[1]
                start_dt = f"{booking_date} {start_str}:00"
                if end_str == "00:00":
                    dt_obj = datetime.strptime(booking_date, "%Y-%m-%d") + timedelta(days=1)
                    end_dt = f"{dt_obj.strftime('%Y-%m-%d')} 00:00:00"
                else:
                    end_dt = f"{booking_date} {end_str}:00"

                # a) Одиночные события (single_events)
                res_single = await self.execute(
                    """
                    SELECT COUNT(*) FROM single_events
                    WHERE calendar_id = ?
                      AND start_datetime < ?
                      AND end_datetime > ?
                      AND status IN ('confirmed')
                    """,
                    (calendar_id, end_dt, start_dt),
                    fetchone=True,
                )
                n_single_events = res_single[0] if res_single else 0

                # b) Повторяющиеся события (recurring_events)
                try:
                    weekday = datetime.strptime(booking_date, "%Y-%m-%d").weekday()
                    recurring_rows = await self.execute(
                        """
                        SELECT id, start_time, end_time FROM recurring_events
                        WHERE calendar_id = ? AND day_of_week = ?
                          AND (start_date IS NULL OR start_date <= ?)
                        """,
                        (calendar_id, weekday, booking_date),
                        fetchall=True,
                    )
                    if recurring_rows:
                        cancelled_rows = await self.execute(
                            """
                            SELECT recurring_event_id FROM single_events
                            WHERE calendar_id = ?
                              AND start_datetime < ?
                              AND end_datetime > ?
                              AND status = 'cancelled'
                              AND recurring_event_id IS NOT NULL
                            """,
                            (calendar_id, end_dt, start_dt),
                            fetchall=True,
                        )
                        cancelled_ids = {r[0] for r in cancelled_rows} if cancelled_rows else set()

                        for re in recurring_rows:
                            re_id, r_start, r_end = re[0], re[1], re[2]
                            if re_id in cancelled_ids:
                                continue

                            r_start_fmt = r_start if len(r_start) == 8 else f"{r_start}:00"
                            r_end_fmt = r_end if len(r_end) == 8 else f"{r_end}:00"

                            re_start_dt = f"{booking_date} {r_start_fmt}"
                            if r_end_fmt == "00:00:00":
                                next_day = (datetime.strptime(booking_date, "%Y-%m-%d") + timedelta(days=1)).strftime("%Y-%m-%d")
                                re_end_dt = f"{next_day} 00:00:00"
                            else:
                                re_end_dt = f"{booking_date} {r_end_fmt}"

                            if re_start_dt < end_dt and re_end_dt > start_dt:
                                n_recurring_events += 1
                except Exception as ex:
                    logger.error("Error querying recurring_events in create_pending: %s", ex)

            total_occupied = n_pending_table + n_pending_bookings + n_single_events + n_recurring_events

            if total_occupied >= max_capacity:
                await self.connection.rollback()
                return 0

            await self.connection.execute(
                """INSERT INTO pending_table
                       (temporary_order_id, location, booking_date, time_slot, telegram_id, expires_at)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (temporary_order_id, location, booking_date, time_slot, telegram_id, expires_at),
            )
            await self.connection.commit()
            return True

        except aiosqlite.IntegrityError:
            await self.connection.rollback()
            return 0

        except Exception as exp:
            await self.connection.rollback()
            logger.exception(
                "Error while creating pending: telegram_id=%s, temporary_order_id=%s, exp=%s",
                telegram_id, temporary_order_id, exp,
            )
    @serialized_transaction
    async def create_pending_booking(self, booking_id: str, location: str, day: str, time_slot: str, telegram_id: int):
        sql = "INSERT INTO pending_bookings(booking_id, location, booking_date, time_slots, telegram_ID) VALUES (?, ?, ?, ?, ?)"
        params = (booking_id, location, day, time_slot, telegram_id)
        await self.execute(sql, parameters=params, commit=True)

    async def get_admin_id(self, location: str):
        sql = "SELECT admin_id from calendar_cards WHERE location=?"
        params = (location,)
        data = await self.execute(sql, parameters=params, fetchone=True)
        if not data:
            return -1
        return data[0]

    @serialized_transaction
    async def cancel_pending_by_order_id(self, temporary_order_id: str) -> None:
        """
        Удаляет все холды в pending_table для данного temporary_order_id.
        Используется для отката частично записанных слотов при ошибке создания брони.
        """
        await self.execute(
            "DELETE FROM pending_table WHERE temporary_order_id = ?",
            (temporary_order_id,),
            commit=True,
        )

    @serialized_transaction
    async def save_message_id(self, telegram_id: int, message_id: int, chat_id: int):
        sql = "INSERT INTO message_ids(telegram_id, message_id, chat_id) VALUES (?, ?, ?)"
        params = (telegram_id, message_id, chat_id)
        await self.execute(sql, parameters=params, commit=True)

    async def get_booked_slots(self, location: str, date_str: str) -> dict:
        """
        Возвращает список занятых time_slot и доступную сетку слотов для данной локации и даты.
        Учитывает как single_events, так и recurring_events (с учётом отмен).
        Разбивает события любой длительности (в т.ч. многочасовые) на 1-часовые слоты
        по часам работы локации (start_hour..end__hour из calendars, иначе дефолт из config).
        pending_table учитывается отдельно через db.pendings().
        """

        calendar_id = location
        if not calendar_id:
            logger.warning("get_booked_slots: unknown location=%s", location)
            return {"max_quantity": 1, "slots": [], "time_slots": TIME_SLOTS}

        try:
            target_date = date_type.fromisoformat(date_str)
        except ValueError:
            logger.warning("get_booked_slots: invalid date_str=%s", date_str)
            return {"max_quantity": 1, "slots": [], "time_slots": TIME_SLOTS}

        from_str = f"{date_str} 00:00:00"
        to_str = f"{date_str} 23:59:59"

        active = await self.get_single_events_for_calendar(
            calendar_id, from_str, to_str, statuses=["confirmed", "pending_payment"]
        )
        cancelled = await self.get_single_events_for_calendar(
            calendar_id, from_str, to_str, statuses=["cancelled"]
        )
        cancelled_pairs = _build_cancelled_pairs(cancelled)
        recurring = await self.get_recurring_events_for_calendar(calendar_id)

        grid = _build_grid(active, cancelled_pairs, recurring, target_date, target_date)

        row = await self.execute(
            "SELECT max_events_per_hour, start_hour, end_hour FROM calendars WHERE id=?",
            (calendar_id,),
            fetchone=True,
        )
        max_quantity = row[0] if row else courts.get(location, 1)
        s_h = row[1] if row and row[1] is not None else start_h
        e_h = row[2] if row and row[2] is not None else end_h
        location_slots = build_time_slots(s_h, e_h, step)

        booked_slots = []
        for e in grid:
            try:
                e_start = datetime.fromisoformat(e["start_datetime"])
                e_end = datetime.fromisoformat(e["end_datetime"])
            except Exception:
                continue

            for slot in location_slots:
                parts = slot.split("-")
                s_start_str, s_end_str = parts[0], parts[1]
                slot_start = datetime.fromisoformat(f"{date_str} {s_start_str}:00")
                if s_end_str == "00:00":
                    next_d = target_date + timedelta(days=1)
                    slot_end = datetime.fromisoformat(f"{next_d.isoformat()} 00:00:00")
                else:
                    slot_end = datetime.fromisoformat(f"{date_str} {s_end_str}:00")

                if e_start < slot_end and e_end > slot_start:
                    booked_slots.append(slot)

        return {
            "max_quantity": max_quantity,
            "slots": booked_slots,
            "time_slots": location_slots,
        }

    # ---------------------------------------------------------
    # Calendar DB
    # ---------------------------------------------------------

    async def check_calendar_exists(self, calendar_id: str) -> bool:
        row = await self.execute("SELECT id FROM calendars WHERE id=?", (calendar_id,), fetchone=True)
        return row is not None

    async def get_user(self, telegram_id: int) -> Optional[dict]:
        sql = """SELECT telegram_id, username, full_name, phone, bio, photo_url,
                        COALESCE(is_independent, 0), COALESCE(is_trainer, 0), created_at
                 FROM calendar_users WHERE telegram_id=?"""
        params = (telegram_id,)
        try:
            row = await self.execute(sql, parameters=params, fetchone=True)
            if not row:
                return None
            return {
                "telegram_id": row[0],
                "username": row[1],
                "full_name": row[2],
                "phone": row[3],
                "bio": row[4],
                "photo_url": row[5],
                "is_independent": bool(row[6]),
                "is_trainer": bool(row[7]),
                "created_at": row[8],
            }
        except Exception:
            logger.exception("get_user failed: telegram_id=%s", telegram_id)
            return None

    async def get_all_calendar_users(self) -> List[dict]:
        sql = """SELECT telegram_id, username, full_name, phone, bio, photo_url,
                        COALESCE(is_independent, 0), COALESCE(is_trainer, 0), created_at
                 FROM calendar_users"""
        try:
            rows = await self.execute(sql, fetchall=True)
            if not rows:
                return []
            return [
                {
                    "telegram_id": r[0],
                    "username": r[1],
                    "full_name": r[2],
                    "phone": r[3],
                    "bio": r[4],
                    "photo_url": r[5],
                    "is_independent": bool(r[6]),
                    "is_trainer": bool(r[7]),
                    "created_at": r[8],
                }
                for r in rows
            ]
        except Exception:
            logger.exception("get_all_users failed")
            return []

    @serialized_transaction
    async def create_calendar_user(
            self,
            telegram_id: int,
            username: Optional[str],
            full_name: str,
            phone: Optional[str] = None,
            bio: Optional[str] = None,
            photo_url: Optional[str] = None,
            is_independent: bool = False,
            is_trainer: bool = False,
    ) -> Optional[dict]:
        sql = """
            INSERT INTO calendar_users (telegram_id, username, full_name, phone, bio, photo_url, is_independent, is_trainer)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(telegram_id) DO UPDATE SET
                username=excluded.username,
                full_name=excluded.full_name,
                phone=COALESCE(excluded.phone, calendar_users.phone),
                bio=COALESCE(excluded.bio, calendar_users.bio),
                photo_url=COALESCE(excluded.photo_url, calendar_users.photo_url),
                is_independent=excluded.is_independent,
                is_trainer=excluded.is_trainer
        """
        params = (
            telegram_id, username, full_name, phone, bio, photo_url,
            1 if is_independent else 0, 1 if is_trainer else 0,
        )
        try:
            await self.execute(sql, parameters=params, commit=True)
            return await self.get_user(telegram_id)
        except Exception:
            logger.exception("create_user failed: telegram_id=%s", telegram_id)
            return None

    @serialized_transaction
    async def update_calendar_user_by_admin(self, target_telegram_id: int, data: dict) -> Optional[dict]:
        existing = await self.get_user(target_telegram_id)
        if not existing:
            return None
        updates = []
        params = []
        for f in ("full_name", "username", "phone", "bio", "photo_url"):
            if f in data:
                updates.append(f"{f}=?")
                params.append(data[f])
        for bf in ("is_independent", "is_trainer"):
            if bf in data and data[bf] is not None:
                updates.append(f"{bf}=?")
                params.append(1 if data[bf] else 0)
        if updates:
            params.append(target_telegram_id)
            await self.execute(
                f"UPDATE calendar_users SET {', '.join(updates)} WHERE telegram_id=?",
                tuple(params),
                commit=True,
            )
        return await self.get_user(target_telegram_id)

    @serialized_transaction
    async def delete_user(self, telegram_id: int) -> bool:
        sql = "DELETE FROM calendar_users WHERE telegram_id=?"
        params = (telegram_id,)
        try:
            await self.execute(sql, parameters=params, commit=True)
            return True
        except Exception:
            logger.exception("delete_user failed: telegram_id=%s", telegram_id)
            return False

    # ──────────────────────────────────────────────────────────────────────────
    #  CALENDARS
    # ──────────────────────────────────────────────────────────────────────────

    async def get_calendar(self, calendar_id: str) -> Optional[dict]:
        sql = "SELECT id, name, max_events_per_hour, created_at FROM calendars WHERE id=?"
        params = (calendar_id,)
        try:
            row = await self.execute(sql, parameters=params, fetchone=True)
            if not row:
                return None
            return {
                "id": row[0],
                "name": row[1],
                "max_events_per_hour": row[2],
                "created_at": row[3],
            }
        except Exception:
            logger.exception("get_calendar failed: calendar_id=%s", calendar_id)
            return None

    async def get_user_calendars(self, telegram_id: int) -> List[dict]:
        sql = """
            SELECT c.id, c.name, c.max_events_per_hour, c.created_at,
                   cm.role, COALESCE(cm.can_edit_schedule, 1), COALESCE(cm.employment_type, 'club')
            FROM calendars c
            JOIN calendar_members cm ON c.id = cm.calendar_id
            WHERE cm.telegram_id=?
        """
        params = (telegram_id,)
        try:
            rows = await self.execute(sql, parameters=params, fetchall=True)
            if not rows:
                return []
            return [
                {
                    "id": r[0],
                    "name": r[1],
                    "max_events_per_hour": r[2],
                    "created_at": r[3],
                    "role": r[4] or "trainer",
                    "can_edit_schedule": bool(r[5]),
                    "employment_type": r[6] or "club",
                }
                for r in rows
            ]
        except Exception:
            logger.exception("get_user_calendars failed: telegram_id=%s", telegram_id)
            return []

    @serialized_transaction
    async def create_calendar(
            self,
            id: str,
            name: str,
            max_events_per_hour: int = 1,
            owner_telegram_id: Optional[int] = None,
    ) -> Optional[dict]:
        existing = await self.get_calendar(id)
        if existing:
            return None

        try:
            await self.connection.execute(
                "INSERT INTO calendars (id, name, max_events_per_hour) VALUES (?, ?, ?)",
                (id, name, max_events_per_hour),
            )
            calendar_id = id

            if owner_telegram_id is not None:
                await self.connection.execute(
                    "INSERT OR IGNORE INTO calendar_members (calendar_id, telegram_id) VALUES (?, ?)",
                    (calendar_id, owner_telegram_id),
                )

            await self.connection.commit()
            return await self.get_calendar(calendar_id)
        except Exception:
            await self.connection.rollback()
            logger.exception("create_calendar failed: id=%s, name=%s", id, name)
            return None

    @serialized_transaction
    async def delete_calendar(self, calendar_id: str) -> bool:
        try:
            await self.connection.execute("DELETE FROM calendar_members WHERE calendar_id=?", (calendar_id,))
            await self.connection.execute("DELETE FROM single_events WHERE calendar_id=?", (calendar_id,))
            await self.connection.execute("DELETE FROM recurring_events WHERE calendar_id=?", (calendar_id,))
            await self.connection.execute("DELETE FROM calendars WHERE id=?", (calendar_id,))
            await self.connection.commit()
            return True
        except Exception:
            await self.connection.rollback()
            logger.exception("delete_calendar failed: calendar_id=%s", calendar_id)
            return False

    @serialized_transaction
    async def create_booking(
        self,
        telegram_id: int,
        location: str,
        booking_date: str,
        time_slot: str,
        screenshot_path: str = "",
        price: float = 0.0,
        booking_id: str | None = None,
        calendar_id: int = 0
    ):
        sql = """
        INSERT OR IGNORE INTO bookings (telegram_id, location, booking_date, time_slot, screenshot_path, price, booking_id, calendar_id)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """
        params = (telegram_id, location, booking_date, time_slot, screenshot_path, price, booking_id, calendar_id)
        await self.execute(sql, parameters=params, commit=True)

    @serialized_transaction
    async def confirm_admin_booking(
        self,
        booking_id: str,
        booking_data: list,
        date_str: str,
        location: str,
        tg_id: int,
        screenshot: str,
        title: str,
    ) -> None:
        """
        Атомарно подтверждает бронь администратором:
          1. Удаляет все записи из pending_bookings (kill_from_pending_bookings).
          2. Для каждого слота создаёт single_event в календаре.
          3. Для каждого слота создаёт запись в bookings.

        Выполняется в одной транзакции (BEGIN IMMEDIATE) — либо всё,
        либо ничего. Декоратор @serialized_transaction обеспечивает
        asyncio-уровневую сериализацию поверх SQLite-локка.
        """
        conn = self.connection
        try:
            await conn.execute("BEGIN IMMEDIATE")

            # 1. Удаляем из pending_bookings
            await conn.execute(
                "DELETE FROM pending_bookings WHERE booking_id=?",
                (booking_id,),
            )

            for rec in booking_data:
                slot_time = rec[3]
                dts = self._slot_to_datetimes(date_str, slot_time)

                event_row_id = None
                if dts:
                    start_dt, end_dt = dts

                    # 2. Гарантируем запись в calendars
                    await conn.execute(
                        "INSERT OR IGNORE INTO calendars (id, name, max_events_per_hour) VALUES (?, ?, ?)",
                        (location, f"Корт {location}", courts.get(location, 1)),
                    )

                    # 3. Создаём single_event
                    await conn.execute(
                        """INSERT INTO single_events
                               (calendar_id, created_by, title, start_datetime, end_datetime, status)
                           VALUES (?, NULL, ?, ?, ?, 'confirmed')""",
                        (location, title, start_dt, end_dt),
                    )
                    async with conn.execute("SELECT last_insert_rowid()") as cur:
                        row = await cur.fetchone()
                    event_row_id = row[0] if row else None

                # 4. Получаем эффективную цену с учётом скидки
                eff = await self._effective_slot_price(location, date_str, slot_time)
                price = eff["effective_price"] if eff else 0.0

                # 5. Создаём запись в bookings
                await conn.execute(
                    """INSERT OR IGNORE INTO bookings
                           (telegram_id, location, booking_date, time_slot,
                            screenshot_path, price, booking_id, calendar_id)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                    (tg_id, location, date_str, slot_time,
                     screenshot, price, booking_id, event_row_id or 0),
                )

            await conn.commit()
        except Exception:
            await conn.rollback()
            logger.exception(
                "confirm_admin_booking failed: booking_id=%s, tg_id=%s",
                booking_id, tg_id,
            )
            raise


    @serialized_transaction
    async def reschedule_booking(
        self,
        telegram_id: int,
        booking_id: str,
        new_date: str,
        moves: dict[str, str],
    ) -> dict:
        """
        Атомарно переносит часть слотов брони (или все) на новую дату (Ташкентское время).

        moves — {старый_слот: новый_слот}. Слоты брони, которых нет в moves, остаются на месте.

        В одной транзакции:
          1. Проверяем, что все старые слоты есть в брони, а новый слот не совпадает
             с остающимся слотом этой же брони.
          2. Проверяем цену: цена нового слота должна совпадать с ценой старого.
          3. Удаляем события и строки bookings только переносимых слотов
             (до проверки вместимости, чтобы слот не конфликтовал сам с собой).
          4. Для каждого нового слота проверяем вместимость (_slot_occupancy) и создаём
             новые single_events и строки bookings.

        Возвращает {"status": "ok"} или:
          {"status": "not_found"}                                  — бронь не найдена
          {"status": "unknown_old_slot", "slot": ...}              — такого слота нет в брони
          {"status": "duplicate_slot", "slot": ...}                — новый слот уже есть в этой брони
          {"status": "price_mismatch", "slot": ..., "old_price": ..., "new_price": ...}
          {"status": "occupied", "slot": ...}                      — новый слот занят
        При любой другой ошибке: rollback + исключение.
        """
        try:
            await self.execute("BEGIN IMMEDIATE")

            rows = await self.execute(
                """SELECT location, booking_date, time_slot, screenshot_path, price, calendar_id
                   FROM bookings WHERE telegram_id=? AND booking_id=?""",
                (telegram_id, booking_id),
                fetchall=True,
            )
            
            if not rows:
                await self.connection.rollback()
                return {"status": "not_found"}

            if not rows[0][5]:
                await self.connection.rollback()
                return {"status": "old_booking"}

            rows_by_slot = {row[2]: row for row in rows}
            location = rows[0][0]
            screenshot_path = rows[0][3]

            # 1. Валидация слотов
            for old_slot in moves:
                if old_slot not in rows_by_slot:
                    await self.connection.rollback()
                    return {"status": "unknown_old_slot", "slot": old_slot}

            staying = {(row[1], row[2]) for slot, row in rows_by_slot.items() if slot not in moves}
            for new_slot in moves.values():
                if (new_date, new_slot) in staying:
                    await self.connection.rollback()
                    return {"status": "duplicate_slot", "slot": new_slot}

            # 2. Цена нового слота должна совпадать с ценой старого
            for old_slot, new_slot in moves.items():
                old_price = rows_by_slot[old_slot][4]
                price_row = await self.get_price(location, new_slot)  # возвращает кортеж (price,) или None
                new_price = price_row[0] if price_row else None
                if new_price is None or new_price != old_price:
                    await self.connection.rollback()
                    return {
                        "status": "price_mismatch",
                        "slot": new_slot,
                        "old_price": old_price,
                        "new_price": new_price,
                    }

            # 3. Освобождаем переносимые слоты: удаляем события календаря и строки bookings.
            # booking_id НЕ уникален (одна бронь на несколько часов = несколько строк),
            # поэтому строку определяем по booking_id + дате + слоту.
            title = f"Booking #{telegram_id}"
            for old_slot in moves:
                _, old_date, _, _, _, event_id = rows_by_slot[old_slot]
                if event_id:
                    old_title = await self._delete_booking_event(event_id)
                    if old_title:
                        title = old_title

                await self.execute(
                    "DELETE FROM bookings WHERE telegram_id=? AND booking_id=? AND booking_date=? AND time_slot=?",
                    (telegram_id, booking_id, old_date, old_slot),
                )

            # 4. Занимаем новые слоты и создаём новые строки bookings
            for old_slot, new_slot in moves.items():
                old_price = rows_by_slot[old_slot][4]

                occupied, capacity = await self._slot_occupancy(location, new_date, new_slot)
                if occupied >= capacity:
                    await self.connection.rollback()
                    return {"status": "occupied", "slot": new_slot}

                start_dt, end_dt = self._slot_to_datetimes(new_date, new_slot)
                await self.execute(
                    """INSERT INTO single_events
                           (calendar_id, created_by, title, start_datetime, end_datetime, status)
                       VALUES (?, NULL, ?, ?, ?, 'confirmed')""",
                    (location, title, start_dt, end_dt),
                )
                new_event_id = (await self.execute("SELECT last_insert_rowid()", fetchone=True))[0]

                await self.execute(
                    """INSERT INTO bookings
                           (telegram_id, location, booking_date, time_slot,
                            screenshot_path, price, booking_id, calendar_id)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                    (telegram_id, location, new_date, new_slot,
                     screenshot_path, old_price, booking_id, new_event_id),
                )

            await self.connection.commit()
            return {"status": "ok"}
        except Exception:
            await self.connection.rollback()
            logger.exception("reschedule_booking failed: booking_id=%s", booking_id)
            raise

    async def _delete_booking_event(self, event_id: int) -> Optional[str]:
        """
        Удаляет событие календаря по bookings.calendar_id и возвращает его title
        (None, если события уже нет).
        НЕ коммитит — вызывать только внутри открытой транзакции.
        """
        row = await self.execute("SELECT title FROM single_events WHERE id=?", (event_id,), fetchone=True)
        if not row:
            return None
        await self.execute("DELETE FROM single_events WHERE id=?", (event_id,))
        return row[0]

    @serialized_transaction
    async def update_calendar_capacity(
            self, calendar_id: str, max_events_per_hour: int
    ) -> Optional[dict]:
        sql = "UPDATE calendars SET max_events_per_hour=? WHERE id=?"
        params = (max_events_per_hour, calendar_id)
        try:
            await self.execute(sql, parameters=params, commit=True)
            return await self.get_calendar(calendar_id)
        except Exception:
            logger.exception("update_calendar_capacity failed: calendar_id=%s", calendar_id)
            return None

    # ──────────────────────────────────────────────────────────────────────────
    #  CALENDAR MEMBERS
    # ──────────────────────────────────────────────────────────────────────────

    async def check_member_access(self, calendar_id: str, telegram_id: int) -> bool:
        sql = "SELECT 1 FROM calendar_members WHERE calendar_id=? AND telegram_id=?"
        params = (calendar_id, telegram_id)
        try:
            row = await self.execute(sql, parameters=params, fetchone=True)
            return row is not None
        except Exception:
            logger.exception("check_member_access failed: calendar_id=%s, telegram_id=%s", calendar_id, telegram_id)
            return False

    async def get_calendar_members(self, calendar_id: str) -> List[dict]:
        sql = "SELECT calendar_id, telegram_id FROM calendar_members WHERE calendar_id=?"
        params = (calendar_id,)
        try:
            rows = await self.execute(sql, parameters=params, fetchall=True)
            if not rows:
                return []
            return [{"calendar_id": r[0], "telegram_id": r[1]} for r in rows]
        except Exception:
            logger.exception("get_calendar_members failed: calendar_id=%s", calendar_id)
            return []

    @serialized_transaction
    async def add_member(
        self,
        calendar_id: str,
        telegram_id: int,
        role: str = "trainer",
        can_edit_schedule: bool = True,
        employment_type: str = "club",
    ) -> Optional[dict]:
        try:
            await self.connection.execute(
                """
                INSERT INTO calendar_members (calendar_id, telegram_id, role, can_edit_schedule, employment_type)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(calendar_id, telegram_id) DO UPDATE SET
                    role=excluded.role,
                    can_edit_schedule=excluded.can_edit_schedule,
                    employment_type=excluded.employment_type
                """,
                (calendar_id, telegram_id, role, 1 if can_edit_schedule else 0, employment_type),
            )
            await self.connection.commit()
            return {
                "calendar_id": calendar_id,
                "telegram_id": telegram_id,
                "role": role,
                "can_edit_schedule": can_edit_schedule,
                "employment_type": employment_type,
            }
        except Exception:
            logger.exception("add_member failed: calendar_id=%s, telegram_id=%s", calendar_id, telegram_id)
            return None

    async def get_member_role(self, calendar_id: str, telegram_id: int) -> Optional[str]:
        """Возвращает роль пользователя в календаре: 'admin', 'trainer' или None."""
        sql = "SELECT role FROM calendar_members WHERE calendar_id=? AND telegram_id=?"
        try:
            row = await self.execute(sql, (calendar_id, telegram_id), fetchone=True)
            return row[0] if row else None
        except Exception:
            logger.exception("get_member_role failed: calendar_id=%s, telegram_id=%s", calendar_id, telegram_id)
            return None

    async def get_monthly_stats(self, calendar_id: str, from_date: str, to_date: str) -> dict:
        try:
            return await self.get_extended_monthly_stats(calendar_id, from_date, to_date)
        except Exception:
            logger.exception("get_monthly_stats failed: calendar_id=%s", calendar_id)
            return {
                "from_date": from_date,
                "to_date": to_date,
                "total_bookings": 0,
                "bookings_earned": 0,
                "trainer_rent_earned": 0,
                "club_students_earned": 0,
                "total_earned": 0,
                "refunds_total": 0,
                "expenses_total": 0,
                "salaries_total": 0,
                "net_profit": 0,
                "avg_booking_check": 0.0,
                "avg_student_payment": 0.0,
                "court_utilization_pct": 0.0,
                "daily": [],
            }

    async def get_daily_booking_details(self, calendar_id: str, target_date: str) -> List[dict]:
        """Детализация броней за конкретную дату и локацию (для админа)."""
        rows = await self.execute(
            """
            SELECT b.telegram_id, b.time_slot, b.price, b.booking_id,
                   u.name, u.number, se.title
            FROM bookings b
            LEFT JOIN users u ON u.id = b.telegram_id
            LEFT JOIN single_events se ON se.id = b.calendar_id
            WHERE b.location = ? AND b.booking_date = ?
            ORDER BY b.time_slot ASC
            """,
            (calendar_id, target_date),
            fetchall=True,
        ) or []
        result = []
        for tg_id, time_slot, price, booking_id, u_name, u_number, se_title in rows:
            source = "PlayOn" if tg_id == 0 else "bot"
            phone = u_number
            if not phone and tg_id == 0 and se_title and se_title.startswith("PlayOn - "):
                phone = se_title[len("PlayOn - "):].strip() or None
            result.append({
                "name": u_name if tg_id != 0 else None,
                "phone": phone,
                "amount": price or 0,
                "source": source,
                "telegram_id": tg_id,
                "time_slot": time_slot,
                "booking_id": booking_id,
            })
        return result

    @serialized_transaction
    async def remove_member(self, calendar_id: int, telegram_id: int) -> bool:
        sql = "DELETE FROM calendar_members WHERE calendar_id=? AND telegram_id=?"
        params = (calendar_id, telegram_id)
        try:
            await self.execute(sql, parameters=params, commit=True)
            return True
        except Exception:
            logger.exception("remove_member failed: calendar_id=%s, telegram_id=%s", calendar_id, telegram_id)
            return False

    # ──────────────────────────────────────────────────────────────────────────
    #  SINGLE EVENTS
    # ──────────────────────────────────────────────────────────────────────────

    @staticmethod
    def _single_event_row_to_dict(r: tuple) -> dict:
        return {
            "id": r[0],
            "calendar_id": r[1],
            "created_by": r[2],
            "title": r[3],
            "start_datetime": r[4],
            "end_datetime": r[5],
            "status": r[6],
            "recurring_event_id": r[7],
            "created_at": r[8],
            "event_type": r[9],
            "student_id": r[10],
            "group_id": r[11],
            "trainer_id": r[12],
            "send_poll": bool(r[13]) if r[13] is not None else False,
            "poll_send_time": r[14],
            "poll_days_before": r[15] if r[15] is not None else 0,
            "send_trainer_summary": bool(r[16]) if r[16] is not None else False,
            "summary_send_time": r[17],
            "summary_days_before": r[18] if r[18] is not None else 0,
        }

    async def get_single_event(self, event_id: int) -> Optional[dict]:
        sql = """
            SELECT id, calendar_id, created_by, title,
                   start_datetime, end_datetime, status, recurring_event_id, created_at,
                   event_type, student_id, group_id, trainer_id,
                   send_poll, poll_send_time, poll_days_before,
                   send_trainer_summary, summary_send_time, summary_days_before
            FROM single_events WHERE id=?
        """
        params = (event_id,)
        try:
            row = await self.execute(sql, parameters=params, fetchone=True)
            if not row:
                return None
            return self._single_event_row_to_dict(row)
        except Exception:
            logger.exception("get_single_event failed: event_id=%s", event_id)
            return None

    @serialized_transaction
    async def update_single_event(
        self,
        event_id: int,
        start_datetime: Optional[str] = None,
        end_datetime: Optional[str] = None,
        title: Optional[str] = None,
        crm_fields: Optional[dict] = None,
    ):
        updates = []
        params = []
        if start_datetime is not None:
            updates.append("start_datetime=?")
            params.append(start_datetime)
        if end_datetime is not None:
            updates.append("end_datetime=?")
            params.append(end_datetime)
        if title is not None:
            updates.append("title=?")
            params.append(title)
        if crm_fields:
            for k in (
                "event_type", "student_id", "group_id", "trainer_id",
                "send_poll", "poll_send_time", "poll_days_before",
                "send_trainer_summary", "summary_send_time", "summary_days_before",
            ):
                if k in crm_fields:
                    updates.append(f"{k}=?")
                    v = crm_fields[k]
                    if k in ("send_poll", "send_trainer_summary") and v is not None:
                        params.append(1 if v else 0)
                    else:
                        params.append(v)

        if updates:
            params.append(event_id)
            sql = f"UPDATE single_events SET {', '.join(updates)} WHERE id=?"
            await self.execute(sql, parameters=tuple(params), commit=True)
        return await self.get_single_event(event_id)

    @serialized_transaction
    async def cancel_single_event(self, event_id: int) -> Optional[dict]:
        await self.execute(
            "UPDATE single_events SET status='cancelled' WHERE id=?",
            (event_id,),
            commit=True,
        )
        return await self.get_single_event(event_id)

    @serialized_transaction
    async def delete_single_event(self, event_id: int) -> bool:
        sql = "DELETE FROM single_events WHERE id=?"
        await self.execute(sql, parameters=(event_id,), commit=True)
        return True

    async def get_single_events_for_calendar(
            self,
            calendar_id: str,
            from_dt: str,
            to_dt: str,
            statuses: Optional[List[str]] = None,
    ) -> List[dict]:
        """
        from_dt / to_dt — строки в формате 'YYYY-MM-DD HH:MM:SS'.
        statuses — опциональный список статусов (напр. ['confirmed', 'pending_payment']).
        """
        try:
            if statuses:
                placeholders = ", ".join("?" * len(statuses))
                sql = f"""
                    SELECT id, calendar_id, created_by, title,
                           start_datetime, end_datetime, status, recurring_event_id, created_at,
                           event_type, student_id, group_id, trainer_id,
                           send_poll, poll_send_time, poll_days_before,
                           send_trainer_summary, summary_send_time, summary_days_before
                    FROM single_events
                    WHERE calendar_id=? AND start_datetime<? AND end_datetime>?
                      AND status IN ({placeholders})
                """
                params = (calendar_id, to_dt, from_dt, *statuses)
            else:
                sql = """
                    SELECT id, calendar_id, created_by, title,
                           start_datetime, end_datetime, status, recurring_event_id, created_at,
                           event_type, student_id, group_id, trainer_id,
                           send_poll, poll_send_time, poll_days_before,
                           send_trainer_summary, summary_send_time, summary_days_before
                    FROM single_events
                    WHERE calendar_id=? AND start_datetime<? AND end_datetime>?
                """
                params = (calendar_id, to_dt, from_dt)

            lst = []
            pending_table_sql = "SELECT * FROM pending_table WHERE booking_date BETWEEN ? AND ? AND location = ? AND expires_at > ?"
            pendinds_params = (from_dt[:10], to_dt[:10], calendar_id, datetime.now().strftime('%Y-%m-%d %H:%M:%S'))
            pending_table = await self.execute(pending_table_sql, parameters=pendinds_params, fetchall=True)

            pending_bookings_sql = "SELECT * FROM pending_bookings WHERE booking_date BETWEEN ? AND ? AND location = ?"
            pending_bookings_params = (from_dt[:10], to_dt[:10], calendar_id)
            pending_bookings = await self.execute(pending_bookings_sql, parameters=pending_bookings_params, fetchall=True)

            if pending_table:
                for pending in pending_table:
                    lst.append(
                        {
                            "id": pending[5],
                            "calendar_id": calendar_id,
                            "created_by": 0,
                            "title": f"Пользователь думает...",
                            "start_datetime": f"{pending[1]} {pending[2][:5]}:00",
                            "end_datetime": f"{pending[1]} {pending[2][6:]}:00",
                            "status": "pending",
                            "recurring_event_id": 0,
                            "created_at": 0,
                        }
                    )

            if pending_bookings:
                for pending in pending_bookings:
                    lst.append(
                        {
                            "id": pending[0],
                            "calendar_id": calendar_id,
                            "created_by": 0,
                            "title": f"{pending[0]} ждет подтверждения от админа",
                            "start_datetime": f"{pending[2]} {pending[3][:5]}:00",
                            "end_datetime": f"{pending[2]} {pending[3][6:]}:00",
                            "status": "pending",
                            "recurring_event_id": 0,
                            "created_at": 0,
                        }
                    )

            rows = await self.execute(sql, parameters=params, fetchall=True)
            return_rows = []
            if rows:
                return_rows = [self._single_event_row_to_dict(r) for r in rows]
            
            final = return_rows + lst
            if not final:
                return []
            return sorted(final, key=lambda x: x["start_datetime"])
        except Exception:
            logger.exception("get_single_events_for_calendar failed: calendar_id=%s", calendar_id)
            return []

    @serialized_transaction
    async def create_single_event(
            self,
            calendar_id: str,
            created_by: Optional[int],
            title: str,
            start_datetime: str,
            end_datetime: str,
            status: str,
            recurring_event_id: Optional[int] = None,
            event_type: Optional[str] = None,
            student_id: Optional[int] = None,
            group_id: Optional[int] = None,
            trainer_id: Optional[int] = None,
            send_poll: bool = False,
            poll_send_time: Optional[str] = None,
            poll_days_before: int = 0,
            send_trainer_summary: bool = False,
            summary_send_time: Optional[str] = None,
            summary_days_before: int = 0,
    ) -> Optional[dict]:
        """start_datetime / end_datetime — строки 'YYYY-MM-DD HH:MM:SS'."""
        try:
            # Гарантируем существование записи в calendars для этого calendar_id
            await self.connection.execute(
                "INSERT OR IGNORE INTO calendars (id, name, max_events_per_hour) VALUES (?, ?, ?)",
                (calendar_id, f"Корт {calendar_id}", courts.get(calendar_id, 1)),
            )

            # Гарантируем существование записи в calendar_users для created_by (если указан)
            if created_by:
                await self.connection.execute(
                    "INSERT OR IGNORE INTO calendar_users (telegram_id, username, full_name) VALUES (?, ?, ?)",
                    (created_by, "", "User"),
                )
            else:
                created_by = None

            if recurring_event_id:
                async with self.connection.execute("SELECT id FROM recurring_events WHERE id=?", (recurring_event_id,)) as cursor:
                    rec_row = await cursor.fetchone()
                if not rec_row:
                    recurring_event_id = None

            sql = """
                INSERT INTO single_events
                    (calendar_id, created_by, title, start_datetime, end_datetime, status, recurring_event_id,
                     event_type, student_id, group_id, trainer_id,
                     send_poll, poll_send_time, poll_days_before,
                     send_trainer_summary, summary_send_time, summary_days_before)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """
            params = (
                calendar_id, created_by, title, start_datetime, end_datetime, status, recurring_event_id,
                event_type, student_id, group_id, trainer_id,
                1 if send_poll else 0, poll_send_time, poll_days_before,
                1 if send_trainer_summary else 0, summary_send_time, summary_days_before,
            )
            await self.connection.execute(sql, params)
            await self.connection.commit()

            row = await self.execute("SELECT last_insert_rowid()", fetchone=True)
            return await self.get_single_event(row[0])
        except Exception:
            await self.connection.rollback()
            logger.exception("create_single_event failed: calendar_id=%s", calendar_id)
            return None

    @staticmethod
    def _recurring_event_row_to_dict(r: tuple) -> dict:
        return {
            "id": r[0],
            "calendar_id": r[1],
            "created_by": r[2],
            "title": r[3],
            "day_of_week": r[4],
            "start_time": r[5],
            "end_time": r[6],
            "created_at": r[7],
            "start_date": r[8],
            "event_type": r[9],
            "student_id": r[10],
            "group_id": r[11],
            "trainer_id": r[12],
            "send_poll": bool(r[13]) if r[13] is not None else False,
            "poll_send_time": r[14],
            "poll_days_before": r[15] if r[15] is not None else 0,
            "send_trainer_summary": bool(r[16]) if r[16] is not None else False,
            "summary_send_time": r[17],
            "summary_days_before": r[18] if r[18] is not None else 0,
        }

    async def get_recurring_events_for_calendar(
            self,
            calendar_id: str,
            days_of_week: Optional[List[int]] = None,
    ) -> List[dict]:
        try:
            cols = """id, calendar_id, created_by, title,
                      day_of_week, start_time, end_time, created_at,
                      start_date, event_type, student_id, group_id, trainer_id,
                      send_poll, poll_send_time, poll_days_before,
                      send_trainer_summary, summary_send_time, summary_days_before"""
            if days_of_week is not None:
                placeholders = ", ".join("?" * len(days_of_week))
                sql = f"""
                    SELECT {cols}
                    FROM recurring_events
                    WHERE calendar_id=? AND day_of_week IN ({placeholders})
                """
                params = (calendar_id, *days_of_week)
            else:
                sql = f"SELECT {cols} FROM recurring_events WHERE calendar_id=?"
                params = (calendar_id,)

            rows = await self.execute(sql, parameters=params, fetchall=True)
            if not rows:
                return []
            return [self._recurring_event_row_to_dict(r) for r in rows]
        except Exception:
            logger.exception("get_recurring_events_for_calendar failed: calendar_id=%s", calendar_id)
            return []

    async def get_recurring_event(self, event_id: int) -> Optional[dict]:
        sql = """
            SELECT id, calendar_id, created_by, title,
                   day_of_week, start_time, end_time, created_at,
                   start_date, event_type, student_id, group_id, trainer_id,
                   send_poll, poll_send_time, poll_days_before,
                   send_trainer_summary, summary_send_time, summary_days_before
            FROM recurring_events WHERE id=?
        """
        try:
            row = await self.execute(sql, (event_id,), fetchone=True)
            if not row:
                return None
            return self._recurring_event_row_to_dict(row)
        except Exception:
            logger.exception("get_recurring_event failed: event_id=%s", event_id)
            return None

    @serialized_transaction
    async def create_recurring_event(
            self,
            calendar_id: str,
            created_by: Optional[int],
            title: str,
            day_of_week: int,
            start_time: str,
            end_time: str,
            start_date: Optional[str] = None,
            event_type: Optional[str] = None,
            student_id: Optional[int] = None,
            group_id: Optional[int] = None,
            trainer_id: Optional[int] = None,
            send_poll: bool = False,
            poll_send_time: Optional[str] = None,
            poll_days_before: int = 0,
            send_trainer_summary: bool = False,
            summary_send_time: Optional[str] = None,
            summary_days_before: int = 0,
    ) -> Optional[dict]:
        """start_time / end_time — строки 'HH:MM:SS'."""
        try:
            await self.connection.execute(
                "INSERT OR IGNORE INTO calendars (id, name, max_events_per_hour) VALUES (?, ?, ?)",
                (calendar_id, f"Корт {calendar_id}", courts.get(calendar_id, 1)),
            )
            if created_by:
                await self.connection.execute(
                    "INSERT OR IGNORE INTO calendar_users (telegram_id, username, full_name) VALUES (?, ?, ?)",
                    (created_by, "", "User"),
                )
            else:
                created_by = None

            sql = """
                INSERT INTO recurring_events
                    (calendar_id, created_by, title, day_of_week, start_time, end_time,
                     start_date, event_type, student_id, group_id, trainer_id,
                     send_poll, poll_send_time, poll_days_before,
                     send_trainer_summary, summary_send_time, summary_days_before)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """
            params = (
                calendar_id, created_by, title, day_of_week, start_time, end_time,
                start_date, event_type, student_id, group_id, trainer_id,
                1 if send_poll else 0, poll_send_time, poll_days_before,
                1 if send_trainer_summary else 0, summary_send_time, summary_days_before,
            )
            await self.connection.execute(sql, params)
            await self.connection.commit()

            row = await self.execute("SELECT last_insert_rowid()", fetchone=True)
            return await self.get_recurring_event(row[0])
        except Exception:
            await self.connection.rollback()
            logger.exception("create_recurring_event failed: calendar_id=%s", calendar_id)
            return None

    @serialized_transaction
    async def create_recurring_events_bulk(
            self,
            calendar_id: str,
            created_by: int,
            title: str,
            days_of_week: List[int],
            start_time: str,
            end_time: str,
            start_date: Optional[str] = None,
            event_type: Optional[str] = None,
            student_id: Optional[int] = None,
            group_id: Optional[int] = None,
            trainer_id: Optional[int] = None,
            send_poll: bool = False,
            poll_send_time: Optional[str] = None,
            poll_days_before: int = 0,
            send_trainer_summary: bool = False,
            summary_send_time: Optional[str] = None,
            summary_days_before: int = 0,
    ) -> List[dict]:
        """Создать события для нескольких дней недели в одном коммите."""
        sql = """
            INSERT INTO recurring_events
                (calendar_id, created_by, title, day_of_week, start_time, end_time,
                 start_date, event_type, student_id, group_id, trainer_id,
                 send_poll, poll_send_time, poll_days_before,
                 send_trainer_summary, summary_send_time, summary_days_before)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """
        try:
            ids = []
            for day in days_of_week:
                await self.connection.execute(
                    sql,
                    (
                        calendar_id, created_by, title, day, start_time, end_time,
                        start_date, event_type, student_id, group_id, trainer_id,
                        1 if send_poll else 0, poll_send_time, poll_days_before,
                        1 if send_trainer_summary else 0, summary_send_time, summary_days_before,
                    ),
                )
                cursor = await self.connection.execute("SELECT last_insert_rowid()")
                row = await cursor.fetchone()
                ids.append(row[0])
            await self.connection.commit()

            result = []
            for event_id in ids:
                event = await self.get_recurring_event(event_id)
                if event:
                    result.append(event)
            return result
        except Exception:
            await self.connection.rollback()
            logger.exception("create_recurring_events_bulk failed: calendar_id=%s", calendar_id)
            return []

    @serialized_transaction
    async def update_recurring_event_title(self, event_id: int, title: str) -> Optional[dict]:
        """Обновляет название повторяющегося события."""
        sql = "UPDATE recurring_events SET title=? WHERE id=?"
        try:
            await self.execute(sql, parameters=(title, event_id), commit=True)
            return await self.get_recurring_event(event_id)
        except Exception:
            logger.exception("update_recurring_event_title failed: event_id=%s", event_id)
            return None

    @serialized_transaction
    async def update_recurring_event(
        self,
        event_id: int,
        title: Optional[str] = None,
        start_time: Optional[str] = None,
        end_time: Optional[str] = None,
        start_date: Optional[str] = None,
        update_start_date: bool = False,
        crm_fields: Optional[dict] = None,
    ) -> Optional[dict]:
        updates = []
        params = []
        if title is not None:
            updates.append("title=?")
            params.append(title)
        if start_time is not None:
            updates.append("start_time=?")
            params.append(start_time)
        if end_time is not None:
            updates.append("end_time=?")
            params.append(end_time)
        if update_start_date:
            updates.append("start_date=?")
            params.append(start_date)
        if crm_fields:
            for k in (
                "event_type", "student_id", "group_id", "trainer_id",
                "send_poll", "poll_send_time", "poll_days_before",
                "send_trainer_summary", "summary_send_time", "summary_days_before",
            ):
                if k in crm_fields:
                    updates.append(f"{k}=?")
                    v = crm_fields[k]
                    if k in ("send_poll", "send_trainer_summary") and v is not None:
                        params.append(1 if v else 0)
                    else:
                        params.append(v)
        if updates:
            params.append(event_id)
            await self.execute(
                f"UPDATE recurring_events SET {', '.join(updates)} WHERE id=?",
                parameters=tuple(params),
                commit=True,
            )
        return await self.get_recurring_event(event_id)

    @serialized_transaction
    async def delete_recurring_event(self, event_id: int) -> bool:
        sql = "DELETE FROM recurring_events WHERE id=?"
        params = (event_id,)
        try:
            await self.execute(sql, parameters=params, commit=True)
            return True
        except Exception:
            logger.exception("delete_recurring_event failed: event_id=%s", event_id)
            return False

    @serialized_transaction
    async def cancel_recurring_instance(
            self,
            recurring_event_id: int,
            cancel_date: str,
            created_by: int,
    ) -> Optional[dict]:
        try:
            rec = await self.get_recurring_event(recurring_event_id)
            if not rec:
                return None

            dt = datetime.strptime(cancel_date, "%Y-%m-%d")
            if dt.weekday() != rec["day_of_week"]:
                return None

            start_dt = f"{cancel_date} {rec['start_time']}"
            end_dt = f"{cancel_date} {rec['end_time']}"

            sql = """
                INSERT INTO single_events
                    (calendar_id, created_by, title, start_datetime, end_datetime, status, recurring_event_id)
                VALUES (?, ?, ?, ?, ?, 'cancelled', ?)
            """
            params = (rec["calendar_id"], created_by, rec["title"], start_dt, end_dt, recurring_event_id)
            await self.execute(sql, parameters=params, commit=True)

            row = await self.execute("SELECT last_insert_rowid()", fetchone=True)
            return await self.get_single_event(row[0])
        except Exception:
            logger.exception("cancel_recurring_instance failed: recurring_event_id=%s", recurring_event_id)
            return None


    # ──────────────────────────────────────────────────────────────────────────
    #  STATS
    # ──────────────────────────────────────────────────────────────────────────

    async def get_calendar_stats(self, calendar_id: str) -> dict:
        """Статистика: активные, отменённые, кол-во повторяющихся серий."""
        try:
            active_row = await self.execute(
                "SELECT COUNT(*) FROM single_events WHERE calendar_id=? AND status IN ('confirmed', 'pending_payment')",
                parameters=(calendar_id,),
                fetchone=True,
            )
            cancelled_row = await self.execute(
                "SELECT COUNT(*) FROM single_events WHERE calendar_id=? AND status='cancelled'",
                parameters=(calendar_id,),
                fetchone=True,
            )
            recurring_row = await self.execute(
                "SELECT COUNT(*) FROM recurring_events WHERE calendar_id=?",
                parameters=(calendar_id,),
                fetchone=True,
            )
            return {
                "calendar_id": calendar_id,
                "active_single_events": active_row[0] if active_row else 0,
                "cancelled_events": cancelled_row[0] if cancelled_row else 0,
                "recurring_series": recurring_row[0] if recurring_row else 0,
            }
        except Exception:
            logger.exception("get_calendar_stats failed: calendar_id=%s", calendar_id)
            return {
                "calendar_id": calendar_id,
                "active_single_events": 0,
                "cancelled_events": 0,
                "recurring_series": 0,
            }

    async def get_events_on_date(self, calendar_id: str, target_date: str) -> dict:
        """
        Все активные события на конкретную дату.
        target_date — строка 'YYYY-MM-DD'.

        Возвращает: {"date": ..., "single_events": [...], "recurring_instances": [...]}
        """
        try:
            from_dt = f"{target_date} 00:00:00"
            to_dt = f"{target_date} 23:59:59"

            # Одиночные (confirmed / pending_payment)
            single_rows = await self.execute(
                """
                SELECT id, calendar_id, created_by, title,
                       start_datetime, end_datetime, status, recurring_event_id, created_at
                FROM single_events
                WHERE calendar_id=? AND start_datetime>=? AND end_datetime<=?
                  AND status IN ('confirmed', 'pending_payment')
                """,
                parameters=(calendar_id, from_dt, to_dt),
                fetchall=True,
            )

            # Отменённые экземпляры повторяющихся (чтобы исключить из виртуальных)
            cancelled_rows = await self.execute(
                """
                SELECT recurring_event_id FROM single_events
                WHERE calendar_id=? AND start_datetime>=? AND end_datetime<=?
                  AND status='cancelled' AND recurring_event_id IS NOT NULL
                """,
                parameters=(calendar_id, from_dt, to_dt),
                fetchall=True,
            )
            cancelled_ids = {r[0] for r in cancelled_rows} if cancelled_rows else set()

            # Повторяющиеся на нужный день недели (0=Пн, 6=Вс)
            weekday = datetime.strptime(target_date, "%Y-%m-%d").weekday()
            recurring_rows = await self.execute(
                """
                SELECT id, title, start_time, end_time
                FROM recurring_events
                WHERE calendar_id=? AND day_of_week=?
                  AND (start_date IS NULL OR start_date <= ?)
                """,
                parameters=(calendar_id, weekday, target_date),
                fetchall=True,
            )

            recurring_instances = [
                {
                    "recurring_event_id": r[0],
                    "title": r[1],
                    "start_datetime": f"{target_date} {r[2]}",
                    "end_datetime": f"{target_date} {r[3]}",
                    "status": "confirmed",
                    "type": "recurring_instance",
                }
                for r in (recurring_rows or [])
                if r[0] not in cancelled_ids
            ]

            return {
                "date": target_date,
                "single_events": [
                    {
                        "id": r[0],
                        "calendar_id": r[1],
                        "created_by": r[2],
                        "title": r[3],
                        "start_datetime": r[4],
                        "end_datetime": r[5],
                        "status": r[6],
                        "recurring_event_id": r[7],
                        "created_at": r[8],
                    }
                    for r in (single_rows or [])
                ],
                "recurring_instances": recurring_instances,
            }
        except Exception:
            logger.exception("get_events_on_date failed: calendar_id=%s, target_date=%s", calendar_id, target_date)
            return {"date": target_date, "single_events": [], "recurring_instances": []}

    # ─── Hot Slots, Slot Discounts & Payment Notifications ───────────────────

    async def create_promo_tables(self) -> None:
        """Идемпотентные миграции для горячих слотов, скидок и настроек уведомлений."""
        await self.connection.execute(
            """CREATE TABLE IF NOT EXISTS slot_discounts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                location TEXT NOT NULL,
                booking_date TEXT NOT NULL,
                time_slot TEXT NOT NULL,
                original_price INTEGER NOT NULL,
                discount_price INTEGER NOT NULL,
                created_by INTEGER,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                UNIQUE (location, booking_date, time_slot)
            )"""
        )
        await self.connection.execute(
            """CREATE INDEX IF NOT EXISTS ix_slot_discounts_loc_date_slot
               ON slot_discounts (location, booking_date, time_slot)"""
        )

        # users.hot_slots_notify
        async with self.connection.execute("PRAGMA table_info(users)") as cur:
            user_cols = {row[1] for row in await cur.fetchall()}
        if user_cols and "hot_slots_notify" not in user_cols:
            await self.connection.execute(
                "ALTER TABLE users ADD COLUMN hot_slots_notify INTEGER DEFAULT 1"
            )

        # calendar_members.notify_on_payment
        async with self.connection.execute("PRAGMA table_info(calendar_members)") as cur:
            cm_cols = {row[1] for row in await cur.fetchall()}
        if cm_cols and "notify_on_payment" not in cm_cols:
            await self.connection.execute(
                "ALTER TABLE calendar_members ADD COLUMN notify_on_payment INTEGER DEFAULT 1"
            )

        await self.connection.commit()

    async def _effective_slot_price(
        self, location: str, booking_date: str, time_slot: str
    ) -> Optional[dict]:
        """
        Возвращает базовую и эффективную цену слота с учётом точечной скидки
        для конкретной пары (location, booking_date, time_slot).
        """
        async with self.connection.execute(
            "SELECT price FROM price WHERE location = ? AND time_slot = ?",
            (location, time_slot),
        ) as cur:
            prow = await cur.fetchone()
        if not prow or prow[0] is None:
            return None
        base_price = int(prow[0])

        async with self.connection.execute(
            """SELECT discount_price FROM slot_discounts
               WHERE location = ? AND booking_date = ? AND time_slot = ?""",
            (location, booking_date, time_slot),
        ) as cur:
            drow = await cur.fetchone()

        if drow and drow[0] is not None and 0 < int(drow[0]) < base_price:
            disc = int(drow[0])
            return {
                "time_slot": time_slot,
                "original_price": base_price,
                "discount_price": disc,
                "effective_price": disc,
                "has_discount": True,
            }
        return {
            "time_slot": time_slot,
            "original_price": base_price,
            "discount_price": None,
            "effective_price": base_price,
            "has_discount": False,
        }

    async def get_effective_prices_bulk(
        self, location: str, booking_date: str, time_slots: list
    ) -> List[dict]:
        result: List[dict] = []
        for slot in time_slots:
            info = await self._effective_slot_price(location, booking_date, slot)
            if info:
                result.append(info)
        return result

    @serialized_transaction
    async def upsert_slot_discounts(
        self,
        location: str,
        booking_date: str,
        time_slots: List[str],
        discount_price: int,
        created_by: int,
    ) -> dict:
        conn = self.connection
        try:
            await conn.execute("BEGIN IMMEDIATE")
            saved = []
            for slot in time_slots:
                occupied, cap = await self._slot_occupancy(location, booking_date, slot)
                if occupied >= cap:
                    await conn.rollback()
                    return {"status": "occupied", "slot": slot}

                async with conn.execute(
                    "SELECT price FROM price WHERE location=? AND time_slot=?",
                    (location, slot),
                ) as cur:
                    prow = await cur.fetchone()
                if not prow or prow[0] is None:
                    await conn.rollback()
                    return {"status": "no_price", "slot": slot}
                orig_price = int(prow[0])
                if not (0 < discount_price < orig_price):
                    await conn.rollback()
                    return {
                        "status": "invalid_price",
                        "slot": slot,
                        "original_price": orig_price,
                    }

                await conn.execute(
                    """INSERT INTO slot_discounts
                           (location, booking_date, time_slot, original_price, discount_price, created_by)
                       VALUES (?, ?, ?, ?, ?, ?)
                       ON CONFLICT(location, booking_date, time_slot)
                       DO UPDATE SET
                           original_price = excluded.original_price,
                           discount_price = excluded.discount_price,
                           created_by = excluded.created_by,
                           created_at = CURRENT_TIMESTAMP""",
                    (location, booking_date, slot, orig_price, discount_price, created_by),
                )
                saved.append({
                    "location": location,
                    "booking_date": booking_date,
                    "time_slot": slot,
                    "original_price": orig_price,
                    "discount_price": discount_price,
                    "created_by": created_by,
                })

            await conn.commit()
            return {"status": "ok", "discounts": saved}
        except Exception:
            await conn.rollback()
            logger.exception("upsert_slot_discounts failed")
            raise

    @serialized_transaction
    async def delete_slot_discounts(
        self, location: str, booking_date: str, time_slots: List[str]
    ) -> int:
        if not time_slots:
            return 0
        conn = self.connection
        try:
            await conn.execute("BEGIN IMMEDIATE")
            ph = ", ".join("?" * len(time_slots))
            cur = await conn.execute(
                f"""DELETE FROM slot_discounts
                    WHERE location = ? AND booking_date = ? AND time_slot IN ({ph})""",
                (location, booking_date, *time_slots),
            )
            deleted = cur.rowcount or 0
            await conn.commit()
            return deleted
        except Exception:
            await conn.rollback()
            logger.exception("delete_slot_discounts failed")
            raise

    async def list_slot_discounts(
        self, location: str, booking_date: Optional[str] = None
    ) -> List[dict]:
        sql = """SELECT id, location, booking_date, time_slot, original_price, discount_price, created_by, created_at
                 FROM slot_discounts WHERE location = ?"""
        params: list = [location]
        if booking_date:
            sql += " AND booking_date = ?"
            params.append(booking_date)
        sql += " ORDER BY booking_date ASC, time_slot ASC"
        rows = await self.execute(sql, tuple(params), fetchall=True) or []
        return [
            {
                "id": r[0],
                "location": r[1],
                "booking_date": r[2],
                "time_slot": r[3],
                "original_price": r[4],
                "discount_price": r[5],
                "created_by": r[6],
                "created_at": r[7],
            }
            for r in rows
        ]

    @serialized_transaction
    async def check_slots_availability_and_prices(
        self, location: str, booking_date: str, time_slots: List[str]
    ) -> dict:
        conn = self.connection
        try:
            await conn.execute("BEGIN IMMEDIATE")
            slots_info = []
            for slot in time_slots:
                occupied, cap = await self._slot_occupancy(location, booking_date, slot)
                if occupied >= cap:
                    await conn.rollback()
                    return {"status": "occupied", "slot": slot}
                eff = await self._effective_slot_price(location, booking_date, slot)
                if not eff:
                    await conn.rollback()
                    return {"status": "no_price", "slot": slot}
                slots_info.append(eff)
            await conn.rollback()
            return {"status": "ok", "slots": slots_info}
        except Exception:
            await conn.rollback()
            raise

    async def get_hot_slots_subscribers(self) -> List[Tuple[int, str]]:
        rows = await self.execute(
            "SELECT id, COALESCE(language, 'ru') FROM users WHERE COALESCE(hot_slots_notify, 1) = 1",
            fetchall=True,
        ) or []
        return [(int(r[0]), r[1] or "ru") for r in rows]

    @serialized_transaction
    async def set_user_hot_slots_notify(self, telegram_id: int, enabled: bool) -> bool:
        conn = self.connection
        try:
            await conn.execute("BEGIN IMMEDIATE")
            async with conn.execute("SELECT 1 FROM users WHERE id = ?", (telegram_id,)) as cur:
                if not await cur.fetchone():
                    await conn.rollback()
                    return False
            await conn.execute(
                "UPDATE users SET hot_slots_notify = ? WHERE id = ?",
                (1 if enabled else 0, telegram_id),
            )
            await conn.commit()
            return True
        except Exception:
            await conn.rollback()
            raise

    async def get_court_members_payment_notify(self, location: str) -> List[dict]:
        rows = await self.execute(
            """SELECT cm.telegram_id, cu.username, cu.full_name, cm.role,
                      COALESCE(cm.notify_on_payment, 1)
               FROM calendar_members cm
               LEFT JOIN calendar_users cu ON cu.telegram_id = cm.telegram_id
               WHERE cm.calendar_id = ?
               ORDER BY cm.role ASC, cu.full_name ASC""",
            (location,),
            fetchall=True,
        ) or []
        return [
            {
                "telegram_id": r[0],
                "username": r[1],
                "full_name": r[2],
                "role": r[3],
                "notify_on_payment": bool(r[4]),
            }
            for r in rows
        ]

    @serialized_transaction
    async def set_court_member_payment_notify(
        self, location: str, telegram_id: int, notify_on_payment: bool
    ) -> bool:
        conn = self.connection
        try:
            await conn.execute("BEGIN IMMEDIATE")
            cur = await conn.execute(
                """UPDATE calendar_members
                   SET notify_on_payment = ?
                   WHERE calendar_id = ? AND telegram_id = ?""",
                (1 if notify_on_payment else 0, location, telegram_id),
            )
            updated = (cur.rowcount or 0) > 0
            await conn.commit()
            return updated
        except Exception:
            await conn.rollback()
            raise

    async def get_payment_notify_recipients(self, location: str) -> List[int]:
        rows = await self.execute(
            """SELECT telegram_id FROM calendar_members
               WHERE calendar_id = ? AND COALESCE(notify_on_payment, 1) = 1""",
            (location,),
            fetchall=True,
        ) or []
        return [int(r[0]) for r in rows]


db = Database()
# asyncio.run(db.connect())
# asyncio.run(db.gg())


