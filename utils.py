from config.config import PLAY_ON_API_KEY
from httpx import AsyncClient
from config.config import *
import base64
from nanoid import generate
import logging
from network.client import get_http_client
from fastapi import Body, Depends, FastAPI, HTTPException, Header, status
import secrets


logger = logging.getLogger(__name__)


async def send_check_to_admin(client: AsyncClient, photo_bytes, filename, content_type, caption, reply_markup):
    try:
        url = f'https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendPhoto'
        response = await client.post(
            url,
            data={
                'chat_id': ADMIN_ID,
                'caption': caption,
                'reply_markup': reply_markup
            },
            files={'photo': (filename, photo_bytes, content_type)},
            timeout=60
        )
        response.json()
        return 1

    except Exception as exp:
        print(f"Error while sending photo to admin from\n {caption}")
        return 0


async def notify_admin(func_name: str, error: str, arguments=None):
    if arguments is None:
        arguments = {"00": 00}
    try:
        url = f'https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage'
        text = (f"Func name:\n ```{func_name}``` \n\nError:\n ```{error}```  \n "
                f"Arguments:\n ```{arguments.items() if arguments else 0}```\n")
        response = await get_http_client().post(
            url,
            data={
                'chat_id': ADMIN_ID,
                'text': text,
                'parse_mode': 'MarkdownV2'
            },
            timeout=60
        )
        response.json()

    except Exception as exp:
        logger.error("Error in notify admin: %s", exp)



alphabet = '0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz'


def nanoid_generate():
    return generate(alphabet, 8)


async def notify_court_members_payment(
    bot,
    db,
    location: str,
    booking_date: str,
    time_slots: list,
    total_price,
    order_id: str,
    client_name: str = "Неизвестно",
    client_username: str = None,
    client_phone: str = "Неизвестно",
) -> None:
    """
    Отправляет уведомление об успешной оплате участникам корта из calendar_members,
    у которых COALESCE(notify_on_payment, 1) = 1.
    """
    try:
        recipients = await db.get_payment_notify_recipients(location)
        if not recipients:
            return
        cal_row = await db.execute(
            "SELECT name FROM calendars WHERE id = ?", (location,), fetchone=True
        )
        court_name = cal_row[0] if cal_row else location
        slots_str = ", ".join(time_slots) if isinstance(time_slots, (list, tuple)) else str(time_slots)
        price_str = f"{int(total_price):,}".replace(",", " ") if total_price is not None else "0"
        client_str = client_name or "Неизвестно"
        if client_username:
            uname = client_username.lstrip("@")
            client_str += f" (@{uname})"

        text = (
            f"💳 <b>Новая оплаченная бронь</b>\n\n"
            f"🏟 <b>Корт:</b> {court_name}\n"
            f"📅 <b>Дата:</b> {booking_date}\n"
            f"⏰ <b>Слоты:</b> {slots_str}\n"
            f"💰 <b>Сумма:</b> {price_str} сум\n"
            f"👤 <b>Клиент:</b> {client_str}\n"
            f"📞 <b>Телефон:</b> {client_phone or 'Неизвестно'}\n"
            f"🔖 <code>booking_{order_id}</code>"
        )
        for uid in recipients:
            try:
                await bot.send_message(chat_id=uid, text=text, parse_mode="HTML")
            except Exception as exc:
                logger.warning("Failed to notify court member %s about payment %s: %s", uid, order_id, exc)
    except Exception as exc:
        logger.warning("notify_court_members_payment failed for order %s: %s", order_id, exc)
    



