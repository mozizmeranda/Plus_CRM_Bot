import logging
from aiogram import Bot, Dispatcher, types, F
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from .keyboards import get_registration_keyboard, keyboard, languages, offer_confirm_kb
from aiogram.types import ReplyKeyboardRemove
from .states import Registration
from .utils import is_valid_phone, offer_message, offer_accepted_and_phone, asking_for_number, texts, number_got
from database.database import db
from config.config import TELEGRAM_TOKEN
from .admin import router as admin_router
from config import config
from fastapi import APIRouter, Header, Request, status, HTTPException
import traceback
import os
from aiogram_sqlite_storage.sqlitestore import SQLStorage

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

bot_router = APIRouter(prefix="/webhook", tags=["Bot webhook endpoint"])
bot = Bot(token=TELEGRAM_TOKEN)
storage = SQLStorage(os.path.join(BASE_DIR, "fsm_storage.db"))
dp = Dispatcher(storage=storage)
dp.include_router(admin_router)



# --- Logging ---
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s"
)
logger = logging.getLogger(__name__)


async def on_startup():
    await db.create_tables()
    logger.info("Database tables created / checked.")


# --- /start handler ---
@dp.message(Command("start"))
async def start_func(message: types.Message, state: FSMContext):
    parts = (message.text or "").split(maxsplit=1)
    start_arg = parts[1].strip() if len(parts) > 1 else ""

    if start_arg.startswith("stu_"):
        invite_token = start_arg[4:]
        existing_user = await db.get_user_data_by_id(message.from_user.id)
        if existing_user:
            res = await db.link_student_by_invite_token(
                invite_token, message.from_user.id, phone=existing_user[0]
            )
            if res["status"] == "already_used":
                await message.answer("❌ Эта пригласительная ссылка уже использована другим пользователем.")
            elif res["status"] == "not_found":
                await message.answer("❌ Пригласительная ссылка недействительна.")
            else:
                await message.answer(
                    f"✅ Вы успешно привязаны к профилю ученика ({res['full_name']})!",
                    reply_markup=keyboard,
                )
            return
        await state.set_state(Registration.language)
        await state.update_data(invite_token=invite_token)
    else:
        await state.set_state(Registration.language)

    logger.info(
        "Start command | user_id=%s | username=%s",
        message.from_user.id,
        message.from_user.username
    )
    await message.answer(
        "Пожалуйста, выберите язык\n"
        "Please choose your language\n"
        "Iltimos, tilni tanlang",
        reply_markup=languages
    )


@dp.callback_query(F.data.startswith("l_"), Registration.language)
async def choice_language(call: types.CallbackQuery, state: FSMContext):
    lang = call.data.split("_")
    await state.update_data(language=lang[1])
    logger.info(
        "Language chosen | user_id=%s | username=%s | lang=%s",
        call.from_user.id,
        call.from_user.username,
        lang[1]
    )
    await call.message.edit_reply_markup(reply_markup=None)
    await call.message.answer(text=offer_message[lang[1]], reply_markup=offer_confirm_kb(lang[1]), parse_mode="HTML")
    await state.set_state(Registration.OffertaOk)
    await call.answer()


@dp.callback_query(F.data.startswith("offer_accept"), Registration.OffertaOk)
async def accept_offer(callback: types.CallbackQuery, state: FSMContext):
    lang = callback.data.split(":")[1]

    await callback.message.answer(
        text=offer_accepted_and_phone[lang],
        reply_markup=get_registration_keyboard(lang)
    )

    await state.set_state(Registration.phone_number)
    logger.info(
        "Offer accepted | user_id=%s | username=%s | lang=%s",
        callback.from_user.id,
        callback.from_user.username,
        lang
    )
    await callback.message.edit_reply_markup(reply_markup=None)
    await callback.answer()


# --- Phone number input ---
@dp.message(Registration.phone_number)
async def get_number(message: types.Message, state: FSMContext):
    user_data = await state.get_data()
    lang = user_data.get("language", "ru")

    # Log full user object for debugging
    logger.info("Phone input received | user=%s", vars(message.from_user))

    if message.text or message.contact:
        number = message.text or message.contact.phone_number

        if message.text and not is_valid_phone(message.text):
            logger.warning(
                "Invalid phone number | user_id=%s | username=%s | text=%s",
                message.from_user.id,
                message.from_user.username,
                message.text
            )
            await message.answer(texts["phone_error"][lang])
            return

        # Insert into DB
        logger.info(
            "Saving user to DB | user_id=%s | username=%s | full_name=%s | phone=%s | lang=%s",
            message.from_user.id,
            message.from_user.username,
            message.from_user.full_name,
            number,
            lang
        )
        await db.insert_into(
            message.from_user.id,
            message.from_user.full_name,
            message.from_user.username,
            number,
            lang
        )

        invite_token = user_data.get("invite_token")
        if invite_token:
            res = await db.link_student_by_invite_token(
                invite_token, message.from_user.id, phone=number
            )
            if res["status"] == "already_used":
                await message.answer("❌ Эта пригласительная ссылка уже использована другим пользователем.")
            elif res["status"] == "linked":
                await message.answer(f"✅ Вы успешно привязаны к профилю ученика ({res['full_name']})!")

        await message.reply(
            number_got[lang],
            reply_markup=ReplyKeyboardRemove()
        )

        await message.answer(
            texts["greeting"][lang],
            reply_markup=keyboard
        )
        await state.clear()
    else:
        logger.warning(
            "Wrong input received | user_id=%s | username=%s | text=%s",
            message.from_user.id,
            message.from_user.username,
            message.text
        )
        await message.answer(texts["wrong_input"][lang])
        

@dp.callback_query(F.data.startswith("rs_offer_accept"))
async def accept_offer(callback: types.CallbackQuery, state: FSMContext):
    lang = callback.data.split(":")[1]

    await state.set_state(Registration.phone_number)
    logger.info(
        "RS Offer accepted | user_id=%s | username=%s | lang=%s",
        callback.from_user.id,
        callback.from_user.username,
        lang
    )

    await callback.message.answer(
        texts["greeting"][lang],
        reply_markup=keyboard
    )
    await callback.answer()


@dp.callback_query(F.data.startswith("crm_poll:"))
async def crm_poll_callback(call: types.CallbackQuery):
    from datetime import datetime
    from zoneinfo import ZoneInfo
    from calendar_api.crm_scheduler import notify_trainer_attendance_change

    parts = call.data.split(":")
    if len(parts) != 3:
        await call.answer("Некорректные данные", show_alert=True)
        return
    action, target_id_str = parts[1], parts[2]
    try:
        target_id = int(target_id_str)
    except ValueError:
        await call.answer("Некорректные данные", show_alert=True)
        return

    if action == "mute":
        stu = await db.get_crm_student(target_id)
        if not stu or (stu.get("telegram_id") and stu["telegram_id"] != call.from_user.id):
            await call.answer("Профиль ученика не найден", show_alert=True)
            return
        await db.update_crm_student(target_id, {"polls_enabled": False})
        await call.message.edit_reply_markup(reply_markup=None)
        await call.answer("🔕 Опросы отключены. Вы можете включить их снова в Панели ученика.", show_alert=True)
        return

    if action not in ("yes", "no"):
        await call.answer()
        return

    att = await db.get_attendance_by_id(target_id)
    if not att:
        await call.message.edit_text("Опрос уже не актуален")
        await call.answer()
        return

    stu = await db.get_crm_student(att["student_id"])
    if not stu:
        await call.message.edit_text("Опрос уже не актуален")
        await call.answer()
        return

    now_dt = datetime.now(ZoneInfo("Asia/Tashkent")).replace(tzinfo=None)
    event_date = att["event_date"]
    ev = None
    start_time_str = ""
    is_stale = False

    if att.get("single_event_id"):
        ev = await db.get_single_event(att["single_event_id"])
        if not ev or ev["status"] == "cancelled" or datetime.fromisoformat(ev["start_datetime"]) <= now_dt:
            is_stale = True
        else:
            start_time_str = ev["start_datetime"][11:19]
    elif att.get("recurring_event_id"):
        ev = await db.get_recurring_event(att["recurring_event_id"])
        if (
            not ev
            or await db.is_training_cancelled(event_date, recurring_event_id=att["recurring_event_id"])
            or datetime.fromisoformat(f"{event_date} {ev['start_time']}") <= now_dt
        ):
            is_stale = True
        else:
            start_time_str = ev["start_time"]
    else:
        is_stale = True

    if is_stale:
        await call.message.edit_text("Опрос уже не актуален")
        await call.answer()
        return

    new_status = "confirmed" if action == "yes" else "declined"
    was_declined = att["status"] == "declined"

    await db.upsert_attendance(
        student_id=stu["id"],
        event_date=event_date,
        status=new_status,
        single_event_id=att.get("single_event_id"),
        recurring_event_id=att.get("recurring_event_id"),
    )

    if new_status == "declined" or (new_status == "confirmed" and was_declined):
        await notify_trainer_attendance_change(
            event=ev,
            student=stu,
            event_date=event_date,
            start_time_str=start_time_str,
            new_status=new_status,
            was_declined=was_declined,
        )

    reply_text = "✅ Вы подтвердили участие в тренировке." if new_status == "confirmed" else "❌ Вы отметили, что не придете."
    await call.message.edit_text(f"{call.message.text}\n\n{reply_text}")
    await call.answer(reply_text)


_HOT_NOTIFY_OFF_TEXTS = {
    "ru": "🔕 Вы отписались от уведомлений о горячих слотах. Вернуть их можно в профиле.",
    "en": "🔕 You have unsubscribed from hot slot notifications. You can re-enable them in your profile.",
    "uz": "🔕 Qaynoq slotlar haqidagi bildirishnomalar o'chirildi. Ularni profildan qayta yoqishingiz mumkin.",
    "uz-cyr": "🔕 Қайноқ слотлар ҳақидаги билдиришномалар ўчирилди. Уларни профилдан қайта ёқишингиз мумкин.",
}


@dp.callback_query(F.data == "hot_notify_off")
async def hot_slots_notify_off(call: types.CallbackQuery):
    user_id = call.from_user.id
    await db.set_user_hot_slots_notify(user_id, False)
    lang = await db.get_user_language(user_id) or "ru"
    reply_msg = _HOT_NOTIFY_OFF_TEXTS.get(lang, _HOT_NOTIFY_OFF_TEXTS["ru"])

    # Убираем кнопку отписки, оставляя кнопку Mini App (и любые другие кнопки)
    if call.message and call.message.reply_markup and call.message.reply_markup.inline_keyboard:
        new_rows = []
        for row in call.message.reply_markup.inline_keyboard:
            kept = [btn for btn in row if btn.callback_data != "hot_notify_off"]
            if kept:
                new_rows.append(kept)
        try:
            await call.message.edit_reply_markup(
                reply_markup=types.InlineKeyboardMarkup(inline_keyboard=new_rows) if new_rows else None
            )
        except Exception as exc:
            logger.warning("Failed to update markup on hot_notify_off for %s: %s", user_id, exc)

    await call.answer(reply_msg, show_alert=True)


@bot_router.post("", status_code=status.HTTP_200_OK)
async def telegram_webhook(
        request: Request,
        # FastAPI автоматически сопоставит этот параметр с заголовком X-Telegram-Bot-Api-Secret-Token
        x_telegram_bot_api_secret_token: str | None = Header(default=None)
):
    """Эндпоинт, куда Telegram шлет POST-запросы"""

    # 1. ПРОВЕРКА БЕЗОПАСНОСТИ:
    # Если заголовок не совпадает с секретом из config.py — сбрасываем фейковый запрос с кодом 403
    if x_telegram_bot_api_secret_token != config.WEBHOOK_SECRET:
        logger.warning("Попытка доступа с неверным секретным токеном!")
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Invalid secret token"
        )

    # 2. ОБРАБОТКА АПДЕЙТА:
    try:
        update_json = await request.json()
        update = types.Update(**update_json)

        # Передаем обновление в диспетчер aiogram
        await dp.feed_update(bot=bot, update=update)

    except Exception as e:
        # Логируем ошибку со стектрейсом у себя в консоли/файле
        logger.exception("Ошибка при обработке вебхука Telegram: %s", e)
        await bot.send_message(chat_id=config.ADMIN_ID, text=f"Error in webhookhandler\n\n{traceback.format_exc()}")


# --- Main ---
# async def main():
#     await dp.start_polling(bot)
#
# if __name__ == "__main__":
#     import asyncio
#     asyncio.run(main())
