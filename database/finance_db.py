# database/finance_db.py
from datetime import date, datetime, timedelta
from typing import Dict, List, Optional
from zoneinfo import ZoneInfo

from config.config import end_h, start_h

tashkent_tz = ZoneInfo("Asia/Tashkent")


def _now_str() -> str:
    return datetime.now(tashkent_tz).strftime("%Y-%m-%d %H:%M:%S")


def _pct_change(current: float, previous: float) -> Optional[float]:
    if previous == 0:
        return None if current == 0 else 100.0
    return round(((current - previous) / previous) * 100.0, 2)


class FinanceDbMixin:
    """Расширенные финансовые методы: отмена (void), заметки, типы оплаты, зарплаты, расходы, возвраты, аналитика."""

    # ── Student Payments (extended + void + history) ─────────────────────────

    async def get_student_payment_by_id(self, payment_id: int) -> Optional[dict]:
        row = await self.execute(
            """SELECT id, student_id, trainer_id, calendar_id, amount, paid_at,
                      subscription_start_date, next_payment_date, group_id,
                      comment, student_comment, admin_comment, payment_method, status,
                      voided_by, voided_at, void_reason,
                      prev_subscription_start_date, prev_next_payment_date, prev_status, created_at
               FROM crm_student_payments WHERE id=?""",
            (payment_id,),
            fetchone=True,
        )
        if not row:
            return None
        return {
            "id": row[0],
            "student_id": row[1],
            "trainer_id": row[2],
            "calendar_id": row[3],
            "amount": row[4],
            "paid_at": row[5],
            "subscription_start_date": row[6],
            "next_payment_date": row[7],
            "group_id": row[8],
            "comment": row[9],
            "student_comment": row[10],
            "admin_comment": row[11],
            "payment_method": row[12],
            "status": row[13] or "active",
            "voided_by": row[14],
            "voided_at": row[15],
            "void_reason": row[16],
            "prev_subscription_start_date": row[17],
            "prev_next_payment_date": row[18],
            "prev_status": row[19],
            "created_at": row[20],
        }

    async def get_student_payments_history(self, student_id: int) -> dict:
        rows = await self.execute(
            """SELECT p.id, p.student_id, p.trainer_id, p.calendar_id, p.amount, p.paid_at,
                      p.subscription_start_date, p.next_payment_date, p.group_id,
                      p.comment, p.student_comment, p.admin_comment, p.payment_method, p.status,
                      p.voided_by, p.voided_at, p.void_reason, p.created_at,
                      COALESCE((SELECT SUM(r.amount) FROM crm_refunds r
                                WHERE r.student_payment_id = p.id AND r.status = 'active'), 0)
               FROM crm_student_payments p
               WHERE p.student_id=?
               ORDER BY p.paid_at DESC, p.id DESC""",
            (student_id,),
            fetchall=True,
        ) or []
        payments = [
            {
                "id": r[0],
                "student_id": r[1],
                "trainer_id": r[2],
                "calendar_id": r[3],
                "amount": r[4],
                "paid_at": r[5],
                "subscription_start_date": r[6],
                "next_payment_date": r[7],
                "group_id": r[8],
                "comment": r[9],
                "student_comment": r[10],
                "admin_comment": r[11],
                "payment_method": r[12],
                "status": r[13] or "active",
                "voided_by": r[14],
                "voided_at": r[15],
                "void_reason": r[16],
                "created_at": r[17],
                "refunded_amount": r[18],
            }
            for r in rows
        ]
        ref_row = await self.execute(
            "SELECT COALESCE(SUM(amount), 0) FROM crm_refunds WHERE student_id=? AND status='active'",
            (student_id,),
            fetchone=True,
        )
        total_refunds = ref_row[0] if ref_row else 0
        gross_paid = sum(p["amount"] or 0 for p in payments if p["status"] == "active")
        return {
            "student_id": student_id,
            "total_paid": gross_paid - total_refunds,
            "payments": payments,
        }

    async def record_student_payment_v2(
        self,
        student_id: int,
        payment_made: bool,
        subscription_start_date: Optional[str] = None,
        update_subscription_start_date: bool = False,
        next_payment_date: Optional[str] = None,
        update_next_payment_date: bool = False,
        group_id: Optional[int] = None,
        amount: Optional[float] = None,
        status_val: Optional[str] = None,
        comment: Optional[str] = None,
        student_comment: Optional[str] = None,
        admin_comment: Optional[str] = None,
        payment_method: Optional[str] = None,
        paid_at: Optional[str] = None,
    ) -> dict:
        stu = await self.get_crm_student(student_id)
        if not stu:
            return {"student": None, "payment": None}

        today_str = datetime.now(tashkent_tz).date().isoformat()
        eff_paid_at = paid_at or today_str
        eff_amount = amount if amount is not None else (stu.get("payment_amount") or 0.0)
        eff_stu_comment = student_comment if student_comment is not None else comment
        is_per_session = stu.get("billing_type") == "per_session"

        eff_group_id = group_id
        if eff_group_id is None and payment_made:
            grp_rows = await self.execute(
                "SELECT group_id FROM crm_group_members WHERE student_id=?",
                (student_id,),
                fetchall=True,
            ) or []
            if len(grp_rows) == 1:
                eff_group_id = grp_rows[0][0]

        updates = []
        params = []
        if payment_made:
            updates.append("status=?")
            params.append("active")
            updates.append("paused_at=NULL")
            updates.append("pause_reason=NULL")
            updates.append("last_notif_7d_date=NULL")
            updates.append("last_notif_3d_date=NULL")
        elif status_val is not None:
            updates.append("status=?")
            params.append(status_val)

        if not is_per_session:
            if update_subscription_start_date:
                updates.append("subscription_start_date=?")
                params.append(subscription_start_date)
            if update_next_payment_date:
                updates.append("next_payment_date=?")
                params.append(next_payment_date)
                if not payment_made:
                    updates.append("last_notif_7d_date=NULL")
                    updates.append("last_notif_3d_date=NULL")

        if amount is not None:
            updates.append("payment_amount=?")
            params.append(amount)

        eff_sub_start = None if is_per_session else (
            subscription_start_date if update_subscription_start_date else stu.get("subscription_start_date")
        )
        eff_next_date = None if is_per_session else (
            next_payment_date if update_next_payment_date else stu.get("next_payment_date")
        )

        payment_id = None
        async with self._tx_lock:
            if payment_made:
                await self.connection.execute(
                    """INSERT INTO crm_student_payments
                       (student_id, trainer_id, calendar_id, amount, paid_at,
                        subscription_start_date, next_payment_date, group_id,
                        comment, student_comment, admin_comment, payment_method, status,
                        prev_subscription_start_date, prev_next_payment_date, prev_status)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'active', ?, ?, ?)""",
                    (
                        student_id,
                        stu.get("trainer_id"),
                        stu.get("calendar_id"),
                        eff_amount,
                        eff_paid_at,
                        eff_sub_start,
                        eff_next_date,
                        eff_group_id,
                        comment,
                        eff_stu_comment,
                        admin_comment,
                        payment_method,
                        stu.get("subscription_start_date"),
                        stu.get("next_payment_date"),
                        stu.get("status"),
                    ),
                )
                row = await self.execute("SELECT last_insert_rowid()", fetchone=True)
                payment_id = row[0]
            if updates:
                params.append(student_id)
                await self.connection.execute(
                    f"UPDATE crm_students SET {', '.join(updates)} WHERE id=?",
                    tuple(params),
                )
            await self.connection.commit()

        updated_stu = await self.get_crm_student(student_id)
        payment = await self.get_student_payment_by_id(payment_id) if payment_id else None
        return {"student": updated_stu, "payment": payment}

    async def void_student_payment(self, payment_id: int, voided_by: int, reason: str) -> dict:
        payment = await self.get_student_payment_by_id(payment_id)
        if not payment:
            return {"status": "not_found"}
        if payment["status"] == "voided":
            return {"status": "already_voided"}

        newer = await self.execute(
            """SELECT 1 FROM crm_student_payments
               WHERE student_id=? AND status='active' AND id > ?
               LIMIT 1""",
            (payment["student_id"], payment_id),
            fetchone=True,
        )
        is_latest = newer is None
        now = _now_str()

        async with self._tx_lock:
            await self.connection.execute(
                """UPDATE crm_student_payments
                   SET status='voided', voided_by=?, voided_at=?, void_reason=?
                   WHERE id=?""",
                (voided_by, now, reason, payment_id),
            )
            if is_latest:
                await self.connection.execute(
                    """UPDATE crm_students
                       SET subscription_start_date=?, next_payment_date=?, status=?
                       WHERE id=?""",
                    (
                        payment["prev_subscription_start_date"],
                        payment["prev_next_payment_date"],
                        payment["prev_status"],
                        payment["student_id"],
                    ),
                )
            await self.connection.commit()

        return {
            "status": "voided",
            "reverted_student": is_latest,
            "payment": await self.get_student_payment_by_id(payment_id),
        }

    async def pause_student_subscription(self, student_id: int, reason: Optional[str] = None) -> dict:
        stu = await self.get_crm_student(student_id)
        if not stu:
            return {"status": "not_found"}
        if stu.get("billing_type") == "per_session":
            return {"status": "per_session"}
        if stu.get("status") == "paused":
            return {"status": "already_paused", "student": stu}
        today_str = datetime.now(tashkent_tz).date().isoformat()
        async with self._tx_lock:
            await self.connection.execute(
                "UPDATE crm_students SET status='paused', paused_at=?, pause_reason=? WHERE id=?",
                (today_str, reason, student_id),
            )
            await self.connection.commit()
        return {"status": "paused", "student": await self.get_crm_student(student_id)}

    async def resume_student_subscription(self, student_id: int) -> dict:
        stu = await self.get_crm_student(student_id)
        if not stu:
            return {"status": "not_found"}
        if stu.get("status") != "paused":
            return {"status": "not_paused", "student": stu}

        today = datetime.now(tashkent_tz).date()
        paused_days = 0
        if stu.get("paused_at"):
            try:
                paused_d = date.fromisoformat(stu["paused_at"])
                paused_days = max(0, (today - paused_d).days)
            except ValueError:
                paused_days = 0

        new_npd = stu.get("next_payment_date")
        if new_npd and paused_days > 0:
            try:
                new_npd = (date.fromisoformat(new_npd) + timedelta(days=paused_days)).isoformat()
            except ValueError:
                pass

        async with self._tx_lock:
            await self.connection.execute(
                """UPDATE crm_students
                   SET status='active', paused_at=NULL, pause_reason=NULL,
                       next_payment_date=?, last_notif_7d_date=NULL, last_notif_3d_date=NULL
                   WHERE id=?""",
                (new_npd, student_id),
            )
            await self.connection.commit()
        return {
            "status": "resumed",
            "paused_days": paused_days,
            "student": await self.get_crm_student(student_id),
        }

    async def void_trainer_rent_payment(
        self, calendar_id: str, payment_id: int, voided_by: int, reason: str
    ) -> dict:
        row = await self.execute(
            "SELECT id, status FROM crm_trainer_rent_payments WHERE id=? AND calendar_id=?",
            (payment_id, calendar_id),
            fetchone=True,
        )
        if not row:
            return {"status": "not_found"}
        if row[1] == "voided":
            return {"status": "already_voided"}

        now = _now_str()
        async with self._tx_lock:
            await self.connection.execute(
                """UPDATE crm_trainer_rent_payments
                   SET status='voided', voided_by=?, voided_at=?, void_reason=?
                   WHERE id=?""",
                (voided_by, now, reason, payment_id),
            )
            await self.connection.commit()

        r = await self.execute(
            """SELECT id, calendar_id, trainer_id, amount, paid_at, next_payment_date,
                      comment, payment_method, status, voided_by, voided_at, void_reason, created_by, created_at
               FROM crm_trainer_rent_payments WHERE id=?""",
            (payment_id,),
            fetchone=True,
        )
        return {
            "status": "voided",
            "payment": {
                "id": r[0], "calendar_id": r[1], "trainer_id": r[2], "amount": r[3],
                "paid_at": r[4], "next_payment_date": r[5], "comment": r[6],
                "payment_method": r[7], "status": r[8], "voided_by": r[9],
                "voided_at": r[10], "void_reason": r[11], "created_by": r[12], "created_at": r[13],
            },
        }

    # ── Salary Rates & Payouts ───────────────────────────────────────────────

    async def create_salary_rate(
        self,
        calendar_id: str,
        trainer_id: int,
        rate_type: str,
        rate_value: float,
        effective_from: str,
        comment: Optional[str],
        created_by: int,
    ) -> dict:
        async with self._tx_lock:
            await self.connection.execute(
                """INSERT INTO crm_trainer_salary_rates
                   (calendar_id, trainer_id, rate_type, rate_value, effective_from, comment, created_by)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (calendar_id, trainer_id, rate_type, rate_value, effective_from, comment, created_by),
            )
            await self.connection.commit()
            row = await self.execute("SELECT last_insert_rowid()", fetchone=True)
            rate_id = row[0]
        r = await self.execute(
            """SELECT id, calendar_id, trainer_id, rate_type, rate_value, effective_from, comment, created_by, created_at
               FROM crm_trainer_salary_rates WHERE id=?""",
            (rate_id,),
            fetchone=True,
        )
        return {
            "id": r[0], "calendar_id": r[1], "trainer_id": r[2], "rate_type": r[3],
            "rate_value": r[4], "effective_from": r[5], "comment": r[6],
            "created_by": r[7], "created_at": r[8],
        }

    async def list_salary_rates(self, calendar_id: str, trainer_id: Optional[int] = None) -> List[dict]:
        sql = """SELECT sr.id, sr.calendar_id, sr.trainer_id, cu.full_name, sr.rate_type,
                        sr.rate_value, sr.effective_from, sr.comment, sr.created_by, sr.created_at
                 FROM crm_trainer_salary_rates sr
                 LEFT JOIN calendar_users cu ON cu.telegram_id = sr.trainer_id
                 WHERE sr.calendar_id=?"""
        params: list = [calendar_id]
        if trainer_id is not None:
            sql += " AND sr.trainer_id=?"
            params.append(trainer_id)
        sql += " ORDER BY sr.effective_from DESC, sr.id DESC"
        rows = await self.execute(sql, tuple(params), fetchall=True) or []
        return [
            {
                "id": r[0], "calendar_id": r[1], "trainer_id": r[2], "trainer_name": r[3],
                "rate_type": r[4], "rate_value": r[5], "effective_from": r[6],
                "comment": r[7], "created_by": r[8], "created_at": r[9],
            }
            for r in rows
        ]

    @staticmethod
    def _pick_rate_for_date(rates_desc: List[dict], on_date: str) -> Optional[dict]:
        """rates_desc отсортированы по effective_from DESC, id DESC."""
        for r in rates_desc:
            if r["effective_from"] <= on_date:
                return r
        return None

    async def create_salary_payout(
        self,
        calendar_id: str,
        trainer_id: int,
        amount: float,
        paid_at: str,
        period_from: Optional[str],
        period_to: Optional[str],
        payment_method: Optional[str],
        comment: Optional[str],
        created_by: int,
        trainer_comment: Optional[str] = None,
        admin_comment: Optional[str] = None,
    ) -> dict:
        eff_trainer_comment = trainer_comment if trainer_comment is not None else comment
        async with self._tx_lock:
            await self.connection.execute(
                """INSERT INTO crm_trainer_salary_payouts
                   (calendar_id, trainer_id, amount, paid_at, period_from, period_to,
                    payment_method, comment, trainer_comment, admin_comment, status, created_by)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'active', ?)""",
                (
                    calendar_id, trainer_id, amount, paid_at, period_from, period_to,
                    payment_method, comment, eff_trainer_comment, admin_comment, created_by,
                ),
            )
            await self.connection.commit()
            row = await self.execute("SELECT last_insert_rowid()", fetchone=True)
            pid = row[0]
        return await self._get_salary_payout(pid)

    async def _get_salary_payout(self, payout_id: int) -> Optional[dict]:
        r = await self.execute(
            """SELECT sp.id, sp.calendar_id, sp.trainer_id, cu.full_name, sp.amount, sp.paid_at,
                      sp.period_from, sp.period_to, sp.payment_method, sp.comment,
                      COALESCE(sp.trainer_comment, sp.comment), sp.admin_comment,
                      sp.status, sp.voided_by, sp.voided_at, sp.void_reason, sp.created_by, sp.created_at
               FROM crm_trainer_salary_payouts sp
               LEFT JOIN calendar_users cu ON cu.telegram_id = sp.trainer_id
               WHERE sp.id=?""",
            (payout_id,),
            fetchone=True,
        )
        if not r:
            return None
        return {
            "id": r[0], "calendar_id": r[1], "trainer_id": r[2], "trainer_name": r[3],
            "amount": r[4], "paid_at": r[5], "period_from": r[6], "period_to": r[7],
            "payment_method": r[8], "comment": r[9],
            "trainer_comment": r[10], "admin_comment": r[11],
            "status": r[12], "voided_by": r[13], "voided_at": r[14], "void_reason": r[15],
            "created_by": r[16], "created_at": r[17],
        }

    async def list_salary_payouts(
        self,
        calendar_id: str,
        trainer_id: Optional[int] = None,
        from_date: Optional[str] = None,
        to_date: Optional[str] = None,
    ) -> List[dict]:
        sql = """SELECT sp.id, sp.calendar_id, sp.trainer_id, cu.full_name, sp.amount, sp.paid_at,
                        sp.period_from, sp.period_to, sp.payment_method, sp.comment,
                        COALESCE(sp.trainer_comment, sp.comment), sp.admin_comment,
                        sp.status, sp.voided_by, sp.voided_at, sp.void_reason, sp.created_by, sp.created_at
                 FROM crm_trainer_salary_payouts sp
                 LEFT JOIN calendar_users cu ON cu.telegram_id = sp.trainer_id
                 WHERE sp.calendar_id=?"""
        params: list = [calendar_id]
        if trainer_id is not None:
            sql += " AND sp.trainer_id=?"
            params.append(trainer_id)
        if from_date:
            sql += " AND sp.paid_at >= ?"
            params.append(from_date)
        if to_date:
            sql += " AND sp.paid_at <= ?"
            params.append(to_date)
        sql += " ORDER BY sp.paid_at DESC, sp.id DESC"
        rows = await self.execute(sql, tuple(params), fetchall=True) or []
        return [
            {
                "id": r[0], "calendar_id": r[1], "trainer_id": r[2], "trainer_name": r[3],
                "amount": r[4], "paid_at": r[5], "period_from": r[6], "period_to": r[7],
                "payment_method": r[8], "comment": r[9],
                "trainer_comment": r[10], "admin_comment": r[11],
                "status": r[12], "voided_by": r[13], "voided_at": r[14], "void_reason": r[15],
                "created_by": r[16], "created_at": r[17],
            }
            for r in rows
        ]

    async def void_salary_payout(self, calendar_id: str, payout_id: int, voided_by: int, reason: str) -> dict:
        existing = await self._get_salary_payout(payout_id)
        if not existing or existing["calendar_id"] != calendar_id:
            return {"status": "not_found"}
        if existing["status"] == "voided":
            return {"status": "already_voided"}
        async with self._tx_lock:
            await self.connection.execute(
                """UPDATE crm_trainer_salary_payouts
                   SET status='voided', voided_by=?, voided_at=?, void_reason=?
                   WHERE id=?""",
                (voided_by, _now_str(), reason, payout_id),
            )
            await self.connection.commit()
        return {"status": "voided", "payout": await self._get_salary_payout(payout_id)}

    async def _calc_trainer_salary_accrued(
        self,
        calendar_id: str,
        trainer_id: int,
        tr_rates: List[dict],
        from_date: Optional[str],
        to_date: str,
    ) -> dict:
        date_filter_p = "AND p.paid_at BETWEEN ? AND ?" if from_date else "AND p.paid_at <= ?"
        p_params = (calendar_id, trainer_id, from_date, to_date) if from_date else (calendar_id, trainer_id, to_date)
        pay_rows = await self.execute(
            f"""SELECT p.amount, p.paid_at,
                       COALESCE((SELECT SUM(r.amount) FROM crm_refunds r
                                 WHERE r.student_payment_id = p.id AND r.status = 'active'), 0)
                FROM crm_student_payments p
                WHERE p.calendar_id=? AND p.trainer_id=? AND COALESCE(p.status, 'active')='active'
                  {date_filter_p}""",
            p_params,
            fetchall=True,
        ) or []

        date_filter_r = "AND refund_date BETWEEN ? AND ?" if from_date else "AND refund_date <= ?"
        r_params = (calendar_id, trainer_id, from_date, to_date) if from_date else (calendar_id, trainer_id, to_date)
        unlinked_ref_rows = await self.execute(
            f"""SELECT amount, refund_date FROM crm_refunds
                WHERE calendar_id=? AND trainer_id=? AND student_payment_id IS NULL
                  AND status='active' {date_filter_r}""",
            r_params,
            fetchall=True,
        ) or []
        unlinked_ref_total = sum(r[0] or 0 for r in unlinked_ref_rows)
        club_earned = max(0.0, sum(max(0.0, (r[0] or 0) - (r[2] or 0)) for r in pay_rows) - unlinked_ref_total)

        date_filter_a = "AND a.event_date BETWEEN ? AND ?" if from_date else "AND a.event_date <= ?"
        a_params = (from_date, to_date, calendar_id, trainer_id, calendar_id, trainer_id) if from_date else (to_date, calendar_id, trainer_id, calendar_id, trainer_id)
        att_rows = await self.execute(
            f"""SELECT DISTINCT a.event_date, COALESCE(a.single_event_id, 0), COALESCE(a.recurring_event_id, 0)
                FROM crm_attendance a
                LEFT JOIN single_events se ON se.id = a.single_event_id
                LEFT JOIN recurring_events re ON re.id = a.recurring_event_id
                WHERE a.status='attended'
                  {date_filter_a}
                  AND (
                    (se.id IS NOT NULL AND se.calendar_id=? AND COALESCE(se.trainer_id, se.created_by)=?)
                    OR
                    (re.id IS NOT NULL AND re.calendar_id=? AND COALESCE(re.trainer_id, re.created_by)=?)
                  )""",
            a_params,
            fetchall=True,
        ) or []

        estimated_salary = 0.0
        eff_rate = self._pick_rate_for_date(tr_rates, to_date)
        if tr_rates:
            for p_amt, p_date, p_ref in pay_rows:
                net_amt = max(0.0, (p_amt or 0) - (p_ref or 0))
                r_on_date = self._pick_rate_for_date(tr_rates, p_date)
                if r_on_date and r_on_date["rate_type"] == "percent":
                    estimated_salary += net_amt * (r_on_date["rate_value"] / 100.0)
            for ref_amt, ref_date in unlinked_ref_rows:
                r_on_date = self._pick_rate_for_date(tr_rates, ref_date)
                if r_on_date and r_on_date["rate_type"] == "percent":
                    estimated_salary -= (ref_amt or 0) * (r_on_date["rate_value"] / 100.0)
            for ev_date, _, _ in att_rows:
                r_on_date = self._pick_rate_for_date(tr_rates, ev_date)
                if r_on_date and r_on_date["rate_type"] == "per_session":
                    estimated_salary += r_on_date["rate_value"]

            if from_date is not None:
                if eff_rate and eff_rate["rate_type"] == "fixed":
                    estimated_salary += eff_rate["rate_value"]
            else:
                # Накопительно по месяцам от первой фиксированной ставки до to_date
                fixed_starts = [r["effective_from"] for r in tr_rates if r["rate_type"] == "fixed" and r["effective_from"] <= to_date]
                if fixed_starts:
                    min_ym = min(fixed_starts)[:7]
                    y, m = int(min_ym[:4]), int(min_ym[5:7])
                    end_y, end_m = int(to_date[:4]), int(to_date[5:7])
                    while (y, m) <= (end_y, end_m):
                        m_end = f"{y:04d}-{m:02d}-31"
                        check_d = min(m_end, to_date)
                        r_m = self._pick_rate_for_date(tr_rates, check_d)
                        if r_m and r_m["rate_type"] == "fixed":
                            estimated_salary += r_m["rate_value"]
                        m += 1
                        if m > 12:
                            m = 1
                            y += 1

        estimated_salary = max(0.0, estimated_salary)
        return {
            "club_earned": club_earned,
            "payments_count": len(pay_rows),
            "attended_sessions": len(att_rows),
            "current_rate": eff_rate,
            "estimated_salary": round(estimated_salary, 2),
        }

    async def get_trainer_stats_breakdown(self, calendar_id: str, from_date: str, to_date: str) -> List[dict]:
        members = await self.get_calendar_members_detailed(calendar_id)
        all_rates = await self.list_salary_rates(calendar_id)
        rates_by_tr: Dict[int, List[dict]] = {}
        for r in all_rates:
            rates_by_tr.setdefault(r["trainer_id"], []).append(r)

        result = []
        for m in members:
            if m["role"] == "admin" and not m.get("is_trainer", False):
                continue
            tid = m["telegram_id"]
            emp_type = m["employment_type"]
            if emp_type == "rent" or m["is_independent"]:
                rent_row = await self.execute(
                    """SELECT COALESCE(SUM(amount), 0), COUNT(*)
                       FROM crm_trainer_rent_payments
                       WHERE calendar_id=? AND trainer_id=? AND COALESCE(status, 'active')='active'
                         AND paid_at BETWEEN ? AND ?""",
                    (calendar_id, tid, from_date, to_date),
                    fetchone=True,
                )
                result.append({
                    "trainer_id": tid,
                    "full_name": m["full_name"],
                    "role": m["role"],
                    "employment_type": emp_type,
                    "is_independent": m["is_independent"],
                    "rent_paid": rent_row[0] if rent_row else 0,
                    "rent_payments_count": rent_row[1] if rent_row else 0,
                })
                continue

            # Штатный тренер (club)
            tr_rates = rates_by_tr.get(tid, [])
            cur_acc = await self._calc_trainer_salary_accrued(calendar_id, tid, tr_rates, from_date, to_date)
            cum_acc = await self._calc_trainer_salary_accrued(calendar_id, tid, tr_rates, None, to_date)

            payout_row = await self.execute(
                """SELECT COALESCE(SUM(amount), 0) FROM crm_trainer_salary_payouts
                   WHERE calendar_id=? AND trainer_id=? AND status='active'
                     AND paid_at BETWEEN ? AND ?""",
                (calendar_id, tid, from_date, to_date),
                fetchone=True,
            )
            salary_paid = payout_row[0] if payout_row else 0

            cum_payout_row = await self.execute(
                """SELECT COALESCE(SUM(amount), 0) FROM crm_trainer_salary_payouts
                   WHERE calendar_id=? AND trainer_id=? AND status='active' AND paid_at <= ?""",
                (calendar_id, tid, to_date),
                fetchone=True,
            )
            cum_salary_paid = cum_payout_row[0] if cum_payout_row else 0

            balance_due = round(cur_acc["estimated_salary"] - salary_paid, 2)
            cumulative_balance_due = round(cum_acc["estimated_salary"] - cum_salary_paid, 2)

            result.append({
                "trainer_id": tid,
                "full_name": m["full_name"],
                "role": m["role"],
                "employment_type": emp_type,
                "is_independent": False,
                "club_students_earned": cur_acc["club_earned"],
                "payments_count": cur_acc["payments_count"],
                "attended_sessions": cur_acc["attended_sessions"],
                "current_rate": cur_acc["current_rate"],
                "estimated_salary": cur_acc["estimated_salary"],
                "salary_paid": salary_paid,
                "balance_due": balance_due,
                "cumulative_balance_due": cumulative_balance_due,
            })

        return result

    # ── Club Expenses & Refunds ──────────────────────────────────────────────

    async def create_club_expense(
        self,
        calendar_id: str,
        category: str,
        amount: float,
        expense_date: str,
        payment_method: Optional[str],
        comment: Optional[str],
        created_by: int,
    ) -> dict:
        async with self._tx_lock:
            await self.connection.execute(
                """INSERT INTO crm_club_expenses
                   (calendar_id, category, amount, expense_date, payment_method, comment, status, created_by)
                   VALUES (?, ?, ?, ?, ?, ?, 'active', ?)""",
                (calendar_id, category, amount, expense_date, payment_method, comment, created_by),
            )
            await self.connection.commit()
            row = await self.execute("SELECT last_insert_rowid()", fetchone=True)
            eid = row[0]
        return await self._get_club_expense(eid)

    async def _get_club_expense(self, expense_id: int) -> Optional[dict]:
        r = await self.execute(
            """SELECT id, calendar_id, category, amount, expense_date, payment_method, comment,
                      status, voided_by, voided_at, void_reason, created_by, created_at
               FROM crm_club_expenses WHERE id=?""",
            (expense_id,),
            fetchone=True,
        )
        if not r:
            return None
        return {
            "id": r[0], "calendar_id": r[1], "category": r[2], "amount": r[3],
            "expense_date": r[4], "payment_method": r[5], "comment": r[6],
            "status": r[7], "voided_by": r[8], "voided_at": r[9],
            "void_reason": r[10], "created_by": r[11], "created_at": r[12],
        }

    async def list_club_expenses(
        self,
        calendar_id: str,
        from_date: Optional[str] = None,
        to_date: Optional[str] = None,
        category: Optional[str] = None,
    ) -> List[dict]:
        sql = """SELECT id, calendar_id, category, amount, expense_date, payment_method, comment,
                        status, voided_by, voided_at, void_reason, created_by, created_at
                 FROM crm_club_expenses WHERE calendar_id=?"""
        params: list = [calendar_id]
        if from_date:
            sql += " AND expense_date >= ?"
            params.append(from_date)
        if to_date:
            sql += " AND expense_date <= ?"
            params.append(to_date)
        if category:
            sql += " AND category = ?"
            params.append(category)
        sql += " ORDER BY expense_date DESC, id DESC"
        rows = await self.execute(sql, tuple(params), fetchall=True) or []
        return [
            {
                "id": r[0], "calendar_id": r[1], "category": r[2], "amount": r[3],
                "expense_date": r[4], "payment_method": r[5], "comment": r[6],
                "status": r[7], "voided_by": r[8], "voided_at": r[9],
                "void_reason": r[10], "created_by": r[11], "created_at": r[12],
            }
            for r in rows
        ]

    async def void_club_expense(self, calendar_id: str, expense_id: int, voided_by: int, reason: str) -> dict:
        existing = await self._get_club_expense(expense_id)
        if not existing or existing["calendar_id"] != calendar_id:
            return {"status": "not_found"}
        if existing["status"] == "voided":
            return {"status": "already_voided"}
        async with self._tx_lock:
            await self.connection.execute(
                """UPDATE crm_club_expenses
                   SET status='voided', voided_by=?, voided_at=?, void_reason=?
                   WHERE id=?""",
                (voided_by, _now_str(), reason, expense_id),
            )
            await self.connection.commit()
        return {"status": "voided", "expense": await self._get_club_expense(expense_id)}

    async def create_refund(
        self,
        calendar_id: str,
        amount: float,
        refund_date: str,
        reason: str,
        student_id: Optional[int],
        student_payment_id: Optional[int],
        booking_id: Optional[str],
        payment_method: Optional[str],
        admin_comment: Optional[str],
        created_by: int,
    ) -> dict:
        refund_trainer_id: Optional[int] = None
        if student_payment_id is not None:
            p_row = await self.execute(
                "SELECT student_id, trainer_id, calendar_id FROM crm_student_payments WHERE id=?",
                (student_payment_id,),
                fetchone=True,
            )
            if not p_row:
                return {"status": "error", "code": 404, "detail": "Student payment not found"}
            if student_id is None:
                student_id = p_row[0]
            refund_trainer_id = p_row[1]
            check_cal = p_row[2] or calendar_id
        elif student_id is not None:
            s_row = await self.execute(
                "SELECT trainer_id, calendar_id FROM crm_students WHERE id=?",
                (student_id,),
                fetchone=True,
            )
            if not s_row:
                return {"status": "error", "code": 404, "detail": "Student not found"}
            refund_trainer_id = s_row[0]
            check_cal = s_row[1] or calendar_id
        else:
            check_cal = calendar_id

        if refund_trainer_id is not None:
            tr_row = await self.execute(
                """SELECT COALESCE(cm.employment_type, 'club'), COALESCE(cu.is_independent, 0)
                   FROM calendar_users cu
                   LEFT JOIN calendar_members cm
                     ON cm.calendar_id = ? AND cm.telegram_id = cu.telegram_id
                   WHERE cu.telegram_id = ?""",
                (check_cal, refund_trainer_id),
                fetchone=True,
            )
            if tr_row and (tr_row[0] == "rent" or tr_row[1] == 1):
                return {
                    "status": "error",
                    "code": 422,
                    "detail": "Cannot create club refund for rent or independent trainer",
                }

        async with self._tx_lock:
            await self.connection.execute(
                """INSERT INTO crm_refunds
                   (calendar_id, student_id, student_payment_id, booking_id, trainer_id, amount, refund_date,
                    payment_method, reason, admin_comment, status, created_by)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'active', ?)""",
                (
                    calendar_id, student_id, student_payment_id, booking_id, refund_trainer_id,
                    amount, refund_date, payment_method, reason, admin_comment, created_by,
                ),
            )
            await self.connection.commit()
            row = await self.execute("SELECT last_insert_rowid()", fetchone=True)
            rid = row[0]
        return {"status": "created", "refund": await self._get_refund(rid)}

    async def _get_refund(self, refund_id: int) -> Optional[dict]:
        r = await self.execute(
            """SELECT id, calendar_id, student_id, student_payment_id, booking_id, trainer_id, amount,
                      refund_date, payment_method, reason, admin_comment, status,
                      voided_by, voided_at, void_reason, created_by, created_at
               FROM crm_refunds WHERE id=?""",
            (refund_id,),
            fetchone=True,
        )
        if not r:
            return None
        return {
            "id": r[0], "calendar_id": r[1], "student_id": r[2],
            "student_payment_id": r[3], "booking_id": r[4], "trainer_id": r[5],
            "amount": r[6], "refund_date": r[7], "payment_method": r[8], "reason": r[9],
            "admin_comment": r[10], "status": r[11], "voided_by": r[12],
            "voided_at": r[13], "void_reason": r[14], "created_by": r[15], "created_at": r[16],
        }

    async def list_refunds(
        self,
        calendar_id: str,
        from_date: Optional[str] = None,
        to_date: Optional[str] = None,
    ) -> List[dict]:
        sql = """SELECT id, calendar_id, student_id, student_payment_id, booking_id, trainer_id, amount,
                        refund_date, payment_method, reason, admin_comment, status,
                        voided_by, voided_at, void_reason, created_by, created_at
                 FROM crm_refunds WHERE calendar_id=?"""
        params: list = [calendar_id]
        if from_date:
            sql += " AND refund_date >= ?"
            params.append(from_date)
        if to_date:
            sql += " AND refund_date <= ?"
            params.append(to_date)
        sql += " ORDER BY refund_date DESC, id DESC"
        rows = await self.execute(sql, tuple(params), fetchall=True) or []
        return [
            {
                "id": r[0], "calendar_id": r[1], "student_id": r[2],
                "student_payment_id": r[3], "booking_id": r[4], "trainer_id": r[5],
                "amount": r[6], "refund_date": r[7], "payment_method": r[8], "reason": r[9],
                "admin_comment": r[10], "status": r[11], "voided_by": r[12],
                "voided_at": r[13], "void_reason": r[14], "created_by": r[15], "created_at": r[16],
            }
            for r in rows
        ]

    async def void_refund(self, calendar_id: str, refund_id: int, voided_by: int, reason: str) -> dict:
        existing = await self._get_refund(refund_id)
        if not existing or existing["calendar_id"] != calendar_id:
            return {"status": "not_found"}
        if existing["status"] == "voided":
            return {"status": "already_voided"}
        async with self._tx_lock:
            await self.connection.execute(
                """UPDATE crm_refunds
                   SET status='voided', voided_by=?, voided_at=?, void_reason=?
                   WHERE id=?""",
                (voided_by, _now_str(), reason, refund_id),
            )
            await self.connection.commit()
        return {"status": "voided", "refund": await self._get_refund(refund_id)}

    # ── Extended Stats & Daily Details ───────────────────────────────────────

    async def _compute_period_summary(self, calendar_id: str, from_date: str, to_date: str) -> dict:
        b_row = await self.execute(
            """SELECT COUNT(*), COALESCE(SUM(price), 0)
               FROM bookings WHERE location=? AND booking_date BETWEEN ? AND ?""",
            (calendar_id, from_date, to_date),
            fetchone=True,
        )
        total_bookings = b_row[0] if b_row else 0
        bookings_earned = b_row[1] if b_row else 0

        rent_row = await self.execute(
            """SELECT COALESCE(SUM(amount), 0) FROM crm_trainer_rent_payments
               WHERE calendar_id=? AND COALESCE(status, 'active')='active'
                 AND paid_at BETWEEN ? AND ?""",
            (calendar_id, from_date, to_date),
            fetchone=True,
        )
        trainer_rent_earned = rent_row[0] if rent_row else 0

        club_stu_row = await self.execute(
            """SELECT COALESCE(SUM(p.amount), 0), COUNT(*)
               FROM crm_student_payments p
               LEFT JOIN calendar_members cm
                 ON cm.calendar_id = p.calendar_id AND cm.telegram_id = p.trainer_id
               LEFT JOIN calendar_users cu
                 ON cu.telegram_id = p.trainer_id
               WHERE p.calendar_id = ?
                 AND COALESCE(p.status, 'active') = 'active'
                 AND p.paid_at BETWEEN ? AND ?
                 AND COALESCE(cm.employment_type, 'club') != 'rent'
                 AND COALESCE(cu.is_independent, 0) = 0""",
            (calendar_id, from_date, to_date),
            fetchone=True,
        )
        club_students_earned = club_stu_row[0] if club_stu_row else 0
        club_payments_count = club_stu_row[1] if club_stu_row else 0

        ref_row = await self.execute(
            """SELECT COALESCE(SUM(amount), 0) FROM crm_refunds
               WHERE calendar_id=? AND status='active' AND refund_date BETWEEN ? AND ?""",
            (calendar_id, from_date, to_date),
            fetchone=True,
        )
        refunds_total = ref_row[0] if ref_row else 0

        exp_row = await self.execute(
            """SELECT COALESCE(SUM(amount), 0) FROM crm_club_expenses
               WHERE calendar_id=? AND status='active' AND expense_date BETWEEN ? AND ?""",
            (calendar_id, from_date, to_date),
            fetchone=True,
        )
        expenses_total = exp_row[0] if exp_row else 0

        sal_row = await self.execute(
            """SELECT COALESCE(SUM(amount), 0) FROM crm_trainer_salary_payouts
               WHERE calendar_id=? AND status='active' AND paid_at BETWEEN ? AND ?""",
            (calendar_id, from_date, to_date),
            fetchone=True,
        )
        salaries_total = sal_row[0] if sal_row else 0

        gross_earned = bookings_earned + trainer_rent_earned + club_students_earned
        net_profit = (gross_earned - refunds_total) - expenses_total - salaries_total

        return {
            "total_bookings": total_bookings,
            "bookings_earned": bookings_earned,
            "trainer_rent_earned": trainer_rent_earned,
            "club_students_earned": club_students_earned,
            "club_payments_count": club_payments_count,
            "total_earned": gross_earned,
            "refunds_total": refunds_total,
            "expenses_total": expenses_total,
            "salaries_total": salaries_total,
            "net_profit": net_profit,
        }

    async def get_extended_monthly_stats(self, calendar_id: str, from_date: str, to_date: str) -> dict:
        cur = await self._compute_period_summary(calendar_id, from_date, to_date)

        rows = await self.execute(
            """SELECT booking_date, COUNT(*) as bookings_count, COALESCE(SUM(price), 0) as total_earned
               FROM bookings
               WHERE location = ? AND booking_date BETWEEN ? AND ?
               GROUP BY booking_date
               ORDER BY booking_date""",
            (calendar_id, from_date, to_date),
            fetchall=True,
        ) or []
        daily = [{"date": r[0], "bookings_count": r[1], "total_earned": r[2]} for r in rows]

        # Средний чек
        avg_booking_check = round(cur["bookings_earned"] / cur["total_bookings"], 2) if cur["total_bookings"] else 0.0
        avg_student_payment = round(cur["club_students_earned"] / cur["club_payments_count"], 2) if cur["club_payments_count"] else 0.0

        # Загрузка кортов за период
        cal_row = await self.execute(
            "SELECT max_events_per_hour, start_hour, end_hour FROM calendars WHERE id=?",
            (calendar_id,),
            fetchone=True,
        )
        max_cap = cal_row[0] if cal_row else 1
        s_h = cal_row[1] if cal_row and cal_row[1] is not None else start_h
        e_h = cal_row[2] if cal_row and cal_row[2] is not None else end_h
        if e_h == 0 and s_h > 0:
            e_h = 24
        hours_per_day = max(1, e_h - s_h)

        d_from = date.fromisoformat(from_date)
        d_to = date.fromisoformat(to_date)
        days_count = max(1, (d_to - d_from).days + 1)
        total_capacity_slots = max_cap * hours_per_day * days_count

        # Считаем занятые слоты (single_events + recurring_events) по часам
        from_dt = f"{from_date} 00:00:00"
        to_dt = f"{to_date} 23:59:59"
        s_events = await self.execute(
            """SELECT start_datetime, end_datetime FROM single_events
               WHERE calendar_id=? AND start_datetime<=? AND end_datetime>=?
                 AND status IN ('confirmed', 'pending_payment')""",
            (calendar_id, to_dt, from_dt),
            fetchall=True,
        ) or []
        occupied_hours = 0.0
        for st_s, en_s in s_events:
            try:
                st = max(datetime.fromisoformat(st_s), datetime.fromisoformat(from_dt))
                en = min(datetime.fromisoformat(en_s), datetime.fromisoformat(f"{to_date} 23:59:59"))
                if en > st:
                    occupied_hours += (en - st).total_seconds() / 3600.0
            except Exception:
                pass

        rec_rows = await self.execute(
            "SELECT id, day_of_week, start_time, end_time, start_date FROM recurring_events WHERE calendar_id=?",
            (calendar_id,),
            fetchall=True,
        ) or []
        cancelled_rows = await self.execute(
            """SELECT recurring_event_id, substr(start_datetime, 1, 10) FROM single_events
               WHERE calendar_id=? AND status='cancelled' AND recurring_event_id IS NOT NULL
                 AND start_datetime BETWEEN ? AND ?""",
            (calendar_id, from_dt, to_dt),
            fetchall=True,
        ) or []
        cancelled_pairs = {(r[0], r[1]) for r in cancelled_rows}
        cur_d = d_from
        while cur_d <= d_to:
            d_str = cur_d.isoformat()
            wd = cur_d.weekday()
            for r_id, r_wd, r_st, r_en, r_sd in rec_rows:
                if r_wd != wd or (r_sd and d_str < r_sd) or (r_id, d_str) in cancelled_pairs:
                    continue
                try:
                    st_dt = datetime.fromisoformat(f"{d_str} {r_st}")
                    en_d = (cur_d + timedelta(days=1)).isoformat() if r_en == "00:00:00" else d_str
                    en_dt = datetime.fromisoformat(f"{en_d} {r_en}")
                    occupied_hours += max(0.0, (en_dt - st_dt).total_seconds() / 3600.0)
                except Exception:
                    pass
            cur_d += timedelta(days=1)

        court_utilization_pct = round(min(100.0, (occupied_hours / total_capacity_slots) * 100.0), 2)

        # Разбивка броней по источникам (PlayOn vs bot)
        src_rows = await self.execute(
            """SELECT CASE WHEN telegram_id = 0 THEN 'PlayOn' ELSE 'bot' END as src,
                      COUNT(*), COALESCE(SUM(price), 0)
               FROM bookings
               WHERE location=? AND booking_date BETWEEN ? AND ?
               GROUP BY src""",
            (calendar_id, from_date, to_date),
            fetchall=True,
        ) or []
        bookings_by_source = {
            "PlayOn": {"count": 0, "earned": 0.0},
            "bot": {"count": 0, "earned": 0.0},
        }
        for src_k, src_cnt, src_amt in src_rows:
            if src_k in bookings_by_source:
                bookings_by_source[src_k] = {"count": src_cnt, "earned": src_amt or 0.0}

        # Разбивка поступлений и расходов по способам оплаты (полная сверка кассы)
        pm_rows = await self.execute(
            """SELECT COALESCE(p.payment_method, 'unknown'), COALESCE(SUM(p.amount), 0)
               FROM crm_student_payments p
               LEFT JOIN calendar_members cm ON cm.calendar_id = p.calendar_id AND cm.telegram_id = p.trainer_id
               LEFT JOIN calendar_users cu ON cu.telegram_id = p.trainer_id
               WHERE p.calendar_id=? AND COALESCE(p.status, 'active')='active'
                 AND p.paid_at BETWEEN ? AND ?
                 AND COALESCE(cm.employment_type, 'club') != 'rent'
                 AND COALESCE(cu.is_independent, 0) = 0
               GROUP BY COALESCE(p.payment_method, 'unknown')""",
            (calendar_id, from_date, to_date),
            fetchall=True,
        ) or []
        by_payment_method: Dict[str, float] = {}
        for pm_key, pm_amt in pm_rows:
            by_payment_method[pm_key] = by_payment_method.get(pm_key, 0.0) + (pm_amt or 0.0)

        rent_pm_rows = await self.execute(
            """SELECT COALESCE(payment_method, 'unknown'), COALESCE(SUM(amount), 0)
               FROM crm_trainer_rent_payments
               WHERE calendar_id=? AND COALESCE(status, 'active')='active'
                 AND paid_at BETWEEN ? AND ?
               GROUP BY COALESCE(payment_method, 'unknown')""",
            (calendar_id, from_date, to_date),
            fetchall=True,
        ) or []
        for pm_key, pm_amt in rent_pm_rows:
            by_payment_method[pm_key] = by_payment_method.get(pm_key, 0.0) + (pm_amt or 0.0)

        cashflow_by_method: Dict[str, dict] = {}
        for pm_key, amt in by_payment_method.items():
            cashflow_by_method[pm_key] = {
                "inflow": amt, "expenses": 0.0, "salaries": 0.0, "refunds": 0.0, "net": amt,
            }

        async def _accum_outflow(table: str, date_col: str, field: str) -> None:
            o_rows = await self.execute(
                f"""SELECT COALESCE(payment_method, 'unknown'), COALESCE(SUM(amount), 0)
                    FROM {table}
                    WHERE calendar_id=? AND status='active' AND {date_col} BETWEEN ? AND ?
                    GROUP BY COALESCE(payment_method, 'unknown')""",
                (calendar_id, from_date, to_date),
                fetchall=True,
            ) or []
            for pm_key, pm_amt in o_rows:
                val = pm_amt or 0.0
                if pm_key not in cashflow_by_method:
                    cashflow_by_method[pm_key] = {
                        "inflow": 0.0, "expenses": 0.0, "salaries": 0.0, "refunds": 0.0, "net": 0.0,
                    }
                cashflow_by_method[pm_key][field] += val
                cashflow_by_method[pm_key]["net"] -= val

        await _accum_outflow("crm_club_expenses", "expense_date", "expenses")
        await _accum_outflow("crm_trainer_salary_payouts", "paid_at", "salaries")
        await _accum_outflow("crm_refunds", "refund_date", "refunds")

        # Разбивка расходов по категориям
        exp_cat_rows = await self.execute(
            """SELECT category, COALESCE(SUM(amount), 0)
               FROM crm_club_expenses
               WHERE calendar_id=? AND status='active' AND expense_date BETWEEN ? AND ?
               GROUP BY category""",
            (calendar_id, from_date, to_date),
            fetchall=True,
        ) or []
        expenses_by_category = {cat: amt for cat, amt in exp_cat_rows}

        # Текущая дебиторка (должники) + возрастная разбивка
        today_dt = datetime.now(tashkent_tz).date()
        today_str = today_dt.isoformat()
        debt_rows = await self.execute(
            """SELECT COALESCE(s.payment_amount, 0), s.next_payment_date
               FROM crm_students s
               LEFT JOIN calendar_members cm ON cm.calendar_id = s.calendar_id AND cm.telegram_id = s.trainer_id
               LEFT JOIN calendar_users cu ON cu.telegram_id = s.trainer_id
               WHERE (s.calendar_id=? OR s.calendar_id IS NULL)
                 AND COALESCE(s.billing_type, 'subscription') != 'per_session'
                 AND COALESCE(s.status, '') NOT IN ('paused', 'archived')
                 AND COALESCE(cm.employment_type, 'club') != 'rent'
                 AND COALESCE(cu.is_independent, 0) = 0
                 AND (s.status = 'waiting_for_payment' OR (s.next_payment_date IS NOT NULL AND s.next_payment_date < ?))""",
            (calendar_id, today_str),
            fetchall=True,
        ) or []
        debtors_count = len(debt_rows)
        expected_debt_amount = sum(r[0] for r in debt_rows)
        debt_aging = {
            "1_7_days": {"count": 0, "amount": 0.0},
            "8_30_days": {"count": 0, "amount": 0.0},
            "over_30_days": {"count": 0, "amount": 0.0},
        }
        for d_amt, d_npd in debt_rows:
            days_over = 1
            if d_npd:
                try:
                    days_over = max(1, (today_dt - date.fromisoformat(d_npd)).days)
                except Exception:
                    days_over = 1
            if days_over <= 7:
                bucket = "1_7_days"
            elif days_over <= 30:
                bucket = "8_30_days"
            else:
                bucket = "over_30_days"
            debt_aging[bucket]["count"] += 1
            debt_aging[bucket]["amount"] += d_amt

        # Сравнение с прошлым периодом такой же длительности
        prev_to = d_from - timedelta(days=1)
        prev_from = prev_to - timedelta(days=days_count - 1)
        prev = await self._compute_period_summary(calendar_id, prev_from.isoformat(), prev_to.isoformat())

        return {
            "from_date": from_date,
            "to_date": to_date,
            **cur,
            "avg_booking_check": avg_booking_check,
            "avg_student_payment": avg_student_payment,
            "court_utilization_pct": court_utilization_pct,
            "bookings_by_source": bookings_by_source,
            "by_payment_method": by_payment_method,
            "cashflow_by_method": cashflow_by_method,
            "expenses_by_category": expenses_by_category,
            "debtors_count": debtors_count,
            "expected_debt_amount": expected_debt_amount,
            "debt_aging": debt_aging,
            "daily": daily,
            "previous_period": {
                "from_date": prev_from.isoformat(),
                "to_date": prev_to.isoformat(),
                "total_bookings": prev["total_bookings"],
                "total_earned": prev["total_earned"],
                "net_profit": prev["net_profit"],
                "earned_change_pct": _pct_change(cur["total_earned"], prev["total_earned"]),
                "net_profit_change_pct": _pct_change(cur["net_profit"], prev["net_profit"]),
            },
        }

    async def get_group_stats_breakdown(self, calendar_id: str, from_date: str, to_date: str) -> List[dict]:
        today_str = datetime.now(tashkent_tz).date().isoformat()
        grp_rows = await self.execute(
            """SELECT g.id, g.name, g.trainer_id, cu.full_name
               FROM crm_groups g
               LEFT JOIN calendar_members cm ON cm.calendar_id = g.calendar_id AND cm.telegram_id = g.trainer_id
               LEFT JOIN calendar_users cu ON cu.telegram_id = g.trainer_id
               WHERE g.calendar_id=?
                 AND COALESCE(cm.employment_type, 'club') != 'rent'
                 AND COALESCE(cu.is_independent, 0) = 0
               ORDER BY g.name ASC""",
            (calendar_id,),
            fetchall=True,
        ) or []

        result = []
        for g_id, g_name, tr_id, tr_name in grp_rows:
            members = await self.execute(
                """SELECT s.id, s.status, COALESCE(s.billing_type, 'subscription'),
                          s.next_payment_date, COALESCE(s.payment_amount, 0)
                   FROM crm_group_members gm
                   JOIN crm_students s ON s.id = gm.student_id
                   WHERE gm.group_id=?""",
                (g_id,),
                fetchall=True,
            ) or []
            students_count = len(members)
            debtors_count = 0
            expected_debt = 0.0
            for _, m_status, m_bill, m_npd, m_amt in members:
                if m_bill == "per_session" or m_status in ("paused", "archived"):
                    continue
                if m_status == "waiting_for_payment" or (m_npd and m_npd < today_str):
                    debtors_count += 1
                    expected_debt += m_amt

            pay_rows = await self.execute(
                """SELECT p.student_id, p.amount,
                          COALESCE((SELECT SUM(r.amount) FROM crm_refunds r
                                    WHERE r.student_payment_id = p.id AND r.status='active'), 0)
                   FROM crm_student_payments p
                   WHERE p.group_id=? AND COALESCE(p.status, 'active')='active'
                     AND p.paid_at BETWEEN ? AND ?""",
                (g_id, from_date, to_date),
                fetchall=True,
            ) or []
            paid_students = {r[0] for r in pay_rows}
            earned = sum(max(0.0, (r[1] or 0.0) - (r[2] or 0.0)) for r in pay_rows)

            # Подсчёт тренировок группы за период
            from_dt = f"{from_date} 00:00:00"
            to_dt = f"{to_date} 23:59:59"
            s_cnt_row = await self.execute(
                """SELECT COUNT(*) FROM single_events
                   WHERE calendar_id=? AND group_id=? AND start_datetime BETWEEN ? AND ?
                     AND status IN ('confirmed', 'pending_payment')""",
                (calendar_id, g_id, from_dt, to_dt),
                fetchone=True,
            )
            sessions_count = s_cnt_row[0] if s_cnt_row else 0

            rec_rows = await self.execute(
                "SELECT id, day_of_week, start_date FROM recurring_events WHERE calendar_id=? AND group_id=?",
                (calendar_id, g_id),
                fetchall=True,
            ) or []
            if rec_rows:
                cancelled_rows = await self.execute(
                    """SELECT recurring_event_id, substr(start_datetime, 1, 10) FROM single_events
                       WHERE calendar_id=? AND status='cancelled' AND recurring_event_id IS NOT NULL
                         AND start_datetime BETWEEN ? AND ?""",
                    (calendar_id, from_dt, to_dt),
                    fetchall=True,
                ) or []
                cancelled_pairs = {(r[0], r[1]) for r in cancelled_rows}
                cur_d = date.fromisoformat(from_date)
                end_d = date.fromisoformat(to_date)
                while cur_d <= end_d:
                    d_str = cur_d.isoformat()
                    wd = cur_d.weekday()
                    for r_id, r_wd, r_sd in rec_rows:
                        if r_wd == wd and (not r_sd or d_str >= r_sd) and (r_id, d_str) not in cancelled_pairs:
                            sessions_count += 1
                    cur_d += timedelta(days=1)

            result.append({
                "group_id": g_id,
                "name": g_name,
                "trainer_id": tr_id,
                "trainer_name": tr_name,
                "students_count": students_count,
                "paid_students_count": len(paid_students),
                "payments_count": len(pay_rows),
                "earned": earned,
                "debtors_count": debtors_count,
                "expected_debt": expected_debt,
                "sessions_count": sessions_count,
            })

        return result

    async def get_extended_daily_details(self, calendar_id: str, target_date: str) -> dict:
        bookings = await self.get_daily_booking_details(calendar_id, target_date)
        playon_count = sum(1 for b in bookings if b["source"] == "PlayOn")
        playon_earned = sum(b["amount"] for b in bookings if b["source"] == "PlayOn")
        bot_count = sum(1 for b in bookings if b["source"] == "bot")
        bot_earned = sum(b["amount"] for b in bookings if b["source"] == "bot")

        summary = await self._compute_period_summary(calendar_id, target_date, target_date)
        summary["playon_count"] = playon_count
        summary["playon_earned"] = playon_earned
        summary["bot_count"] = bot_count
        summary["bot_earned"] = bot_earned

        stu_rows = await self.execute(
            """SELECT p.id, p.student_id, s.full_name, p.trainer_id, p.amount,
                      p.payment_method, p.student_comment, p.admin_comment
               FROM crm_student_payments p
               LEFT JOIN crm_students s ON s.id = p.student_id
               LEFT JOIN calendar_members cm ON cm.calendar_id = p.calendar_id AND cm.telegram_id = p.trainer_id
               LEFT JOIN calendar_users cu ON cu.telegram_id = p.trainer_id
               WHERE p.calendar_id=? AND p.paid_at=? AND COALESCE(p.status, 'active')='active'
                 AND COALESCE(cm.employment_type, 'club') != 'rent'
                 AND COALESCE(cu.is_independent, 0) = 0""",
            (calendar_id, target_date),
            fetchall=True,
        ) or []
        club_student_payments = [
            {
                "id": r[0], "student_id": r[1], "student_name": r[2], "trainer_id": r[3],
                "amount": r[4], "payment_method": r[5], "student_comment": r[6], "admin_comment": r[7],
            }
            for r in stu_rows
        ]

        rent_rows = await self.execute(
            """SELECT rp.id, rp.trainer_id, cu.full_name, rp.amount, rp.payment_method, rp.comment
               FROM crm_trainer_rent_payments rp
               LEFT JOIN calendar_users cu ON cu.telegram_id = rp.trainer_id
               WHERE rp.calendar_id=? AND rp.paid_at=? AND COALESCE(rp.status, 'active')='active'""",
            (calendar_id, target_date),
            fetchall=True,
        ) or []
        trainer_rent_payments = [
            {
                "id": r[0], "trainer_id": r[1], "trainer_name": r[2],
                "amount": r[3], "payment_method": r[4], "comment": r[5],
            }
            for r in rent_rows
        ]

        return {
            "calendar_id": calendar_id,
            "date": target_date,
            "summary": summary,
            "bookings": bookings,
            "club_student_payments": club_student_payments,
            "trainer_rent_payments": trainer_rent_payments,
        }

    async def get_finance_export_data(self, calendar_id: str, from_date: str, to_date: str) -> dict:
        stats = await self.get_extended_monthly_stats(calendar_id, from_date, to_date)
        trainers = await self.get_trainer_stats_breakdown(calendar_id, from_date, to_date)
        expenses = await self.list_club_expenses(calendar_id, from_date, to_date)
        payouts = await self.list_salary_payouts(calendar_id, from_date=from_date, to_date=to_date)
        refunds = await self.list_refunds(calendar_id, from_date, to_date)
        rent_payments = await self.get_trainer_rent_payments(calendar_id, from_date, to_date)

        stu_pay_rows = await self.execute(
            """SELECT p.id, s.full_name, cu.full_name, p.amount, p.paid_at, p.payment_method,
                      p.status, p.student_comment, p.admin_comment
               FROM crm_student_payments p
               LEFT JOIN crm_students s ON s.id = p.student_id
               LEFT JOIN calendar_members cm ON cm.calendar_id = p.calendar_id AND cm.telegram_id = p.trainer_id
               LEFT JOIN calendar_users cu ON cu.telegram_id = p.trainer_id
               WHERE p.calendar_id=? AND p.paid_at BETWEEN ? AND ?
                 AND COALESCE(cm.employment_type, 'club') != 'rent'
                 AND COALESCE(cu.is_independent, 0) = 0
               ORDER BY p.paid_at DESC, p.id DESC""",
            (calendar_id, from_date, to_date),
            fetchall=True,
        ) or []

        # Лист «Абонементы» в формате таблицы клуба (все клубные ученики корта)
        cal_row = await self.execute("SELECT name FROM calendars WHERE id=?", (calendar_id,), fetchone=True)
        calendar_name = cal_row[0] if cal_row else calendar_id

        all_stu_rows = await self.execute(
            """SELECT s.id, s.full_name, s.subscription_start_date, s.next_payment_date,
                      s.status, COALESCE(s.billing_type, 'subscription'), s.payment_amount,
                      s.phone, s.notes,
                      (SELECT GROUP_CONCAT(g.name, ', ')
                       FROM crm_group_members gm
                       JOIN crm_groups g ON g.id = gm.group_id
                       WHERE gm.student_id = s.id) as group_names
               FROM crm_students s
               LEFT JOIN calendar_members cm ON cm.calendar_id = s.calendar_id AND cm.telegram_id = s.trainer_id
               LEFT JOIN calendar_users cu ON cu.telegram_id = s.trainer_id
               WHERE s.calendar_id=?
                 AND COALESCE(cm.employment_type, 'club') != 'rent'
                 AND COALESCE(cu.is_independent, 0) = 0
               ORDER BY s.full_name ASC""",
            (calendar_id,),
            fetchall=True,
        ) or []
        subscriptions = []
        for idx, (s_id, s_name, s_sub_start, s_npd, s_status, s_bill, s_amt, s_phone, s_notes, s_groups) in enumerate(all_stu_rows, start=1):
            last_p = await self.execute(
                """SELECT paid_at, amount, payment_method, COALESCE(admin_comment, student_comment, comment)
                   FROM crm_student_payments
                   WHERE student_id=? AND COALESCE(status, 'active')='active' AND paid_at BETWEEN ? AND ?
                   ORDER BY paid_at DESC, id DESC LIMIT 1""",
                (s_id, from_date, to_date),
                fetchone=True,
            )
            is_paid = last_p is not None and s_status != "waiting_for_payment"
            paid_at_val = last_p[0] if last_p else ""
            paid_amt = last_p[1] if last_p else 0
            debt_amt = (s_amt or 0) if (not is_paid and s_bill != "per_session" and s_status != "paused") else 0
            pm_val = last_p[2] if last_p else ""
            comment_val = (last_p[3] if last_p and last_p[3] else s_notes) or ""
            subscriptions.append([
                idx,
                calendar_name,
                s_groups or ("Разовые" if s_bill == "per_session" else "Индивидуально"),
                s_name,
                s_sub_start or "",
                s_npd or "",
                paid_at_val,
                "TRUE" if is_paid else ("PAUSED" if s_status == "paused" else "FALSE"),
                paid_amt,
                debt_amt,
                pm_val or "",
                s_phone or "",
                comment_val,
            ])

        ledger_data = await self.get_finance_ledger(calendar_id, from_date, to_date, limit=5000, offset=0)

        return {
            "calendar_name": calendar_name,
            "stats": stats,
            "trainers": trainers,
            "subscriptions": subscriptions,
            "student_payments": stu_pay_rows,
            "rent_payments": rent_payments,
            "expenses": expenses,
            "payouts": payouts,
            "refunds": refunds,
            "ledger": ledger_data["items"],
        }

    async def get_payments_overview(
        self,
        requester_id: int,
        calendar_id: Optional[str] = None,
        group_id: Optional[int] = None,
        without_group: bool = False,
        trainer_id: Optional[int] = None,
        payment_state: str = "all",
        q: str = "",
        from_date: Optional[str] = None,
        to_date: Optional[str] = None,
    ) -> dict:
        where_parts = ["COALESCE(status, '') != 'archived'"]
        params: list = []
        if calendar_id:
            where_parts.append("(calendar_id=? OR calendar_id IS NULL)")
            params.append(calendar_id)
        if trainer_id is not None:
            where_parts.append("trainer_id=?")
            params.append(trainer_id)
        if group_id is not None:
            where_parts.append("id IN (SELECT student_id FROM crm_group_members WHERE group_id=?)")
            params.append(group_id)
        elif without_group:
            where_parts.append("id NOT IN (SELECT student_id FROM crm_group_members)")

        sql = f"SELECT {self._STUDENT_SELECT_COLS} FROM crm_students WHERE {' AND '.join(where_parts)} ORDER BY full_name ASC"
        rows = await self.execute(sql, tuple(params), fetchall=True) or []

        q_norm = q.strip().casefold()
        q_digits = "".join(ch for ch in q if ch.isdigit())

        accessible: List[dict] = []
        for r in rows:
            stu = self._student_row_to_dict(r)
            if not await self.can_access_student_finances(requester_id, stu):
                continue
            if q_norm:
                name_match = q_norm in (stu["full_name"] or "").casefold()
                phone_digits = "".join(ch for ch in (stu["phone"] or "") if ch.isdigit())
                phone_match = bool(q_digits and q_digits in phone_digits)
                if not (name_match or phone_match):
                    continue
            accessible.append(stu)

        stu_ids = [s["id"] for s in accessible]
        groups_map = await self._load_student_groups_map(stu_ids)
        cal_names = await self._load_calendar_names_map()

        tr_rows = await self.execute("SELECT telegram_id, full_name FROM calendar_users", fetchall=True) or []
        tr_names = {r[0]: r[1] for r in tr_rows}

        # Последний активный платёж для каждого ученика (1 батч-запрос)
        last_pay_map: Dict[int, dict] = {}
        if stu_ids:
            ph = ", ".join("?" * len(stu_ids))
            p_where = [f"student_id IN ({ph})", "COALESCE(status, 'active') = 'active'"]
            p_params: list = list(stu_ids)
            if from_date:
                p_where.append("paid_at >= ?")
                p_params.append(from_date)
            if to_date:
                p_where.append("paid_at <= ?")
                p_params.append(to_date)
            p_rows = await self.execute(
                f"""SELECT student_id, amount, paid_at, payment_method,
                           COALESCE(student_comment, comment), admin_comment
                    FROM crm_student_payments
                    WHERE {' AND '.join(p_where)}
                    ORDER BY paid_at DESC, id DESC""",
                tuple(p_params),
                fetchall=True,
            ) or []
            for sid, amt, p_at, pm, s_comm, a_comm in p_rows:
                if sid not in last_pay_map:
                    last_pay_map[sid] = {
                        "amount": amt,
                        "paid_at": p_at,
                        "payment_method": pm,
                        "student_comment": s_comm,
                        "admin_comment": a_comm,
                    }

        today = datetime.now(tashkent_tz).date()
        counts = {"all": 0, "paid": 0, "debtors": 0, "overdue": 0, "paused": 0, "per_session": 0}
        enriched: List[dict] = []
        total_paid_amount = 0.0
        total_debt_amount = 0.0

        for stu in accessible:
            sid = stu["id"]
            lp = last_pay_map.get(sid)
            is_per_session = stu.get("billing_type") == "per_session"
            is_paused = stu.get("status") == "paused"

            days_until = None
            if stu.get("next_payment_date"):
                try:
                    days_until = (date.fromisoformat(stu["next_payment_date"]) - today).days
                except ValueError:
                    pass

            is_overdue = (
                not is_per_session
                and not is_paused
                and (stu.get("status") == "waiting_for_payment" or (days_until is not None and days_until < 0))
            )
            is_debtor = (
                not is_per_session
                and not is_paused
                and (
                    is_overdue
                    or (days_until is not None and days_until <= 7)
                    or (lp is None and stu.get("status") != "active")
                )
            )
            is_paid = (lp is not None) and (stu.get("status") != "waiting_for_payment") and not is_paused

            counts["all"] += 1
            if is_paused:
                counts["paused"] += 1
            elif is_per_session:
                counts["per_session"] += 1
            else:
                if is_paid:
                    counts["paid"] += 1
                if is_debtor:
                    counts["debtors"] += 1
                if is_overdue:
                    counts["overdue"] += 1

            item = {
                "id": sid,
                "full_name": stu["full_name"],
                "phone": stu["phone"],
                "calendar_id": stu.get("calendar_id"),
                "calendar_name": cal_names.get(stu["calendar_id"]) if stu.get("calendar_id") else None,
                "groups": groups_map.get(sid, []),
                "trainer_id": stu.get("trainer_id"),
                "trainer_name": tr_names.get(stu["trainer_id"]) if stu.get("trainer_id") else None,
                "billing_type": stu.get("billing_type", "subscription"),
                "status": stu.get("status"),
                "subscription_start_date": stu.get("subscription_start_date"),
                "next_payment_date": stu.get("next_payment_date"),
                "days_until_payment": days_until,
                "payment_amount": stu.get("payment_amount"),
                "last_paid_at": lp["paid_at"] if lp else None,
                "last_paid_amount": lp["amount"] if lp else None,
                "last_payment_method": lp["payment_method"] if lp else None,
                "last_student_comment": lp["student_comment"] if lp else None,
                "last_admin_comment": lp["admin_comment"] if lp else None,
                "notes": stu.get("notes"),
                "is_paid": is_paid,
                "is_debtor": is_debtor,
                "is_overdue": is_overdue,
            }

            if payment_state == "paid" and not is_paid:
                continue
            if payment_state == "debtors" and not is_debtor:
                continue
            if payment_state == "overdue" and not is_overdue:
                continue
            if payment_state == "paused" and not is_paused:
                continue
            if payment_state == "per_session" and not is_per_session:
                continue

            if lp:
                total_paid_amount += lp["amount"] or 0.0
            if is_debtor:
                total_debt_amount += stu.get("payment_amount") or 0.0
            enriched.append(item)

        return {
            "counts": counts,
            "summary": {
                "total_students": len(enriched),
                "paid_count": sum(1 for x in enriched if x["is_paid"]),
                "debtors_count": sum(1 for x in enriched if x["is_debtor"]),
                "paused_count": sum(1 for x in enriched if x["status"] == "paused"),
                "total_paid_amount": total_paid_amount,
                "total_debt_amount": total_debt_amount,
            },
            "items": enriched,
        }

    # ── Ledger, Timeseries, Owner Overview, Rent Debtors, Trainer Finance ──

    async def get_finance_ledger(
        self,
        calendar_id: str,
        from_date: str,
        to_date: str,
        entry_type: Optional[str] = None,
        payment_method: Optional[str] = None,
        category: Optional[str] = None,
        limit: int = 50,
        offset: int = 0,
    ) -> dict:
        items: List[dict] = []

        if entry_type in (None, "booking") and not payment_method and not category:
            b_rows = await self.execute(
                """SELECT rowid, booking_date, time_slot, COALESCE(price, 0), telegram_id, booking_id
                   FROM bookings
                   WHERE location=? AND booking_date BETWEEN ? AND ?""",
                (calendar_id, from_date, to_date),
                fetchall=True,
            ) or []
            for r_id, b_date, t_slot, price, tg_id, b_id in b_rows:
                src = "PlayOn" if tg_id == 0 else "Бот"
                items.append({
                    "id": f"booking:{r_id}",
                    "entry_type": "booking",
                    "direction": "in",
                    "date": b_date,
                    "amount": price or 0.0,
                    "payment_method": None,
                    "category": None,
                    "title": f"Бронь корта ({src}) {t_slot or ''}".strip(),
                    "comment": b_id,
                    "ref_id": r_id,
                })

        if entry_type in (None, "student_payment") and not category:
            sql = """SELECT p.id, p.paid_at, p.amount, p.payment_method,
                            s.full_name, cu.full_name, COALESCE(p.student_comment, p.comment), p.admin_comment
                     FROM crm_student_payments p
                     LEFT JOIN crm_students s ON s.id = p.student_id
                     LEFT JOIN calendar_members cm ON cm.calendar_id = p.calendar_id AND cm.telegram_id = p.trainer_id
                     LEFT JOIN calendar_users cu ON cu.telegram_id = p.trainer_id
                     WHERE p.calendar_id=? AND COALESCE(p.status, 'active')='active'
                       AND p.paid_at BETWEEN ? AND ?
                       AND COALESCE(cm.employment_type, 'club') != 'rent'
                       AND COALESCE(cu.is_independent, 0) = 0"""
            params: list = [calendar_id, from_date, to_date]
            if payment_method:
                sql += " AND COALESCE(p.payment_method, 'unknown') = ?"
                params.append(payment_method)
            for p_id, p_at, amt, pm, s_name, tr_name, s_comm, a_comm in (await self.execute(sql, tuple(params), fetchall=True) or []):
                items.append({
                    "id": f"student_payment:{p_id}",
                    "entry_type": "student_payment",
                    "direction": "in",
                    "date": p_at,
                    "amount": amt or 0.0,
                    "payment_method": pm,
                    "category": None,
                    "title": f"Оплата ученика: {s_name or '—'}" + (f" (тренер {tr_name})" if tr_name else ""),
                    "comment": a_comm or s_comm,
                    "ref_id": p_id,
                })

        if entry_type in (None, "trainer_rent") and not category:
            sql = """SELECT rp.id, rp.paid_at, rp.amount, rp.payment_method, cu.full_name, rp.comment
                     FROM crm_trainer_rent_payments rp
                     LEFT JOIN calendar_users cu ON cu.telegram_id = rp.trainer_id
                     WHERE rp.calendar_id=? AND COALESCE(rp.status, 'active')='active'
                       AND rp.paid_at BETWEEN ? AND ?"""
            params = [calendar_id, from_date, to_date]
            if payment_method:
                sql += " AND COALESCE(rp.payment_method, 'unknown') = ?"
                params.append(payment_method)
            for rp_id, p_at, amt, pm, tr_name, comm in (await self.execute(sql, tuple(params), fetchall=True) or []):
                items.append({
                    "id": f"trainer_rent:{rp_id}",
                    "entry_type": "trainer_rent",
                    "direction": "in",
                    "date": p_at,
                    "amount": amt or 0.0,
                    "payment_method": pm,
                    "category": None,
                    "title": f"Аренда тренера: {tr_name or '—'}",
                    "comment": comm,
                    "ref_id": rp_id,
                })

        if entry_type in (None, "club_expense"):
            sql = """SELECT id, expense_date, amount, payment_method, category, comment
                     FROM crm_club_expenses
                     WHERE calendar_id=? AND status='active' AND expense_date BETWEEN ? AND ?"""
            params = [calendar_id, from_date, to_date]
            if payment_method:
                sql += " AND COALESCE(payment_method, 'unknown') = ?"
                params.append(payment_method)
            if category:
                sql += " AND category = ?"
                params.append(category)
            for e_id, e_date, amt, pm, cat, comm in (await self.execute(sql, tuple(params), fetchall=True) or []):
                items.append({
                    "id": f"club_expense:{e_id}",
                    "entry_type": "club_expense",
                    "direction": "out",
                    "date": e_date,
                    "amount": amt or 0.0,
                    "payment_method": pm,
                    "category": cat,
                    "title": f"Расход клуба ({cat})",
                    "comment": comm,
                    "ref_id": e_id,
                })

        if entry_type in (None, "salary_payout") and not category:
            sql = """SELECT sp.id, sp.paid_at, sp.amount, sp.payment_method, cu.full_name,
                            sp.period_from, sp.period_to, COALESCE(sp.admin_comment, sp.trainer_comment, sp.comment)
                     FROM crm_trainer_salary_payouts sp
                     LEFT JOIN calendar_users cu ON cu.telegram_id = sp.trainer_id
                     WHERE sp.calendar_id=? AND sp.status='active' AND sp.paid_at BETWEEN ? AND ?"""
            params = [calendar_id, from_date, to_date]
            if payment_method:
                sql += " AND COALESCE(sp.payment_method, 'unknown') = ?"
                params.append(payment_method)
            for sp_id, p_at, amt, pm, tr_name, pf, pt, comm in (await self.execute(sql, tuple(params), fetchall=True) or []):
                per_lbl = f" ({pf}..{pt})" if (pf or pt) else ""
                items.append({
                    "id": f"salary_payout:{sp_id}",
                    "entry_type": "salary_payout",
                    "direction": "out",
                    "date": p_at,
                    "amount": amt or 0.0,
                    "payment_method": pm,
                    "category": None,
                    "title": f"Зарплата тренеру: {tr_name or '—'}{per_lbl}",
                    "comment": comm,
                    "ref_id": sp_id,
                })

        if entry_type in (None, "refund") and not category:
            sql = """SELECT r.id, r.refund_date, r.amount, r.payment_method, r.reason, r.admin_comment, s.full_name
                     FROM crm_refunds r
                     LEFT JOIN crm_students s ON s.id = r.student_id
                     WHERE r.calendar_id=? AND r.status='active' AND r.refund_date BETWEEN ? AND ?"""
            params = [calendar_id, from_date, to_date]
            if payment_method:
                sql += " AND COALESCE(r.payment_method, 'unknown') = ?"
                params.append(payment_method)
            for r_id, r_date, amt, pm, reason, a_comm, s_name in (await self.execute(sql, tuple(params), fetchall=True) or []):
                items.append({
                    "id": f"refund:{r_id}",
                    "entry_type": "refund",
                    "direction": "out",
                    "date": r_date,
                    "amount": amt or 0.0,
                    "payment_method": pm,
                    "category": None,
                    "title": f"Возврат{': ' + s_name if s_name else ''} — {reason}",
                    "comment": a_comm,
                    "ref_id": r_id,
                })

        items.sort(key=lambda x: (x["date"] or "", x["ref_id"] or 0), reverse=True)
        total = len(items)
        return {
            "total": total,
            "limit": limit,
            "offset": offset,
            "items": items[offset:offset + limit],
        }

    async def get_finance_timeseries(
        self, calendar_id: str, from_date: str, to_date: str, group_by: str = "day"
    ) -> List[dict]:
        key_expr = "substr({col}, 1, 7)" if group_by == "month" else "{col}"
        buckets: Dict[str, dict] = {}

        def _ensure_bucket(k: str) -> dict:
            if k not in buckets:
                buckets[k] = {"period": k, "earned": 0.0, "refunds": 0.0, "expenses": 0.0, "salaries": 0.0, "net_profit": 0.0}
            return buckets[k]

        # Pre-fill continuous axis
        d_cur = date.fromisoformat(from_date)
        d_end = date.fromisoformat(to_date)
        if group_by == "month":
            y, m = d_cur.year, d_cur.month
            while (y, m) <= (d_end.year, d_end.month):
                _ensure_bucket(f"{y:04d}-{m:02d}")
                m += 1
                if m > 12:
                    m = 1
                    y += 1
        else:
            while d_cur <= d_end:
                _ensure_bucket(d_cur.isoformat())
                d_cur += timedelta(days=1)

        # 1. Bookings
        for k, amt in (await self.execute(
            f"SELECT {key_expr.format(col='booking_date')}, COALESCE(SUM(price), 0) FROM bookings WHERE location=? AND booking_date BETWEEN ? AND ? GROUP BY 1",
            (calendar_id, from_date, to_date),
            fetchall=True,
        ) or []):
            _ensure_bucket(k)["earned"] += amt or 0.0

        # 2. Club student payments
        for k, amt in (await self.execute(
            f"""SELECT {key_expr.format(col='p.paid_at')}, COALESCE(SUM(p.amount), 0)
                FROM crm_student_payments p
                LEFT JOIN calendar_members cm ON cm.calendar_id = p.calendar_id AND cm.telegram_id = p.trainer_id
                LEFT JOIN calendar_users cu ON cu.telegram_id = p.trainer_id
                WHERE p.calendar_id=? AND COALESCE(p.status, 'active')='active'
                  AND p.paid_at BETWEEN ? AND ?
                  AND COALESCE(cm.employment_type, 'club') != 'rent'
                  AND COALESCE(cu.is_independent, 0) = 0
                GROUP BY 1""",
            (calendar_id, from_date, to_date),
            fetchall=True,
        ) or []):
            _ensure_bucket(k)["earned"] += amt or 0.0

        # 3. Rent payments
        for k, amt in (await self.execute(
            f"SELECT {key_expr.format(col='paid_at')}, COALESCE(SUM(amount), 0) FROM crm_trainer_rent_payments WHERE calendar_id=? AND COALESCE(status, 'active')='active' AND paid_at BETWEEN ? AND ? GROUP BY 1",
            (calendar_id, from_date, to_date),
            fetchall=True,
        ) or []):
            _ensure_bucket(k)["earned"] += amt or 0.0

        # 4. Refunds, expenses, salaries
        for tbl, d_col, field in (
            ("crm_refunds", "refund_date", "refunds"),
            ("crm_club_expenses", "expense_date", "expenses"),
            ("crm_trainer_salary_payouts", "paid_at", "salaries"),
        ):
            for k, amt in (await self.execute(
                f"SELECT {key_expr.format(col=d_col)}, COALESCE(SUM(amount), 0) FROM {tbl} WHERE calendar_id=? AND status='active' AND {d_col} BETWEEN ? AND ? GROUP BY 1",
                (calendar_id, from_date, to_date),
                fetchall=True,
            ) or []):
                _ensure_bucket(k)[field] += amt or 0.0

        res = []
        for k in sorted(buckets.keys()):
            b = buckets[k]
            b["net_profit"] = (b["earned"] - b["refunds"]) - b["expenses"] - b["salaries"]
            res.append(b)
        return res

    async def get_owner_finance_overview(self, admin_telegram_id: int, from_date: str, to_date: str) -> dict:
        cal_rows = await self.execute(
            """SELECT c.id, c.name
               FROM calendars c
               JOIN calendar_members cm ON cm.calendar_id = c.id
               WHERE cm.telegram_id = ? AND cm.role = 'admin'
               ORDER BY c.name ASC""",
            (admin_telegram_id,),
            fetchall=True,
        ) or []

        totals = {
            "total_bookings": 0,
            "bookings_earned": 0.0,
            "trainer_rent_earned": 0.0,
            "club_students_earned": 0.0,
            "total_earned": 0.0,
            "refunds_total": 0.0,
            "expenses_total": 0.0,
            "salaries_total": 0.0,
            "net_profit": 0.0,
        }
        calendars = []
        for cal_id, cal_name in cal_rows:
            s = await self._compute_period_summary(cal_id, from_date, to_date)
            for k in totals:
                totals[k] += s[k]
            calendars.append({"calendar_id": cal_id, "calendar_name": cal_name, **s})

        return {
            "from_date": from_date,
            "to_date": to_date,
            "totals": totals,
            "calendars": calendars,
        }

    async def get_trainer_rent_debtors(self, calendar_id: str) -> List[dict]:
        today_dt = datetime.now(tashkent_tz).date()
        today_str = today_dt.isoformat()
        members = await self.get_calendar_members_detailed(calendar_id)
        result = []
        for m in members:
            if m["role"] == "admin" and not m.get("is_trainer", False):
                continue
            if m["employment_type"] != "rent" and not m["is_independent"]:
                continue
            tid = m["telegram_id"]
            last_row = await self.execute(
                """SELECT paid_at, amount, next_payment_date, payment_method, comment
                   FROM crm_trainer_rent_payments
                   WHERE calendar_id=? AND trainer_id=? AND COALESCE(status, 'active')='active'
                   ORDER BY paid_at DESC, id DESC LIMIT 1""",
                (calendar_id, tid),
                fetchone=True,
            )
            npd = last_row[2] if last_row else None
            is_overdue = bool(npd and npd < today_str)
            days_overdue = 0
            if npd:
                try:
                    days_overdue = max(0, (today_dt - date.fromisoformat(npd)).days)
                except Exception:
                    days_overdue = 0
            result.append({
                "trainer_id": tid,
                "full_name": m["full_name"],
                "username": m.get("username"),
                "phone": m.get("phone"),
                "employment_type": m["employment_type"],
                "is_independent": m["is_independent"],
                "last_paid_at": last_row[0] if last_row else None,
                "last_amount": last_row[1] if last_row else None,
                "next_payment_date": npd,
                "is_overdue": is_overdue,
                "days_overdue": days_overdue,
                "has_ever_paid": last_row is not None,
            })
        result.sort(key=lambda x: (not x["is_overdue"], -x["days_overdue"], x["full_name"] or ""))
        return result

    async def get_trainer_finance_summary(self, trainer_id: int, from_date: str, to_date: str) -> dict:
        earnings = await self.get_trainer_earnings(trainer_id, from_date=from_date, to_date=to_date)
        # Убираем admin_comment из student payments для тренера
        for p in earnings["payments"]:
            p.pop("admin_comment", None)

        cal_rows = await self.execute(
            """SELECT cm.calendar_id, c.name, COALESCE(cm.employment_type, 'club'), COALESCE(cu.is_independent, 0)
               FROM calendar_members cm
               JOIN calendars c ON c.id = cm.calendar_id
               JOIN calendar_users cu ON cu.telegram_id = cm.telegram_id
               WHERE cm.telegram_id = ?
               ORDER BY c.name ASC""",
            (trainer_id,),
            fetchall=True,
        ) or []

        calendars = []
        for cal_id, cal_name, emp_type, is_ind in cal_rows:
            if emp_type == "rent" or is_ind == 1:
                rent_rows = await self.execute(
                    """SELECT id, amount, paid_at, next_payment_date, payment_method, comment
                       FROM crm_trainer_rent_payments
                       WHERE calendar_id=? AND trainer_id=? AND COALESCE(status, 'active')='active'
                         AND paid_at BETWEEN ? AND ?
                       ORDER BY paid_at DESC, id DESC""",
                    (cal_id, trainer_id, from_date, to_date),
                    fetchall=True,
                ) or []
                latest_npd_row = await self.execute(
                    """SELECT next_payment_date FROM crm_trainer_rent_payments
                       WHERE calendar_id=? AND trainer_id=? AND COALESCE(status, 'active')='active'
                       ORDER BY paid_at DESC, id DESC LIMIT 1""",
                    (cal_id, trainer_id),
                    fetchone=True,
                )
                calendars.append({
                    "calendar_id": cal_id,
                    "calendar_name": cal_name,
                    "mode": "rent",
                    "rent_paid_period": sum(r[1] or 0 for r in rent_rows),
                    "next_payment_date": latest_npd_row[0] if latest_npd_row else None,
                    "rent_payments": [
                        {
                            "id": r[0], "amount": r[1], "paid_at": r[2],
                            "next_payment_date": r[3], "payment_method": r[4], "comment": r[5],
                        }
                        for r in rent_rows
                    ],
                })
            else:
                tr_rates = await self.list_salary_rates(cal_id, trainer_id=trainer_id)
                cur_acc = await self._calc_trainer_salary_accrued(cal_id, trainer_id, tr_rates, from_date, to_date)
                cum_acc = await self._calc_trainer_salary_accrued(cal_id, trainer_id, tr_rates, None, to_date)

                payouts_raw = await self.list_salary_payouts(cal_id, trainer_id=trainer_id, from_date=from_date, to_date=to_date)
                active_payouts = [p for p in payouts_raw if p["status"] == "active"]
                salary_paid = sum(p["amount"] or 0 for p in active_payouts)

                cum_p_row = await self.execute(
                    """SELECT COALESCE(SUM(amount), 0) FROM crm_trainer_salary_payouts
                       WHERE calendar_id=? AND trainer_id=? AND status='active' AND paid_at <= ?""",
                    (cal_id, trainer_id, to_date),
                    fetchone=True,
                )
                cum_salary_paid = cum_p_row[0] if cum_p_row else 0

                # Скрываем admin_comment от тренера
                sanitized_payouts = [
                    {
                        "id": p["id"],
                        "amount": p["amount"],
                        "paid_at": p["paid_at"],
                        "period_from": p["period_from"],
                        "period_to": p["period_to"],
                        "payment_method": p["payment_method"],
                        "comment": p["trainer_comment"],
                        "trainer_comment": p["trainer_comment"],
                    }
                    for p in active_payouts
                ]
                calendars.append({
                    "calendar_id": cal_id,
                    "calendar_name": cal_name,
                    "mode": "club",
                    "club_students_earned": cur_acc["club_earned"],
                    "payments_count": cur_acc["payments_count"],
                    "attended_sessions": cur_acc["attended_sessions"],
                    "current_rate": cur_acc["current_rate"],
                    "estimated_salary": cur_acc["estimated_salary"],
                    "salary_paid": salary_paid,
                    "balance_due": round(cur_acc["estimated_salary"] - salary_paid, 2),
                    "cumulative_balance_due": round(cum_acc["estimated_salary"] - cum_salary_paid, 2),
                    "payouts": sanitized_payouts,
                })

        return {
            "trainer_id": trainer_id,
            "from_date": from_date,
            "to_date": to_date,
            "student_earnings": {
                "total_earned": earnings["total_earned"],
                "gross_earned": earnings["gross_earned"],
                "refunded_total": earnings["refunded_total"],
                "payments_count": earnings["payments_count"],
            },
            "calendars": calendars,
        }
