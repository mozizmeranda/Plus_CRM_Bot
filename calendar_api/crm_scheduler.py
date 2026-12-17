# calendar_api/crm_scheduler.py
import asyncio
import logging
from datetime import datetime, timedelta
from typing import Optional
from zoneinfo import ZoneInfo

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from database.crm_db import CANCELLATION_REASONS
from database.database import db

logger = logging.getLogger(__name__)
tashkent_tz = ZoneInfo("Asia/Tashkent")

REASON_LABELS = {r["key"]: r["label"] for r in CANCELLATION_REASONS}


async def _send_tg_message(chat_id: int, text: str, reply_markup: Optional[InlineKeyboardMarkup] = None) -> bool:
    try:
        from telegram_bot.bot_app import bot
        await bot.send_message(chat_id=chat_id, text=text, reply_markup=reply_markup)
        return True
    except Exception as exc:
        logger.warning("Failed to send Telegram message to %s: %s", chat_id, exc)
        return False


def format_cancellation_message(
    title: str,
    event_date: str,
    start_time_str: str,
    reason: Optional[str],
    comment: Optional[str],
) -> str:
    time_hm = start_time_str[:5] if start_time_str else ""
    reason_part = ""
    if reason == "other":
        if comment and comment.strip():
            reason_part = f" Причина: {comment.strip()}."
    elif reason:
        label = REASON_LABELS.get(reason, reason)
        reason_part = f" Причина: {label.lower()}."
    return f"❌ Тренировка {title} {event_date} в {time_hm} отменена.{reason_part}"


async def send_cancellation_notifications(
    event: dict,
    event_date: str,
    start_time_str: str,
    reason: Optional[str],
    comment: Optional[str],
) -> None:
    students = await db.get_students_for_event(
        event.get("event_type"),
        event.get("student_id"),
        event.get("group_id"),
    )
    if not students:
        return
    text = format_cancellation_message(
        title=event.get("title") or "Тренировка",
        event_date=event_date,
        start_time_str=start_time_str,
        reason=reason,
        comment=comment,
    )
    for stu in students:
        tg_id = stu.get("telegram_id")
        if tg_id:
            await _send_tg_message(tg_id, text)


async def notify_trainer_attendance_change(
    event: dict,
    student: dict,
    event_date: str,
    start_time_str: str,
    new_status: str,
    was_declined: bool = False,
) -> None:
    trainer_id = event.get("trainer_id") or event.get("created_by")
    if not trainer_id:
        return
    prefix = ""
    if event.get("group_id"):
        grp = await db.get_crm_group(event["group_id"])
        g_name = grp["name"] if grp else str(event["group_id"])
        prefix = f"[{g_name}] "
    time_hm = start_time_str[:5] if start_time_str else ""
    if new_status == "declined":
        text = f"⚠️ {prefix}Ученик {student['full_name']} не придет на тренировку {event_date} в {time_hm}."
        await _send_tg_message(trainer_id, text)
    elif new_status == "confirmed" and was_declined:
        text = f"✅ {prefix}Ученик {student['full_name']} передумал и придёт на тренировку {event_date} в {time_hm}."
        await _send_tg_message(trainer_id, text)


async def _collect_events_for_date(target_date_str: str) -> list[dict]:
    """Собирает все активные single и не отменённые recurring события на target_date_str."""
    events: list[dict] = []
    from_dt = f"{target_date_str} 00:00:00"
    to_dt = f"{target_date_str} 23:59:59"

    s_rows = await db.execute(
        """SELECT id, calendar_id, created_by, title, start_datetime, end_datetime, status,
                  recurring_event_id, created_at, event_type, student_id, group_id, trainer_id,
                  send_poll, poll_send_time, poll_days_before,
                  send_trainer_summary, summary_send_time, summary_days_before
           FROM single_events
           WHERE start_datetime >= ? AND start_datetime <= ?
             AND status IN ('confirmed', 'pending_payment')""",
        (from_dt, to_dt),
        fetchall=True,
    ) or []
    for r in s_rows:
        ev = db._single_event_row_to_dict(r)
        ev["_kind"] = "single"
        ev["_event_date"] = target_date_str
        ev["_start_time"] = ev["start_datetime"][11:19]
        events.append(ev)

    wd = datetime.strptime(target_date_str, "%Y-%m-%d").weekday()
    r_rows = await db.execute(
        """SELECT id, calendar_id, created_by, title, day_of_week, start_time, end_time, created_at,
                  start_date, event_type, student_id, group_id, trainer_id,
                  send_poll, poll_send_time, poll_days_before,
                  send_trainer_summary, summary_send_time, summary_days_before
           FROM recurring_events
           WHERE day_of_week = ? AND (start_date IS NULL OR start_date <= ?)""",
        (wd, target_date_str),
        fetchall=True,
    ) or []
    for r in r_rows:
        ev = db._recurring_event_row_to_dict(r)
        if await db.is_training_cancelled(target_date_str, recurring_event_id=ev["id"]):
            continue
        ev["_kind"] = "recurring"
        ev["_event_date"] = target_date_str
        ev["_start_time"] = ev["start_time"]
        events.append(ev)

    return events


async def process_due_polls() -> None:
    now_dt = datetime.now(tashkent_tz).replace(tzinfo=None)
    today = now_dt.date()
    now_hm = now_dt.strftime("%H:%M")

    for offset_days in (0, 1):
        target_date = (today + timedelta(days=offset_days)).isoformat()
        events = await _collect_events_for_date(target_date)
        for ev in events:
            if not ev.get("send_poll"):
                continue
            poll_days = ev.get("poll_days_before", 0)
            if poll_days != offset_days:
                continue

            start_dt = datetime.fromisoformat(f"{target_date} {ev['_start_time']}")
            if start_dt <= now_dt:
                continue

            poll_time = ev.get("poll_send_time")
            if not poll_time:
                poll_time, _ = await db.get_poll_rule_for_hour(start_dt.hour)
            if now_hm < poll_time:
                continue

            students = await db.get_students_for_event(
                ev.get("event_type"), ev.get("student_id"), ev.get("group_id")
            )
            single_id = ev["id"] if ev["_kind"] == "single" else None
            rec_id = ev["id"] if ev["_kind"] == "recurring" else None

            existing_att = await db.get_attendance_for_event(
                event_date=target_date,
                single_event_id=single_id,
                recurring_event_id=rec_id,
            )
            sent_student_ids = {a["student_id"] for a in existing_att if a.get("poll_sent")}

            for stu in students:
                if not stu.get("telegram_id") or not stu.get("polls_enabled", True):
                    continue
                if stu["id"] in sent_student_ids:
                    continue

                att = await db.upsert_attendance(
                    student_id=stu["id"],
                    event_date=target_date,
                    status="planned",
                    single_event_id=single_id,
                    recurring_event_id=rec_id,
                    poll_sent=True,
                )
                kb = InlineKeyboardMarkup(inline_keyboard=[
                    [
                        InlineKeyboardButton(text="✅ Приду", callback_data=f"crm_poll:yes:{att['id']}"),
                        InlineKeyboardButton(text="❌ Не приду", callback_data=f"crm_poll:no:{att['id']}"),
                    ],
                    [
                        InlineKeyboardButton(text="🔕 Отключить опросы", callback_data=f"crm_poll:mute:{stu['id']}"),
                    ],
                ])
                text = (
                    f"🎾 Напоминание о тренировке!\n"
                    f"{ev['title']}\n"
                    f"📅 {target_date} в {ev['_start_time'][:5]}\n\n"
                    f"Подтвердите, пожалуйста, участие:"
                )
                await _send_tg_message(stu["telegram_id"], text, reply_markup=kb)


async def process_payment_notifications() -> None:
    now_dt = datetime.now(tashkent_tz).replace(tzinfo=None)
    if not (9 <= now_dt.hour < 21):
        return
    today = now_dt.date()
    today_str = today.isoformat()

    rows = await db.execute(
        """SELECT id, full_name, telegram_id, next_payment_date, payment_amount, trainer_id,
                  status, last_notif_7d_date, last_notif_3d_date
           FROM crm_students
           WHERE next_payment_date IS NOT NULL AND COALESCE(status, '') != 'archived'""",
        fetchall=True,
    ) or []

    for stu_id, full_name, tg_id, npd_str, amount, trainer_id, status_val, n7, n3 in rows:
        try:
            npd = datetime.strptime(npd_str, "%Y-%m-%d").date()
        except Exception:
            continue
        days_left = (npd - today).days

        if 3 < days_left <= 7 and n7 != today_str:
            async with db._tx_lock:
                await db.connection.execute(
                    "UPDATE crm_students SET last_notif_7d_date=? WHERE id=?",
                    (today_str, stu_id),
                )
                await db.connection.commit()
            if tg_id:
                await _send_tg_message(
                    tg_id,
                    f"💳 Напоминание об оплате: до следующей оплаты ({npd_str}) осталось {days_left} дн.",
                )
        elif days_left <= 3 and n3 != today_str:
            async with db._tx_lock:
                await db.connection.execute(
                    "UPDATE crm_students SET status='waiting_for_payment', last_notif_3d_date=? WHERE id=?",
                    (today_str, stu_id),
                )
                await db.connection.commit()
            if tg_id:
                await _send_tg_message(
                    tg_id,
                    f"⚠️ Напоминание об оплате: срок оплаты ({npd_str}) наступает через {max(days_left, 0)} дн.",
                )
            if trainer_id:
                await _send_tg_message(
                    trainer_id,
                    f"💳 У ученика {full_name} подходит срок оплаты ({npd_str}). Статус переведён в «Ожидает оплаты».",
                )


async def process_trainer_summaries() -> None:
    now_dt = datetime.now(tashkent_tz).replace(tzinfo=None)
    today = now_dt.date()
    now_hm = now_dt.strftime("%H:%M")

    for offset_days in (0, 1):
        target_date = (today + timedelta(days=offset_days)).isoformat()
        events = await _collect_events_for_date(target_date)
        for ev in events:
            if not ev.get("send_trainer_summary"):
                continue
            if ev.get("summary_days_before", 0) != offset_days:
                continue

            start_dt = datetime.fromisoformat(f"{target_date} {ev['_start_time']}")
            if start_dt <= now_dt:
                continue

            sum_time = ev.get("summary_send_time")
            if not sum_time:
                continue
            if now_hm < sum_time:
                continue

            single_id = ev["id"] if ev["_kind"] == "single" else None
            rec_id = ev["id"] if ev["_kind"] == "recurring" else None

            if await db.has_trainer_summary_sent(target_date, single_event_id=single_id, recurring_event_id=rec_id):
                continue

            recipient = ev.get("trainer_id") or ev.get("created_by")
            if not recipient:
                continue

            students = await db.get_students_for_event(
                ev.get("event_type"), ev.get("student_id"), ev.get("group_id")
            )
            att_list = await db.get_attendance_for_event(
                event_date=target_date, single_event_id=single_id, recurring_event_id=rec_id
            )
            att_by_stu = {a["student_id"]: a for a in att_list}

            confirmed, declined, no_reply, muted = [], [], [], []
            for stu in students:
                att = att_by_stu.get(stu["id"])
                if not stu.get("telegram_id") or not stu.get("polls_enabled", True):
                    if att and att["status"] == "confirmed":
                        confirmed.append(stu["full_name"])
                    elif att and att["status"] == "declined":
                        declined.append(stu["full_name"])
                    else:
                        muted.append(stu["full_name"])
                else:
                    if att and att["status"] == "confirmed":
                        confirmed.append(stu["full_name"])
                    elif att and att["status"] == "declined":
                        declined.append(stu["full_name"])
                    else:
                        no_reply.append(stu["full_name"])

            lines = [
                f"📋 Сводка перед тренировкой",
                f"🎾 {ev['title']}",
                f"📅 {target_date} в {ev['_start_time'][:5]}",
                "",
                f"✅ Придут ({len(confirmed)}): {', '.join(confirmed) if confirmed else '—'}",
                f"❌ Не придут ({len(declined)}): {', '.join(declined) if declined else '—'}",
                f"❔ Не ответили ({len(no_reply)}): {', '.join(no_reply) if no_reply else '—'}",
                f"🔕 Опрос не получали ({len(muted)}): {', '.join(muted) if muted else '—'}",
            ]
            ok = await _send_tg_message(recipient, "\n".join(lines))
            if ok:
                await db.mark_trainer_summary_sent(
                    target_date, single_event_id=single_id, recurring_event_id=rec_id
                )


async def crm_background_loop() -> None:
    logger.info("CRM background scheduler started")
    while True:
        try:
            await process_due_polls()
            await process_payment_notifications()
            await process_trainer_summaries()
        except asyncio.CancelledError:
            logger.info("CRM background scheduler stopped")
            break
        except Exception:
            logger.exception("Error in CRM background loop")
        await asyncio.sleep(60)
