# calendar_api/crm.py
import logging
import traceback
from datetime import date, datetime
from typing import Literal, Optional
from zoneinfo import ZoneInfo

from aiogram.types import BufferedInputFile
from fastapi import APIRouter, Depends, Header, HTTPException, Query, Response

from calendar_api.auth import get_all_content_admin_ids, is_user_admin, require_content_admin
from calendar_api.crm_scheduler import _send_tg_message, notify_trainer_attendance_change
from calendar_api.excel_export import build_finance_workbook
from calendar_api.helpers import require_calendar_access
from config.crm import (
    AttendanceUpsert,
    CalendarMemberUpdate,
    CalendarUserAdminUpdate,
    ClubExpenseCreate,
    GroupCreate,
    GroupUpdate,
    PauseSubscriptionRequest,
    PollRulesUpdate,
    RefundCreate,
    SalaryPayoutCreate,
    SalaryRateCreate,
    StudentCreate,
    StudentPanelAttendanceRequest,
    StudentPanelSettingsUpdate,
    StudentPaymentUpdate,
    StudentUpdate,
    TrainerRentPaymentCreate,
    VoidPaymentRequest,
)
from database.crm_db import CANCELLATION_REASONS
from database.database import db
from utils import notify_admin

logger = logging.getLogger(__name__)
tashkent_tz = ZoneInfo("Asia/Tashkent")

router = APIRouter(prefix="/v1/crm", tags=["CRM"])


async def _require_student_access(student_id: int, telegram_id: int) -> dict:
    stu = await db.get_crm_student(student_id)
    if not stu:
        raise HTTPException(status_code=404, detail="Student not found")
    if not await db.can_access_student_finances(telegram_id, stu):
        raise HTTPException(status_code=403, detail="Access denied to this student")
    return stu


# ─── 1. Students & Smart Search ──────────────────────────────────────────────

@router.get("/students/search")
async def search_students(
    q: str = Query(default=""),
    calendar_id: Optional[str] = Query(default=None),
    status: Optional[str] = Query(default=None),
    billing_type: Optional[str] = Query(default=None),
    group_id: Optional[int] = Query(default=None),
    without_group: bool = Query(default=False),
    trainer_id: Optional[int] = Query(default=None),
    day_of_week: Optional[int] = Query(default=None, ge=0, le=6),
    time_from: Optional[str] = Query(default=None, description="HH:MM"),
    time_to: Optional[str] = Query(default=None, description="HH:MM"),
    limit: int = Query(default=30, ge=1, le=200),
    telegram_id: int = Header(..., alias="X-Telegram-Id"),
):
    return await db.search_crm_students(
        telegram_id,
        q=q,
        calendar_id=calendar_id,
        status=status,
        billing_type=billing_type,
        group_id=group_id,
        without_group=without_group,
        trainer_id=trainer_id,
        day_of_week=day_of_week,
        time_from=time_from,
        time_to=time_to,
        limit=limit,
    )


@router.post("/students", status_code=201)
async def create_student(
    body: StudentCreate,
    telegram_id: int = Header(..., alias="X-Telegram-Id"),
):
    return await db.create_crm_student(
        full_name=body.full_name,
        created_by=telegram_id,
        phone=body.phone,
        status=body.status,
        billing_type=body.billing_type,
        subscription_start_date=body.subscription_start_date.isoformat() if body.subscription_start_date else None,
        next_payment_date=body.next_payment_date.isoformat() if body.next_payment_date else None,
        payment_amount=body.payment_amount,
        trainer_id=body.trainer_id,
        calendar_id=body.calendar_id,
        notes=body.notes,
        coach_comment=body.coach_comment,
        skill_level=body.skill_level,
    )


@router.get("/students/{student_id}")
async def get_student(
    student_id: int,
    telegram_id: int = Header(..., alias="X-Telegram-Id"),
):
    return await _require_student_access(student_id, telegram_id)


@router.patch("/students/{student_id}")
async def update_student(
    student_id: int,
    body: StudentUpdate,
    telegram_id: int = Header(..., alias="X-Telegram-Id"),
):
    await _require_student_access(student_id, telegram_id)
    data = body.model_dump(exclude_unset=True)
    if "subscription_start_date" in data and data["subscription_start_date"] is not None:
        data["subscription_start_date"] = data["subscription_start_date"].isoformat()
    if "next_payment_date" in data and data["next_payment_date"] is not None:
        data["next_payment_date"] = data["next_payment_date"].isoformat()
    updated = await db.update_crm_student(student_id, data)
    if not updated:
        raise HTTPException(status_code=404, detail="Student not found")
    return updated


@router.delete("/students/{student_id}")
async def delete_student(
    student_id: int,
    telegram_id: int = Header(..., alias="X-Telegram-Id"),
):
    await _require_student_access(student_id, telegram_id)
    await db.delete_crm_student(student_id)
    return {"message": "Student deleted", "id": student_id}


# ─── 2. Groups ───────────────────────────────────────────────────────────────

@router.get("/groups")
async def list_groups(
    calendar_id: Optional[str] = Query(default=None),
    telegram_id: int = Header(..., alias="X-Telegram-Id"),
):
    return await db.list_crm_groups(telegram_id, calendar_id=calendar_id)


@router.post("/groups", status_code=201)
async def create_group(
    body: GroupCreate,
    telegram_id: int = Header(..., alias="X-Telegram-Id"),
):
    eff_trainer = body.trainer_id if body.trainer_id is not None else telegram_id
    return await db.create_crm_group(
        name=body.name,
        trainer_id=eff_trainer,
        calendar_id=body.calendar_id,
        notes=body.notes,
        student_ids=body.student_ids,
    )


@router.get("/groups/{group_id}")
async def get_group(
    group_id: int,
    telegram_id: int = Header(..., alias="X-Telegram-Id"),
):
    grp = await db.get_crm_group(group_id)
    if not grp:
        raise HTTPException(status_code=404, detail="Group not found")
    if not await db.can_access_student_finances(telegram_id, grp):
        raise HTTPException(status_code=403, detail="Access denied")
    return grp


@router.patch("/groups/{group_id}")
async def update_group(
    group_id: int,
    body: GroupUpdate,
    telegram_id: int = Header(..., alias="X-Telegram-Id"),
):
    grp = await db.get_crm_group(group_id)
    if not grp:
        raise HTTPException(status_code=404, detail="Group not found")
    if not await db.can_access_student_finances(telegram_id, grp):
        raise HTTPException(status_code=403, detail="Access denied")
    updated = await db.update_crm_group(group_id, body.model_dump(exclude_unset=True))
    return updated


@router.delete("/groups/{group_id}")
async def delete_group(
    group_id: int,
    telegram_id: int = Header(..., alias="X-Telegram-Id"),
):
    grp = await db.get_crm_group(group_id)
    if not grp:
        raise HTTPException(status_code=404, detail="Group not found")
    if not await db.can_access_student_finances(telegram_id, grp):
        raise HTTPException(status_code=403, detail="Access denied")
    await db.delete_crm_group(group_id)
    return {"message": "Group deleted", "id": group_id}


# ─── 3. Payments & Finances ──────────────────────────────────────────────────

@router.get("/payments/upcoming")
async def upcoming_payments(
    calendar_id: Optional[str] = Query(default=None),
    days_ahead: int = Query(default=7, ge=0, le=365),
    telegram_id: int = Header(..., alias="X-Telegram-Id"),
):
    return await db.get_upcoming_payments(telegram_id, calendar_id=calendar_id, days_ahead=days_ahead)


@router.get("/payments/overview")
async def payments_overview(
    calendar_id: Optional[str] = Query(default=None),
    group_id: Optional[int] = Query(default=None),
    without_group: bool = Query(default=False),
    trainer_id: Optional[int] = Query(default=None),
    payment_state: str = Query(default="all", description="all | paid | debtors | overdue | paused | per_session"),
    q: str = Query(default=""),
    from_date: Optional[date] = Query(default=None),
    to_date: Optional[date] = Query(default=None),
    telegram_id: int = Header(..., alias="X-Telegram-Id"),
):
    return await db.get_payments_overview(
        requester_id=telegram_id,
        calendar_id=calendar_id,
        group_id=group_id,
        without_group=without_group,
        trainer_id=trainer_id,
        payment_state=payment_state,
        q=q,
        from_date=from_date.isoformat() if from_date else None,
        to_date=to_date.isoformat() if to_date else None,
    )


@router.patch("/students/{student_id}/payment")
async def update_student_payment(
    student_id: int,
    body: StudentPaymentUpdate,
    telegram_id: int = Header(..., alias="X-Telegram-Id"),
):
    await _require_student_access(student_id, telegram_id)
    fields_set = body.model_fields_set
    res = await db.record_student_payment_v2(
        student_id=student_id,
        payment_made=body.payment_made,
        subscription_start_date=body.subscription_start_date.isoformat() if body.subscription_start_date else None,
        update_subscription_start_date=("subscription_start_date" in fields_set),
        next_payment_date=body.next_payment_date.isoformat() if body.next_payment_date else None,
        update_next_payment_date=("next_payment_date" in fields_set),
        group_id=body.group_id,
        amount=body.amount,
        status_val=body.status,
        comment=body.comment,
        student_comment=body.student_comment,
        admin_comment=body.admin_comment,
        payment_method=body.payment_method,
        paid_at=body.paid_at.isoformat() if body.paid_at else None,
    )
    updated_stu = res["student"]
    payment = res["payment"]

    if body.payment_made and updated_stu and updated_stu.get("telegram_id"):
        try:
            amt_str = f"{int(payment['amount']):,}".replace(",", " ") if payment and payment.get("amount") else ""
            msg_lines = ["✅ Оплата подтверждена!"]
            if amt_str:
                msg_lines.append(f"💳 Сумма: {amt_str} сум")
            if updated_stu.get("next_payment_date"):
                msg_lines.append(f"📅 Следующая оплата: {updated_stu['next_payment_date']}")
            stu_note = (payment or {}).get("student_comment") or (payment or {}).get("comment")
            if stu_note:
                msg_lines.append(f"💬 Комментарий: {stu_note}")
            await _send_tg_message(updated_stu["telegram_id"], "\n".join(msg_lines))
        except Exception:
            await notify_admin("update_student_payment_notify", traceback.format_exc(), {"student_id": student_id})

    return updated_stu


@router.post("/students/{student_id}/pause")
async def pause_student_subscription(
    student_id: int,
    body: Optional[PauseSubscriptionRequest] = None,
    telegram_id: int = Header(..., alias="X-Telegram-Id"),
):
    await _require_student_access(student_id, telegram_id)
    res = await db.pause_student_subscription(student_id, reason=body.reason if body else None)
    if res["status"] == "per_session":
        raise HTTPException(status_code=422, detail="Cannot pause a per_session student")
    return res["student"]


@router.post("/students/{student_id}/resume")
async def resume_student_subscription(
    student_id: int,
    telegram_id: int = Header(..., alias="X-Telegram-Id"),
):
    await _require_student_access(student_id, telegram_id)
    res = await db.resume_student_subscription(student_id)
    if res["status"] == "not_paused":
        raise HTTPException(status_code=409, detail="Student subscription is not paused")
    return res


@router.get("/students/{student_id}/payments")
async def get_student_payments(
    student_id: int,
    telegram_id: int = Header(..., alias="X-Telegram-Id"),
):
    await _require_student_access(student_id, telegram_id)
    return await db.get_student_payments_history(student_id)


@router.post("/student-payments/{payment_id}/void")
async def void_student_payment(
    payment_id: int,
    body: VoidPaymentRequest,
    telegram_id: int = Header(..., alias="X-Telegram-Id"),
):
    payment = await db.get_student_payment_by_id(payment_id)
    if not payment:
        raise HTTPException(status_code=404, detail="Student payment not found")
    await _require_student_access(payment["student_id"], telegram_id)
    res = await db.void_student_payment(payment_id, voided_by=telegram_id, reason=body.reason)
    if res["status"] == "already_voided":
        raise HTTPException(status_code=409, detail="Payment is already voided")
    return res


@router.get("/trainers/me/earnings")
async def get_my_earnings(
    from_date: Optional[date] = Query(default=None),
    to_date: Optional[date] = Query(default=None),
    telegram_id: int = Header(..., alias="X-Telegram-Id"),
):
    return await db.get_trainer_earnings(
        trainer_id=telegram_id,
        from_date=from_date.isoformat() if from_date else None,
        to_date=to_date.isoformat() if to_date else None,
    )


@router.get("/trainers/me/finance")
async def get_my_finance(
    from_date: Optional[date] = Query(default=None),
    to_date: Optional[date] = Query(default=None),
    telegram_id: int = Header(..., alias="X-Telegram-Id"),
):
    today = datetime.now(tashkent_tz).date()
    f_d = from_date.isoformat() if from_date else today.replace(day=1).isoformat()
    t_d = to_date.isoformat() if to_date else today.isoformat()
    if f_d > t_d:
        raise HTTPException(status_code=422, detail="from_date must be <= to_date")
    return await db.get_trainer_finance_summary(telegram_id, f_d, t_d)


@router.get("/finance/overview")
async def get_owner_finance_overview(
    from_date: Optional[date] = Query(default=None),
    to_date: Optional[date] = Query(default=None),
    telegram_id: int = Header(..., alias="X-Telegram-Id"),
):
    today = datetime.now(tashkent_tz).date()
    f_d = from_date.isoformat() if from_date else today.replace(day=1).isoformat()
    t_d = to_date.isoformat() if to_date else today.isoformat()
    if f_d > t_d:
        raise HTTPException(status_code=422, detail="from_date must be <= to_date")
    return await db.get_owner_finance_overview(telegram_id, f_d, t_d)


@router.get("/calendars/{calendar_id}/finance/ledger")
async def get_calendar_finance_ledger(
    calendar_id: str,
    from_date: Optional[date] = Query(default=None),
    to_date: Optional[date] = Query(default=None),
    entry_type: Optional[Literal["booking", "student_payment", "trainer_rent", "club_expense", "salary_payout", "refund"]] = Query(default=None),
    payment_method: Optional[str] = Query(default=None),
    category: Optional[str] = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    telegram_id: int = Header(..., alias="X-Telegram-Id"),
):
    await _require_cal_admin(calendar_id, telegram_id)
    today = datetime.now(tashkent_tz).date()
    f_d = from_date.isoformat() if from_date else today.replace(day=1).isoformat()
    t_d = to_date.isoformat() if to_date else today.isoformat()
    if f_d > t_d:
        raise HTTPException(status_code=422, detail="from_date must be <= to_date")
    return await db.get_finance_ledger(
        calendar_id, f_d, t_d,
        entry_type=entry_type,
        payment_method=payment_method,
        category=category,
        limit=limit,
        offset=offset,
    )


@router.get("/calendars/{calendar_id}/finance/timeseries")
async def get_calendar_finance_timeseries(
    calendar_id: str,
    from_date: Optional[date] = Query(default=None),
    to_date: Optional[date] = Query(default=None),
    group_by: Literal["day", "month"] = Query(default="day"),
    telegram_id: int = Header(..., alias="X-Telegram-Id"),
):
    await _require_cal_admin(calendar_id, telegram_id)
    today = datetime.now(tashkent_tz).date()
    f_d = from_date.isoformat() if from_date else today.replace(day=1).isoformat()
    t_d = to_date.isoformat() if to_date else today.isoformat()
    if f_d > t_d:
        raise HTTPException(status_code=422, detail="from_date must be <= to_date")
    return await db.get_finance_timeseries(calendar_id, f_d, t_d, group_by=group_by)


@router.get("/calendars/{calendar_id}/trainer-rent/debtors")
async def get_calendar_trainer_rent_debtors(
    calendar_id: str,
    telegram_id: int = Header(..., alias="X-Telegram-Id"),
):
    await _require_cal_admin(calendar_id, telegram_id)
    return await db.get_trainer_rent_debtors(calendar_id)


@router.post("/calendars/{calendar_id}/trainer-rent-payments", status_code=201)
async def create_trainer_rent_payment(
    calendar_id: str,
    body: TrainerRentPaymentCreate,
    telegram_id: int = Header(..., alias="X-Telegram-Id"),
):
    role = await db.get_member_role(calendar_id, telegram_id)
    if role != "admin":
        raise HTTPException(status_code=403, detail="Access denied: admin role required")
    today_str = datetime.now(tashkent_tz).date().isoformat()
    return await db.create_trainer_rent_payment(
        calendar_id=calendar_id,
        trainer_id=body.trainer_id,
        amount=body.amount,
        paid_at=body.paid_at.isoformat() if body.paid_at else today_str,
        next_payment_date=body.next_payment_date.isoformat() if body.next_payment_date else None,
        comment=body.comment,
        created_by=telegram_id,
        payment_method=body.payment_method,
        admin_comment=body.admin_comment,
    )


@router.get("/calendars/{calendar_id}/trainer-rent-payments")
async def list_trainer_rent_payments(
    calendar_id: str,
    from_date: Optional[date] = Query(default=None),
    to_date: Optional[date] = Query(default=None),
    telegram_id: int = Header(..., alias="X-Telegram-Id"),
):
    role = await db.get_member_role(calendar_id, telegram_id)
    if role != "admin":
        raise HTTPException(status_code=403, detail="Access denied: admin role required")
    return await db.get_trainer_rent_payments(
        calendar_id=calendar_id,
        from_date=from_date.isoformat() if from_date else None,
        to_date=to_date.isoformat() if to_date else None,
    )


@router.post("/calendars/{calendar_id}/trainer-rent-payments/{payment_id}/void")
async def void_trainer_rent_payment(
    calendar_id: str,
    payment_id: int,
    body: VoidPaymentRequest,
    telegram_id: int = Header(..., alias="X-Telegram-Id"),
):
    role = await db.get_member_role(calendar_id, telegram_id)
    if role != "admin":
        raise HTTPException(status_code=403, detail="Access denied: admin role required")
    res = await db.void_trainer_rent_payment(calendar_id, payment_id, voided_by=telegram_id, reason=body.reason)
    if res["status"] == "not_found":
        raise HTTPException(status_code=404, detail="Trainer rent payment not found")
    if res["status"] == "already_voided":
        raise HTTPException(status_code=409, detail="Payment is already voided")
    return res


async def _require_cal_admin(calendar_id: str, telegram_id: int) -> None:
    role = await db.get_member_role(calendar_id, telegram_id)
    if role != "admin":
        raise HTTPException(status_code=403, detail="Access denied: admin role required")


@router.get("/calendars/{calendar_id}/stats/trainers")
async def get_calendar_trainer_stats(
    calendar_id: str,
    from_date: date = Query(...),
    to_date: date = Query(...),
    telegram_id: int = Header(..., alias="X-Telegram-Id"),
):
    await _require_cal_admin(calendar_id, telegram_id)
    return await db.get_trainer_stats_breakdown(calendar_id, from_date.isoformat(), to_date.isoformat())


@router.get("/calendars/{calendar_id}/stats/groups")
async def get_calendar_group_stats(
    calendar_id: str,
    from_date: date = Query(...),
    to_date: date = Query(...),
    telegram_id: int = Header(..., alias="X-Telegram-Id"),
):
    await _require_cal_admin(calendar_id, telegram_id)
    return await db.get_group_stats_breakdown(calendar_id, from_date.isoformat(), to_date.isoformat())


@router.post("/calendars/{calendar_id}/trainer-salary-rates", status_code=201)
async def create_trainer_salary_rate(
    calendar_id: str,
    body: SalaryRateCreate,
    telegram_id: int = Header(..., alias="X-Telegram-Id"),
):
    await _require_cal_admin(calendar_id, telegram_id)
    return await db.create_salary_rate(
        calendar_id=calendar_id,
        trainer_id=body.trainer_id,
        rate_type=body.rate_type,
        rate_value=body.rate_value,
        effective_from=body.effective_from.isoformat(),
        comment=body.comment,
        created_by=telegram_id,
    )


@router.get("/calendars/{calendar_id}/trainer-salary-rates")
async def list_trainer_salary_rates(
    calendar_id: str,
    trainer_id: Optional[int] = Query(default=None),
    telegram_id: int = Header(..., alias="X-Telegram-Id"),
):
    await _require_cal_admin(calendar_id, telegram_id)
    return await db.list_salary_rates(calendar_id, trainer_id=trainer_id)


@router.post("/calendars/{calendar_id}/trainer-salary-payouts", status_code=201)
async def create_trainer_salary_payout(
    calendar_id: str,
    body: SalaryPayoutCreate,
    telegram_id: int = Header(..., alias="X-Telegram-Id"),
):
    await _require_cal_admin(calendar_id, telegram_id)
    today_str = datetime.now(tashkent_tz).date().isoformat()
    return await db.create_salary_payout(
        calendar_id=calendar_id,
        trainer_id=body.trainer_id,
        amount=body.amount,
        paid_at=body.paid_at.isoformat() if body.paid_at else today_str,
        period_from=body.period_from.isoformat() if body.period_from else None,
        period_to=body.period_to.isoformat() if body.period_to else None,
        payment_method=body.payment_method,
        comment=body.comment,
        created_by=telegram_id,
        trainer_comment=body.trainer_comment,
        admin_comment=body.admin_comment,
    )


@router.get("/calendars/{calendar_id}/trainer-salary-payouts")
async def list_trainer_salary_payouts(
    calendar_id: str,
    trainer_id: Optional[int] = Query(default=None),
    from_date: Optional[date] = Query(default=None),
    to_date: Optional[date] = Query(default=None),
    telegram_id: int = Header(..., alias="X-Telegram-Id"),
):
    await _require_cal_admin(calendar_id, telegram_id)
    return await db.list_salary_payouts(
        calendar_id,
        trainer_id=trainer_id,
        from_date=from_date.isoformat() if from_date else None,
        to_date=to_date.isoformat() if to_date else None,
    )


@router.post("/calendars/{calendar_id}/trainer-salary-payouts/{payout_id}/void")
async def void_trainer_salary_payout(
    calendar_id: str,
    payout_id: int,
    body: VoidPaymentRequest,
    telegram_id: int = Header(..., alias="X-Telegram-Id"),
):
    await _require_cal_admin(calendar_id, telegram_id)
    res = await db.void_salary_payout(calendar_id, payout_id, voided_by=telegram_id, reason=body.reason)
    if res["status"] == "not_found":
        raise HTTPException(status_code=404, detail="Salary payout not found")
    if res["status"] == "already_voided":
        raise HTTPException(status_code=409, detail="Payout is already voided")
    return res


@router.post("/calendars/{calendar_id}/expenses", status_code=201)
async def create_club_expense(
    calendar_id: str,
    body: ClubExpenseCreate,
    telegram_id: int = Header(..., alias="X-Telegram-Id"),
):
    await _require_cal_admin(calendar_id, telegram_id)
    today_str = datetime.now(tashkent_tz).date().isoformat()
    return await db.create_club_expense(
        calendar_id=calendar_id,
        category=body.category,
        amount=body.amount,
        expense_date=body.expense_date.isoformat() if body.expense_date else today_str,
        payment_method=body.payment_method,
        comment=body.comment,
        created_by=telegram_id,
    )


@router.get("/calendars/{calendar_id}/expenses")
async def list_club_expenses(
    calendar_id: str,
    from_date: Optional[date] = Query(default=None),
    to_date: Optional[date] = Query(default=None),
    category: Optional[str] = Query(default=None),
    telegram_id: int = Header(..., alias="X-Telegram-Id"),
):
    await _require_cal_admin(calendar_id, telegram_id)
    return await db.list_club_expenses(
        calendar_id,
        from_date=from_date.isoformat() if from_date else None,
        to_date=to_date.isoformat() if to_date else None,
        category=category,
    )


@router.post("/calendars/{calendar_id}/expenses/{expense_id}/void")
async def void_club_expense(
    calendar_id: str,
    expense_id: int,
    body: VoidPaymentRequest,
    telegram_id: int = Header(..., alias="X-Telegram-Id"),
):
    await _require_cal_admin(calendar_id, telegram_id)
    res = await db.void_club_expense(calendar_id, expense_id, voided_by=telegram_id, reason=body.reason)
    if res["status"] == "not_found":
        raise HTTPException(status_code=404, detail="Expense not found")
    if res["status"] == "already_voided":
        raise HTTPException(status_code=409, detail="Expense is already voided")
    return res


@router.post("/calendars/{calendar_id}/refunds", status_code=201)
async def create_refund(
    calendar_id: str,
    body: RefundCreate,
    telegram_id: int = Header(..., alias="X-Telegram-Id"),
):
    await _require_cal_admin(calendar_id, telegram_id)
    today_str = datetime.now(tashkent_tz).date().isoformat()
    res = await db.create_refund(
        calendar_id=calendar_id,
        amount=body.amount,
        refund_date=body.refund_date.isoformat() if body.refund_date else today_str,
        reason=body.reason,
        student_id=body.student_id,
        student_payment_id=body.student_payment_id,
        booking_id=body.booking_id,
        payment_method=body.payment_method,
        admin_comment=body.admin_comment,
        created_by=telegram_id,
    )
    if res.get("status") == "error":
        raise HTTPException(status_code=res["code"], detail=res["detail"])
    return res["refund"]


@router.get("/calendars/{calendar_id}/refunds")
async def list_refunds(
    calendar_id: str,
    from_date: Optional[date] = Query(default=None),
    to_date: Optional[date] = Query(default=None),
    telegram_id: int = Header(..., alias="X-Telegram-Id"),
):
    await _require_cal_admin(calendar_id, telegram_id)
    return await db.list_refunds(
        calendar_id,
        from_date=from_date.isoformat() if from_date else None,
        to_date=to_date.isoformat() if to_date else None,
    )


@router.post("/calendars/{calendar_id}/refunds/{refund_id}/void")
async def void_refund(
    calendar_id: str,
    refund_id: int,
    body: VoidPaymentRequest,
    telegram_id: int = Header(..., alias="X-Telegram-Id"),
):
    await _require_cal_admin(calendar_id, telegram_id)
    res = await db.void_refund(calendar_id, refund_id, voided_by=telegram_id, reason=body.reason)
    if res["status"] == "not_found":
        raise HTTPException(status_code=404, detail="Refund not found")
    if res["status"] == "already_voided":
        raise HTTPException(status_code=409, detail="Refund is already voided")
    return res


@router.get("/calendars/{calendar_id}/stats/export-excel")
async def export_finance_excel(
    calendar_id: str,
    from_date: date = Query(...),
    to_date: date = Query(...),
    _admin_id: int = Depends(require_content_admin),
):
    try:
        data = await db.get_finance_export_data(calendar_id, from_date.isoformat(), to_date.isoformat())
        xlsx_bytes = build_finance_workbook(calendar_id, data)
        filename = f"finance_{calendar_id}_{from_date}_{to_date}.xlsx"
        return Response(
            content=xlsx_bytes,
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )
    except Exception:
        await notify_admin("export_finance_excel", traceback.format_exc(), {"calendar_id": calendar_id})
        raise HTTPException(status_code=500, detail="Failed to export Excel")


@router.post("/calendars/{calendar_id}/stats/export-excel/send")
async def send_finance_excel_to_admins(
    calendar_id: str,
    from_date: date = Query(...),
    to_date: date = Query(...),
    requester_id: int = Depends(require_content_admin),
):
    try:
        data = await db.get_finance_export_data(calendar_id, from_date.isoformat(), to_date.isoformat())
        xlsx_bytes = build_finance_workbook(calendar_id, data)
        filename = f"finance_{calendar_id}_{from_date}_{to_date}.xlsx"
    except Exception:
        await notify_admin("send_finance_excel_build", traceback.format_exc(), {"calendar_id": calendar_id})
        raise HTTPException(status_code=500, detail="Failed to build Excel")

    from telegram_bot.bot_app import bot

    try:
        doc = BufferedInputFile(xlsx_bytes, filename=filename)
        await bot.send_document(
            chat_id=requester_id,
            document=doc,
            caption=f"📊 Финансовый отчёт ({calendar_id}) за {from_date} — {to_date}",
        )
        return {"filename": filename, "sent_to": [requester_id], "failed": []}
    except Exception as exc:
        await notify_admin(
            "send_finance_excel_to_admin",
            traceback.format_exc(),
            {"chat_id": requester_id, "calendar_id": calendar_id},
        )
        return {"filename": filename, "sent_to": [], "failed": [{"telegram_id": requester_id, "error": str(exc)}]}


# ─── 4. Trainers, Members, Poll Rules, Attendance, Cancellation Reasons ──────

@router.get("/trainers")
async def list_trainers(
    calendar_id: Optional[str] = Query(default=None),
    include_non_trainers: bool = Query(default=False, description="Включать ли пользователей с is_trainer=false"),
    telegram_id: int = Header(..., alias="X-Telegram-Id"),
):
    return await db.list_trainers(calendar_id=calendar_id, only_trainers=not include_non_trainers)


@router.get("/users")
async def list_all_calendar_users(telegram_id: int = Header(..., alias="X-Telegram-Id")):
    if not await is_user_admin(telegram_id):
        raise HTTPException(status_code=403, detail="Access denied: admin role required")
    return await db.get_all_calendar_users()


@router.patch("/users/{target_telegram_id}")
async def admin_update_calendar_user(
    target_telegram_id: int,
    body: CalendarUserAdminUpdate,
    telegram_id: int = Header(..., alias="X-Telegram-Id"),
):
    if not await is_user_admin(telegram_id):
        raise HTTPException(status_code=403, detail="Access denied: admin role required")
    updated = await db.update_calendar_user_by_admin(target_telegram_id, body.model_dump(exclude_unset=True))
    if not updated:
        raise HTTPException(status_code=404, detail="User not found")
    return updated


@router.get("/calendars/{calendar_id}/members")
async def list_calendar_members(
    calendar_id: str,
    telegram_id: int = Header(..., alias="X-Telegram-Id"),
):
    await require_calendar_access(calendar_id, telegram_id)
    return await db.get_calendar_members_detailed(calendar_id)


@router.patch("/calendars/{calendar_id}/members/{member_telegram_id}")
async def update_calendar_member(
    calendar_id: str,
    member_telegram_id: int,
    body: CalendarMemberUpdate,
    telegram_id: int = Header(..., alias="X-Telegram-Id"),
):
    role = await db.get_member_role(calendar_id, telegram_id)
    if role != "admin":
        raise HTTPException(status_code=403, detail="Access denied: admin role required")
    updated = await db.update_calendar_member(
        calendar_id=calendar_id,
        member_telegram_id=member_telegram_id,
        role=body.role,
        can_edit_schedule=body.can_edit_schedule,
        employment_type=body.employment_type,
    )
    if not updated:
        raise HTTPException(status_code=404, detail="Calendar member not found")
    return updated


@router.get("/poll-rules")
async def get_poll_rules(telegram_id: int = Header(..., alias="X-Telegram-Id")):
    return await db.get_poll_rules()


@router.put("/poll-rules")
async def put_poll_rules(
    body: PollRulesUpdate,
    telegram_id: int = Header(..., alias="X-Telegram-Id"),
):
    return await db.update_poll_rules([r.model_dump() for r in body.rules])


@router.get("/attendance")
async def get_attendance(
    event_date: date = Query(...),
    single_event_id: Optional[int] = Query(default=None),
    recurring_event_id: Optional[int] = Query(default=None),
    telegram_id: int = Header(..., alias="X-Telegram-Id"),
):
    return await db.get_attendance_for_event(
        event_date=event_date.isoformat(),
        single_event_id=single_event_id,
        recurring_event_id=recurring_event_id,
    )


@router.post("/attendance")
async def set_attendance(
    body: AttendanceUpsert,
    telegram_id: int = Header(..., alias="X-Telegram-Id"),
):
    await _require_student_access(body.student_id, telegram_id)
    return await db.upsert_attendance(
        student_id=body.student_id,
        event_date=body.event_date.isoformat(),
        status=body.status,
        single_event_id=body.single_event_id,
        recurring_event_id=body.recurring_event_id,
    )


@router.get("/cancellation-reasons")
async def get_cancellation_reasons():
    return CANCELLATION_REASONS


# ─── 5. Student Panel ────────────────────────────────────────────────────────

@router.get("/student-panel")
async def get_student_panel(telegram_id: int = Header(..., alias="X-Telegram-Id")):
    return await db.get_student_panel_data(telegram_id)


@router.patch("/student-panel/settings")
async def update_student_panel_settings(
    body: StudentPanelSettingsUpdate,
    telegram_id: int = Header(..., alias="X-Telegram-Id"),
):
    stu = await db.get_crm_student_by_telegram(telegram_id)
    if not stu:
        raise HTTPException(status_code=404, detail="Student profile not found")
    updated = await db.update_crm_student(stu["id"], {"polls_enabled": body.polls_enabled})
    return {"polls_enabled": updated["polls_enabled"]}


@router.post("/student-panel/attendance")
async def student_panel_attendance(
    body: StudentPanelAttendanceRequest,
    telegram_id: int = Header(..., alias="X-Telegram-Id"),
):
    stu = await db.get_crm_student_by_telegram(telegram_id)
    if not stu:
        raise HTTPException(status_code=404, detail="Student profile not found")

    event_date_str = body.event_date.isoformat()
    now_dt = datetime.now(tashkent_tz).replace(tzinfo=None)

    if body.single_event_id is not None:
        ev = await db.get_single_event(body.single_event_id)
        if not ev or ev["status"] == "cancelled":
            raise HTTPException(status_code=409, detail="Training is cancelled or no longer active")
        if datetime.fromisoformat(ev["start_datetime"]) <= now_dt:
            raise HTTPException(status_code=409, detail="Training has already started or passed")
        start_time_str = ev["start_datetime"][11:19]
    else:
        ev = await db.get_recurring_event(body.recurring_event_id)
        if not ev:
            raise HTTPException(status_code=409, detail="Training not found")
        if await db.is_training_cancelled(event_date_str, recurring_event_id=body.recurring_event_id):
            raise HTTPException(status_code=409, detail="Training is cancelled")
        if datetime.fromisoformat(f"{event_date_str} {ev['start_time']}") <= now_dt:
            raise HTTPException(status_code=409, detail="Training has already started or passed")
        start_time_str = ev["start_time"]

    existing_list = await db.get_attendance_for_event(
        event_date=event_date_str,
        single_event_id=body.single_event_id,
        recurring_event_id=body.recurring_event_id,
    )
    prev_status = next((a["status"] for a in existing_list if a["student_id"] == stu["id"]), None)
    was_declined = prev_status == "declined"

    att = await db.upsert_attendance(
        student_id=stu["id"],
        event_date=event_date_str,
        status=body.status,
        single_event_id=body.single_event_id,
        recurring_event_id=body.recurring_event_id,
    )

    if body.status == "declined" or (body.status == "confirmed" and was_declined):
        await notify_trainer_attendance_change(
            event=ev,
            student=stu,
            event_date=event_date_str,
            start_time_str=start_time_str,
            new_status=body.status,
            was_declined=was_declined,
        )

    return att
