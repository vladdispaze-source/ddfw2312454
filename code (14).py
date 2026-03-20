
import asyncio
import logging
import re
import os
from aiogram import Bot, Dispatcher, types, F
from aiogram.filters import Command
from aiogram.utils.keyboard import InlineKeyboardBuilder
from aiogram.enums import ParseMode
from aiogram.client.bot import DefaultBotProperties
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage

# Авто-установка asyncpg
try:
    import asyncpg
except ModuleNotFoundError:
    import subprocess, sys
    logging.info("asyncpg не найден — пытаюсь установить через pip...")
    subprocess.check_call([sys.executable, "-m", "pip", "install", "asyncpg"])
    import asyncpg

# ================= КОНФИГУРАЦИЯ =================
TOKEN = "8556222128:AAF7mK4XsW9kVbkee61f5DMqxr5dFkVcnZk"
MANAGER_CHAT_ID = 8783731724
ADMINS = {MANAGER_CHAT_ID}

def is_admin(user_id: int) -> bool:
    return user_id in ADMINS

DATABASE_URL = os.getenv(
    "DATABASE_URL",
    "postgresql://bothost_db_66107fa917bb:-YwOsxG1alf19HpREdC2B5jucVKbhP5FnS-bt4klZFo@node1.pghost.ru:32858/bothost_db_66107fa917bb"
)
# =================================================

bot = Bot(token=TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
dp = Dispatcher(storage=MemoryStorage())

user_discounts: dict[int, int] = {}     # user_id -> percent (активная скидка до покупки)
used_promo_users: set[int] = set()      # user_id -> те, кто УЖЕ использовал скидку при покупке
db_pool: asyncpg.pool.Pool | None = None

async def init_db(pool: asyncpg.pool.Pool):
    async with pool.acquire() as conn:
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS promos (
                code TEXT PRIMARY KEY,
                percent INTEGER NOT NULL
            )
        """)
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS promo_uses (
                user_id BIGINT PRIMARY KEY,
                code TEXT,
                percent INTEGER DEFAULT 0,
                used BOOLEAN DEFAULT FALSE
            )
        """)
        row = await conn.fetchrow("SELECT COUNT(*) AS cnt FROM promos")
        if row and row["cnt"] == 0:
            await conn.execute("INSERT INTO promos(code, percent) VALUES($1, $2), ($3, $4)",
                               "TEST", 10, "ЮМИКО", 10)

async def get_promo_percent(code: str):
    global db_pool
    if not db_pool: return None
    async with db_pool.acquire() as conn:
        row = await conn.fetchrow("SELECT percent FROM promos WHERE code = $1", code)
        return row["percent"] if row else None

async def add_promo_db(code: str, percent: int):
    global db_pool
    async with db_pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO promos(code, percent) VALUES($1, $2) ON CONFLICT (code) DO UPDATE SET percent = EXCLUDED.percent",
            code, percent
        )

async def del_promo_db(code: str):
    global db_pool
    async with db_pool.acquire() as conn:
        await conn.execute("DELETE FROM promos WHERE code = $1", code)

async def list_promos_db():
    global db_pool
    async with db_pool.acquire() as conn:
        rows = await conn.fetch("SELECT code, percent FROM promos ORDER BY code")
        return [(r["code"], r["percent"]) for r in rows]

async def save_promo_use(user_id: int, code: str | None, percent: int, used: bool):
    global db_pool
    if not db_pool: return
    async with db_pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO promo_uses(user_id, code, percent, used) VALUES($1, $2, $3, $4) "
            "ON CONFLICT (user_id) DO UPDATE SET code = EXCLUDED.code, percent = EXCLUDED.percent, used = EXCLUDED.used",
            user_id, code, percent, used
        )

async def mark_promo_used(user_id: int):
    global db_pool
    if not db_pool: return
    async with db_pool.acquire() as conn:
        await conn.execute("UPDATE promo_uses SET used = TRUE WHERE user_id = $1", user_id)
        used_promo_users.add(user_id)

async def load_promo_uses():
    global db_pool
    if not db_pool: return
    async with db_pool.acquire() as conn:
        rows = await conn.fetch("SELECT user_id, percent, used FROM promo_uses")
        for r in rows:
            uid = r["user_id"]
            if r["used"]:
                used_promo_users.add(uid) # Этот юзер уже потратил свой шанс
            elif r["percent"] > 0:
                user_discounts[uid] = r["percent"] # У юзера есть активированная, но не потраченная скидка

class PromoStates(StatesGroup):
    waiting_for_promo = State()

def get_discounted_text(text: str, user_id: int):
    discount = user_discounts.get(user_id, 0)
    if discount == 0:
        return text

    def replace_price(match):
        price_str = match.group(1).replace(" ", "").replace(",", "")
        try:
            price = int(price_str)
        except ValueError:
            return match.group(0)
        new_price = int(price * (1 - discount / 100))
        return f"{new_price} ₽"

    return re.sub(r'([\d\s,]+)\s*₽', replace_price, text)

def main_menu(user_id: int):
    builder = InlineKeyboardBuilder()
    builder.row(types.InlineKeyboardButton(text="🕹 Metro Royale (Буст/Карты)", callback_data="metro"))
    builder.row(types.InlineKeyboardButton(text="🛒 Магазин Предметов", callback_data="metro_shop"))
    
    # Кнопка видна, если скидка еще не активирована И если юзер еще никогда не покупал со скидкой
    if user_id not in user_discounts and user_id not in used_promo_users:
        builder.row(types.InlineKeyboardButton(text="🎟 Ввести промокод", callback_data="enter_promo"))
    
    RULES_URL = os.getenv("RULES_URL", "https://t.me/+SUlaqxQaZzdmZWZh")
    MANAGER_URL = os.getenv("MANAGER_URL", "https://t.me/nn_mng")
    builder.row(types.InlineKeyboardButton(text="‼️ ПРАВИЛА НН ШОПА ‼️", url=RULES_URL))
    builder.row(types.InlineKeyboardButton(text="📞 Связь с менеджером", url=MANAGER_URL))
    return builder.as_markup()

def metro_menu():
    builder = InlineKeyboardBuilder()
    builder.row(types.InlineKeyboardButton(text="🗺 Сопровождение (Карты 5-8)", callback_data="metro_maps"))
    builder.row(types.InlineKeyboardButton(text="💰 Буст Балика (Валюта)", callback_data="boost_palik"))
    builder.row(types.InlineKeyboardButton(text="⬅️ Назад", callback_data="start"))
    return builder.as_markup()

@dp.callback_query(F.data == "enter_promo")
async def promo_start(callback: types.CallbackQuery, state: FSMContext):
    user_id = callback.from_user.id
    if user_id in used_promo_users:
        await callback.answer("Вы уже использовали промокод для покупки.", show_alert=True)
        return
    if user_id in user_discounts:
        await callback.answer("У вас уже активирована скидка.", show_alert=True)
        return

    await callback.message.answer("⌨️ Введите промокод:")
    await state.set_state(PromoStates.waiting_for_promo)
    await callback.answer()

@dp.message(PromoStates.waiting_for_promo)
async def promo_check(message: types.Message, state: FSMContext):
    user_id = message.from_user.id
    code = message.text.strip().upper()
    
    # Кнопка отмены
    if code == "ОТМЕНА":
        await state.clear()
        await message.answer("Ввод отменен.", reply_markup=main_menu(user_id))
        return

    percent = await get_promo_percent(code)
    
    if percent:
        user_discounts[user_id] = percent
        try:
            await save_promo_use(user_id, code, percent, False)
        except Exception as e:
            logging.error(f"Ошибка БД: {e}")

        admin_msg = (f"🔔 <b>Активирован промокод!</b>\n\n"
                     f"Юзер: {message.from_user.full_name}\n"
                     f"ID: <code>{user_id}</code>\n"
                     f"Код: {code} ({percent}%)")
        try:
            await bot.send_message(MANAGER_CHAT_ID, admin_msg)
        except Exception as e:
            logging.error(f"Ошибка админ-уведомления: {e}")

        await message.answer(f"✅ Промокод активирован! Скидка {percent}% применена к ценам.", reply_markup=main_menu(user_id))
        await state.clear()
    else:
        # Если код неверный, мы НЕ блокируем юзера, а даем возможность попробовать снова
        builder = InlineKeyboardBuilder()
        builder.row(types.InlineKeyboardButton(text="⬅️ Назад в меню", callback_data="start"))
        await message.answer("❌ Неверный промокод. Попробуйте еще раз или вернитесь в меню:", reply_markup=builder.as_markup())
        # state не сбрасываем, чтобы юзер мог написать другой код

# Остальные команды (addpromo, delpromo, listpromos, start) остаются без изменений...
@dp.message(Command("addpromo"))
async def cmd_addpromo(message: types.Message):
    if not is_admin(message.from_user.id): return
    parts = message.text.split()
    if len(parts) < 3:
        await message.answer("Использование: /addpromo КОД процент")
        return
    code, percent = parts[1].strip().upper(), int(parts[2])
    await add_promo_db(code, percent)
    await message.answer(f"✅ Промокод {code} добавлен: {percent}%")

@dp.message(Command("delpromo"))
async def cmd_delpromo(message: types.Message):
    if not is_admin(message.from_user.id): return
    parts = message.text.split()
    if len(parts) < 2: return
    await del_promo_db(parts[1].strip().upper())
    await message.answer("✅ Удалено.")

@dp.message(Command("listpromos"))
async def cmd_listpromos(message: types.Message):
    if not is_admin(message.from_user.id): return
    rows = await list_promos_db()
    txt = "Промокоды:\n" + "\n".join(f"{k} — {v}%" for k,v in rows) if rows else "Пусто"
    await message.answer(txt)

@dp.message(Command("start"))
async def cmd_start(message: types.Message, state: FSMContext):
    await state.clear()
    await message.answer(
        "👋 <b>Добро пожаловать в буст сервис MetroRoyale \"NoName\"</b>\n\nВыбирай нужную категорию услуг ниже:",
        reply_markup=main_menu(message.from_user.id)
    )

@dp.callback_query(F.data == "start")
async def back_to_start_callback(callback: types.CallbackQuery, state: FSMContext):
    await state.clear() # Сбрасываем ввод промокода, если юзер нажал "Назад"
    await callback.message.edit_text("Выбирай категорию услуг:", reply_markup=main_menu(callback.from_user.id))
    await callback.answer()

@dp.callback_query(F.data == "metro")
async def metro_section(callback: types.CallbackQuery):
    await callback.message.edit_text("🕹 <b>УСЛУГИ METRO ROYALE</b>", reply_markup=metro_menu())
    await callback.answer()

# [Остальной код каталогов metro_maps, boost_palik, metro_shop остается как был]
@dp.callback_query(F.data == "metro_maps")
async def metro_maps_section(callback: types.CallbackQuery):
    catalog_text = """
🦅 <b>быстрое сопровождение - 200 ₽ 🦅</b>
⚔️ <b>GOLD сопровождение - 1000 ₽ ⚔️</b>
"""
    catalog_text = get_discounted_text(catalog_text, callback.from_user.id)
    builder = InlineKeyboardBuilder()
    items = ["🥷🏿 5-7карта: 7кк (250₽)", "🥷🏿 5-7карта: 10кк (300₽)", "🥷🏿 5-7карта: 15кк (400₽)", "🥷🏿 5-7карта: 20кк (500₽)", "──────────────", "🥷🏿 8карта: 7кк (300₽)", "🥷🏿 8карта: 10кк (350₽)", "🥷🏿 8карта: 12кк (400₽)", "🥷🏿 8карта: 15кк (500₽)", "🥷🏿 8карта: 20кк (600₽)", "──────────────", "🦅 Быстрое сопровождение (200₽)", "⚔️ GOLD сопровождение (1000₽)"]
    for item in items:
        if "──" in item: builder.row(types.InlineKeyboardButton(text=item, callback_data="none"))
        else:
            discounted_item = get_discounted_text(item, callback.from_user.id)
            builder.row(types.InlineKeyboardButton(text=discounted_item, callback_data=f"order:{discounted_item}"))
    builder.row(types.InlineKeyboardButton(text="⬅️ Назад", callback_data="metro")).adjust(1)
    await callback.message.edit_text(f"{catalog_text}\n🗺 <b>Выберите вариант:</b>", reply_markup=builder.as_markup())

@dp.callback_query(F.data == "boost_palik")
async def palik_section(callback: types.CallbackQuery):
    builder = InlineKeyboardBuilder()
    items = ["💵 6кк — 200 ₽", "💵 12кк — 300 ₽", "💵 18кк — 400 ₽", "💵 20кк — 550 ₽", "💵 50кк — 1150 ₽", "💵 100кк — 2200 ₽"]
    for item in items:
        discounted = get_discounted_text(item, callback.from_user.id)
        builder.row(types.InlineKeyboardButton(text=discounted, callback_data=f"order:{discounted}"))
    builder.row(types.InlineKeyboardButton(text="⬅️ Назад", callback_data="metro")).adjust(1)
    await callback.message.edit_text("💰 <b>Количество валюты:</b>", reply_markup=builder.as_markup())

@dp.callback_query(F.data == "metro_shop")
async def shop_section(callback: types.CallbackQuery):
    builder = InlineKeyboardBuilder()
    items = ["🦋 Бабочка дубликат — 1600₽", "🦋 Бабочка — 2400₽", "🦋 Бабочка (подарок) — 5500₽", "🗡 Меч — 12000₽", "🛡 Золотой фулл 6 — 350₽", "🔫 МКА14 — 300₽", "🔫 Др. золотое оружие — 250₽"]
    for item in items:
        discounted = get_discounted_text(item, callback.from_user.id)
        builder.row(types.InlineKeyboardButton(text=discounted, callback_data=f"order:{discounted}"))
    builder.row(types.InlineKeyboardButton(text="⬅️ Назад", callback_data="start")).adjust(1)
    await callback.message.edit_text("🛒 <b>Предметы:</b>", reply_markup=builder.as_markup())

@dp.callback_query(F.data.startswith("order:"))
async def handle_purchase(callback: types.CallbackQuery):
    product_name = callback.data.split(":", 1)[1]
    user_id = callback.from_user.id
    
    # Скидка применяется и исчезает только ПРИ ЗАКАЗЕ
    has_discount_text = ""
    if user_id in user_discounts:
        percent = user_discounts.pop(user_id, None)
        if percent:
            has_discount_text = f" (С КУПОНОМ {percent}%)"
            try:
                await mark_promo_used(user_id)
            except Exception as e:
                logging.error(f"Ошибка отметки использования: {e}")

    manager_text = (f"🛍 <b>Новый заказ!{has_discount_text}</b>\n\n"
                    f"Товар: {product_name}\n"
                    f"Юзер: {callback.from_user.full_name} (@{callback.from_user.username})\n"
                    f"ID: <code>{user_id}</code>")
    await bot.send_message(MANAGER_CHAT_ID, manager_text)

    MANAGER_URL = os.getenv("MANAGER_URL", "https://t.me/nn_mng")
    ub = InlineKeyboardBuilder()
    ub.row(types.InlineKeyboardButton(text="👨‍💻 Менеджер", url=MANAGER_URL))
    ub.row(types.InlineKeyboardButton(text="⬅️ В меню", callback_data="start"))
    await callback.message.edit_text(f"✅ <b>Запрос на «{product_name}» отправлен!</b>\n\nНапишите менеджеру для оплаты.", reply_markup=ub.as_markup())

@dp.callback_query(F.data == "none")
async def handle_none(callback: types.CallbackQuery): await callback.answer()

async def main():
    global db_pool
    logging.basicConfig(level=logging.INFO)
    db_pool = await asyncpg.create_pool(DATABASE_URL)
    await init_db(db_pool)
    await load_promo_uses() 
    try:
        await dp.start_polling(bot)
    finally:
        if db_pool: await db_pool.close()
        await bot.session.close()

if __name__ == "__main__":
    asyncio.run(main())
