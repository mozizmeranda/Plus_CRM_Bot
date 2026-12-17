# routers/events.py
import logging
from datetime import datetime
from typing import Optional
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Body, Header, HTTPException

from database.database import db
from calendar_api.helpers import (
    require_calendar_access,
    require_schedule_edit_access,
    require_slot_crm_access,
    resolve_crm_event_fields,
    _check_capacity,
    _check_recurring_capacity,
)
from calendar_api.crm_scheduler import send_cancellation_notifications
from config.event import (
    CancelEventRequest,
    CancelInstanceRequest,
    SingleEventUpdate,
    RecurringEventUpdate,
)

logger = logging.getLogger(__name__)
tashkent_tz = ZoneInfo("Asia/Tashkent")

router = APIRouter(prefix="/v1", tags=["Events"])


@router.delete("/single-events/{id}")
async def delete_single_event(
    id: int,
    telegram_id: int = Header(..., alias="X-Telegram-Id"),
):
    """Удалить одиночное событие."""
    event = await db.get_single_event(id)
    if not event:
        raise HTTPException(status_code=404, detail="Single event not found")

    await require_schedule_edit_access(event["calendar_id"], telegram_id)

    deleted = await db.delete_single_event(id)
    if not deleted:
        raise HTTPException(status_code=500, detail="Failed to delete event")

    return {"message": "Single event successfully deleted", "id": id}


@router.patch("/single-events/{id}")
async def update_single_event(
    id: int,
    event_update: SingleEventUpdate,
    telegram_id: int = Header(..., alias="X-Telegram-Id"),
):
    """Обновить время и/или CRM-данные одиночного события."""
    event = await db.get_single_event(id)
    if not event:
        raise HTTPException(status_code=404, detail="Single event not found")

    calendar = await require_slot_crm_access(event["calendar_id"], telegram_id, event)
    fields_set = event_update.model_fields_set

    new_start_str = (
        event_update.start_datetime.strftime("%Y-%m-%d %H:%M:%S")
        if event_update.start_datetime is not None
        else event["start_datetime"]
    )
    new_end_str = (
        event_update.end_datetime.strftime("%Y-%m-%d %H:%M:%S")
        if event_update.end_datetime is not None
        else event["end_datetime"]
    )

    time_changed = (new_start_str != event["start_datetime"]) or (new_end_str != event["end_datetime"])
    if time_changed:
        await require_schedule_edit_access(event["calendar_id"], telegram_id)
        await _check_capacity(
            event["calendar_id"], new_start_str, new_end_str,
            calendar["max_events_per_hour"], exclude_event_id=id,
        )

    eff_start_dt = datetime.fromisoformat(new_start_str)

    eff_event_type = event_update.event_type if "event_type" in fields_set else event.get("event_type")
    eff_student_id = event_update.student_id if "student_id" in fields_set else event.get("student_id")
    eff_group_id = event_update.group_id if "group_id" in fields_set else event.get("group_id")
    eff_trainer_id = event_update.trainer_id if "trainer_id" in fields_set else event.get("trainer_id")
    eff_send_poll = (
        bool(event_update.send_poll)
        if "send_poll" in fields_set and event_update.send_poll is not None
        else bool(event.get("send_poll", False))
    )
    eff_poll_time = event_update.poll_send_time if "poll_send_time" in fields_set else event.get("poll_send_time")
    eff_poll_days = event_update.poll_days_before if "poll_days_before" in fields_set else event.get("poll_days_before")
    eff_send_sum = (
        bool(event_update.send_trainer_summary)
        if "send_trainer_summary" in fields_set and event_update.send_trainer_summary is not None
        else bool(event.get("send_trainer_summary", False))
    )
    eff_sum_time = event_update.summary_send_time if "summary_send_time" in fields_set else event.get("summary_send_time")
    eff_sum_days = (
        event_update.summary_days_before
        if "summary_days_before" in fields_set
        else event.get("summary_days_before")
    )

    crm_fields, created_student = await resolve_crm_event_fields(
        calendar_id=event["calendar_id"],
        requester_id=telegram_id,
        event_start_hour=eff_start_dt.hour,
        event_start_minute=eff_start_dt.minute,
        event_type=eff_event_type,
        student_id=eff_student_id,
        new_student=event_update.new_student.model_dump() if event_update.new_student else None,
        group_id=eff_group_id,
        trainer_id=eff_trainer_id,
        send_poll=eff_send_poll,
        poll_send_time=eff_poll_time,
        poll_days_before=eff_poll_days,
        send_trainer_summary=eff_send_sum,
        summary_send_time=eff_sum_time,
        summary_days_before=eff_sum_days,
    )

    updated = await db.update_single_event(
        id,
        start_datetime=new_start_str if time_changed else None,
        end_datetime=new_end_str if time_changed else None,
        title=event_update.title,
        crm_fields=crm_fields,
    )
    if not updated:
        raise HTTPException(status_code=500, detail="Failed to update event")
    if created_student:
        updated["created_student"] = created_student
    return updated


@router.patch("/recurring-events/{id}")
async def update_recurring_event(
    id: int,
    event_update: RecurringEventUpdate,
    telegram_id: int = Header(..., alias="X-Telegram-Id"),
):
    """Обновить повторяющееся событие (время — при can_edit_schedule, CRM-поля — и в своих слотах)."""
    event = await db.get_recurring_event(id)
    if not event:
        raise HTTPException(status_code=404, detail="Recurring event not found")

    calendar = await require_slot_crm_access(event["calendar_id"], telegram_id, event)
    fields_set = event_update.model_fields_set

    new_start_time = (
        event_update.start_time.strftime("%H:%M:%S")
        if event_update.start_time is not None
        else event["start_time"]
    )
    new_end_time = (
        event_update.end_time.strftime("%H:%M:%S")
        if event_update.end_time is not None
        else event["end_time"]
    )
    new_start_date = (
        event_update.start_date.isoformat()
        if "start_date" in fields_set and event_update.start_date is not None
        else (None if "start_date" in fields_set else event.get("start_date"))
    )

    schedule_changed = (
        (new_start_time != event["start_time"])
        or (new_end_time != event["end_time"])
        or ("start_date" in fields_set and new_start_date != event.get("start_date"))
    )
    if schedule_changed:
        await require_schedule_edit_access(event["calendar_id"], telegram_id)

    start_h = int(new_start_time.split(":")[0])
    start_m = int(new_start_time.split(":")[1])

    eff_event_type = event_update.event_type if "event_type" in fields_set else event.get("event_type")
    eff_student_id = event_update.student_id if "student_id" in fields_set else event.get("student_id")
    eff_group_id = event_update.group_id if "group_id" in fields_set else event.get("group_id")
    eff_trainer_id = event_update.trainer_id if "trainer_id" in fields_set else event.get("trainer_id")
    eff_send_poll = (
        bool(event_update.send_poll)
        if "send_poll" in fields_set and event_update.send_poll is not None
        else bool(event.get("send_poll", False))
    )
    eff_poll_time = event_update.poll_send_time if "poll_send_time" in fields_set else event.get("poll_send_time")
    eff_poll_days = event_update.poll_days_before if "poll_days_before" in fields_set else event.get("poll_days_before")
    eff_send_sum = (
        bool(event_update.send_trainer_summary)
        if "send_trainer_summary" in fields_set and event_update.send_trainer_summary is not None
        else bool(event.get("send_trainer_summary", False))
    )
    eff_sum_time = event_update.summary_send_time if "summary_send_time" in fields_set else event.get("summary_send_time")
    eff_sum_days = (
        event_update.summary_days_before
        if "summary_days_before" in fields_set
        else event.get("summary_days_before")
    )

    crm_fields, created_student = await resolve_crm_event_fields(
        calendar_id=event["calendar_id"],
        requester_id=telegram_id,
        event_start_hour=start_h,
        event_start_minute=start_m,
        event_type=eff_event_type,
        student_id=eff_student_id,
        new_student=event_update.new_student.model_dump() if event_update.new_student else None,
        group_id=eff_group_id,
        trainer_id=eff_trainer_id,
        send_poll=eff_send_poll,
        poll_send_time=eff_poll_time,
        poll_days_before=eff_poll_days,
        send_trainer_summary=eff_send_sum,
        summary_send_time=eff_sum_time,
        summary_days_before=eff_sum_days,
    )

    updated = await db.update_recurring_event(
        id,
        title=event_update.title,
        start_time=new_start_time if "start_time" in fields_set else None,
        end_time=new_end_time if "end_time" in fields_set else None,
        start_date=new_start_date,
        update_start_date=("start_date" in fields_set),
        crm_fields=crm_fields,
    )
    if not updated:
        raise HTTPException(status_code=500, detail="Failed to update recurring event")
    if created_student:
        updated["created_student"] = created_student
    return updated


@router.delete("/recurring-events/{id}")
async def delete_recurring_event(
    id: int,
    telegram_id: int = Header(..., alias="X-Telegram-Id"),
):
    """Удалить повторяющееся событие (и все его связанные экземпляры)."""
    event = await db.get_recurring_event(id)
    if not event:
        raise HTTPException(status_code=404, detail="Recurring event not found")

    await require_schedule_edit_access(event["calendar_id"], telegram_id)

    deleted = await db.delete_recurring_event(id)
    if not deleted:
        raise HTTPException(status_code=500, detail="Failed to delete recurring event")

    return {"message": "Recurring event series successfully deleted", "id": id}


@router.post("/single-events/{id}/cancel")
async def cancel_single_event(
    id: int,
    request: Optional[CancelEventRequest] = Body(default=None),
    telegram_id: int = Header(..., alias="X-Telegram-Id"),
):
    """Отменить разовую тренировку (событие убирается из сетки, слот освобождается)."""
    event = await db.get_single_event(id)
    if not event:
        raise HTTPException(status_code=404, detail="Single event not found")

    await require_slot_crm_access(event["calendar_id"], telegram_id, event)

    now_dt = datetime.now(tashkent_tz).replace(tzinfo=None)
    start_dt = datetime.fromisoformat(event["start_datetime"])
    if start_dt <= now_dt:
        raise HTTPException(status_code=422, detail="Cannot cancel a training that has already started or passed")

    cancelled = await db.cancel_single_event(id)
    if not cancelled:
        raise HTTPException(status_code=500, detail="Failed to cancel event")

    event_date = event["start_datetime"][:10]
    start_time_str = event["start_datetime"][11:19]
    reason = request.reason if request else None
    comment = request.comment if request else None

    await db.record_training_cancellation(
        event_date=event_date,
        title=event["title"],
        start_time=start_time_str,
        reason=reason,
        comment=comment,
        cancelled_by=telegram_id,
        single_event_id=id,
    )
    await send_cancellation_notifications(event, event_date, start_time_str, reason, comment)

    return {
        "message": "Single event cancelled",
        "id": id,
        "event_date": event_date,
        "reason": reason,
        "comment": comment,
    }


@router.post("/recurring-events/{id}/cancel-instance")
async def cancel_recurring_instance(
    id: int,
    request: CancelInstanceRequest,
    telegram_id: int = Header(..., alias="X-Telegram-Id"),
):
    """Отменить конкретный экземпляр повторяющегося события."""
    rec_event = await db.get_recurring_event(id)
    if not rec_event:
        raise HTTPException(status_code=404, detail="Recurring event not found")

    await require_slot_crm_access(rec_event["calendar_id"], telegram_id, rec_event)

    cancel_date_str = request.date.strftime("%Y-%m-%d")
    start_dt = datetime.fromisoformat(f"{cancel_date_str} {rec_event['start_time']}")
    now_dt = datetime.now(tashkent_tz).replace(tzinfo=None)
    if start_dt <= now_dt:
        raise HTTPException(status_code=422, detail="Cannot cancel a training that has already started or passed")

    result = await db.cancel_recurring_instance(
        recurring_event_id=id,
        cancel_date=cancel_date_str,
        created_by=telegram_id,
    )
    if result is None:
        raise HTTPException(
            status_code=400,
            detail=f"Date {request.date} does not match the recurring event's day of the week"
        )

    await db.record_training_cancellation(
        event_date=cancel_date_str,
        title=rec_event["title"],
        start_time=rec_event["start_time"],
        reason=request.reason,
        comment=request.comment,
        cancelled_by=telegram_id,
        recurring_event_id=id,
    )
    await send_cancellation_notifications(
        rec_event, cancel_date_str, rec_event["start_time"], request.reason, request.comment
    )

    return {
        "message": f"Event instance successfully cancelled for {request.date}",
        "recurring_event_id": id,
        "cancelled_date": request.date.isoformat(),
        "reason": request.reason,
        "comment": request.comment,
    }
