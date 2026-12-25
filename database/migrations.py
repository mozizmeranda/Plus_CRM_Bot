# database/migrations.py
"""
Версионные миграции SQLite с поддержкой отката (up / down).
Запуск из CLI:
    python -m database.migrations upgrade
    python -m database.migrations downgrade 0001_drop_achievements
"""
import asyncio
import logging
import os
from typing import Awaitable, Callable, List, Tuple

import aiosqlite

logger = logging.getLogger(__name__)


async def _up_0001_drop_achievements(conn: aiosqlite.Connection) -> None:
    await conn.execute("DROP TABLE IF EXISTS crm_skill_ratings")
    await conn.execute("DROP TABLE IF EXISTS crm_skills")
    try:
        await conn.execute("ALTER TABLE crm_students DROP COLUMN skills_json")
    except Exception:
        pass


async def _down_0001_drop_achievements(conn: aiosqlite.Connection) -> None:
    try:
        await conn.execute("ALTER TABLE crm_students ADD COLUMN skills_json TEXT NULL")
    except Exception:
        pass
    await conn.execute(
        """CREATE TABLE IF NOT EXISTS crm_skills (
            key TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            sort_order INTEGER,
            is_active INTEGER DEFAULT 1
        )"""
    )
    await conn.execute(
        """CREATE TABLE IF NOT EXISTS crm_skill_ratings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            student_id INTEGER NOT NULL,
            skill_key TEXT NOT NULL,
            rated_at DATE NOT NULL,
            value INTEGER NOT NULL,
            comment TEXT NULL,
            created_by INTEGER NULL,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            UNIQUE (student_id, skill_key, rated_at),
            FOREIGN KEY (student_id) REFERENCES crm_students (id) ON DELETE CASCADE,
            FOREIGN KEY (skill_key) REFERENCES crm_skills (key)
        )"""
    )


async def _up_0002_feed_tables(conn: aiosqlite.Connection) -> None:
    await conn.execute(
        """CREATE TABLE IF NOT EXISTS feed_posts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NULL,
            text TEXT NOT NULL,
            type TEXT NOT NULL,
            event_date DATE NULL,
            location TEXT NULL,
            external_link TEXT NULL,
            is_published INTEGER NOT NULL DEFAULT 0,
            is_pinned INTEGER NOT NULL DEFAULT 0,
            created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
        )"""
    )
    await conn.execute(
        """CREATE TABLE IF NOT EXISTS feed_post_images (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            post_id INTEGER NOT NULL,
            url TEXT NOT NULL,
            sort_order INTEGER NOT NULL DEFAULT 0,
            FOREIGN KEY (post_id) REFERENCES feed_posts (id) ON DELETE CASCADE
        )"""
    )
    await conn.execute(
        "CREATE INDEX IF NOT EXISTS ix_feed_posts_pub_pin_created ON feed_posts (is_published, is_pinned DESC, created_at DESC, id DESC)"
    )
    await conn.execute("CREATE INDEX IF NOT EXISTS ix_feed_posts_type ON feed_posts (type)")
    await conn.execute(
        "CREATE INDEX IF NOT EXISTS ix_feed_post_images_post_order ON feed_post_images (post_id, sort_order)"
    )


async def _down_0002_feed_tables(conn: aiosqlite.Connection) -> None:
    await conn.execute("DROP INDEX IF EXISTS ix_feed_post_images_post_order")
    await conn.execute("DROP INDEX IF EXISTS ix_feed_posts_type")
    await conn.execute("DROP INDEX IF EXISTS ix_feed_posts_pub_pin_created")
    await conn.execute("DROP TABLE IF EXISTS feed_post_images")
    await conn.execute("DROP TABLE IF EXISTS feed_posts")


INITIAL_MARKET_CATEGORIES = [
    ("Ракетки", "rackets", 1),
    ("Мячи", "balls", 2),
    ("Струны", "strings", 3),
    ("Обувь", "shoes", 4),
    ("Одежда", "apparel", 5),
    ("Сумки и чехлы", "bags", 6),
    ("Аксессуары", "accessories", 7),
    ("Другое", "other", 8),
]


async def _up_0003_market_tables(conn: aiosqlite.Connection) -> None:
    await conn.execute(
        """CREATE TABLE IF NOT EXISTS market_categories (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            slug TEXT NOT NULL UNIQUE,
            sort_order INTEGER NOT NULL DEFAULT 0,
            is_active INTEGER NOT NULL DEFAULT 1
        )"""
    )
    for name, slug, order in INITIAL_MARKET_CATEGORIES:
        await conn.execute(
            "INSERT OR IGNORE INTO market_categories (name, slug, sort_order, is_active) VALUES (?, ?, ?, 1)",
            (name, slug, order),
        )
    await conn.execute(
        """CREATE TABLE IF NOT EXISTS market_items (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL,
            description TEXT NOT NULL,
            category_id INTEGER NOT NULL,
            price REAL NOT NULL,
            currency TEXT NOT NULL DEFAULT 'UZS',
            is_negotiable INTEGER NOT NULL DEFAULT 0,
            condition TEXT NOT NULL,
            brand TEXT NULL,
            size TEXT NULL,
            city TEXT NULL,
            seller_name TEXT NOT NULL,
            seller_phone TEXT NULL,
            seller_telegram TEXT NULL,
            status TEXT NOT NULL DEFAULT 'draft',
            created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (category_id) REFERENCES market_categories (id) ON DELETE RESTRICT
        )"""
    )
    await conn.execute(
        """CREATE TABLE IF NOT EXISTS market_item_images (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            item_id INTEGER NOT NULL,
            url TEXT NOT NULL,
            sort_order INTEGER NOT NULL DEFAULT 0,
            FOREIGN KEY (item_id) REFERENCES market_items (id) ON DELETE CASCADE
        )"""
    )
    await conn.execute(
        "CREATE INDEX IF NOT EXISTS ix_market_categories_active_sort ON market_categories (is_active, sort_order)"
    )
    await conn.execute(
        "CREATE INDEX IF NOT EXISTS ix_market_items_status_cat_curr_price ON market_items (status, category_id, currency, price)"
    )
    await conn.execute("CREATE INDEX IF NOT EXISTS ix_market_items_condition ON market_items (condition)")
    await conn.execute("CREATE INDEX IF NOT EXISTS ix_market_items_brand ON market_items (brand)")
    await conn.execute("CREATE INDEX IF NOT EXISTS ix_market_items_city ON market_items (city)")
    await conn.execute("CREATE INDEX IF NOT EXISTS ix_market_items_created ON market_items (created_at DESC, id DESC)")
    await conn.execute(
        "CREATE INDEX IF NOT EXISTS ix_market_item_images_item_order ON market_item_images (item_id, sort_order)"
    )


async def _down_0003_market_tables(conn: aiosqlite.Connection) -> None:
    await conn.execute("DROP INDEX IF EXISTS ix_market_item_images_item_order")
    await conn.execute("DROP INDEX IF EXISTS ix_market_items_created")
    await conn.execute("DROP INDEX IF EXISTS ix_market_items_city")
    await conn.execute("DROP INDEX IF EXISTS ix_market_items_brand")
    await conn.execute("DROP INDEX IF EXISTS ix_market_items_condition")
    await conn.execute("DROP INDEX IF EXISTS ix_market_items_status_cat_curr_price")
    await conn.execute("DROP INDEX IF EXISTS ix_market_categories_active_sort")
    await conn.execute("DROP TABLE IF EXISTS market_item_images")
    await conn.execute("DROP TABLE IF EXISTS market_items")
    await conn.execute("DROP TABLE IF EXISTS market_categories")


async def _up_0004_market_trusted_seller(conn: aiosqlite.Connection) -> None:
    try:
        await conn.execute(
            "ALTER TABLE market_items ADD COLUMN is_trusted_seller INTEGER NOT NULL DEFAULT 0"
        )
    except Exception:
        pass
    await conn.execute(
        "CREATE INDEX IF NOT EXISTS ix_market_items_trusted ON market_items (is_trusted_seller)"
    )


async def _down_0004_market_trusted_seller(conn: aiosqlite.Connection) -> None:
    await conn.execute("DROP INDEX IF EXISTS ix_market_items_trusted")
    try:
        await conn.execute("ALTER TABLE market_items DROP COLUMN is_trusted_seller")
    except Exception:
        pass


async def _up_0005_finance_and_content_admins(conn: aiosqlite.Connection) -> None:
    await conn.execute(
        """CREATE TABLE IF NOT EXISTS content_admins (
            telegram_id INTEGER PRIMARY KEY,
            note TEXT NULL,
            created_by INTEGER NULL,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP
        )"""
    )

    student_payment_alters = [
        "ALTER TABLE crm_student_payments ADD COLUMN status TEXT NOT NULL DEFAULT 'active'",
        "ALTER TABLE crm_student_payments ADD COLUMN voided_by INTEGER NULL",
        "ALTER TABLE crm_student_payments ADD COLUMN voided_at DATETIME NULL",
        "ALTER TABLE crm_student_payments ADD COLUMN void_reason TEXT NULL",
        "ALTER TABLE crm_student_payments ADD COLUMN payment_method TEXT NULL",
        "ALTER TABLE crm_student_payments ADD COLUMN student_comment TEXT NULL",
        "ALTER TABLE crm_student_payments ADD COLUMN admin_comment TEXT NULL",
        "ALTER TABLE crm_student_payments ADD COLUMN prev_next_payment_date DATE NULL",
        "ALTER TABLE crm_student_payments ADD COLUMN prev_status TEXT NULL",
    ]
    for stmt in student_payment_alters:
        try:
            await conn.execute(stmt)
        except Exception:
            pass

    rent_payment_alters = [
        "ALTER TABLE crm_trainer_rent_payments ADD COLUMN status TEXT NOT NULL DEFAULT 'active'",
        "ALTER TABLE crm_trainer_rent_payments ADD COLUMN voided_by INTEGER NULL",
        "ALTER TABLE crm_trainer_rent_payments ADD COLUMN voided_at DATETIME NULL",
        "ALTER TABLE crm_trainer_rent_payments ADD COLUMN void_reason TEXT NULL",
        "ALTER TABLE crm_trainer_rent_payments ADD COLUMN payment_method TEXT NULL",
        "ALTER TABLE crm_trainer_rent_payments ADD COLUMN admin_comment TEXT NULL",
    ]
    for stmt in rent_payment_alters:
        try:
            await conn.execute(stmt)
        except Exception:
            pass

    await conn.execute(
        """CREATE TABLE IF NOT EXISTS crm_trainer_salary_rates (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            calendar_id TEXT NOT NULL,
            trainer_id INTEGER NOT NULL,
            rate_type TEXT NOT NULL,
            rate_value REAL NOT NULL,
            effective_from DATE NOT NULL,
            comment TEXT NULL,
            created_by INTEGER NULL,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP
        )"""
    )
    await conn.execute(
        "CREATE INDEX IF NOT EXISTS ix_salary_rates_cal_tr_date ON crm_trainer_salary_rates (calendar_id, trainer_id, effective_from DESC)"
    )

    await conn.execute(
        """CREATE TABLE IF NOT EXISTS crm_trainer_salary_payouts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            calendar_id TEXT NOT NULL,
            trainer_id INTEGER NOT NULL,
            amount REAL NOT NULL,
            paid_at DATE NOT NULL,
            period_from DATE NULL,
            period_to DATE NULL,
            payment_method TEXT NULL,
            comment TEXT NULL,
            status TEXT NOT NULL DEFAULT 'active',
            voided_by INTEGER NULL,
            voided_at DATETIME NULL,
            void_reason TEXT NULL,
            created_by INTEGER NULL,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP
        )"""
    )
    await conn.execute(
        "CREATE INDEX IF NOT EXISTS ix_salary_payouts_cal_date ON crm_trainer_salary_payouts (calendar_id, paid_at)"
    )

    await conn.execute(
        """CREATE TABLE IF NOT EXISTS crm_club_expenses (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            calendar_id TEXT NOT NULL,
            category TEXT NOT NULL,
            amount REAL NOT NULL,
            expense_date DATE NOT NULL,
            payment_method TEXT NULL,
            comment TEXT NULL,
            status TEXT NOT NULL DEFAULT 'active',
            voided_by INTEGER NULL,
            voided_at DATETIME NULL,
            void_reason TEXT NULL,
            created_by INTEGER NULL,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP
        )"""
    )
    await conn.execute(
        "CREATE INDEX IF NOT EXISTS ix_club_expenses_cal_date ON crm_club_expenses (calendar_id, expense_date)"
    )

    await conn.execute(
        """CREATE TABLE IF NOT EXISTS crm_refunds (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            calendar_id TEXT NOT NULL,
            student_id INTEGER NULL,
            student_payment_id INTEGER NULL,
            booking_id TEXT NULL,
            amount REAL NOT NULL,
            refund_date DATE NOT NULL,
            payment_method TEXT NULL,
            reason TEXT NOT NULL,
            admin_comment TEXT NULL,
            status TEXT NOT NULL DEFAULT 'active',
            voided_by INTEGER NULL,
            voided_at DATETIME NULL,
            void_reason TEXT NULL,
            created_by INTEGER NULL,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP
        )"""
    )
    await conn.execute(
        "CREATE INDEX IF NOT EXISTS ix_crm_refunds_cal_date ON crm_refunds (calendar_id, refund_date)"
    )


async def _down_0005_finance_and_content_admins(conn: aiosqlite.Connection) -> None:
    await conn.execute("DROP TABLE IF EXISTS crm_refunds")
    await conn.execute("DROP TABLE IF EXISTS crm_club_expenses")
    await conn.execute("DROP TABLE IF EXISTS crm_trainer_salary_payouts")
    await conn.execute("DROP TABLE IF EXISTS crm_trainer_salary_rates")
    await conn.execute("DROP TABLE IF EXISTS content_admins")


async def _up_0006_subscriptions_groups_pause(conn: aiosqlite.Connection) -> None:
    stu_alters = [
        "ALTER TABLE crm_students ADD COLUMN subscription_start_date DATE NULL",
        "ALTER TABLE crm_students ADD COLUMN billing_type TEXT NOT NULL DEFAULT 'subscription'",
        "ALTER TABLE crm_students ADD COLUMN paused_at DATE NULL",
        "ALTER TABLE crm_students ADD COLUMN pause_reason TEXT NULL",
    ]
    for stmt in stu_alters:
        try:
            await conn.execute(stmt)
        except Exception:
            pass

    pay_alters = [
        "ALTER TABLE crm_student_payments ADD COLUMN subscription_start_date DATE NULL",
        "ALTER TABLE crm_student_payments ADD COLUMN prev_subscription_start_date DATE NULL",
        "ALTER TABLE crm_student_payments ADD COLUMN group_id INTEGER NULL",
    ]
    for stmt in pay_alters:
        try:
            await conn.execute(stmt)
        except Exception:
            pass

    await conn.execute(
        "CREATE INDEX IF NOT EXISTS ix_crm_students_billing_status ON crm_students (billing_type, status)"
    )
    await conn.execute(
        "CREATE INDEX IF NOT EXISTS ix_crm_stu_payments_group ON crm_student_payments (group_id)"
    )


async def _down_0006_subscriptions_groups_pause(conn: aiosqlite.Connection) -> None:
    await conn.execute("DROP INDEX IF EXISTS ix_crm_stu_payments_group")
    await conn.execute("DROP INDEX IF EXISTS ix_crm_students_billing_status")
    for col in ("group_id", "prev_subscription_start_date", "subscription_start_date"):
        try:
            await conn.execute(f"ALTER TABLE crm_student_payments DROP COLUMN {col}")
        except Exception:
            pass
    for col in ("pause_reason", "paused_at", "billing_type", "subscription_start_date"):
        try:
            await conn.execute(f"ALTER TABLE crm_students DROP COLUMN {col}")
        except Exception:
            pass


async def _up_0007_calendar_users_is_trainer(conn: aiosqlite.Connection) -> None:
    try:
        await conn.execute(
            "ALTER TABLE calendar_users ADD COLUMN is_trainer INTEGER NOT NULL DEFAULT 0"
        )
    except Exception:
        pass


async def _down_0007_calendar_users_is_trainer(conn: aiosqlite.Connection) -> None:
    try:
        await conn.execute("ALTER TABLE calendar_users DROP COLUMN is_trainer")
    except Exception:
        pass


async def _up_0008_salary_comments_and_refund_trainer(conn: aiosqlite.Connection) -> None:
    for stmt in (
        "ALTER TABLE crm_trainer_salary_payouts ADD COLUMN trainer_comment TEXT NULL",
        "ALTER TABLE crm_trainer_salary_payouts ADD COLUMN admin_comment TEXT NULL",
        "ALTER TABLE crm_refunds ADD COLUMN trainer_id INTEGER NULL",
    ):
        try:
            await conn.execute(stmt)
        except Exception:
            pass
    await conn.execute(
        "CREATE INDEX IF NOT EXISTS ix_crm_refunds_trainer ON crm_refunds (trainer_id, refund_date)"
    )


async def _down_0008_salary_comments_and_refund_trainer(conn: aiosqlite.Connection) -> None:
    await conn.execute("DROP INDEX IF EXISTS ix_crm_refunds_trainer")
    for stmt in (
        "ALTER TABLE crm_refunds DROP COLUMN trainer_id",
        "ALTER TABLE crm_trainer_salary_payouts DROP COLUMN admin_comment",
        "ALTER TABLE crm_trainer_salary_payouts DROP COLUMN trainer_comment",
    ):
        try:
            await conn.execute(stmt)
        except Exception:
            pass


MIGRATIONS: List[Tuple[str, Callable[[aiosqlite.Connection], Awaitable[None]], Callable[[aiosqlite.Connection], Awaitable[None]]]] = [
    ("0002_feed_tables", _up_0002_feed_tables, _down_0002_feed_tables),
    ("0003_market_tables", _up_0003_market_tables, _down_0003_market_tables),
    ("0004_market_trusted_seller", _up_0004_market_trusted_seller, _down_0004_market_trusted_seller),
    ("0005_finance_and_content_admins", _up_0005_finance_and_content_admins, _down_0005_finance_and_content_admins),
    ("0006_subscriptions_groups_pause", _up_0006_subscriptions_groups_pause, _down_0006_subscriptions_groups_pause),
    ("0007_calendar_users_is_trainer", _up_0007_calendar_users_is_trainer, _down_0007_calendar_users_is_trainer),
    ("0008_salary_comments_and_refund_trainer", _up_0008_salary_comments_and_refund_trainer, _down_0008_salary_comments_and_refund_trainer),
]


async def _ensure_migrations_table(conn: aiosqlite.Connection) -> None:
    await conn.execute(
        """CREATE TABLE IF NOT EXISTS schema_migrations (
            version TEXT PRIMARY KEY,
            applied_at DATETIME DEFAULT CURRENT_TIMESTAMP
        )"""
    )
    await conn.commit()


async def run_migrations(conn: aiosqlite.Connection) -> List[str]:
    await _ensure_migrations_table(conn)
    async with conn.execute("SELECT version FROM schema_migrations") as cur:
        applied = {row[0] for row in await cur.fetchall()}

    newly_applied: List[str] = []
    for version, up_fn, _ in MIGRATIONS:
        if version in applied:
            continue
        await up_fn(conn)
        await conn.execute("INSERT INTO schema_migrations (version) VALUES (?)", (version,))
        await conn.commit()
        newly_applied.append(version)
        logger.info("Applied migration %s", version)
    return newly_applied


async def rollback_migration(conn: aiosqlite.Connection, target_version: str) -> bool:
    await _ensure_migrations_table(conn)
    async with conn.execute("SELECT version FROM schema_migrations WHERE version=?", (target_version,)) as cur:
        if not await cur.fetchone():
            return False
    for version, _, down_fn in reversed(MIGRATIONS):
        if version == target_version:
            await down_fn(conn)
            await conn.execute("DELETE FROM schema_migrations WHERE version=?", (version,))
            await conn.commit()
            logger.info("Rolled back migration %s", version)
            return True
    return False


async def _cli_main() -> None:
    import sys

    db_path = os.path.join(os.path.dirname(__file__), "users.db")
    action = sys.argv[1] if len(sys.argv) > 1 else "upgrade"
    async with aiosqlite.connect(db_path) as conn:
        await conn.execute("PRAGMA foreign_keys = ON;")
        if action == "upgrade":
            applied = await run_migrations(conn)
            print("Applied:", applied or "none (up to date)")
        elif action == "downgrade" and len(sys.argv) > 2:
            ok = await rollback_migration(conn, sys.argv[2])
            print("Rolled back:" if ok else "Not found:", sys.argv[2])
        else:
            print("Usage: python -m database.migrations [upgrade | downgrade <version>]")


if __name__ == "__main__":
    asyncio.run(_cli_main())
