# -*- coding: utf-8 -*-
# ============================================================
# Telegram-бот «Свежие клиенты без сайта» v17.1 (Кнопка Позвонить)
# ============================================================

import telebot
from telebot import types
import requests
import time
import threading
import random
import os
import sqlite3
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
import urllib3

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

# ============ НАСТРОЙКИ ============
BOT_TOKEN = "9002989493:AAGAGn6y-B-0cSkJVMkmdeGrcIrL2IP_W7I"
BOT_USERNAME = "client_search_05_bot" 
bot = telebot.TeleBot(BOT_TOKEN)

ADMIN_ID = 7637628167  
PRICE_RUB = 300 

SBER_LINK = "https://www.sberbank.ru/ru/choise_bank?requisiteNumber=79944487255&bankCode=100000000111" 

DB_FILE = "bot_database.db"
LAST_SEARCH_TIME = {} 
DAILY_SEARCH_COUNT = {} 

OVERPASS_MIRRORS = [
    "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
    "https://overpass-api.de/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter"
]
HEADERS = {"User-Agent": "ClientFinderBot/1.0 (clientfinder@yandex.ru)"}

CITY_COORDS = {
    "Москва": (55.7558, 37.6173), "Санкт-Петербург": (59.9343, 30.3351),
    "Краснодар": (45.0355, 38.9753), "Ростов-на-Дону": (47.2357, 39.7015),
    "Казань": (55.7961, 49.1064), "Екатеринбург": (56.8389, 60.6057),
    "Новосибирск": (55.0084, 82.9357), "Нижний Новгород": (56.2965, 43.9361),
    "Самара": (53.1959, 50.1002), "Уфа": (54.7388, 55.9721),
}

PROFIT_NICHES = {
    "автосервис": '["shop"="car_repair"]', "стоматология": '["amenity"="dentist"]',
    "кафе": '["amenity"="cafe"]', "ресторан": '["amenity"="restaurant"]',
    "парикмахерская": '["shop"="hairdresser"]', "салон красоты": '["shop"="beauty"]',
    "шиномонтаж": '["shop"="tyres"]', "автомойка": '["amenity"="car_wash"]',
    "фитнес": '["leisure"="fitness_centre"]', "аптека": '["amenity"="pharmacy"]',
}

# ============ БАЗА ДАННЫХ ============
def init_db():
    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    c.execute('''CREATE TABLE IF NOT EXISTS phones (phone TEXT PRIMARY KEY)''')
    c.execute('''CREATE TABLE IF NOT EXISTS users (
        user_id INTEGER PRIMARY KEY, 
        expire_date TEXT,
        referrer_id INTEGER,
        bonus_paid INTEGER DEFAULT 0
    )''')
    conn.commit()
    conn.close()

def load_used_phones():
    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    c.execute("SELECT phone FROM phones")
    phones = {row[0] for row in c.fetchall()}
    conn.close()
    return phones

def save_phones(phones):
    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    count = 0
    for p in phones:
        try:
            c.execute("INSERT INTO phones (phone) VALUES (?)", (p,))
            count += 1
        except sqlite3.IntegrityError:
            pass 
    conn.commit()
    conn.close()
    return count

def get_user(user_id):
    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    c.execute("SELECT expire_date, referrer_id, bonus_paid FROM users WHERE user_id = ?", (user_id,))
    res = c.fetchone()
    conn.close()
    return res

def add_subscription(user_id, days):
    expire = (datetime.now() + timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")
    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    c.execute("UPDATE users SET expire_date = ? WHERE user_id = ?", (expire, user_id))
    conn.commit()
    conn.close()
    return expire

def is_allowed(user_id):
    if user_id == ADMIN_ID: return True
    res = get_user(user_id)
    if not res or not res[0]: return False
    return datetime.strptime(res[0], "%Y-%m-%d %H:%M:%S") > datetime.now()

# ============ МИНИ-ВЕБСЕРВЕР ============
class HealthHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200); self.end_headers(); self.wfile.write(b"Bot is alive!")
    def log_message(self, fmt, *args): pass

def start_web_server():
    port = int(os.environ.get("PORT", 10000))
    HTTPServer(("0.0.0.0", port), HealthHandler).serve_forever()

# ============ ПОИСК ============
def is_valid_name(name):
    if not name: return False
    name_lower = name.lower().strip()
    if name_lower in ("", "без названия", "без имени", "none", "null", "n/a"): return False
    return len(name.strip()) >= 3

def clean_phone_strict(raw):
    if not raw: return None
    digits = "".join(c for c in str(raw) if c.isdigit())
    if len(digits) == 11 and digits[0] == "8": digits = "7" + digits[1:]
    elif len(digits) == 10: digits = "7" + digits
    if len(digits) == 11 and digits.startswith("7"): return digits
    return None

def has_website(tags):
    return any(tags.get(k) for k in ("website", "contact:website", "url"))

def overpass_query(lat, lon, tag_filter):
    query = f"[out:json][timeout:25];(node(around:20000,{lat},{lon}){tag_filter};way(around:20000,{lat},{lon}){tag_filter};);out center tags;"
    for mirror in OVERPASS_MIRRORS:
        try:
            r = requests.post(mirror, data={"data": query}, headers=HEADERS, timeout=15, verify=False)
            if r.status_code == 200 and r.text.strip().startswith("{"):
                return r.json().get("elements", [])
        except: pass
    return []

def search_businesses(city, category_key, max_results=10):
    tag_filter = PROFIT_NICHES.get(category_key)
    if not tag_filter or city not in CITY_COORDS: return []
    lat, lon = CITY_COORDS[city]
    elements = overpass_query(lat, lon, tag_filter)
    used = load_used_phones()
    found = []

    for el in elements:
        tags = el.get("tags", {}) or {}
        name = tags.get("name", "").strip()
        if not is_valid_name(name) or has_website(tags): continue
        
        phone = clean_phone_strict(tags.get("phone") or tags.get("contact:phone"))
        if not phone or phone in used: continue
        
        el_lat = el.get("lat") or el.get("center", {}).get("lat")
        el_lon = el.get("lon") or el.get("center", {}).get("lon")
        
        addr = ", ".join([a for a in [tags.get("addr:street"), tags.get("addr:housenumber")] if a]) or "адрес не указан"
        found.append({"name": name, "address": addr, "phone": phone, "lat": el_lat, "lon": el_lon})
        if len(found) >= max_results: break
    return found

def send_cards(chat_id, businesses):
    if not businesses:
        bot.send_message(chat_id, "😕 Новых клиентов не найдено (или сервера OSM перегружены).\nПопробуйте еще раз!")
        return
    for i, b in enumerate(businesses, 1):
        offer = f"Добрый день! Увидел «{b['name']}» на карте — у вас нет сайта... Могу сделать сайт за 2500₽. Интересно?"
        wa_url = f"https://wa.me/{b['phone']}?text=" + requests.utils.quote(offer)
        
        card = f"<b>{i}. {b['name']}</b>\n📍 {b['address']}\n📞 +{b['phone']}"
        
        kb = types.InlineKeyboardMarkup()
        # Кнопка WhatsApp
        kb.add(types.InlineKeyboardButton("💬 WhatsApp", url=wa_url))
        # Кнопка Позвонить (работает всегда)
        kb.add(types.InlineKeyboardButton("📞 Позвонить", url=f"tel:+{b['phone']}"))
        
        # Карта
        if b['lat'] and b['lon']:
            map_url = f"https://yandex.ru/maps/?pt={b['lon']},{b['lat']}&z=17&l=map"
            kb.add(types.InlineKeyboardButton("📍 На карте", url=map_url))
        
        bot.send_message(chat_id, card, parse_mode="HTML", reply_markup=kb)
        time.sleep(0.3)

    added = save_phones({b["phone"] for b in businesses})
    bot.send_message(chat_id, f"✅ Отправлено {len(businesses)} карточек.\n💾 Новых в базе: {added}")

# ============ ОБРАБОТЧИКИ ============
def main_keyboard():
    kb = types.ReplyKeyboardMarkup(resize_keyboard=True, row_width=2)
    kb.add(types.KeyboardButton("🎲 Авто-поиск"), types.KeyboardButton("📋 Категории"))
    kb.add(types.KeyboardButton("💳 Оплатить (СБП)"), types.KeyboardButton("🔗 Моя ссылка"))
    kb.add(types.KeyboardButton("✍️ Оставить отзыв"), types.KeyboardButton("🐞 Нашел ошибку"))
    return kb

@bot.message_handler(commands=['start'])
def cmd_start(message):
    args = message.text.split()
    referrer_id = None
    if len(args) > 1 and args[1].startswith("ref"):
        try: referrer_id = int(args[1].replace("ref", ""))
        except: pass

    user = get_user(message.chat.id)
    if not user:
        conn = sqlite3.connect(DB_FILE)
        c = conn.cursor()
        c.execute("INSERT INTO users (user_id, expire_date, referrer_id) VALUES (?, NULL, ?)", (message.chat.id, referrer_id))
        conn.commit(); conn.close()

    if not is_allowed(message.chat.id) and message.chat.id != ADMIN_ID:
        text = (
            "👋 <b>Добро пожаловать в бот «Свежие клиенты»!</b>\n\n"
            "Этот бот находит бизнесы, у которых <b>есть телефон, но НЕТ сайта</b>.\n\n"
            "⚠️ <b>У вас нет активной подписки.</b>\n"
            f"Стоимость доступа — <b>{PRICE_RUB} ₽</b> на 30 дней.\n\n"
            "Нажмите кнопку ниже, чтобы оплатить и получить доступ 👇"
        )
        kb = types.ReplyKeyboardMarkup(resize_keyboard=True)
        kb.add(types.KeyboardButton("💳 Оплатить (СБП)"))
        bot.send_message(message.chat.id, text, parse_mode="HTML", reply_markup=kb)
        return
    
    if message.chat.id == ADMIN_ID:
        sub_text = "👑 У вас безлимитный доступ (Админ)."
    else:
        user_data = get_user(message.chat.id)
        expire_date = datetime.strptime(user_data[0], "%Y-%m-%d %H:%M:%S")
        sub_text = f"📅 Ваша подписка активна до: <b>{expire_date.strftime('%d.%m.%Y')}</b>"

    welcome_text = (
        "👋 <b>Добро пожаловать в бот «Свежие клиенты»!</b>\n\n"
        "📖 <b>Инструкция:</b>\n"
        "1️⃣ <b>🎲 Авто-поиск</b> — бот сам выберет город и нишу.\n"
        "2️⃣ <b>📋 Категории</b> — список городов и ниш.\n"
        "3️⃣ Ручной поиск: <code>Город ниша</code> (пример: <code>Москва кафе</code>).\n\n"
        "⚠️ <b>Важно:</b> Не спамьте в WhatsApp! Если номера нет в WhatsApp, используйте кнопку «Позвонить».\n\n"
        f"{sub_text}\n\n"
        "Приятной работы! 👇"
    )
    bot.send_message(message.chat.id, welcome_text, parse_mode="HTML", reply_markup=main_keyboard())

# === ОПЛАТА СБП ===
@bot.message_handler(func=lambda m: m.text == "💳 Оплатить (СБП)")
def btn_pay_sbp(message):
    if is_allowed(message.chat.id) and message.chat.id != ADMIN_ID:
        bot.send_message(message.chat.id, "✅ У вас уже есть активная подписка!")
        return
        
    text = (
        f"💳 <b>Оплата подписки</b>\n\n"
        f"Сумма: <b>{PRICE_RUB} ₽</b>\n"
        f"Срок: 30 дней\n\n"
        f"1. Переведите {PRICE_RUB} ₽ по ссылке ниже:\n"
        f"<a href='{SBER_LINK}'>💳 Перевести {PRICE_RUB} ₽ по СБП</a>\n\n"
        f"2. После перевода нажмите кнопку «✅ Я оплатил».\n"
        f"3. Админ проверит перевод и выдаст вам доступ."
    )
    kb = types.InlineKeyboardMarkup()
    kb.add(types.InlineKeyboardButton("✅ Я оплатил", callback_data="check_payment"))
    bot.send_message(message.chat.id, text, parse_mode="HTML", reply_markup=kb, disable_web_page_preview=True)

@bot.callback_query_handler(func=lambda call: call.data == "check_payment")
def callback_check_payment(call):
    user_info = f"@{call.from_user.username}" if call.from_user.username else "без ника"
    bot.answer_callback_query(call.id, "Заявка отправлена админу. Ожидайте подтверждения.")
    bot.send_message(call.message.chat.id, "⏳ Спасибо! Админ проверит перевод и выдаст доступ.")
    
    admin_msg = (
        f"🔔 <b>ЗАЯВКА НА ОПЛАТУ!</b>\n\n"
        f"Ник: {user_info}\n"
        f"ID: <code>{call.from_user.id}</code>\n"
        f"Сумма: {PRICE_RUB} ₽\n\n"
        f"<i>Проверь перевод в Сбере.</i>\n"
        f"Если деньги пришли, скопируй ID и отправь боту:\n"
        f"<code>/add {call.from_user.id}</code>"
    )
    bot.send_message(ADMIN_ID, admin_msg, parse_mode="HTML")

# === РЕФЕРАЛЬНАЯ ССЫЛКА ===
@bot.message_handler(func=lambda m: m.text == "🔗 Моя ссылка")
def btn_ref(message):
    if not is_allowed(message.chat.id): return
    ref_link = f"https://t.me/{BOT_USERNAME}?start=ref{message.chat.id}"
    bot.send_message(message.chat.id, f"🔗 Ваша ссылка:\n<code>{ref_link}</code>\n\nЗа каждого друга +10 дней! 🎁", parse_mode="HTML")

# === КАТЕГОРИИ ===
@bot.message_handler(func=lambda m: m.text == "📋 Категории")
def btn_categories(message):
    if not is_allowed(message.chat.id): return
    niches = ", ".join(PROFIT_NICHES.keys())
    cities = ", ".join(CITY_COORDS.keys())
    bot.send_message(message.chat.id, f"🏙 Города:\n{cities}\n\n🏷 Ниши:\n{niches}\n\nПример: <code>Москва кафе</code>", parse_mode="HTML")

# === АДМИН-КОМАНДЫ ===
@bot.message_handler(commands=['add'])
def cmd_add_user(message):
    if message.chat.id != ADMIN_ID: return
    try:
        new_id = int(message.text.split()[1])
        conn = sqlite3.connect(DB_FILE)
        c = conn.cursor()
        c.execute("INSERT OR IGNORE INTO users (user_id, expire_date) VALUES (?, NULL)", (new_id,))
        conn.commit(); conn.close()
        expire = add_subscription(new_id, 30)
        bot.send_message(message.chat.id, f"✅ Пользователь {new_id} добавлен (30 дней).\nДо: {expire}")
    except: bot.send_message(message.chat.id, "⚠️ /add ID")

@bot.message_handler(commands=['addtest'])
def cmd_add_test(message):
    if message.chat.id != ADMIN_ID: return
    try:
        new_id = int(message.text.split()[1])
        conn = sqlite3.connect(DB_FILE)
        c = conn.cursor()
        c.execute("INSERT OR IGNORE INTO users (user_id, expire_date) VALUES (?, NULL)", (new_id,))
        conn.commit(); conn.close()
        expire = add_subscription(new_id, 3)
        bot.send_message(message.chat.id, f"✅ Тест на 3 дня для {new_id}.\nДо: {expire}")
    except: bot.send_message(message.chat.id, "⚠️ /addtest ID")

@bot.message_handler(commands=['stats'])
def cmd_stats(message):
    if message.chat.id != ADMIN_ID: return
    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    c.execute("SELECT COUNT(*) FROM users")
    u = c.fetchone()[0]
    c.execute("SELECT COUNT(*) FROM phones")
    p = c.fetchone()[0]
    conn.close()
    bot.send_message(message.chat.id, f"📊 Подписчиков: {u}\n📞 Номеров: {p}")

# === ПОИСК С АНТИ-СПАМОМ ===
def check_limits(user_id):
    now = time.time()
    last_time = LAST_SEARCH_TIME.get(user_id, 0)
    
    if now - last_time < 60:
        return f"⏳ Подождите {int(60 - (now - last_time))} сек. перед новым поиском."
    
    if user_id not in DAILY_SEARCH_COUNT:
        DAILY_SEARCH_COUNT[user_id] = {"count": 0, "date": datetime.now().date()}
    elif DAILY_SEARCH_COUNT[user_id]["date"] != datetime.now().date():
        DAILY_SEARCH_COUNT[user_id] = {"count": 0, "date": datetime.now().date()}
        
    if DAILY_SEARCH_COUNT[user_id]["count"] >= 20:
        return "⏳ Вы достигли дневного лимита (20 поисков). Возвращайтесь завтра!"
    
    LAST_SEARCH_TIME[user_id] = now
    DAILY_SEARCH_COUNT[user_id]["count"] += 1
    return None

@bot.message_handler(func=lambda m: m.text == "🎲 Авто-поиск")
def btn_auto(message):
    if not is_allowed(message.chat.id): return
    limit_error = check_limits(message.chat.id)
    if limit_error:
        bot.send_message(message.chat.id, limit_error); return

    city = random.choice(list(CITY_COORDS.keys()))
    niche = random.choice(list(PROFIT_NICHES.keys()))
    status = bot.send_message(message.chat.id, f"🎲 Ищу «{niche}» в «{city}»...")
    
    def search_task():
        results = search_businesses(city, niche)
        try: bot.delete_message(message.chat.id, status.message_id)
        except: pass
        send_cards(message.chat.id, results)
        
    threading.Thread(target=search_task, daemon=True).start()

@bot.message_handler(content_types=['text'])
def handle_text(message):
    if not is_allowed(message.chat.id): return
    limit_error = check_limits(message.chat.id)
    if limit_error:
        bot.send_message(message.chat.id, limit_error); return

    parts = message.text.strip().split()
    if len(parts) < 2:
        bot.send_message(message.chat.id, "⚠️ Формат: <code>Город ниша</code>", parse_mode="HTML"); return

    city, category = None, None
    for i in range(len(parts) - 1, 0, -1):
        pc, pcat = " ".join(parts[:i]), parts[i].lower()
        if pc in CITY_COORDS and pcat in PROFIT_NICHES: city, category = pc, pcat; break

    if not city:
        city, category = parts[0], parts[-1].lower()
        if city not in CITY_COORDS: bot.send_message(message.chat.id, f"❓ Город «{city}» нет."); return
        if category not in PROFIT_NICHES: bot.send_message(message.chat.id, f"❓ Ниша «{category}» нет."); return

    status = bot.send_message(message.chat.id, f"🔎 Ищу «{category}» в «{city}»...")
    
    def search_task():
        results = search_businesses(city, category, max_results=10)
        try: bot.delete_message(message.chat.id, status.message_id)
        except: pass
        send_cards(message.chat.id, results)
        
    threading.Thread(target=search_task, daemon=True).start()

# === ОТЗЫВЫ И БАГИ ===
@bot.message_handler(func=lambda m: m.text == "✍️ Оставить отзыв")
def ask_for_review(message):
    if not is_allowed(message.chat.id): return
    msg = bot.send_message(message.chat.id, "Напиши пару слов о боте.")
    bot.register_next_step_handler(msg, process_feedback, "отзыв")

@bot.message_handler(func=lambda m: m.text == "🐞 Нашел ошибку")
def ask_for_bug(message):
    if not is_allowed(message.chat.id): return
    msg = bot.send_message(message.chat.id, "Опиши, что не работает.")
    bot.register_next_step_handler(msg, process_feedback, "ошибку")

def process_feedback(message, feedback_type):
    if not is_allowed(message.chat.id): return
    user_info = f"@{message.from_user.username}" if message.from_user.username else f"ID: {message.chat.id}"
    if feedback_type == "отзыв":
        admin_msg = f"📝 <b>ОТЗЫВ</b> от {user_info}:\n{message.text}"
    else:
        admin_msg = f"🐞 <b>БАГ</b> от {user_info}:\n{message.text}"
    try:
        bot.send_message(ADMIN_ID, admin_msg, parse_mode="HTML")
        bot.send_message(message.chat.id, "✅ Спасибо! Отправлено.")
    except: pass

# ============ ЗАПУСК ============
if __name__ == "__main__":
    init_db()
    threading.Thread(target=start_web_server, daemon=True).start()
    print("🤖 Бот v17.1 (Кнопка Позвонить) запущен.")
    bot.infinity_polling(timeout=60, long_polling_timeout=60)
