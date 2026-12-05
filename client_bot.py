# -*- coding: utf-8 -*-
# ============================================================
# Telegram-бот «Свежие клиенты без сайта» v8.0 (OSM Stable)
# Умные повторные попытки при падении серверов
# ============================================================

import telebot
from telebot import types, apihelper
import requests
import time
import threading
import random
import os
import socket
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
import urllib3

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

# ============ НАСТРОЙКИ ============
BOT_TOKEN = "9002989493:AAGAGn6y-B-0cSkJVMkmdeGrcIrL2IP_W7I"
bot = telebot.TeleBot(BOT_TOKEN)

DB_FILE = "used_phones.txt"
OWNER_CHAT_ID = None

# Зеркала Overpass API
OVERPASS_MIRRORS = [
    "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
    "https://overpass-api.de/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter"
]

# Осмысленный User-Agent (браузерный Mozilla блокируется Overpass с 403)
HEADERS = {"User-Agent": "ClientFinderBot/1.0 (clientfinder@yandex.ru)"}

CITY_COORDS = {
    "Москва": (55.7558, 37.6173), "Санкт-Петербург": (59.9343, 30.3351),
    "Краснодар": (45.0355, 38.9753), "Ростов-на-Дону": (47.2357, 39.7015),
    "Казань": (55.7961, 49.1064), "Екатеринбург": (56.8389, 60.6057),
    "Новосибирск": (55.0084, 82.9357), "Нижний Новгород": (56.2965, 43.9361),
    "Самара": (53.1959, 50.1002), "Уфа": (54.7388, 55.9721),
}

BIG_CITIES = list(CITY_COORDS.keys())

PROFIT_NICHES = {
    "автосервис":     '["shop"="car_repair"]',
    "стоматология":   '["amenity"="dentist"]',
    "кафе":           '["amenity"="cafe"]',
    "ресторан":       '["amenity"="restaurant"]',
    "парикмахерская": '["shop"="hairdresser"]',
    "салон красоты":  '["shop"="beauty"]',
    "шиномонтаж":     '["shop"="tyres"]',
    "автомойка":      '["amenity"="car_wash"]',
    "фитнес":         '["leisure"="fitness_centre"]',
    "аптека":         '["amenity"="pharmacy"]',
}

ALL_CATEGORIES = {
    **PROFIT_NICHES,
    "бар":       '["amenity"="bar"]',
    "пекарня":   '["shop"="bakery"]',
    "гостиница": '["tourism"="hotel"]',
    "юрист":     '["office"="lawyer"]',
    "магазин":   '["shop"]',
}

# ============ АВТОПОИСК ПРОКСИ ДЛЯ VPN ============
def find_working_proxy():
    ports = [1080, 1081, 2080, 10808, 8080, 7890, 10809]
    for port in ports:
        for p_type in ["socks5", "http"]:
            proxy_url = f"{p_type}://127.0.0.1:{port}"
            try:
                with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                    s.settimeout(0.5)
                    if s.connect_ex(("127.0.0.1", port)) != 0: continue
                r = requests.get("https://api.telegram.org", proxies={"https": proxy_url}, timeout=3, verify=False)
                if r.status_code in (200, 404, 401):
                    print(f"✅ Найден рабочий прокси: {proxy_url}")
                    return proxy_url
            except: pass
    return None

working_proxy = find_working_proxy()
if working_proxy: apihelper.proxy = {'https': working_proxy}

# ============ МИНИ-ВЕБСЕРВЕР ============
class HealthHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200); self.end_headers(); self.wfile.write(b"Bot is alive!")
    def log_message(self, fmt, *args): pass

def start_web_server():
    port = int(os.environ.get("PORT", 10000))
    HTTPServer(("0.0.0.0", port), HealthHandler).serve_forever()

# ============ БАЗА ДАННЫХ ============
def load_used_phones():
    if not os.path.exists(DB_FILE): return set()
    try:
        with open(DB_FILE, "r", encoding="utf-8") as f: return set(line.strip() for line in f if line.strip())
    except: return set()

def save_phones(phones):
    existing = load_used_phones()
    new_ones = phones - existing
    if not new_ones: return 0
    try:
        with open(DB_FILE, "a", encoding="utf-8") as f:
            for p in new_ones: f.write(p + "\n")
        return len(new_ones)
    except: return 0

def db_stats(): return len(load_used_phones())

# ============ ФИЛЬТР КАЧЕСТВА ============
def is_valid_name(name):
    if not name: return False
    name_lower = name.lower().strip()
    if name_lower in ("", "без названия", "без имени", "none", "null", "n/a"): return False
    if not any(c.isalpha() for c in name): return False
    if len(name.strip()) < 3: return False
    return True

def clean_phone_strict(raw):
    if not raw: return None
    digits = "".join(c for c in str(raw) if c.isdigit())
    if len(digits) == 11 and digits[0] == "8": digits = "7" + digits[1:]
    elif len(digits) == 10: digits = "7" + digits
    if len(digits) != 11: return None
    if not digits.startswith("79"): return None
    return digits

def has_website(tags):
    for key in ("website", "contact:website", "url"):
        if tags.get(key): return True
    return False

# ============ OVERPASS С ПОВТОРНЫМИ ПОПЫТКАМИ ============
def overpass_query_around(lat, lon, tag_filter):
    query = f"""
    [out:json][timeout:25];
    (
      node(around:20000,{lat},{lon}){tag_filter};
      way(around:20000,{lat},{lon}){tag_filter};
    );
    out center tags;
    """
    errors = []
    diagnostics = []

    for mirror in OVERPASS_MIRRORS:
        host = mirror.split("/")[2]
        # Делаем 3 попытки к каждому зеркалу
        for attempt in range(3):
            try:
                r = requests.post(mirror, data={"data": query}, headers=HEADERS, timeout=15, verify=False)
                
                if r.status_code in (502, 504):
                    msg = f"{host} → HTTP {r.status_code} (Попытка {attempt+1}/3)"
                    print(f"  ⚠ {msg}, ждем 3 сек...")
                    time.sleep(3)
                    continue # Пробуем еще раз
                
                if r.status_code != 200:
                    errors.append(f"{host} → HTTP {r.status_code}")
                    break # Другая ошибка, переходим к следующему зеркалу

                if not r.text.strip().startswith("{"):
                    errors.append(f"{host} → не-JSON")
                    break

                elements = r.json().get("elements", [])
                diagnostics.append(f"{host} → OK, {len(elements)} элементов")
                return elements, None, diagnostics

            except requests.exceptions.Timeout:
                if attempt == 2:
                    errors.append(f"{host} → таймаут 15с")
                    break
                time.sleep(2)
                continue
            except Exception as e:
                errors.append(f"{host} → {type(e).__name__}")
                break
        
        # Если цикл попыток закончился, добавляем ошибку в диагностику
        if errors and errors[-1] not in diagnostics:
            diagnostics.append(errors[-1])

    return [], "Все зеркала Overpass не ответили.", diagnostics

# ============ ПОИСК ============
def search_businesses(city, category_key, max_results=10):
    tag_filter = ALL_CATEGORIES.get(category_key) or PROFIT_NICHES.get(category_key)
    if not tag_filter: return [], f"Ниша «{category_key}» не найдена.", []

    coords = CITY_COORDS.get(city)
    if not coords: return [], f"Город «{city}» нет в словаре.", []

    lat, lon = coords
    elements, error, diag = overpass_query_around(lat, lon, tag_filter)

    if error: return [], error, diag
    if not elements: return [], None, diag

    used = load_used_phones()
    found = []

    for el in elements:
        tags = el.get("tags", {}) or {}
        name = tags.get("name", "").strip()
        if not is_valid_name(name) or has_website(tags): continue
        
        phone = clean_phone_strict(tags.get("phone") or tags.get("contact:phone"))
        if not phone or phone in used: continue
        
        addr_parts = [tags.get("addr:street"), tags.get("addr:housenumber")]
        address = ", ".join([a for a in addr_parts if a]) or "адрес не указан"
        found.append({"name": name, "address": address, "phone": phone})
        
        if len(found) >= max_results: break

    return found, None, diag

# ============ ОТПРАВКА ============
def send_cards(chat_id, businesses, header_text=""):
    if not businesses:
        bot.send_message(chat_id, "😕 Новых клиентов не найдено.")
        return
    if header_text: bot.send_message(chat_id, header_text)

    for i, b in enumerate(businesses, 1):
        offer = f"Добрый день! Увидел «{b['name']}» на карте — у вас нет сайта... Могу сделать одностраничный сайт за 2 500 ₽ под ключ. Интересно?"
        wa_url = f"https://wa.me/{b['phone']}?text=" + requests.utils.quote(offer)
        card = f"<b>{i}. {b['name']}</b>\n📍 {b['address']}\n📞 +{b['phone']}"
        kb = types.InlineKeyboardMarkup().add(types.InlineKeyboardButton("💬 Написать в WhatsApp", url=wa_url))
        bot.send_message(chat_id, card, parse_mode="HTML", reply_markup=kb)
        time.sleep(0.5)

    phones = {b["phone"] for b in businesses}
    added = save_phones(phones)
    bot.send_message(chat_id, f"✅ Отправлено {len(businesses)} карточек.\n💾 Новых в базе: {added}\n📊 Всего: {db_stats()}")

def auto_search(chat_id, count=10):
    city = random.choice(BIG_CITIES)
    niche = random.choice(list(PROFIT_NICHES.keys()))
    status = bot.send_message(chat_id, f"🎲 Авто-поиск: «{niche}» в «{city}»\nИщу клиентов (Overpass)...")
    
    results, error, diag = search_businesses(city, niche, max_results=count)
    
    try: bot.delete_message(chat_id, status.message_id)
    except: pass

    diag_text = "🔧 <b>Диагностика зеркал:</b>\n" + "\n".join(f"• {d}" for d in diag)

    if error:
        bot.send_message(chat_id, f"❌ {error}\n\n{diag_text}", parse_mode="HTML"); return
    if not results:
        bot.send_message(chat_id, f"😕 В «{city}» по «{niche}» новых клиентов нет.\n\n{diag_text}", parse_mode="HTML"); return

    send_cards(chat_id, results, header_text=f"✅ {city} — «{niche}»: {len(results)} новых клиентов")
    bot.send_message(chat_id, diag_text, parse_mode="HTML")

def daily_autopilot():
    MSK = timezone(timedelta(hours=3))
    while True:
        try:
            now = datetime.now(MSK)
            target = now.replace(hour=10, minute=0, second=0, microsecond=0)
            if target <= now: target += timedelta(days=1)
            wait_seconds = (target - now).total_seconds()
            while wait_seconds > 0:
                time.sleep(min(30, wait_seconds))
                wait_seconds = (target - datetime.now(MSK)).total_seconds()
            if OWNER_CHAT_ID: auto_search(OWNER_CHAT_ID, count=5)
        except: time.sleep(60)

def main_keyboard():
    kb = types.ReplyKeyboardMarkup(resize_keyboard=True, row_width=1)
    kb.add(types.KeyboardButton("🎲 Авто-поиск"), types.KeyboardButton("📋 Категории и города"), types.KeyboardButton("📊 Статистика базы"))
    return kb

@bot.message_handler(commands=['start'])
def cmd_start(message):
    global OWNER_CHAT_ID
    OWNER_CHAT_ID = message.chat.id
    text = "👋 Привет!\n\nЯ нахожу бизнесы с телефоном, но БЕЗ сайта (Overpass API).\n\n🎲 <b>Авто-поиск</b> — 1 город + 1 ниша.\n📋 <b>Категории</b>.\n📊 <b>Статистика</b>.\n\n📝 Ручной поиск: <code>Город ниша</code>"
    bot.send_message(message.chat.id, text, parse_mode="HTML", reply_markup=main_keyboard())

@bot.message_handler(func=lambda m: m.text == "🎲 Авто-поиск")
def btn_auto(message): threading.Thread(target=auto_search, args=(message.chat.id, 10), daemon=True).start()

@bot.message_handler(func=lambda m: m.text == "📋 Категории и города")
def btn_categories(message):
    niches = "\n".join(f"• {k}" for k in sorted(ALL_CATEGORIES.keys()))
    bot.send_message(message.chat.id, f"📋 <b>Формат:</b> <code>Город ниша</code>\n\n🏙 <b>Города:</b> {', '.join(CITY_COORDS.keys())}\n\n🏷 <b>Ниши:</b>\n{niches}", parse_mode="HTML")

@bot.message_handler(func=lambda m: m.text == "📊 Статистика базы")
def btn_stats(message):
    bot.send_message(message.chat.id, f"📊 <b>Статистика</b>\n\n💾 Контактов: <b>{db_stats()}</b>\n📁 Файл: <code>{DB_FILE}</code>", parse_mode="HTML")

@bot.message_handler(content_types=['text'])
def handle_text(message):
    parts = message.text.strip().split()
    if len(parts) < 2:
        bot.send_message(message.chat.id, "⚠️ Формат: <code>Город ниша</code>", parse_mode="HTML"); return

    city, category = None, None
    for i in range(len(parts) - 1, 0, -1):
        pc, pcat = " ".join(parts[:i]), parts[i].lower()
        if pc in CITY_COORDS and pcat in ALL_CATEGORIES: city, category = pc, pcat; break

    if not city:
        city, category = parts[0], parts[-1].lower()
        if city not in CITY_COORDS: bot.send_message(message.chat.id, f"❓ Город «{city}» нет в словаре."); return
        if category not in ALL_CATEGORIES: bot.send_message(message.chat.id, f"❓ Ниша «{category}» не найдена."); return

    status = bot.send_message(message.chat.id, f"🔎 Ищу «{category}» в «{city}»...")
    results, error, diag = search_businesses(city, category, max_results=10)
    try: bot.delete_message(message.chat.id, status.message_id)
    except: pass

    diag_text = "🔧 <b>Диагностика:</b>\n" + "\n".join(f"• {d}" for d in diag)
    if error: bot.send_message(message.chat.id, f"❌ {error}\n\n{diag_text}", parse_mode="HTML"); return
    if not results: bot.send_message(message.chat.id, f"😕 Не найдено.\n\n{diag_text}", parse_mode="HTML"); return

    send_cards(message.chat.id, results, header_text=f"✅ Найдено {len(results)} новых клиентов:")
    bot.send_message(message.chat.id, diag_text, parse_mode="HTML")

if __name__ == "__main__":
    print("=" * 50)
    print("Бот v8.0 (OSM Stable)")
    print("=" * 50)
    threading.Thread(target=start_web_server, daemon=True).start()
    threading.Thread(target=daily_autopilot, daemon=True).start()
    print("🤖 Бот запущен. Ожидаю сообщения...")
    bot.infinity_polling(timeout=60, long_polling_timeout=60)
