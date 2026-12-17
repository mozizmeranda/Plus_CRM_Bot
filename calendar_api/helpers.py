# calendar_api/helpers.py
"""
Общие вспомогательные функции для calendar_api/calendar.py и calendar_api/event.py.
"""
import logging
from datetime import datetime, timedelta, date
from typing import Optional, List, Tuple

from fastapi import HTTPException

from database.database import db
from calendar_api.grid_utils import _build_cancelled_pairs, _build_grid  # noqa: F401 — реэкспорт

logger = logging.getLogger(__name__)


async def require_calendar_access(calendar_id: str, telegram_id: int) -> dict:
    """Проверяет доступ и возвращает данные календаря. 403 если нет доступа."""
    has_access = await db.check_member_access(calendar_id, telegram_id)
    if not has_access:
        raise HTTPException(status_code=403, detail="You do not have access to this calendar")
    calendar = await db.get_calendar(calendar_id)
    if not calendar:
        raise HTTPException(status_code=404, detail="Calendar not found")
    return calendar


async def require_schedule_edit_access(calendar_id: str, telegram_id: int) -> dict:
    """Проверяет право на создание/удаление/перенос событий (role=='admin' или can_edit_schedule=True)."""
    calendar = await require_calendar_access(calendar_id, telegram_id)
    perms = await db.get_member_permissions(calendar_id, telegram_id)
    if not perms or (perms["role"] != "admin" and not perms["can_edit_schedule"]):
        raise HTTPException(status_code=403, detail="Schedule editing is not allowed for this member")
    return calendar


async def require_slot_crm_access(calendar_id: str, telegram_id: int, event: dict) -> dict:
    """
    Проверяет право менять CRM-данные или отменять тренировку.
    Разрешено: admin, участник с can_edit_schedule=True, либо тренер в своём слоте.
    """
    calendar = await require_calendar_access(calendar_id, telegram_id)
    perms = await db.get_member_permissions(calendar_id, telegram_id)
    if not perms:
        raise HTTPException(status_code=403, detail="Access denied")
    if perms["role"] == "admin" or perms["can_edit_schedule"]:
        return calendar
    if event.get("trainer_id") == telegram_id or event.get("created_by") == telegram_id:
        return calendar
    raise HTTPException(status_code=403, detail="You can only modify CRM fields or cancel your own slots")


def _offset_minutes(start_hour: int, start_minute: int, hhmm: str, days_before: int) -> int:
    """Вычисляет смещение в минутах от начала дня события (отрицательное = накануне)."""
    try:
        parts = hhmm.split(":")
        h, m = int(parts[0]), int(parts[1])
    except Exception:
        raise HTTPException(status_code=422, detail=f"Invalid time format '{hhmm}', expected HH:MM")
    if not (0 <= h <= 23 and 0 <= m <= 59):
        raise HTTPException(status_code=422, detail=f"Invalid time '{hhmm}'")
    return (h * 60 + m) - (days_before * 24 * 60)


def validate_summary_and_poll_times(
    event_start_hour: int,
    event_start_minute: int,
    send_poll: bool,
    poll_send_time: Optional[str],
    poll_days_before: int,
    send_trainer_summary: bool,
    summary_send_time: Optional[str],
    summary_days_before: int,
) -> None:
    """Проверяет, что сводка отправляется до начала тренировки и позже опроса (если опрос включён)."""
    event_min = event_start_hour * 60 + event_start_minute
    if send_poll and poll_send_time:
        poll_min = _offset_minutes(event_start_hour, event_start_minute, poll_send_time, poll_days_before)
        if poll_min >= event_min:
            raise HTTPException(status_code=422, detail="Poll send time must be before training start")
    if send_trainer_summary:
        if not summary_send_time:
            raise HTTPException(status_code=422, detail="summary_send_time is required")
        sum_min = _offset_minutes(event_start_hour, event_start_minute, summary_send_time, summary_days_before)
        if sum_min >= event_min:
            raise HTTPException(status_code=422, detail="Trainer summary must be sent before training start")
        if send_poll and poll_send_time:
            poll_min = _offset_minutes(event_start_hour, event_start_minute, poll_send_time, poll_days_before)
            if sum_min <= poll_min:
                raise HTTPException(status_code=422, detail="Trainer summary must be sent after poll")


async def resolve_crm_event_fields(
    calendar_id: str,
    requester_id: int,
    event_start_hour: int,
    event_start_minute: int,
    event_type: Optional[str],
    student_id: Optional[int],
    new_student: Optional[dict],
    group_id: Optional[int],
    trainer_id: Optional[int],
    send_poll: bool,
    poll_send_time: Optional[str],
    poll_days_before: Optional[int],
    send_trainer_summary: bool,
    summary_send_time: Optional[str],
    summary_days_before: Optional[int],
) -> Tuple[dict, Optional[dict]]:
    """
    Обрабатывает new_student, авто-очистку привязок при смене event_type,
    подставляет дефолтные poll_send_time и summary_send_time и валидирует их.
    Возвращает (crm_fields_dict, created_student_or_none).
    """
    created_student = None
    eff_student_id = student_id
    eff_group_id = group_id
    eff_trainer_id = trainer_id

    if new_student is not None:
        created_student = await db.create_crm_student(
            full_name=new_student["full_name"],
            phone=new_student.get("phone"),
            trainer_id=eff_trainer_id or requester_id,
            calendar_id=calendar_id,
            created_by=requester_id,
        )
        eff_student_id = created_student["id"]
        if event_type is None:
            event_type = "individual"

    # Авто-очистка лишних привязок
    if event_type == "group":
        eff_student_id = None
    elif event_type == "individual":
        eff_group_id = None
    elif event_type is None:
        eff_student_id = None
        eff_group_id = None

    eff_poll_days = poll_days_before if poll_days_before is not None else 0
    eff_poll_time = poll_send_time
    if send_poll and not eff_poll_time:
        rule_time, rule_days = await db.get_poll_rule_for_hour(event_start_hour)
        eff_poll_time = rule_time
        if poll_days_before is None:
            eff_poll_days = rule_days

    eff_sum_days = summary_days_before if summary_days_before is not None else 0
    eff_sum_time = summary_send_time
    if send_trainer_summary and not eff_sum_time:
        if event_start_hour == 0:
            eff_sum_time = f"23:{event_start_minute:02d}"
            if summary_days_before is None:
                eff_sum_days = 1
        else:
            eff_sum_time = f"{event_start_hour - 1:02d}:{event_start_minute:02d}"
            if summary_days_before is None:
                eff_sum_days = 0

    validate_summary_and_poll_times(
        event_start_hour=event_start_hour,
        event_start_minute=event_start_minute,
        send_poll=send_poll,
        poll_send_time=eff_poll_time,
        poll_days_before=eff_poll_days,
        send_trainer_summary=send_trainer_summary,
        summary_send_time=eff_sum_time,
        summary_days_before=eff_sum_days,
    )

    return {
        "event_type": event_type,
        "student_id": eff_student_id,
        "group_id": eff_group_id,
        "trainer_id": eff_trainer_id,
        "send_poll": send_poll,
        "poll_send_time": eff_poll_time,
        "poll_days_before": eff_poll_days,
        "send_trainer_summary": send_trainer_summary,
        "summary_send_time": eff_sum_time,
        "summary_days_before": eff_sum_days,
    }, created_student


async def _check_capacity(
    calendar_id: str,
    start_dt: str,
    end_dt: str,
    max_events: int,
    exclude_event_id: Optional[int] = None,
):
    """Проверяет лимит событий в час. Бросает 400 если превышен."""
    start = datetime.fromisoformat(start_dt)
    end = datetime.fromisoformat(end_dt)
    from_date = start.date()
    to_date = end.date()

    from_str = f"{from_date} 00:00:00"
    to_str = f"{to_date} 23:59:59"

    active = await db.get_single_events_for_calendar(
        calendar_id, from_str, to_str, statuses=["confirmed", "pending_payment"]
    )
    cancelled = await db.get_single_events_for_calendar(
        calendar_id, from_str, to_str, statuses=["cancelled"]
    )
    cancelled_pairs = _build_cancelled_pairs(cancelled)
    recurring = await db.get_recurring_events_for_calendar(calendar_id)

    grid = []
    for e in active:
        grid.append({
            "type": "single",
            "id": e["id"],
            "start": e["start_datetime"],
            "end": e["end_datetime"],
        })

    current = from_date
    while current <= to_date:
        weekday = current.weekday()
        date_str = current.isoformat()
        for re in recurring:
            if re.get("start_date") and date_str < re["start_date"]:
                continue
            if re["day_of_week"] == weekday and (re["id"], date_str) not in cancelled_pairs:
                grid.append({
                    "type": "recurring_instance",
                    "id": re["id"],
                    "start": f"{current} {re['start_time']}",
                    "end": f"{current + timedelta(days=1) if re['end_time'] == '00:00:00' else current} {re['end_time']}",
                })
        current += timedelta(days=1)

    if exclude_event_id is not None:
        grid = [e for e in grid if not (e["type"] == "single" and e["id"] == exclude_event_id)]

    current_hour = start.replace(minute=0, second=0, microsecond=0)
    end_hour = end.replace(minute=0, second=0, microsecond=0)
    if end.minute > 0 or end.second > 0:
        end_hour += timedelta(hours=1)

    while current_hour < end_hour:
        block_end = current_hour + timedelta(hours=1)
        count = sum(
            1 for e in grid
            if datetime.fromisoformat(e["start"]) < block_end
            and datetime.fromisoformat(e["end"]) > current_hour
        )
        if count + 1 > max_events:
            raise HTTPException(
                status_code=400,
                detail=f"Limit reached: max {max_events} events/hour at {current_hour.time().isoformat()}"
            )
        current_hour += timedelta(hours=1)


async def _check_recurring_capacity(
    calendar_id: str,
    start_time: str,
    end_time: str,
    days_of_week: List[int],
    max_events: int,
    start_date: Optional[date] = None,
):
    """
    Checks capacity for a new recurring event against all existing events
    (single_events + recurring_events) starting from max(today, start_date).
    Raises HTTPException 400 if limit is exceeded for any day_of_week.
    """
    today = date.today()
    effective_start = max(today, start_date) if start_date else today
    look_ahead = effective_start + timedelta(weeks=4)

    from_str = f"{effective_start} 00:00:00"
    to_str = f"{look_ahead} 23:59:59"

    active = await db.get_single_events_for_calendar(
        calendar_id, from_str, to_str, statuses=["confirmed", "pending_payment"]
    )
    cancelled = await db.get_single_events_for_calendar(
        calendar_id, from_str, to_str, statuses=["cancelled"]
    )
    cancelled_pairs = _build_cancelled_pairs(cancelled)
    recurring = await db.get_recurring_events_for_calendar(calendar_id)

    for target_day in days_of_week:
        days_ahead = (target_day - effective_start.weekday()) % 7
        check_date = effective_start + timedelta(days=days_ahead)
        date_str = check_date.isoformat()

        grid = []
        for e in active:
            if e["start_datetime"][:10] == date_str:
                grid.append({"start": e["start_datetime"], "end": e["end_datetime"]})

        for re in recurring:
            if re.get("start_date") and date_str < re["start_date"]:
                continue
            if re["day_of_week"] == target_day and (re["id"], date_str) not in cancelled_pairs:
                end_date = check_date + timedelta(days=1) if re["end_time"] == "00:00:00" else check_date
                grid.append({
                    "start": f"{check_date} {re['start_time']}",
                    "end": f"{end_date} {re['end_time']}",
                })

        new_start = datetime.fromisoformat(f"{check_date} {start_time}")
        end_date_new = check_date + timedelta(days=1) if end_time == "00:00:00" else check_date
        new_end = datetime.fromisoformat(f"{end_date_new} {end_time}")

        hour_blocks = []
        block_start = new_start.replace(minute=0, second=0, microsecond=0)
        while block_start < new_end:
            hour_blocks.append((block_start, block_start + timedelta(hours=1)))
            block_start += timedelta(hours=1)

        overlap_count = max(
            sum(
                1 for e in grid
                if datetime.fromisoformat(e["start"]) < hb_end
                and datetime.fromisoformat(e["end"]) > hb_start
            )
            for hb_start, hb_end in hour_blocks
        )

        if overlap_count + 1 > max_events:
            raise HTTPException(
                status_code=400,
                detail=(
                    f"Limit reached for day_of_week={target_day} at {start_time[:5]}: "
                    f"max {max_events} events/slot, found {overlap_count}"
                )
            )
