# calendar_api/crm.py
import logging
from datetime import date, datetime
from typing import Optional
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Header, HTTPException, Query

from calendar_api.crm_scheduler import notify_trainer_attendance_change
from calendar_api.helpers import require_calendar_access
from config.crm import (
    AttendanceUpsert,
    CalendarMemberUpdate,
    GroupCreate,
    GroupUpdate,
    PollRulesUpdate,
    SkillRatingsCreate,
    StudentCreate,
    StudentPanelAttendanceRequest,
    StudentPanelSettingsUpdate,
    StudentPaymentUpdate,
    StudentUpdate,
    TrainerRentPaymentCreate,
)
from database.crm_db import CANCELLATION_REASONS
from database.database import db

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
    limit: int = Query(default=30, ge=1, le=200),
    telegram_id: int = Header(..., alias="X-Telegram-Id"),
):
    return await db.search_crm_students(telegram_id, q=q, calendar_id=calendar_id, limit=limit)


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
        next_payment_date=body.next_payment_date.isoformat() if body.next_payment_date else None,
        payment_amount=body.payment_amount,
        trainer_id=body.trainer_id,
        calendar_id=body.calendar_id,
        notes=body.notes,
        coach_comment=body.coach_comment,
        skill_level=body.skill_level,
        skills_json=body.skills_json,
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


@router.patch("/students/{student_id}/payment")
async def update_student_payment(
    student_id: int,
    body: StudentPaymentUpdate,
    telegram_id: int = Header(..., alias="X-Telegram-Id"),
):
    await _require_student_access(student_id, telegram_id)
    fields_set = body.model_fields_set
    updated = await db.record_student_payment(
        student_id=student_id,
        payment_made=body.payment_made,
        next_payment_date=body.next_payment_date.isoformat() if body.next_payment_date else None,
        update_next_payment_date=("next_payment_date" in fields_set),
        amount=body.amount,
        status_val=body.status,
        comment=body.comment,
        paid_at=body.paid_at.isoformat() if body.paid_at else None,
    )
    return updated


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


# ─── 4. Trainers, Members, Poll Rules, Attendance, Cancellation Reasons ──────

@router.get("/trainers")
async def list_trainers(
    calendar_id: Optional[str] = Query(default=None),
    telegram_id: int = Header(..., alias="X-Telegram-Id"),
):
    return await db.list_trainers(calendar_id=calendar_id)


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


@router.get("/student-panel/progress")
async def get_student_panel_progress(
    from_date: Optional[date] = Query(default=None),
    to_date: Optional[date] = Query(default=None),
    telegram_id: int = Header(..., alias="X-Telegram-Id"),
):
    stu = await db.get_crm_student_by_telegram(telegram_id)
    if not stu:
        raise HTTPException(status_code=404, detail="Student profile not found")
    return await db.get_student_progress_data(
        stu["id"],
        from_date=from_date.isoformat() if from_date else None,
        to_date=to_date.isoformat() if to_date else None,
    )


# ─── 6. Skills & Skill Ratings ───────────────────────────────────────────────

@router.get("/skills")
async def list_skills():
    return await db.get_active_skills()


@router.post("/students/{student_id}/skill-ratings")
async def save_student_skill_ratings(
    student_id: int,
    body: SkillRatingsCreate,
    telegram_id: int = Header(..., alias="X-Telegram-Id"),
):
    await _require_student_access(student_id, telegram_id)
    today = datetime.now(tashkent_tz).date()
    if body.rated_at > today:
        raise HTTPException(status_code=422, detail="rated_at cannot be in the future")

    active_keys = {s["key"] for s in await db.get_active_skills()}
    for item in body.ratings:
        if item.skill_key not in active_keys:
            raise HTTPException(status_code=422, detail=f"Unknown or inactive skill_key: {item.skill_key}")

    return await db.save_skill_ratings(
        student_id=student_id,
        rated_at=body.rated_at.isoformat(),
        ratings=[r.model_dump() for r in body.ratings],
        created_by=telegram_id,
    )


@router.get("/students/{student_id}/skill-ratings")
async def get_student_skill_ratings(
    student_id: int,
    from_date: Optional[date] = Query(default=None),
    to_date: Optional[date] = Query(default=None),
    telegram_id: int = Header(..., alias="X-Telegram-Id"),
):
    await _require_student_access(student_id, telegram_id)
    return await db.get_skill_ratings_history(
        student_id=student_id,
        from_date=from_date.isoformat() if from_date else None,
        to_date=to_date.isoformat() if to_date else None,
    )


@router.delete("/skill-ratings/{rating_id}")
async def delete_student_skill_rating(
    rating_id: int,
    telegram_id: int = Header(..., alias="X-Telegram-Id"),
):
    existing = await db.get_skill_rating_by_id(rating_id)
    if not existing:
        raise HTTPException(status_code=404, detail="Skill rating not found")
    await _require_student_access(existing["student_id"], telegram_id)
    return await db.delete_skill_rating(rating_id)
