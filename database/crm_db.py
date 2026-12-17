# database/crm_db.py
import json
import logging
import re
import secrets
from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

from config import config

logger = logging.getLogger(__name__)
tashkent_tz = ZoneInfo("Asia/Tashkent")

DEFAULT_SKILLS = [
    ("forehand", "Форхенд", 1),
    ("backhand", "Бэкхенд", 2),
    ("serve", "Подача", 3),
    ("return", "Приём подачи", 4),
    ("volley", "Игра с лёта", 5),
    ("smash", "Смэш", 6),
    ("footwork", "Работа ног", 7),
    ("endurance", "Выносливость", 8),
    ("tactics", "Тактика", 9),
    ("consistency", "Стабильность", 10),
]

CANCELLATION_REASONS = [
    {"key": "weather", "label": "Погода"},
    {"key": "court_repair", "label": "Ремонт корта"},
    {"key": "court_unavailable", "label": "Корт занят или турнир"},
    {"key": "trainer_sick", "label": "Болезнь тренера"},
    {"key": "trainer_unavailable", "label": "Тренер не может провести"},
    {"key": "not_enough_students", "label": "Мало участников"},
    {"key": "holiday", "label": "Праздничный день"},
    {"key": "other", "label": "Другое"},
]


def build_invite_link(invite_token: Optional[str]) -> Optional[str]:
    if not invite_token or not config.BOT_LINK:
        return None
    base = config.BOT_LINK.rstrip("/")
    return f"{base}?start=stu_{invite_token}"


def _digits_only(val: Optional[str]) -> str:
    if not val:
        return ""
    return re.sub(r"\D", "", val)


async def run_crm_migrations(conn) -> None:
    """Безопасные авто-миграции колонок, CRM-таблиц и стартовых справочников."""
    alter_statements = [
        # calendar_users
        "ALTER TABLE calendar_users ADD COLUMN phone TEXT NULL",
        "ALTER TABLE calendar_users ADD COLUMN bio TEXT NULL",
        "ALTER TABLE calendar_users ADD COLUMN photo_url TEXT NULL",
        "ALTER TABLE calendar_users ADD COLUMN is_independent INTEGER DEFAULT 0",
        # calendar_members
        "ALTER TABLE calendar_members ADD COLUMN role TEXT DEFAULT 'trainer'",
        "ALTER TABLE calendar_members ADD COLUMN can_edit_schedule INTEGER DEFAULT 1",
        "ALTER TABLE calendar_members ADD COLUMN employment_type TEXT DEFAULT 'club'",
        # recurring_events
        "ALTER TABLE recurring_events ADD COLUMN start_date DATE NULL",
        "ALTER TABLE recurring_events ADD COLUMN event_type TEXT NULL",
        "ALTER TABLE recurring_events ADD COLUMN student_id INTEGER NULL",
        "ALTER TABLE recurring_events ADD COLUMN group_id INTEGER NULL",
        "ALTER TABLE recurring_events ADD COLUMN trainer_id INTEGER NULL",
        "ALTER TABLE recurring_events ADD COLUMN send_poll INTEGER DEFAULT 0",
        "ALTER TABLE recurring_events ADD COLUMN poll_send_time TEXT NULL",
        "ALTER TABLE recurring_events ADD COLUMN poll_days_before INTEGER DEFAULT 0",
        "ALTER TABLE recurring_events ADD COLUMN send_trainer_summary INTEGER DEFAULT 0",
        "ALTER TABLE recurring_events ADD COLUMN summary_send_time TEXT NULL",
        "ALTER TABLE recurring_events ADD COLUMN summary_days_before INTEGER DEFAULT 0",
        # single_events
        "ALTER TABLE single_events ADD COLUMN event_type TEXT NULL",
        "ALTER TABLE single_events ADD COLUMN student_id INTEGER NULL",
        "ALTER TABLE single_events ADD COLUMN group_id INTEGER NULL",
        "ALTER TABLE single_events ADD COLUMN trainer_id INTEGER NULL",
        "ALTER TABLE single_events ADD COLUMN send_poll INTEGER DEFAULT 0",
        "ALTER TABLE single_events ADD COLUMN poll_send_time TEXT NULL",
        "ALTER TABLE single_events ADD COLUMN poll_days_before INTEGER DEFAULT 0",
        "ALTER TABLE single_events ADD COLUMN send_trainer_summary INTEGER DEFAULT 0",
        "ALTER TABLE single_events ADD COLUMN summary_send_time TEXT NULL",
        "ALTER TABLE single_events ADD COLUMN summary_days_before INTEGER DEFAULT 0",
    ]
    for stmt in alter_statements:
        try:
            await conn.execute(stmt)
        except Exception:
            pass

    table_statements = [
        """CREATE TABLE IF NOT EXISTS crm_students (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            full_name TEXT NOT NULL,
            phone TEXT NULL,
            telegram_id INTEGER UNIQUE NULL,
            invite_token TEXT UNIQUE,
            status TEXT NULL,
            next_payment_date DATE NULL,
            payment_amount REAL NULL,
            trainer_id INTEGER NULL,
            calendar_id TEXT NULL,
            notes TEXT NULL,
            coach_comment TEXT NULL,
            skill_level TEXT NULL,
            skills_json TEXT NULL,
            polls_enabled INTEGER DEFAULT 1,
            last_notif_7d_date DATE NULL,
            last_notif_3d_date DATE NULL,
            created_by INTEGER NULL,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP
        )""",
        """CREATE TABLE IF NOT EXISTS crm_groups (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            trainer_id INTEGER NULL,
            calendar_id TEXT NULL,
            notes TEXT NULL,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP
        )""",
        """CREATE TABLE IF NOT EXISTS crm_group_members (
            group_id INTEGER NOT NULL,
            student_id INTEGER NOT NULL,
            added_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (group_id, student_id),
            FOREIGN KEY (group_id) REFERENCES crm_groups (id) ON DELETE CASCADE,
            FOREIGN KEY (student_id) REFERENCES crm_students (id) ON DELETE CASCADE
        )""",
        """CREATE TABLE IF NOT EXISTS crm_attendance (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            student_id INTEGER NOT NULL,
            single_event_id INTEGER NULL,
            recurring_event_id INTEGER NULL,
            event_date DATE NOT NULL,
            status TEXT NOT NULL DEFAULT 'planned',
            poll_sent INTEGER DEFAULT 0,
            updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
        )""",
        """CREATE TABLE IF NOT EXISTS crm_student_payments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            student_id INTEGER NOT NULL,
            trainer_id INTEGER NULL,
            calendar_id TEXT NULL,
            amount REAL NOT NULL,
            paid_at DATE NOT NULL,
            next_payment_date DATE NULL,
            comment TEXT NULL,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP
        )""",
        """CREATE TABLE IF NOT EXISTS crm_trainer_rent_payments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            calendar_id TEXT NOT NULL,
            trainer_id INTEGER NOT NULL,
            amount REAL NOT NULL,
            paid_at DATE NOT NULL,
            next_payment_date DATE NULL,
            comment TEXT NULL,
            created_by INTEGER NULL,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP
        )""",
        """CREATE TABLE IF NOT EXISTS crm_poll_schedule_rules (
            event_hour INTEGER PRIMARY KEY,
            send_time TEXT NOT NULL,
            days_before INTEGER NOT NULL DEFAULT 0
        )""",
        """CREATE TABLE IF NOT EXISTS crm_skills (
            key TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            sort_order INTEGER,
            is_active INTEGER DEFAULT 1
        )""",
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
        )""",
        """CREATE TABLE IF NOT EXISTS crm_trainer_summaries (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            single_event_id INTEGER NULL,
            recurring_event_id INTEGER NULL,
            event_date DATE NOT NULL,
            sent_at DATETIME DEFAULT CURRENT_TIMESTAMP
        )""",
        """CREATE UNIQUE INDEX IF NOT EXISTS ix_crm_trainer_summaries_uniq
           ON crm_trainer_summaries (COALESCE(single_event_id, 0), COALESCE(recurring_event_id, 0), event_date)""",
        """CREATE TABLE IF NOT EXISTS crm_training_cancellations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            single_event_id INTEGER NULL,
            recurring_event_id INTEGER NULL,
            event_date DATE NOT NULL,
            title TEXT NULL,
            start_time TEXT NULL,
            reason TEXT NULL,
            comment TEXT NULL,
            cancelled_by INTEGER NULL,
            cancelled_at DATETIME DEFAULT CURRENT_TIMESTAMP
        )""",
    ]
    for stmt in table_statements:
        await conn.execute(stmt)

    # Seed crm_poll_schedule_rules if empty
    async with conn.execute("SELECT COUNT(*) FROM crm_poll_schedule_rules") as cur:
        cnt = (await cur.fetchone())[0]
    if cnt == 0:
        for h in range(24):
            if h <= 10:
                send_time, days_before = "20:00", 1
            else:
                send_time, days_before = f"{h - 4:02d}:00", 0
            await conn.execute(
                "INSERT OR IGNORE INTO crm_poll_schedule_rules (event_hour, send_time, days_before) VALUES (?, ?, ?)",
                (h, send_time, days_before),
            )

    # Seed crm_skills if empty
    async with conn.execute("SELECT COUNT(*) FROM crm_skills") as cur:
        cnt = (await cur.fetchone())[0]
    if cnt == 0:
        for key, name, order in DEFAULT_SKILLS:
            await conn.execute(
                "INSERT OR IGNORE INTO crm_skills (key, name, sort_order, is_active) VALUES (?, ?, ?, 1)",
                (key, name, order),
            )

    # One-time migration of crm_students.skills_json -> crm_skill_ratings
    async with conn.execute("SELECT COUNT(*) FROM crm_skill_ratings") as cur:
        ratings_cnt = (await cur.fetchone())[0]
    if ratings_cnt == 0:
        today_str = datetime.now(tashkent_tz).date().isoformat()
        async with conn.execute(
            "SELECT id, skills_json, trainer_id FROM crm_students WHERE skills_json IS NOT NULL AND skills_json != ''"
        ) as cur:
            students_with_skills = await cur.fetchall()
        for stu_id, skills_raw, trainer_id in students_with_skills:
            try:
                skills_dict = json.loads(skills_raw)
                if not isinstance(skills_dict, dict):
                    continue
                for sk_key, val in skills_dict.items():
                    if val is None:
                        continue
                    try:
                        int_val = int(val)
                    except (TypeError, ValueError):
                        continue
                    if 1 <= int_val <= 10:
                        await conn.execute(
                            """INSERT OR IGNORE INTO crm_skill_ratings
                               (student_id, skill_key, rated_at, value, created_by)
                               VALUES (?, ?, ?, ?, ?)""",
                            (stu_id, sk_key, today_str, int_val, trainer_id),
                        )
            except Exception:
                continue

    await conn.commit()


class CRMDbMixin:
    """CRM-методы для Database."""

    @staticmethod
    def _student_row_to_dict(r: tuple) -> dict:
        skills_dict = None
        if r[13]:
            try:
                skills_dict = json.loads(r[13])
            except Exception:
                skills_dict = None
        return {
            "id": r[0],
            "full_name": r[1],
            "phone": r[2],
            "telegram_id": r[3],
            "invite_token": r[4],
            "invite_link": build_invite_link(r[4]),
            "status": r[5],
            "next_payment_date": r[6],
            "payment_amount": r[7],
            "trainer_id": r[8],
            "calendar_id": r[9],
            "notes": r[10],
            "coach_comment": r[11],
            "skill_level": r[12],
            "skills_json": skills_dict,
            "polls_enabled": bool(r[14]) if r[14] is not None else True,
            "last_notif_7d_date": r[15],
            "last_notif_3d_date": r[16],
            "created_by": r[17],
            "created_at": r[18],
        }

    # ── Permissions & Privacy ────────────────────────────────────────────────

    async def get_member_permissions(self, calendar_id: str, telegram_id: int) -> Optional[dict]:
        row = await self.execute(
            """SELECT role, COALESCE(can_edit_schedule, 1), COALESCE(employment_type, 'club')
               FROM calendar_members WHERE calendar_id=? AND telegram_id=?""",
            (calendar_id, telegram_id),
            fetchone=True,
        )
        if not row:
            return None
        return {
            "role": row[0] or "trainer",
            "can_edit_schedule": bool(row[1]),
            "employment_type": row[2] or "club",
        }

    async def can_access_student_finances(self, requester_id: int, student: dict) -> bool:
        """
        К ученикам и оплатам тренера-арендатора (employment_type = 'rent')
        или свободного тренера (is_independent = 1) доступ имеет ТОЛЬКО сам этот тренер.
        К ученикам клубного тренера доступ имеют сам тренер и admin клуба.
        """
        trainer_id = student.get("trainer_id")
        if trainer_id == requester_id:
            return True
        if trainer_id is None and student.get("created_by") == requester_id:
            return True

        cal_id = student.get("calendar_id")
        if not cal_id:
            return False

        req_perms = await self.get_member_permissions(cal_id, requester_id)
        if not req_perms or req_perms["role"] != "admin":
            return False

        # Проверяем, не является ли тренер ученика свободным или арендатором
        if trainer_id is not None:
            u_row = await self.execute(
                "SELECT COALESCE(is_independent, 0) FROM calendar_users WHERE telegram_id=?",
                (trainer_id,),
                fetchone=True,
            )
            if u_row and u_row[0]:
                return False

            tr_perms = await self.get_member_permissions(cal_id, trainer_id)
            if tr_perms and tr_perms["employment_type"] == "rent":
                return False

        return True

    # ── Students ─────────────────────────────────────────────────────────────

    async def get_crm_student(self, student_id: int) -> Optional[dict]:
        row = await self.execute(
            """SELECT id, full_name, phone, telegram_id, invite_token, status,
                      next_payment_date, payment_amount, trainer_id, calendar_id,
                      notes, coach_comment, skill_level, skills_json, polls_enabled,
                      last_notif_7d_date, last_notif_3d_date, created_by, created_at
               FROM crm_students WHERE id=?""",
            (student_id,),
            fetchone=True,
        )
        return self._student_row_to_dict(row) if row else None

    async def get_crm_student_by_telegram(self, telegram_id: int) -> Optional[dict]:
        row = await self.execute(
            """SELECT id, full_name, phone, telegram_id, invite_token, status,
                      next_payment_date, payment_amount, trainer_id, calendar_id,
                      notes, coach_comment, skill_level, skills_json, polls_enabled,
                      last_notif_7d_date, last_notif_3d_date, created_by, created_at
               FROM crm_students WHERE telegram_id=?""",
            (telegram_id,),
            fetchone=True,
        )
        return self._student_row_to_dict(row) if row else None

    async def create_crm_student(
        self,
        full_name: str,
        created_by: int,
        phone: Optional[str] = None,
        status: Optional[str] = None,
        next_payment_date: Optional[str] = None,
        payment_amount: Optional[float] = None,
        trainer_id: Optional[int] = None,
        calendar_id: Optional[str] = None,
        notes: Optional[str] = None,
        coach_comment: Optional[str] = None,
        skill_level: Optional[str] = None,
        skills_json: Optional[dict] = None,
    ) -> dict:
        token = secrets.token_urlsafe(12)
        eff_trainer = trainer_id if trainer_id is not None else created_by
        skills_str = json.dumps(skills_json, ensure_ascii=False) if skills_json is not None else None
        async with self._tx_lock:
            await self.connection.execute(
                """INSERT INTO crm_students
                   (full_name, phone, invite_token, status, next_payment_date, payment_amount,
                    trainer_id, calendar_id, notes, coach_comment, skill_level, skills_json, created_by)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    full_name,
                    phone,
                    token,
                    status,
                    next_payment_date,
                    payment_amount,
                    eff_trainer,
                    calendar_id,
                    notes,
                    coach_comment,
                    skill_level,
                    skills_str,
                    created_by,
                ),
            )
            await self.connection.commit()
            row = await self.execute("SELECT last_insert_rowid()", fetchone=True)
            stu_id = row[0]

        if skills_json:
            today_str = datetime.now(tashkent_tz).date().isoformat()
            await self.save_skill_ratings(
                stu_id,
                today_str,
                [{"skill_key": k, "value": int(v)} for k, v in skills_json.items() if v is not None],
                created_by,
            )
        return await self.get_crm_student(stu_id)

    async def update_crm_student(self, student_id: int, data: dict) -> Optional[dict]:
        old = await self.get_crm_student(student_id)
        if not old:
            return None

        allowed = {
            "full_name", "phone", "status", "next_payment_date", "payment_amount",
            "trainer_id", "calendar_id", "notes", "coach_comment", "skill_level", "polls_enabled",
        }
        updates = []
        params = []
        for k, v in data.items():
            if k in allowed:
                updates.append(f"{k}=?")
                if k == "polls_enabled" and v is not None:
                    params.append(1 if v else 0)
                else:
                    params.append(v)

        skills_changed = "skills_json" in data and data["skills_json"] is not None
        if skills_changed:
            updates.append("skills_json=?")
            params.append(json.dumps(data["skills_json"], ensure_ascii=False))

        if updates:
            params.append(student_id)
            async with self._tx_lock:
                await self.connection.execute(
                    f"UPDATE crm_students SET {', '.join(updates)} WHERE id=?",
                    tuple(params),
                )
                await self.connection.commit()

        if skills_changed:
            old_skills = old.get("skills_json") or {}
            new_skills = data["skills_json"] or {}
            changed_items = [
                {"skill_key": k, "value": int(v)}
                for k, v in new_skills.items()
                if v is not None and old_skills.get(k) != v
            ]
            if changed_items:
                today_str = datetime.now(tashkent_tz).date().isoformat()
                await self.save_skill_ratings(student_id, today_str, changed_items, old.get("trainer_id"))

        return await self.get_crm_student(student_id)

    async def delete_crm_student(self, student_id: int) -> bool:
        async with self._tx_lock:
            await self.connection.execute("DELETE FROM crm_students WHERE id=?", (student_id,))
            await self.connection.commit()
        return True

    async def search_crm_students(
        self,
        requester_id: int,
        q: str = "",
        calendar_id: Optional[str] = None,
        limit: int = 30,
    ) -> List[dict]:
        sql = """SELECT id, full_name, phone, telegram_id, invite_token, status,
                        next_payment_date, payment_amount, trainer_id, calendar_id,
                        notes, coach_comment, skill_level, skills_json, polls_enabled,
                        last_notif_7d_date, last_notif_3d_date, created_by, created_at
                 FROM crm_students"""
        params: list = []
        if calendar_id:
            sql += " WHERE (calendar_id=? OR calendar_id IS NULL)"
            params.append(calendar_id)
        sql += " ORDER BY full_name ASC"

        rows = await self.execute(sql, tuple(params), fetchall=True) or []
        q_norm = q.strip().casefold()
        q_digits = _digits_only(q)

        result = []
        for r in rows:
            stu = self._student_row_to_dict(r)
            if not await self.can_access_student_finances(requester_id, stu):
                continue
            if q_norm:
                name_match = q_norm in (stu["full_name"] or "").casefold()
                phone_match = bool(q_digits and q_digits in _digits_only(stu["phone"]))
                if not (name_match or phone_match):
                    continue
            result.append(stu)
            if len(result) >= limit:
                break
        return result

    async def link_student_by_invite_token(
        self, invite_token: str, telegram_id: int, phone: Optional[str] = None
    ) -> dict:
        row = await self.execute(
            "SELECT id, full_name, telegram_id, phone FROM crm_students WHERE invite_token=?",
            (invite_token,),
            fetchone=True,
        )
        if not row:
            return {"status": "not_found"}
        stu_id, full_name, existing_tg, existing_phone = row
        if existing_tg is not None and existing_tg != telegram_id:
            return {"status": "already_used"}

        new_phone = existing_phone or phone
        async with self._tx_lock:
            await self.connection.execute(
                "UPDATE crm_students SET telegram_id=?, phone=? WHERE id=?",
                (telegram_id, new_phone, stu_id),
            )
            await self.connection.commit()
        return {"status": "linked", "student_id": stu_id, "full_name": full_name}

    # ── Groups ───────────────────────────────────────────────────────────────

    async def get_crm_group(self, group_id: int) -> Optional[dict]:
        row = await self.execute(
            "SELECT id, name, trainer_id, calendar_id, notes, created_at FROM crm_groups WHERE id=?",
            (group_id,),
            fetchone=True,
        )
        if not row:
            return None
        members = await self.execute(
            """SELECT s.id, s.full_name, s.phone, s.telegram_id, s.status, s.polls_enabled
               FROM crm_group_members gm
               JOIN crm_students s ON s.id = gm.student_id
               WHERE gm.group_id=?
               ORDER BY s.full_name""",
            (group_id,),
            fetchall=True,
        ) or []
        students = [
            {
                "id": m[0],
                "full_name": m[1],
                "phone": m[2],
                "telegram_id": m[3],
                "status": m[4],
                "polls_enabled": bool(m[5]) if m[5] is not None else True,
            }
            for m in members
        ]
        return {
            "id": row[0],
            "name": row[1],
            "trainer_id": row[2],
            "calendar_id": row[3],
            "notes": row[4],
            "created_at": row[5],
            "students": students,
            "student_ids": [s["id"] for s in students],
        }

    async def list_crm_groups(self, requester_id: int, calendar_id: Optional[str] = None) -> List[dict]:
        sql = "SELECT id, trainer_id, calendar_id FROM crm_groups"
        params: list = []
        if calendar_id:
            sql += " WHERE calendar_id=?"
            params.append(calendar_id)
        sql += " ORDER BY name ASC"
        rows = await self.execute(sql, tuple(params), fetchall=True) or []
        groups = []
        for g_id, tr_id, cal_id in rows:
            if not await self.can_access_student_finances(
                requester_id, {"trainer_id": tr_id, "calendar_id": cal_id}
            ):
                continue
            g = await self.get_crm_group(g_id)
            if g:
                groups.append(g)
        return groups

    async def create_crm_group(
        self,
        name: str,
        trainer_id: Optional[int],
        calendar_id: Optional[str],
        notes: Optional[str],
        student_ids: List[int],
    ) -> dict:
        async with self._tx_lock:
            await self.connection.execute(
                "INSERT INTO crm_groups (name, trainer_id, calendar_id, notes) VALUES (?, ?, ?, ?)",
                (name, trainer_id, calendar_id, notes),
            )
            row = await self.execute("SELECT last_insert_rowid()", fetchone=True)
            group_id = row[0]
            for sid in student_ids:
                await self.connection.execute(
                    "INSERT OR IGNORE INTO crm_group_members (group_id, student_id) VALUES (?, ?)",
                    (group_id, sid),
                )
            await self.connection.commit()
        return await self.get_crm_group(group_id)

    async def update_crm_group(self, group_id: int, data: dict) -> Optional[dict]:
        existing = await self.get_crm_group(group_id)
        if not existing:
            return None
        updates = []
        params = []
        for k in ("name", "trainer_id", "calendar_id", "notes"):
            if k in data and data[k] is not None:
                updates.append(f"{k}=?")
                params.append(data[k])
        async with self._tx_lock:
            if updates:
                params.append(group_id)
                await self.connection.execute(
                    f"UPDATE crm_groups SET {', '.join(updates)} WHERE id=?",
                    tuple(params),
                )
            if "student_ids" in data and data["student_ids"] is not None:
                await self.connection.execute("DELETE FROM crm_group_members WHERE group_id=?", (group_id,))
                for sid in data["student_ids"]:
                    await self.connection.execute(
                        "INSERT OR IGNORE INTO crm_group_members (group_id, student_id) VALUES (?, ?)",
                        (group_id, sid),
                    )
            await self.connection.commit()
        return await self.get_crm_group(group_id)

    async def delete_crm_group(self, group_id: int) -> bool:
        async with self._tx_lock:
            await self.connection.execute("DELETE FROM crm_groups WHERE id=?", (group_id,))
            await self.connection.commit()
        return True

    # ── Payments & Finances ──────────────────────────────────────────────────

    async def get_upcoming_payments(
        self, requester_id: int, calendar_id: Optional[str] = None, days_ahead: int = 7
    ) -> List[dict]:
        today = datetime.now(tashkent_tz).date()
        cutoff = (today + timedelta(days=days_ahead)).isoformat()

        sql = """SELECT id, full_name, phone, telegram_id, invite_token, status,
                        next_payment_date, payment_amount, trainer_id, calendar_id,
                        notes, coach_comment, skill_level, skills_json, polls_enabled,
                        last_notif_7d_date, last_notif_3d_date, created_by, created_at
                 FROM crm_students
                 WHERE (next_payment_date IS NOT NULL AND next_payment_date <= ?)
                    OR status = 'waiting_for_payment'"""
        params: list = [cutoff]
        if calendar_id:
            sql += " AND (calendar_id=? OR calendar_id IS NULL)"
            params.append(calendar_id)
        sql += " ORDER BY next_payment_date ASC"

        rows = await self.execute(sql, tuple(params), fetchall=True) or []
        result = []
        for r in rows:
            stu = self._student_row_to_dict(r)
            if not await self.can_access_student_finances(requester_id, stu):
                continue
            days_until = None
            if stu["next_payment_date"]:
                try:
                    npd = date.fromisoformat(stu["next_payment_date"])
                    days_until = (npd - today).days
                except ValueError:
                    pass
            stu["days_until_payment"] = days_until
            result.append(stu)
        return result

    async def record_student_payment(
        self,
        student_id: int,
        payment_made: bool,
        next_payment_date: Optional[str] = None,
        update_next_payment_date: bool = False,
        amount: Optional[float] = None,
        status_val: Optional[str] = None,
        comment: Optional[str] = None,
        paid_at: Optional[str] = None,
    ) -> Optional[dict]:
        stu = await self.get_crm_student(student_id)
        if not stu:
            return None

        today_str = datetime.now(tashkent_tz).date().isoformat()
        eff_paid_at = paid_at or today_str
        eff_amount = amount if amount is not None else (stu.get("payment_amount") or 0.0)

        updates = []
        params = []
        if payment_made:
            updates.append("status=?")
            params.append("active")
        elif status_val is not None:
            updates.append("status=?")
            params.append(status_val)

        if update_next_payment_date:
            updates.append("next_payment_date=?")
            params.append(next_payment_date)

        if amount is not None:
            updates.append("payment_amount=?")
            params.append(amount)

        async with self._tx_lock:
            if payment_made:
                await self.connection.execute(
                    """INSERT INTO crm_student_payments
                       (student_id, trainer_id, calendar_id, amount, paid_at, next_payment_date, comment)
                       VALUES (?, ?, ?, ?, ?, ?, ?)""",
                    (
                        student_id,
                        stu.get("trainer_id"),
                        stu.get("calendar_id"),
                        eff_amount,
                        eff_paid_at,
                        next_payment_date if update_next_payment_date else stu.get("next_payment_date"),
                        comment,
                    ),
                )
            if updates:
                params.append(student_id)
                await self.connection.execute(
                    f"UPDATE crm_students SET {', '.join(updates)} WHERE id=?",
                    tuple(params),
                )
            await self.connection.commit()

        return await self.get_crm_student(student_id)

    async def get_trainer_earnings(
        self, trainer_id: int, from_date: Optional[str] = None, to_date: Optional[str] = None
    ) -> dict:
        sql = """SELECT p.id, p.student_id, s.full_name, p.calendar_id, p.amount, p.paid_at, p.next_payment_date, p.comment, p.created_at
                 FROM crm_student_payments p
                 LEFT JOIN crm_students s ON s.id = p.student_id
                 WHERE p.trainer_id=?"""
        params: list = [trainer_id]
        if from_date:
            sql += " AND p.paid_at >= ?"
            params.append(from_date)
        if to_date:
            sql += " AND p.paid_at <= ?"
            params.append(to_date)
        sql += " ORDER BY p.paid_at DESC, p.id DESC"

        rows = await self.execute(sql, tuple(params), fetchall=True) or []
        payments = [
            {
                "id": r[0],
                "student_id": r[1],
                "student_name": r[2],
                "calendar_id": r[3],
                "amount": r[4],
                "paid_at": r[5],
                "next_payment_date": r[6],
                "comment": r[7],
                "created_at": r[8],
            }
            for r in rows
        ]
        return {
            "trainer_id": trainer_id,
            "total_earned": sum(p["amount"] or 0 for p in payments),
            "payments_count": len(payments),
            "payments": payments,
        }

    async def create_trainer_rent_payment(
        self,
        calendar_id: str,
        trainer_id: int,
        amount: float,
        paid_at: str,
        next_payment_date: Optional[str],
        comment: Optional[str],
        created_by: int,
    ) -> dict:
        async with self._tx_lock:
            await self.connection.execute(
                """INSERT INTO crm_trainer_rent_payments
                   (calendar_id, trainer_id, amount, paid_at, next_payment_date, comment, created_by)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (calendar_id, trainer_id, amount, paid_at, next_payment_date, comment, created_by),
            )
            await self.connection.commit()
            row = await self.execute("SELECT last_insert_rowid()", fetchone=True)
            rec_id = row[0]
        r = await self.execute(
            """SELECT id, calendar_id, trainer_id, amount, paid_at, next_payment_date, comment, created_by, created_at
               FROM crm_trainer_rent_payments WHERE id=?""",
            (rec_id,),
            fetchone=True,
        )
        return {
            "id": r[0],
            "calendar_id": r[1],
            "trainer_id": r[2],
            "amount": r[3],
            "paid_at": r[4],
            "next_payment_date": r[5],
            "comment": r[6],
            "created_by": r[7],
            "created_at": r[8],
        }

    async def get_trainer_rent_payments(
        self, calendar_id: str, from_date: Optional[str] = None, to_date: Optional[str] = None
    ) -> List[dict]:
        sql = """SELECT rp.id, rp.calendar_id, rp.trainer_id, cu.full_name, rp.amount,
                        rp.paid_at, rp.next_payment_date, rp.comment, rp.created_by, rp.created_at
                 FROM crm_trainer_rent_payments rp
                 LEFT JOIN calendar_users cu ON cu.telegram_id = rp.trainer_id
                 WHERE rp.calendar_id=?"""
        params: list = [calendar_id]
        if from_date:
            sql += " AND rp.paid_at >= ?"
            params.append(from_date)
        if to_date:
            sql += " AND rp.paid_at <= ?"
            params.append(to_date)
        sql += " ORDER BY rp.paid_at DESC, rp.id DESC"
        rows = await self.execute(sql, tuple(params), fetchall=True) or []
        return [
            {
                "id": r[0],
                "calendar_id": r[1],
                "trainer_id": r[2],
                "trainer_name": r[3],
                "amount": r[4],
                "paid_at": r[5],
                "next_payment_date": r[6],
                "comment": r[7],
                "created_by": r[8],
                "created_at": r[9],
            }
            for r in rows
        ]

    # ── Trainers & Calendar Members ──────────────────────────────────────────

    async def list_trainers(self, calendar_id: Optional[str] = None) -> List[dict]:
        users = await self.execute(
            """SELECT telegram_id, username, full_name, phone, bio, photo_url, COALESCE(is_independent, 0), created_at
               FROM calendar_users ORDER BY full_name""",
            fetchall=True,
        ) or []
        member_map: Dict[int, dict] = {}
        if calendar_id:
            m_rows = await self.execute(
                """SELECT telegram_id, role, COALESCE(can_edit_schedule, 1), COALESCE(employment_type, 'club')
                   FROM calendar_members WHERE calendar_id=?""",
                (calendar_id,),
                fetchall=True,
            ) or []
            for m in m_rows:
                member_map[m[0]] = {
                    "role": m[1] or "trainer",
                    "can_edit_schedule": bool(m[2]),
                    "employment_type": m[3] or "club",
                }
        res = []
        for u in users:
            item = {
                "telegram_id": u[0],
                "username": u[1],
                "full_name": u[2],
                "phone": u[3],
                "bio": u[4],
                "photo_url": u[5],
                "is_independent": bool(u[6]),
                "created_at": u[7],
            }
            if calendar_id:
                mem = member_map.get(u[0])
                item["is_member"] = mem is not None
                item["role"] = mem["role"] if mem else None
                item["can_edit_schedule"] = mem["can_edit_schedule"] if mem else None
                item["employment_type"] = mem["employment_type"] if mem else None
            res.append(item)
        return res

    async def get_calendar_members_detailed(self, calendar_id: str) -> List[dict]:
        rows = await self.execute(
            """SELECT cm.calendar_id, cm.telegram_id, cm.role,
                      COALESCE(cm.can_edit_schedule, 1), COALESCE(cm.employment_type, 'club'),
                      cu.username, cu.full_name, cu.phone, cu.bio, cu.photo_url, COALESCE(cu.is_independent, 0)
               FROM calendar_members cm
               JOIN calendar_users cu ON cu.telegram_id = cm.telegram_id
               WHERE cm.calendar_id=?
               ORDER BY cu.full_name""",
            (calendar_id,),
            fetchall=True,
        ) or []
        return [
            {
                "calendar_id": r[0],
                "telegram_id": r[1],
                "role": r[2] or "trainer",
                "can_edit_schedule": bool(r[3]),
                "employment_type": r[4] or "club",
                "username": r[5],
                "full_name": r[6],
                "phone": r[7],
                "bio": r[8],
                "photo_url": r[9],
                "is_independent": bool(r[10]),
            }
            for r in rows
        ]

    async def update_calendar_member(
        self,
        calendar_id: str,
        member_telegram_id: int,
        role: Optional[str] = None,
        can_edit_schedule: Optional[bool] = None,
        employment_type: Optional[str] = None,
    ) -> Optional[dict]:
        row = await self.execute(
            "SELECT 1 FROM calendar_members WHERE calendar_id=? AND telegram_id=?",
            (calendar_id, member_telegram_id),
            fetchone=True,
        )
        if not row:
            return None
        updates = []
        params = []
        if role is not None:
            updates.append("role=?")
            params.append(role)
        if can_edit_schedule is not None:
            updates.append("can_edit_schedule=?")
            params.append(1 if can_edit_schedule else 0)
        if employment_type is not None:
            updates.append("employment_type=?")
            params.append(employment_type)
        if updates:
            params.extend([calendar_id, member_telegram_id])
            async with self._tx_lock:
                await self.connection.execute(
                    f"UPDATE calendar_members SET {', '.join(updates)} WHERE calendar_id=? AND telegram_id=?",
                    tuple(params),
                )
                await self.connection.commit()
        members = await self.get_calendar_members_detailed(calendar_id)
        for m in members:
            if m["telegram_id"] == member_telegram_id:
                return m
        return None

    # ── Poll Rules ───────────────────────────────────────────────────────────

    async def get_poll_rules(self) -> List[dict]:
        rows = await self.execute(
            "SELECT event_hour, send_time, days_before FROM crm_poll_schedule_rules ORDER BY event_hour",
            fetchall=True,
        ) or []
        return [{"event_hour": r[0], "send_time": r[1], "days_before": r[2]} for r in rows]

    async def get_poll_rule_for_hour(self, event_hour: int) -> Tuple[str, int]:
        row = await self.execute(
            "SELECT send_time, days_before FROM crm_poll_schedule_rules WHERE event_hour=?",
            (event_hour,),
            fetchone=True,
        )
        if row:
            return row[0], row[1]
        if event_hour <= 10:
            return "20:00", 1
        return f"{event_hour - 4:02d}:00", 0

    async def update_poll_rules(self, rules: List[dict]) -> List[dict]:
        async with self._tx_lock:
            for r in rules:
                await self.connection.execute(
                    """INSERT INTO crm_poll_schedule_rules (event_hour, send_time, days_before)
                       VALUES (?, ?, ?)
                       ON CONFLICT(event_hour) DO UPDATE SET
                           send_time=excluded.send_time,
                           days_before=excluded.days_before""",
                    (r["event_hour"], r["send_time"], r["days_before"]),
                )
            await self.connection.commit()
        return await self.get_poll_rules()

    # ── Attendance ───────────────────────────────────────────────────────────

    async def get_attendance_for_event(
        self,
        event_date: str,
        single_event_id: Optional[int] = None,
        recurring_event_id: Optional[int] = None,
    ) -> List[dict]:
        if single_event_id is not None:
            cond = "a.single_event_id = ? AND a.event_date = ?"
            params = (single_event_id, event_date)
        elif recurring_event_id is not None:
            cond = "a.recurring_event_id = ? AND a.event_date = ?"
            params = (recurring_event_id, event_date)
        else:
            cond = "a.event_date = ?"
            params = (event_date,)

        rows = await self.execute(
            f"""SELECT a.id, a.student_id, s.full_name, s.phone, a.single_event_id,
                       a.recurring_event_id, a.event_date, a.status, a.poll_sent, a.updated_at
                FROM crm_attendance a
                LEFT JOIN crm_students s ON s.id = a.student_id
                WHERE {cond}
                ORDER BY a.id ASC""",
            params,
            fetchall=True,
        ) or []
        return [
            {
                "id": r[0],
                "student_id": r[1],
                "student_name": r[2],
                "student_phone": r[3],
                "single_event_id": r[4],
                "recurring_event_id": r[5],
                "event_date": r[6],
                "status": r[7],
                "poll_sent": bool(r[8]),
                "updated_at": r[9],
            }
            for r in rows
        ]

    async def get_attendance_by_id(self, attendance_id: int) -> Optional[dict]:
        row = await self.execute(
            """SELECT id, student_id, single_event_id, recurring_event_id, event_date, status, poll_sent, updated_at
               FROM crm_attendance WHERE id=?""",
            (attendance_id,),
            fetchone=True,
        )
        if not row:
            return None
        return {
            "id": row[0],
            "student_id": row[1],
            "single_event_id": row[2],
            "recurring_event_id": row[3],
            "event_date": row[4],
            "status": row[5],
            "poll_sent": bool(row[6]),
            "updated_at": row[7],
        }

    async def upsert_attendance(
        self,
        student_id: int,
        event_date: str,
        status: str,
        single_event_id: Optional[int] = None,
        recurring_event_id: Optional[int] = None,
        poll_sent: Optional[bool] = None,
    ) -> dict:
        if single_event_id is not None:
            existing = await self.execute(
                "SELECT id, poll_sent FROM crm_attendance WHERE student_id=? AND single_event_id=? AND event_date=?",
                (student_id, single_event_id, event_date),
                fetchone=True,
            )
        else:
            existing = await self.execute(
                "SELECT id, poll_sent FROM crm_attendance WHERE student_id=? AND recurring_event_id=? AND event_date=?",
                (student_id, recurring_event_id, event_date),
                fetchone=True,
            )

        now_str = datetime.now(tashkent_tz).strftime("%Y-%m-%d %H:%M:%S")
        async with self._tx_lock:
            if existing:
                att_id = existing[0]
                eff_poll = (1 if poll_sent else 0) if poll_sent is not None else existing[1]
                await self.connection.execute(
                    "UPDATE crm_attendance SET status=?, poll_sent=?, updated_at=? WHERE id=?",
                    (status, eff_poll, now_str, att_id),
                )
            else:
                eff_poll = 1 if poll_sent else 0
                await self.connection.execute(
                    """INSERT INTO crm_attendance
                       (student_id, single_event_id, recurring_event_id, event_date, status, poll_sent, updated_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?)""",
                    (student_id, single_event_id, recurring_event_id, event_date, status, eff_poll, now_str),
                )
                row = await self.execute("SELECT last_insert_rowid()", fetchone=True)
                att_id = row[0]
            await self.connection.commit()
        return await self.get_attendance_by_id(att_id)

    # ── Cancellations ────────────────────────────────────────────────────────

    async def record_training_cancellation(
        self,
        event_date: str,
        title: Optional[str],
        start_time: Optional[str],
        reason: Optional[str],
        comment: Optional[str],
        cancelled_by: int,
        single_event_id: Optional[int] = None,
        recurring_event_id: Optional[int] = None,
    ) -> int:
        async with self._tx_lock:
            await self.connection.execute(
                """INSERT INTO crm_training_cancellations
                   (single_event_id, recurring_event_id, event_date, title, start_time, reason, comment, cancelled_by)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (single_event_id, recurring_event_id, event_date, title, start_time, reason, comment, cancelled_by),
            )
            await self.connection.commit()
            row = await self.execute("SELECT last_insert_rowid()", fetchone=True)
            return row[0]

    async def is_training_cancelled(
        self,
        event_date: str,
        single_event_id: Optional[int] = None,
        recurring_event_id: Optional[int] = None,
    ) -> bool:
        if single_event_id is not None:
            row = await self.execute(
                "SELECT status FROM single_events WHERE id=?",
                (single_event_id,),
                fetchone=True,
            )
            if not row or row[0] == "cancelled":
                return True
            c_row = await self.execute(
                "SELECT 1 FROM crm_training_cancellations WHERE single_event_id=? AND event_date=?",
                (single_event_id, event_date),
                fetchone=True,
            )
            return c_row is not None
        if recurring_event_id is not None:
            s_row = await self.execute(
                """SELECT 1 FROM single_events
                   WHERE recurring_event_id=? AND substr(start_datetime, 1, 10)=? AND status='cancelled'""",
                (recurring_event_id, event_date),
                fetchone=True,
            )
            if s_row:
                return True
            c_row = await self.execute(
                "SELECT 1 FROM crm_training_cancellations WHERE recurring_event_id=? AND event_date=?",
                (recurring_event_id, event_date),
                fetchone=True,
            )
            return c_row is not None
        return False

    # ── Skills & Ratings ─────────────────────────────────────────────────────

    async def get_active_skills(self) -> List[dict]:
        rows = await self.execute(
            "SELECT key, name, sort_order, is_active FROM crm_skills WHERE is_active=1 ORDER BY sort_order, key",
            fetchall=True,
        ) or []
        return [{"key": r[0], "name": r[1], "sort_order": r[2], "is_active": bool(r[3])} for r in rows]

    async def recalculate_student_skills_json(self, student_id: int) -> dict:
        rows = await self.execute(
            """SELECT skill_key, value
               FROM crm_skill_ratings
               WHERE student_id=?
               ORDER BY rated_at DESC, id DESC""",
            (student_id,),
            fetchall=True,
        ) or []
        latest: Dict[str, int] = {}
        for sk_key, val in rows:
            if sk_key not in latest:
                latest[sk_key] = val
        skills_str = json.dumps(latest, ensure_ascii=False)
        async with self._tx_lock:
            await self.connection.execute(
                "UPDATE crm_students SET skills_json=? WHERE id=?",
                (skills_str, student_id),
            )
            await self.connection.commit()
        return latest

    async def save_skill_ratings(
        self, student_id: int, rated_at: str, ratings: List[dict], created_by: Optional[int]
    ) -> dict:
        async with self._tx_lock:
            for item in ratings:
                await self.connection.execute(
                    """INSERT INTO crm_skill_ratings
                       (student_id, skill_key, rated_at, value, comment, created_by)
                       VALUES (?, ?, ?, ?, ?, ?)
                       ON CONFLICT(student_id, skill_key, rated_at) DO UPDATE SET
                           value=excluded.value,
                           comment=excluded.comment,
                           created_by=excluded.created_by""",
                    (
                        student_id,
                        item["skill_key"],
                        rated_at,
                        item["value"],
                        item.get("comment"),
                        created_by,
                    ),
                )
            await self.connection.commit()
        latest = await self.recalculate_student_skills_json(student_id)
        return {"student_id": student_id, "rated_at": rated_at, "skills": latest}

    async def get_skill_ratings_history(
        self, student_id: int, from_date: Optional[str] = None, to_date: Optional[str] = None
    ) -> List[dict]:
        sql = """SELECT r.id, r.student_id, r.skill_key, k.name, r.rated_at, r.value, r.comment, r.created_by, r.created_at
                 FROM crm_skill_ratings r
                 LEFT JOIN crm_skills k ON k.key = r.skill_key
                 WHERE r.student_id=?"""
        params: list = [student_id]
        if from_date:
            sql += " AND r.rated_at >= ?"
            params.append(from_date)
        if to_date:
            sql += " AND r.rated_at <= ?"
            params.append(to_date)
        sql += " ORDER BY r.rated_at DESC, k.sort_order ASC"
        rows = await self.execute(sql, tuple(params), fetchall=True) or []
        return [
            {
                "id": r[0],
                "student_id": r[1],
                "skill_key": r[2],
                "skill_name": r[3],
                "rated_at": r[4],
                "value": r[5],
                "comment": r[6],
                "created_by": r[7],
                "created_at": r[8],
            }
            for r in rows
        ]

    async def get_skill_rating_by_id(self, rating_id: int) -> Optional[dict]:
        row = await self.execute(
            "SELECT id, student_id, skill_key, rated_at, value FROM crm_skill_ratings WHERE id=?",
            (rating_id,),
            fetchone=True,
        )
        if not row:
            return None
        return {"id": row[0], "student_id": row[1], "skill_key": row[2], "rated_at": row[3], "value": row[4]}

    async def delete_skill_rating(self, rating_id: int) -> Optional[dict]:
        existing = await self.get_skill_rating_by_id(rating_id)
        if not existing:
            return None
        async with self._tx_lock:
            await self.connection.execute("DELETE FROM crm_skill_ratings WHERE id=?", (rating_id,))
            await self.connection.commit()
        latest = await self.recalculate_student_skills_json(existing["student_id"])
        return {"deleted_id": rating_id, "student_id": existing["student_id"], "skills": latest}

    async def get_student_progress_data(
        self, student_id: int, from_date: Optional[str] = None, to_date: Optional[str] = None
    ) -> dict:
        active_skills = await self.get_active_skills()
        sql = "SELECT skill_key, rated_at, value FROM crm_skill_ratings WHERE student_id=?"
        params: list = [student_id]
        if from_date:
            sql += " AND rated_at >= ?"
            params.append(from_date)
        if to_date:
            sql += " AND rated_at <= ?"
            params.append(to_date)
        sql += " ORDER BY rated_at ASC"
        rows = await self.execute(sql, tuple(params), fetchall=True) or []

        dates = sorted({r[1] for r in rows})
        date_idx = {d: i for i, d in enumerate(dates)}
        skills_series: Dict[str, List[Optional[int]]] = {
            sk["key"]: [None] * len(dates) for sk in active_skills
        }
        for sk_key, rated_at, val in rows:
            if sk_key in skills_series:
                skills_series[sk_key][date_idx[rated_at]] = val
        return {"dates": dates, "skills": skills_series}

    # ── Event Students & Scheduler Helpers ───────────────────────────────────

    async def get_students_for_event(
        self,
        event_type: Optional[str],
        student_id: Optional[int],
        group_id: Optional[int],
    ) -> List[dict]:
        if event_type == "individual" and student_id:
            stu = await self.get_crm_student(student_id)
            return [stu] if stu else []
        if event_type == "group" and group_id:
            rows = await self.execute(
                """SELECT s.id, s.full_name, s.phone, s.telegram_id, s.invite_token, s.status,
                          s.next_payment_date, s.payment_amount, s.trainer_id, s.calendar_id,
                          s.notes, s.coach_comment, s.skill_level, s.skills_json, s.polls_enabled,
                          s.last_notif_7d_date, s.last_notif_3d_date, s.created_by, s.created_at
                   FROM crm_group_members gm
                   JOIN crm_students s ON s.id = gm.student_id
                   WHERE gm.group_id=?""",
                (group_id,),
                fetchall=True,
            ) or []
            return [self._student_row_to_dict(r) for r in rows]
        return []

    async def has_trainer_summary_sent(
        self,
        event_date: str,
        single_event_id: Optional[int] = None,
        recurring_event_id: Optional[int] = None,
    ) -> bool:
        row = await self.execute(
            """SELECT 1 FROM crm_trainer_summaries
               WHERE COALESCE(single_event_id, 0)=? AND COALESCE(recurring_event_id, 0)=? AND event_date=?""",
            (single_event_id or 0, recurring_event_id or 0, event_date),
            fetchone=True,
        )
        return row is not None

    async def mark_trainer_summary_sent(
        self,
        event_date: str,
        single_event_id: Optional[int] = None,
        recurring_event_id: Optional[int] = None,
    ) -> None:
        async with self._tx_lock:
            await self.connection.execute(
                """INSERT OR IGNORE INTO crm_trainer_summaries
                   (single_event_id, recurring_event_id, event_date)
                   VALUES (?, ?, ?)""",
                (single_event_id, recurring_event_id, event_date),
            )
            await self.connection.commit()

    # ── Student Panel ────────────────────────────────────────────────────────

    async def get_student_panel_data(self, telegram_id: int) -> dict:
        cal_user = await self.get_user(telegram_id)
        is_trainer = cal_user is not None
        trainer_banner = (
            {"title": "Кабинет тренера", "url": config.MINI_APP_URL}
            if is_trainer
            else None
        )
        all_trainers = await self.list_trainers()
        self_practice = {"enabled": True, "url": config.MINI_APP_URL}

        student = await self.get_crm_student_by_telegram(telegram_id)
        if not student:
            return {
                "is_student": False,
                "is_trainer": is_trainer,
                "trainer_banner": trainer_banner,
                "promo_banner": {
                    "title": "Тренировки по теннису с персональным тренером",
                    "description": "Попросите вашего тренера отправить пригласительную ссылку для доступа к личному кабинету ученика.",
                },
                "trainers": all_trainers,
                "self_practice_booking": self_practice,
            }

        today = datetime.now(tashkent_tz).date()
        now_dt = datetime.now(tashkent_tz).replace(tzinfo=None)

        # 1. payment_info
        days_left = None
        indicator_color = "none"
        npd_str = student.get("next_payment_date")
        if npd_str:
            try:
                npd = date.fromisoformat(npd_str)
                days_left = (npd - today).days
                if days_left <= 3:
                    indicator_color = "red"
                elif days_left <= 7:
                    indicator_color = "yellow"
                else:
                    indicator_color = "green"
            except ValueError:
                pass
        if student.get("status") == "waiting_for_payment":
            indicator_color = "red"

        payment_info = {
            "next_payment_date": npd_str,
            "days_left": days_left,
            "indicator_color": indicator_color,
            "status": student.get("status"),
            "payment_amount": student.get("payment_amount"),
        }

        # 2. upcoming_trainings (up to 5)
        group_rows = await self.execute(
            "SELECT group_id FROM crm_group_members WHERE student_id=?",
            (student["id"],),
            fetchall=True,
        ) or []
        group_ids = [g[0] for g in group_rows]

        upcoming: List[dict] = []
        now_str = now_dt.strftime("%Y-%m-%d %H:%M:%S")
        limit_dt = (today + timedelta(days=30)).isoformat()

        # Single events
        if group_ids:
            ph = ", ".join("?" * len(group_ids))
            s_sql = f"""SELECT id, calendar_id, title, start_datetime, end_datetime, event_type, group_id, trainer_id
                        FROM single_events
                        WHERE status IN ('confirmed', 'pending_payment')
                          AND end_datetime > ?
                          AND (student_id = ? OR group_id IN ({ph}))
                        ORDER BY start_datetime ASC LIMIT 10"""
            s_params = (now_str, student["id"], *group_ids)
        else:
            s_sql = """SELECT id, calendar_id, title, start_datetime, end_datetime, event_type, group_id, trainer_id
                       FROM single_events
                       WHERE status IN ('confirmed', 'pending_payment')
                         AND end_datetime > ?
                         AND student_id = ?
                       ORDER BY start_datetime ASC LIMIT 10"""
            s_params = (now_str, student["id"])

        for r in (await self.execute(s_sql, s_params, fetchall=True) or []):
            ev_date = r[3][:10]
            if await self.is_training_cancelled(ev_date, single_event_id=r[0]):
                continue
            att = await self.execute(
                "SELECT status FROM crm_attendance WHERE student_id=? AND single_event_id=? AND event_date=?",
                (student["id"], r[0], ev_date),
                fetchone=True,
            )
            upcoming.append({
                "type": "single",
                "single_event_id": r[0],
                "recurring_event_id": None,
                "calendar_id": r[1],
                "title": r[2],
                "event_date": ev_date,
                "start_datetime": r[3],
                "end_datetime": r[4],
                "event_type": r[5],
                "group_id": r[6],
                "trainer_id": r[7],
                "attendance_status": att[0] if att else "planned",
                "can_respond": datetime.fromisoformat(r[3]) > now_dt,
            })

        # Recurring events over next 30 days
        if group_ids:
            ph = ", ".join("?" * len(group_ids))
            r_sql = f"""SELECT id, calendar_id, title, day_of_week, start_time, end_time, start_date, event_type, group_id, trainer_id
                        FROM recurring_events
                        WHERE student_id = ? OR group_id IN ({ph})"""
            r_params = (student["id"], *group_ids)
        else:
            r_sql = """SELECT id, calendar_id, title, day_of_week, start_time, end_time, start_date, event_type, group_id, trainer_id
                       FROM recurring_events
                       WHERE student_id = ?"""
            r_params = (student["id"],)

        rec_rows = await self.execute(r_sql, r_params, fetchall=True) or []
        for offset in range(30):
            d = today + timedelta(days=offset)
            d_str = d.isoformat()
            wd = d.weekday()
            for r in rec_rows:
                if r[3] != wd:
                    continue
                if r[6] and d_str < r[6]:
                    continue
                start_dt_str = f"{d_str} {r[4]}"
                end_date = (d + timedelta(days=1)).isoformat() if r[5] == "00:00:00" else d_str
                end_dt_str = f"{end_date} {r[5]}"
                if datetime.fromisoformat(end_dt_str) <= now_dt:
                    continue
                if await self.is_training_cancelled(d_str, recurring_event_id=r[0]):
                    continue
                att = await self.execute(
                    "SELECT status FROM crm_attendance WHERE student_id=? AND recurring_event_id=? AND event_date=?",
                    (student["id"], r[0], d_str),
                    fetchone=True,
                )
                upcoming.append({
                    "type": "recurring_instance",
                    "single_event_id": None,
                    "recurring_event_id": r[0],
                    "calendar_id": r[1],
                    "title": r[2],
                    "event_date": d_str,
                    "start_datetime": start_dt_str,
                    "end_datetime": end_dt_str,
                    "event_type": r[7],
                    "group_id": r[8],
                    "trainer_id": r[9],
                    "attendance_status": att[0] if att else "planned",
                    "can_respond": datetime.fromisoformat(start_dt_str) > now_dt,
                })

        upcoming.sort(key=lambda x: x["start_datetime"])
        upcoming = upcoming[:5]

        # 3. gamification
        att_rows = await self.execute(
            "SELECT event_date, status FROM crm_attendance WHERE student_id=? ORDER BY event_date DESC, id DESC",
            (student["id"],),
            fetchall=True,
        ) or []
        total_attended = sum(1 for _, st in att_rows if st == "attended")
        month_prefix = today.strftime("%Y-%m")
        month_attended = sum(1 for dt_s, st in att_rows if st == "attended" and dt_s.startswith(month_prefix))
        streak = 0
        for _, st in att_rows:
            if st == "attended":
                streak += 1
            elif st in ("missed", "declined"):
                break

        gamification = {
            "total_attended": total_attended,
            "month_attended": month_attended,
            "streak": streak,
        }

        # 4. player_card
        active_skills = await self.get_active_skills()
        saved_skills = student.get("skills_json") or {}
        skills_map = {sk["key"]: saved_skills.get(sk["key"], None) for sk in active_skills}
        player_card = {
            "skill_level": student.get("skill_level"),
            "skills": skills_map,
            "skill_labels": [{"key": sk["key"], "name": sk["name"]} for sk in active_skills],
        }

        # 5. coach_comment
        coach_comment = student.get("coach_comment")

        # 6. history
        recent_att = [
            {"event_date": r[0], "status": r[1]}
            for r in att_rows[:10]
        ]
        pay_rows = await self.execute(
            """SELECT amount, paid_at, next_payment_date, comment
               FROM crm_student_payments WHERE student_id=?
               ORDER BY paid_at DESC, id DESC LIMIT 5""",
            (student["id"],),
            fetchall=True,
        ) or []
        recent_payments = [
            {"amount": r[0], "paid_at": r[1], "next_payment_date": r[2], "comment": r[3]}
            for r in pay_rows
        ]

        # 7. trainers
        my_trainer = None
        other_trainers = []
        for tr in all_trainers:
            if tr["telegram_id"] == student.get("trainer_id"):
                my_trainer = tr
            else:
                other_trainers.append(tr)

        return {
            "is_student": True,
            "is_trainer": is_trainer,
            "trainer_banner": trainer_banner,
            "student_data": {
                "id": student["id"],
                "full_name": student["full_name"],
                "polls_enabled": student["polls_enabled"],
                "payment_info": payment_info,
                "upcoming_trainings": upcoming,
                "gamification": gamification,
                "player_card": player_card,
                "coach_comment": coach_comment,
                "history": {
                    "recent_attendance": recent_att,
                    "recent_payments": recent_payments,
                },
                "my_trainer": my_trainer,
                "other_trainers": other_trainers,
                "self_practice_booking": self_practice,
            },
        }
