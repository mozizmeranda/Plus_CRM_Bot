import asyncio
import html
import json
import logging
import re
from datetime import date, datetime, timedelta
from typing import Dict, List, Optional
from zoneinfo import ZoneInfo

import httpx
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, WebAppInfo
from fastapi import APIRouter, Header, HTTPException, Query
from pydantic import BaseModel, Field

from config import config
from database.database import db
from telegram_bot.bot_app import bot

logger = logging.getLogger(__name__)
tashkent_tz = ZoneInfo("Asia/Tashkent")

router = APIRouter(prefix="/admin", tags=["Hot Slots"])

# ─── Constants & Localization ────────────────────────────────────────────────

CLUB_NAME = "Tennis Plus"

RU_MONTHS_GEN = {
    1: "января", 2: "февраля", 3: "марта", 4: "апреля",
    5: "мая", 6: "июня", 7: "июля", 8: "августа",
    9: "сентября", 10: "октября", 11: "ноября", 12: "декабря",
}

RU_WEEKDAYS = {
    0: "понедельник",
    1: "вторник",
    2: "среда",
    3: "четверг",
    4: "пятница",
    5: "суббота",
    6: "воскресенье",
}

BROADCAST_BUTTONS = {
    "book": {
        "ru": "🎾 Открыть / Забронировать",
        "en": "🎾 Open / Book now",
        "uz": "🎾 Ochish / Band qilish",
        "uz-cyr": "🎾 Очиш / Банд қилиш",
    },
    "unsub": {
        "ru": "🔕 Отключить такие уведомления",
        "en": "🔕 Disable these notifications",
        "uz": "🔕 Bunday bildirishnomalarni o'chirish",
        "uz-cyr": "🔕 Бундай билдиришномаларни ўчириш",
    },
}


# ─── Request Models ──────────────────────────────────────────────────────────

class HotSlotDiscountCreate(BaseModel):
    location: str
    booking_date: str = Field(..., description="YYYY-MM-DD")
    time_slots: List[str] = Field(..., min_length=1)
    discount_price: int = Field(..., gt=0)
    telegram_id: Optional[int] = None


class HotSlotDiscountDelete(BaseModel):
    location: str
    booking_date: str = Field(..., description="YYYY-MM-DD")
    time_slots: List[str] = Field(..., min_length=1)
    telegram_id: Optional[int] = None


class HotSlotGenerateBody(BaseModel):
    location: str
    booking_date: str = Field(..., description="YYYY-MM-DD")
    time_slots: List[str] = Field(..., min_length=1)
    discount_price: Optional[int] = None
    trainer_note: Optional[str] = None
    telegram_id: Optional[int] = None


class HotSlotBroadcastBody(BaseModel):
    location: str
    texts: Dict[str, str] = Field(
        ..., description="Словарь текстов с ключами ru, en, uz, uz-cyr"
    )
    booking_date: Optional[str] = None
    time_slots: Optional[List[str]] = None
    discount_price: Optional[int] = None
    telegram_id: Optional[int] = None


class CourtMemberPaymentNotifyUpdate(BaseModel):
    location: str
    telegram_id: int
    notify_on_payment: bool


# ─── Helpers ─────────────────────────────────────────────────────────────────

def _validate_iso_date(date_str: str) -> date:
    try:
        return datetime.strptime(date_str, "%Y-%m-%d").date()
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid booking_date format, expected YYYY-MM-DD")


async def _require_hot_slots_access(
    location: str,
    header_tg_id: Optional[int],
    body_tg_id: Optional[int] = None,
) -> int:
    actor_id = header_tg_id if header_tg_id is not None else body_tg_id
    if not actor_id:
        raise HTTPException(status_code=401, detail="Missing X-Telegram-Id header or telegram_id")
    if config.ADMIN_ID and int(actor_id) == int(config.ADMIN_ID):
        return int(actor_id)
    role = await db.get_member_role(location, int(actor_id))
    if role not in ("admin", "trainer"):
        raise HTTPException(
            status_code=403,
            detail="Access denied: admin or trainer role required for this location",
        )
    return int(actor_id)


_VALID_TG_TAG_RE = re.compile(
    r"</?(?:b|strong|i|em|u|ins|s|strike|del|code|pre|blockquote)\s*>"
    r"|<a\s+href=\"[^\"]+\"\s*>"
    r"|</a>",
    re.IGNORECASE,
)


def _to_telegram_html(text: str) -> str:
    """
    Санитайзер текста для Telegram parse_mode='HTML':
    - Конвертирует случайный Markdown (**bold**, ~~strike~~, ### Заголовок)
    - Заменяет <br>/<p> на переносы строк
    - Экранирует лишние &, <, >, сохраняя только валидные Telegram HTML-теги
    """
    if not text:
        return ""
    s = text.replace("\r\n", "\n")
    # HTML line breaks / paragraphs -> newlines
    s = re.sub(r"<\s*br\s*/?\s*>", "\n", s, flags=re.IGNORECASE)
    s = re.sub(r"</\s*p\s*>\s*<\s*p[^>]*>", "\n\n", s, flags=re.IGNORECASE)
    s = re.sub(r"</?\s*p[^>]*>", "", s, flags=re.IGNORECASE)
    # Strip markdown headings
    s = re.sub(r"(?m)^\s*#{1,6}\s+", "", s)
    # Convert accidental **bold** and ~~strike~~
    s = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", s, flags=re.DOTALL)
    s = re.sub(r"~~(.+?)~~", r"<s>\1</s>", s, flags=re.DOTALL)

    # Protect valid Telegram HTML tags while escaping everything else
    tokens: List[str] = []

    def _stash(match: re.Match) -> str:
        idx = len(tokens)
        tokens.append(match.group(0))
        return f"\x00TG_TAG_{idx}\x00"

    protected = _VALID_TG_TAG_RE.sub(_stash, s)
    escaped = html.escape(protected, quote=False)

    for idx, tag in enumerate(tokens):
        escaped = escaped.replace(f"\x00TG_TAG_{idx}\x00", tag)
    return escaped.strip()


def _strip_html_tags(text: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", "", text or ""))


def _season_ru(month: int) -> str:
    if month in (12, 1, 2):
        return "зима"
    if month in (3, 4, 5):
        return "весна"
    if month in (6, 7, 8):
        return "лето"
    return "осень"


def _fmt_sum(val: int) -> str:
    return f"{int(val):,}".replace(",", " ")


def _build_gemini_prompt(
    court_name: str,
    target_date: date,
    slots_info: List[dict],
    discount_price: Optional[int],
    trainer_note: Optional[str],
) -> tuple[str, dict]:
    today = datetime.now(tashkent_tz).date()
    if target_date == today:
        relative_day = "сегодня"
    elif target_date == today + timedelta(days=1):
        relative_day = "завтра"
    else:
        relative_day = "обычный день"

    weekday = RU_WEEKDAYS[target_date.weekday()]
    is_weekend = target_date.weekday() >= 5
    season = _season_ru(target_date.month)
    date_human = f"{target_date.day} {RU_MONTHS_GEN[target_date.month]} {target_date.year}"
    date_iso = target_date.isoformat()

    slot_lines = []
    for s in slots_info:
        orig = s["original_price"]
        eff_disc = discount_price if discount_price is not None else s.get("discount_price")
        if eff_disc is not None and 0 < eff_disc < orig:
            diff = orig - eff_disc
            slot_lines.append(
                f"- {s['time_slot']}: обычная цена {_fmt_sum(orig)} сум, "
                f"новая цена {_fmt_sum(eff_disc)} сум (скидка {_fmt_sum(diff)} сум)"
            )
        else:
            slot_lines.append(f"- {s['time_slot']}: цена {_fmt_sum(orig)} сум")

    note_block = ""
    if trainer_note and trainer_note.strip():
        note_block = (
            f"\nДополнительный повод/акция (органично вплети смысл в текст, "
            f"НЕ пиши фразу «Заметка от тренера:»): {trainer_note.strip()}"
        )

    prompt = (
        f"Ты копирайтер теннисного клуба {CLUB_NAME}. Напиши короткое, живое, привлекательное "
        f"уведомление о горящих свободных слотах на корте для рассылки в Telegram.\n\n"
        f"Исходные данные:\n"
        f"- Клуб: {CLUB_NAME}\n"
        f"- Корт / локация: {court_name}\n"
        f"- Дата: {date_human} ({date_iso}), {weekday}"
        f"{' (выходной день)' if is_weekend else ' (будний день)'}\n"
        f"- Относительно сегодняшнего дня: {relative_day}"
        f"{' — обязательно упомяни это явно!' if relative_day in ('сегодня', 'завтра') else ''}\n"
        f"- Время года: {season} (используй уместный живой контекст, например зимой — тёплый уютный крытый корт)\n"
        f"- Свободные слоты и цены:\n" + "\n".join(slot_lines) +
        f"{note_block}\n\n"
        f"Строгие правила оформления:\n"
        f"1. Верни JSON с 4 обязательными ключами: \"ru\", \"en\", \"uz\", \"uz-cyr\".\n"
        f"2. Все 4 версии должны передавать одинаковый смысл, даты, слоты и цифры.\n"
        f"3. Используй ТОЛЬКО Telegram HTML-теги: <b>, <s>, <i>. "
        f"НИКАКОГО Markdown (**, ###, ~~) и никаких <br> или <p> — переносы строк обычным \\n.\n"
        f"4. Если есть скидка, укажи старую цену в <s>...</s>, новую цену в <b>...</b> и размер скидки как «скидка X сум». "
        f"НЕ используй канцеляризм «ваша выгода».\n"
        f"5. Добавь уместные эмодзи, текст должен быть компактным и читаемым на экране смартфона."
    )

    meta = {
        "club_name": CLUB_NAME,
        "court_name": court_name,
        "booking_date": date_iso,
        "date_human": date_human,
        "weekday": weekday,
        "is_weekend": is_weekend,
        "relative_day": relative_day,
        "season": season,
        "slots": slots_info,
    }
    return prompt, meta


async def _call_gemini(prompt: str) -> Dict[str, str]:
    if not config.GEMINI_API_KEY:
        raise HTTPException(status_code=500, detail="GEMINI_API_KEY is not configured")

    url = (
        f"https://generativelanguage.googleapis.com/v1beta/models/"
        f"{config.GEMINI_MODEL}:generateContent?key={config.GEMINI_API_KEY}"
    )
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            "responseMimeType": "application/json",
            "responseSchema": {
                "type": "OBJECT",
                "properties": {
                    "ru": {"type": "STRING"},
                    "en": {"type": "STRING"},
                    "uz": {"type": "STRING"},
                    "uz-cyr": {"type": "STRING"},
                },
                "required": ["ru", "en", "uz", "uz-cyr"],
            },
        },
    }

    async with httpx.AsyncClient(timeout=httpx.Timeout(30.0, connect=10.0)) as client:
        resp = await client.post(url, json=payload)

    if resp.status_code >= 400:
        logger.error("Gemini API error %s: %s", resp.status_code, resp.text[:500])
        raise HTTPException(status_code=502, detail=f"Gemini API error: {resp.status_code}")

    data = resp.json()
    try:
        raw_text = data["candidates"][0]["content"]["parts"][0]["text"]
        parsed = json.loads(raw_text)
    except Exception as exc:
        logger.error("Failed to parse Gemini response: %s | raw=%s", exc, str(data)[:500])
        raise HTTPException(status_code=502, detail="Invalid JSON returned by Gemini API")

    result: Dict[str, str] = {}
    for lang_key in ("ru", "en", "uz", "uz-cyr"):
        if lang_key not in parsed or not isinstance(parsed[lang_key], str):
            raise HTTPException(status_code=502, detail=f"Gemini response missing '{lang_key}'")
        result[lang_key] = _to_telegram_html(parsed[lang_key])
    return result


def _build_broadcast_markup(lang: str) -> InlineKeyboardMarkup:
    lang_key = lang if lang in ("ru", "en", "uz", "uz-cyr") else "ru"
    book_text = BROADCAST_BUTTONS["book"][lang_key]
    unsub_text = BROADCAST_BUTTONS["unsub"][lang_key]
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=book_text, web_app=WebAppInfo(url=config.MINI_APP_URL))],
            [InlineKeyboardButton(text=unsub_text, callback_data="hot_notify_off")],
        ]
    )


async def _run_hot_slots_broadcast(
    location: str,
    texts: Dict[str, str],
    initiator_id: int,
) -> None:
    subscribers = await db.get_hot_slots_subscribers()
    delivered = 0
    failed = 0

    sanitized_texts = {k: _to_telegram_html(v) for k, v in texts.items() if isinstance(v, str)}
    fallback_text = sanitized_texts.get("ru") or next(iter(sanitized_texts.values()), "")

    for user_id, lang in subscribers:
        msg_text = sanitized_texts.get(lang) or fallback_text
        if not msg_text:
            continue
        markup = _build_broadcast_markup(lang)
        try:
            await bot.send_message(
                chat_id=user_id,
                text=msg_text,
                parse_mode="HTML",
                reply_markup=markup,
            )
            delivered += 1
        except TelegramRetryAfter as e:
            await asyncio.sleep(float(e.retry_after) + 0.1)
            try:
                await bot.send_message(
                    chat_id=user_id,
                    text=msg_text,
                    parse_mode="HTML",
                    reply_markup=markup,
                )
                delivered += 1
            except Exception:
                failed += 1
        except TelegramBadRequest:
            try:
                await bot.send_message(
                    chat_id=user_id,
                    text=_strip_html_tags(msg_text),
                    reply_markup=markup,
                )
                delivered += 1
            except Exception:
                failed += 1
        except TelegramForbiddenError:
            failed += 1
        except Exception as exc:
            logger.warning("Hot slots broadcast error for user %s: %s", user_id, exc)
            failed += 1

        await asyncio.sleep(0.05)

    report = (
        f"📣 <b>Рассылка горячих слотов завершена</b>\n"
        f"📍 Локация: <b>{location}</b>\n"
        f"✅ Доставлено: <b>{delivered}</b>\n"
        f"❌ Не доставлено: <b>{failed}</b>\n"
        f"👥 Всего получателей: <b>{len(subscribers)}</b>"
    )
    report_targets = {initiator_id}
    if config.ADMIN_ID:
        report_targets.add(int(config.ADMIN_ID))
    for target_id in report_targets:
        try:
            await bot.send_message(chat_id=target_id, text=report, parse_mode="HTML")
        except Exception as exc:
            logger.warning("Failed to send broadcast report to %s: %s", target_id, exc)


# ─── Hot Slots Endpoints ─────────────────────────────────────────────────────

@router.post("/hot-slots/discount")
async def create_or_update_hot_slot_discount(
    body: HotSlotDiscountCreate,
    x_telegram_id: Optional[int] = Header(default=None, alias="X-Telegram-Id"),
):
    actor_id = await _require_hot_slots_access(body.location, x_telegram_id, body.telegram_id)
    _validate_iso_date(body.booking_date)

    res = await db.upsert_slot_discounts(
        location=body.location,
        booking_date=body.booking_date,
        time_slots=body.time_slots,
        discount_price=body.discount_price,
        created_by=actor_id,
    )
    if res["status"] == "occupied":
        raise HTTPException(status_code=409, detail=f"Slot {res['slot']} is already occupied")
    if res["status"] == "no_price":
        raise HTTPException(status_code=400, detail=f"No base price found for slot {res['slot']}")
    if res["status"] == "invalid_price":
        raise HTTPException(
            status_code=400,
            detail=f"discount_price must be between 1 and {res['original_price'] - 1} for slot {res['slot']}",
        )
    return {"status": "ok", "discounts": res["discounts"]}


@router.delete("/hot-slots/discount")
async def delete_hot_slot_discount(
    body: HotSlotDiscountDelete,
    x_telegram_id: Optional[int] = Header(default=None, alias="X-Telegram-Id"),
):
    await _require_hot_slots_access(body.location, x_telegram_id, body.telegram_id)
    _validate_iso_date(body.booking_date)
    deleted = await db.delete_slot_discounts(body.location, body.booking_date, body.time_slots)
    return {"status": "ok", "deleted": deleted}


@router.get("/hot-slots/discounts")
async def get_hot_slot_discounts(
    location: str = Query(...),
    booking_date: Optional[str] = Query(default=None),
    telegram_id: Optional[int] = Query(default=None),
    x_telegram_id: Optional[int] = Header(default=None, alias="X-Telegram-Id"),
):
    await _require_hot_slots_access(location, x_telegram_id, telegram_id)
    if booking_date:
        _validate_iso_date(booking_date)
    discounts = await db.list_slot_discounts(location, booking_date=booking_date)
    return {"discounts": discounts}


@router.post("/hot-slots/generate")
async def generate_hot_slots_texts(
    body: HotSlotGenerateBody,
    x_telegram_id: Optional[int] = Header(default=None, alias="X-Telegram-Id"),
):
    await _require_hot_slots_access(body.location, x_telegram_id, body.telegram_id)
    target_date = _validate_iso_date(body.booking_date)

    check = await db.check_slots_availability_and_prices(
        body.location, body.booking_date, body.time_slots
    )
    if check["status"] == "occupied":
        raise HTTPException(status_code=409, detail=f"Slot {check['slot']} is already occupied")
    if check["status"] == "no_price":
        raise HTTPException(status_code=400, detail=f"No base price found for slot {check['slot']}")

    slots_info = check["slots"]
    if body.discount_price is not None:
        for s in slots_info:
            if not (0 < body.discount_price < s["original_price"]):
                raise HTTPException(
                    status_code=400,
                    detail=f"discount_price must be between 1 and {s['original_price'] - 1} for slot {s['time_slot']}",
                )

    cal_row = await db.execute(
        "SELECT name FROM calendars WHERE id = ?", (body.location,), fetchone=True
    )
    court_name = cal_row[0] if cal_row else body.location

    prompt, meta = _build_gemini_prompt(
        court_name=court_name,
        target_date=target_date,
        slots_info=slots_info,
        discount_price=body.discount_price,
        trainer_note=body.trainer_note,
    )
    texts = await _call_gemini(prompt)
    return {"texts": texts, "meta": meta}


@router.post("/hot-slots/broadcast")
async def broadcast_hot_slots(
    body: HotSlotBroadcastBody,
    x_telegram_id: Optional[int] = Header(default=None, alias="X-Telegram-Id"),
):
    actor_id = await _require_hot_slots_access(body.location, x_telegram_id, body.telegram_id)
    if not body.texts or not body.texts.get("ru"):
        raise HTTPException(status_code=400, detail="texts must contain at least 'ru'")

    saved_discounts = None
    if body.discount_price is not None and body.booking_date and body.time_slots:
        _validate_iso_date(body.booking_date)
        res = await db.upsert_slot_discounts(
            location=body.location,
            booking_date=body.booking_date,
            time_slots=body.time_slots,
            discount_price=body.discount_price,
            created_by=actor_id,
        )
        if res["status"] == "occupied":
            raise HTTPException(status_code=409, detail=f"Slot {res['slot']} is already occupied")
        if res["status"] == "no_price":
            raise HTTPException(status_code=400, detail=f"No base price found for slot {res['slot']}")
        if res["status"] == "invalid_price":
            raise HTTPException(
                status_code=400,
                detail=f"discount_price must be between 1 and {res['original_price'] - 1} for slot {res['slot']}",
            )
        saved_discounts = res["discounts"]

    asyncio.create_task(_run_hot_slots_broadcast(body.location, body.texts, actor_id))
    return {
        "status": "started",
        "discounts_saved": saved_discounts,
    }


# ─── Court Members Payment Notifications (Swagger Admin) ─────────────────────

@router.get("/court-members/payment-notify", tags=["Admin"])
async def list_court_members_payment_notify(
    location: str = Query(...),
    x_telegram_id: Optional[int] = Header(default=None, alias="X-Telegram-Id"),
):
    if x_telegram_id is not None:
        await _require_hot_slots_access(location, x_telegram_id)
    members = await db.get_court_members_payment_notify(location)
    return {"location": location, "members": members}


@router.put("/court-members/payment-notify", tags=["Admin"])
async def update_court_member_payment_notify(
    body: CourtMemberPaymentNotifyUpdate,
    x_telegram_id: Optional[int] = Header(default=None, alias="X-Telegram-Id"),
):
    if x_telegram_id is not None:
        await _require_hot_slots_access(body.location, x_telegram_id)
    updated = await db.set_court_member_payment_notify(
        location=body.location,
        telegram_id=body.telegram_id,
        notify_on_payment=body.notify_on_payment,
    )
    if not updated:
        raise HTTPException(status_code=404, detail="Court member not found")
    return {
        "status": "ok",
        "location": body.location,
        "telegram_id": body.telegram_id,
        "notify_on_payment": body.notify_on_payment,
    }
