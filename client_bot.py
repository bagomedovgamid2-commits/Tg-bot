# -*- coding: utf-8 -*-
# ============================================================
# Telegram-бот «Свежие клиенты без сайта» v10.1 (ИСПРАВЛЕННЫЙ)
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
bot = telebot.TeleBot(BOT_TOKEN)

ADMIN_ID = 7637628167  
DAYS_FOR_SUB = 30 

DB_FILE = "bot_database.db"

# Добавлено 3-е зеркало для надежности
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

# ============ БАЗА ДАННЫХ (SQLITE) ============
def init_db():
    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    c.execute('''CREATE TABLE IF NOT EXISTS phones (phone TEXT PRIMARY KEY)''')
    c.execute('''CREATE TABLE IF NOT EXISTS users (user_id INTEGER PRIMARY KEY, expire_date TEXT)''')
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

def is_allowed(user_id):
    if user_id == ADMIN_ID: return True
    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    c.execute("SELECT expire_date FROM users WHERE user_id = ?", (user_id,))
    res = c.fetchone()
    conn.close()
    if not res: return False
    
    expire_date = datetime.strptime(res[0], "%Y-%m-%d %H:%M:%S")
    return expire_date > datetime.now()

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
    if len(digits) == 11 and digits.startswith("79"): return digits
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
        
        addr = ", ".join([a for a in [tags.get("addr:street"), tags.get("addr:housenumber")] if a]) or "адрес не указан"
        found.append({"name": name, "address": addr, "phone": phone})
        if len(found) >= max_results: break
    return found

# ============ ОТПРАВКА ============
def send_cards(chat_id, businesses):
    if not businesses:
        bot.send_message(chat_id, "😕 Новых клиентов не найдено (или сервера OSM перегружены).")
        return
    for i, b in enumerate(businesses, 1):
        offer = f"Добрый день! Увидел «{b['name']}» на карте — у вас нет сайта... Могу сделать сайт за 2500₽. Интересно?"
        wa_url = f"https://wa.me/{b['phone']}?text=" + requests.utils.quote(offer)
        card = f"<b>{i}. {b['name']}</b>\n📍 {b['address']}\n📞 +{b['phone']}"
        kb = types.InlineKeyboardMarkup().add(types.InlineKeyboardButton("💬 Написать в WhatsApp", url=wa_url))
        bot.send_message(chat_id, card, parse_mode="HTML", reply_markup=kb)
        time.sleep(0.3)

    added = save_phones({b["phone"] for b in businesses})
    bot.send_message(chat_id, f"✅ Отправлено {len(businesses)} карточек.\n💾 Новых в базе: {added}")

# ============ ОБРАБОТЧИКИ ============
def main_keyboard():
    kb = types.ReplyKeyboardMarkup(resize_keyboard=True, row_width=1)
    kb.add(types.KeyboardButton("🎲 Авто-поиск"), types.KeyboardButton("📋 Категории"))
    return kb

@bot.message_handler(commands=['start'])
def cmd_start(message):
    if not is_allowed(message.chat.id):
        bot.send_message(message.chat.id, "⛔ Ваша подписка истекла или не активирована.\nДля продления напишите: @ваш_ник_в_тг")
        return
    bot.send_message(message.chat.id, "👋 Добро пожаловать!\nБот ищет клиентов на сайты.", reply_markup=main_keyboard())

@bot.message_handler(commands=['add'])
def cmd_add_user(message):
    if message.chat.id != ADMIN_ID: return
    try:
        new_id = int(message.text.split()[1])
        expire = (datetime.now() + timedelta(days=DAYS_FOR_SUB)).strftime("%Y-%m-%d %H:%M:%S")
        conn = sqlite3.connect(DB_FILE)
        c = conn.cursor()
        c.execute("INSERT OR REPLACE INTO users (user_id, expire_date) VALUES (?, ?)", (new_id, expire))
        conn.commit(); conn.close()
        bot.send_message(message.chat.id, f"✅ Пользователь {new_id} добавлен.\nПодписка до: {expire}")
    except:
        bot.send_message(message.chat.id, "⚠️ Формат: /add 123456789")

@bot.message_handler(commands=['stats'])
def cmd_stats(message):
    if message.chat.id != ADMIN_ID: return
    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    c.execute("SELECT COUNT(*) FROM users")
    users_count = c.fetchone()[0]
    c.execute("SELECT COUNT(*) FROM phones")
    phones_count = c.fetchone()[0]
    conn.close()
    bot.send_message(message.chat.id, f"📊 Статистика:\n👥 Подписчиков: {users_count}\n📞 Номеров в базе: {phones_count}")

@bot.message_handler(func=lambda m: m.text == "🎲 Авто-поиск")
def btn_auto(message):
    if not is_allowed(message.chat.id): return
    city = random.choice(list(CITY_COORDS.keys()))
    niche = random.choice(list(PROFIT_NICHES.keys()))
    status = bot.send_message(message.chat.id, f"🎲 Ищу «{niche}» в «{city}»...")
    
    def search_task():
        results = search_businesses(city, niche)
        try: bot.delete_message(message.chat.id, status.message_id)
        except: pass
        send_cards(message.chat.id, results)
        
    threading.Thread(target=search_task, daemon=True).start()

# ВОЗВРАЩАЕМ ОБРАБОТКУ ТЕКСТА (Ручной поиск)
@bot.message_handler(content_types=['text'])
def handle_text(message):
    if not is_allowed(message.chat.id): return
    
    parts = message.text.strip().split()
    if len(parts) < 2:
        bot.send_message(message.chat.id, "⚠️ Формат: <code>Город ниша</code>\nПример: <code>Москва кафе</code>", parse_mode="HTML")
        return

    city, category = None, None
    for i in range(len(parts) - 1, 0, -1):
        pc, pcat = " ".join(parts[:i]), parts[i].lower()
        if pc in CITY_COORDS and pcat in PROFIT_NICHES: city, category = pc, pcat; break

    if not city:
        city, category = parts[0], parts[-1].lower()
        if city not in CITY_COORDS: bot.send_message(message.chat.id, f"❓ Город «{city}» нет в словаре."); return
        if category not in PROFIT_NICHES: bot.send_message(message.chat.id, f"❓ Ниша «{category}» не найдена."); return

    status = bot.send_message(message.chat.id, f"🔎 Ищу «{category}» в «{city}»...")
    
    def search_task():
        results = search_businesses(city, category, max_results=10)
        try: bot.delete_message(message.chat.id, status.message_id)
        except: pass
        send_cards(message.chat.id, results)
        
    threading.Thread(target=search_task, daemon=True).start()

# ============ ЗАПУСК ============
if __name__ == "__main__":
    init_db()
    threading.Thread(target=start_web_server, daemon=True).start()
    print("🤖 Бот v10.1 (Исправленный) запущен.")
    bot.infinity_polling(timeout=60, long_polling_timeout=60)
