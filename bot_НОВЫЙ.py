import telebot
from telebot import types
import requests
import sqlite3
import threading
import time
import random
import uuid

TOKEN = "7787810610:AAHnohKUKbUKOnP742lt1faL2v4IGd22y-g"
ACCESS_KEY = "cde2fd1733a1f9573e66c732a92e28dbf85139dcd51deb3c"
API_BASE = "https://zoom-game.ru/api"

# ─── Supabase ─────────────────────────────────────────────────────────────────
SUPABASE_URL = "https://vhutvktlpsfvplolqyam.supabase.co"
SUPABASE_KEY = "sb_publishable_kB2pBejTcB3w2JeSCLDcuA_1rRQRvKq"

SUPABASE_HEADERS = {
    "apikey": SUPABASE_KEY,
    "Authorization": f"Bearer {SUPABASE_KEY}",
    "Content-Type": "application/json",
    "Prefer": "return=representation"
}

def supabase_upsert(table, data):
    """INSERT или UPDATE в Supabase (merge by primary key)."""
    url = f"{SUPABASE_URL}/rest/v1/{table}"
    headers = {**SUPABASE_HEADERS, "Prefer": "resolution=merge-duplicates,return=representation"}
    try:
        payload = data if isinstance(data, list) else [data]
        r = requests.post(url, headers=headers, json=payload, timeout=10)
        return r.json() if r.status_code < 300 else None
    except Exception as e:
        return None

def supabase_delete(table, params):
    """DELETE из Supabase по условию."""
    url = f"{SUPABASE_URL}/rest/v1/{table}"
    try:
        r = requests.delete(url, headers=SUPABASE_HEADERS, params=params, timeout=10)
        return r.status_code < 300
    except Exception as e:
        return False

def sync_user_to_supabase(user_id, username, piggy, free_spins):
    """Синхронизирует данные пользователя в Supabase."""
    supabase_upsert("users", {
        "user_id": str(user_id),
        "username": username or "",
        "piggy": piggy,
        "free_spins": free_spins,
        "updated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    })

def log_cheque_to_supabase(cheque_id, creator_id, ctype, amount, activations):
    """Логирует чек в Supabase."""
    supabase_upsert("cheques", {
        "cheque_id": cheque_id,
        "creator_id": str(creator_id),
        "type": ctype,
        "amount": amount,
        "activations": activations,
        "used": 0,
        "active": True,
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    })

def log_game_to_supabase(user_id, username, game, bet, win_amount):
    """Логирует результат игры в Supabase."""
    supabase_upsert("game_logs", {
        "user_id": str(user_id),
        "username": username or "",
        "game": game,
        "bet": bet,
        "win_amount": win_amount,
        "profit": win_amount - bet,
        "played_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    })

# ─── Настройки ────────────────────────────────────────────────────────────────
ADMIN_IDS     = [8543349402,6037070383]          # замените на реальные Telegram user_id
CHANNEL_URL   = "https://t.me/FOXCoinr"
GROUP_LINK    = "https://t.me/+S3nCJE1x1Cw4MWNi"   # ← замени на ссылку игрового чата
SHOP_LINK     = "https://t.me/bytecoin_za_friends_bot"   # ← замени на ссылку магазина
MAIN_CHAT_ID  = -1003822900072       # chat_id основного чата (куда слать чеки)
EXTRA_CHAT_IDS = []                  # добавьте сюда ID остальных чатов, например: [-1001234567890]
FREE_SPIN_BET = 100                  # ставка одного фри спина в FC
MIN_BET       = 50                   # минимальная ставка в FC

bot = telebot.TeleBot(TOKEN)

# ─── Авто-регистрация чатов ───────────────────────────────────────────────────
# Чаты регистрируются автоматически при первой ставке через record_chat_bet
# Второй чат также регистрируется вручную через EXTRA_CHAT_IDS при старте

# ─── БД ───────────────────────────────────────────────────────────────────────

def init_db():
    conn = sqlite3.connect("bot.db")
    c = conn.cursor()
    c.execute("""
        CREATE TABLE IF NOT EXISTS users (
            user_id    INTEGER PRIMARY KEY,
            username   TEXT,
            piggy      REAL    DEFAULT 0,
            free_spins INTEGER DEFAULT 0
        )
    """)
    c.execute("""
        CREATE TABLE IF NOT EXISTS processed_transfers (
            unique_id TEXT PRIMARY KEY
        )
    """)
    # Фри спины по играм
    c.execute("""
        CREATE TABLE IF NOT EXISTS free_spins_game (
            user_id INTEGER,
            game    TEXT,
            qty     INTEGER DEFAULT 0,
            PRIMARY KEY (user_id, game)
        )
    """)
    # Чеки
    c.execute("""
        CREATE TABLE IF NOT EXISTS cheques (
            cheque_id   TEXT PRIMARY KEY,
            creator_id  INTEGER,
            type        TEXT,
            amount      REAL,
            activations INTEGER,
            used        INTEGER DEFAULT 0,
            active      INTEGER DEFAULT 1
        )
    """)
    c.execute("""
        CREATE TABLE IF NOT EXISTS cheque_claims (
            cheque_id TEXT,
            user_id   INTEGER,
            PRIMARY KEY (cheque_id, user_id)
        )
    """)
    # Статистика чатов
    c.execute("""
        CREATE TABLE IF NOT EXISTS chat_stats (
            chat_id    INTEGER PRIMARY KEY,
            chat_title TEXT,
            total_bets REAL DEFAULT 0
        )
    """)
    # Статистика игроков (сбрасывается каждый день)
    c.execute("""
        CREATE TABLE IF NOT EXISTS game_stats (
            user_id   INTEGER PRIMARY KEY,
            win_day   REAL    DEFAULT 0,
            lose_day  REAL    DEFAULT 0,
            max_win   REAL    DEFAULT 0,
            risk_win  REAL    DEFAULT 0,
            stat_date TEXT    DEFAULT ''
        )
    """)
    # Известные чаты бота (для рассылки чеков)
    c.execute("""
        CREATE TABLE IF NOT EXISTS known_chats (
            chat_id    INTEGER PRIMARY KEY,
            chat_title TEXT
        )
    """)
    # Сообщения с чеками по чатам (для обновления счётчика)
    c.execute("""
        CREATE TABLE IF NOT EXISTS cheque_messages (
            cheque_id  TEXT,
            chat_id    INTEGER,
            message_id INTEGER,
            PRIMARY KEY (cheque_id, chat_id)
        )
    """)
    conn.commit()
    conn.close()

# ─── Известные чаты ───────────────────────────────────────────────────────────

def register_chat(chat_id, chat_title):
    """Сохраняет чат в Supabase."""
    try:
        supabase_upsert("known_chats", {
            "chat_id": str(chat_id),
            "chat_title": chat_title or "Неизвестный чат"
        })
    except Exception as e:
        pass

def get_all_chats():
    """Читает чаты из Supabase."""
    try:
        import requests as _req
        url = f"{SUPABASE_URL}/rest/v1/known_chats"
        r = _req.get(url, headers=SUPABASE_HEADERS,
                     params={"select": "chat_id,chat_title"}, timeout=10)
        if r.status_code < 300:
            return [(int(row["chat_id"]), row["chat_title"]) for row in r.json()]
    except Exception as e:
        pass
    return []

# ─── Пользователи ─────────────────────────────────────────────────────────────

def _sb_get(table, params):
    """GET запрос к Supabase."""
    try:
        r = requests.get(f"{SUPABASE_URL}/rest/v1/{table}",
                         headers=SUPABASE_HEADERS, params=params, timeout=10)
        if r.status_code < 300:
            return r.json()
    except Exception as e:
        pass
    return None

def _sb_patch(table, params, data):
    """PATCH запрос к Supabase."""
    try:
        headers = {**SUPABASE_HEADERS, "Prefer": "return=representation"}
        r = requests.patch(f"{SUPABASE_URL}/rest/v1/{table}",
                           headers=headers, params=params, json=data, timeout=10)
        return r.status_code < 300
    except Exception as e:
        pass
    return False

def get_user(user_id, username=None):
    uid = str(user_id)
    rows = _sb_get("users", {"user_id": f"eq.{uid}", "select": "user_id,username,piggy,free_spins"})
    if rows:
        r = rows[0]
        return (int(r["user_id"]), r["username"], r["piggy"], r["free_spins"])
    # Создаём нового пользователя
    supabase_upsert("users", {
        "user_id": uid, "username": username or "", "piggy": 0, "free_spins": 0,
        "updated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    })
    return (user_id, username or "", 0, 0)

def update_piggy(user_id, amount):
    uid = str(user_id)
    rows = _sb_get("users", {"user_id": f"eq.{uid}", "select": "piggy"})
    current = rows[0]["piggy"] if rows else 0
    new_val = max(0, (current or 0) + amount)
    _sb_patch("users", {"user_id": f"eq.{uid}"},
              {"piggy": new_val, "updated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())})

def withdraw_piggy(user_id):
    uid = str(user_id)
    rows = _sb_get("users", {"user_id": f"eq.{uid}", "select": "piggy"})
    amount = rows[0]["piggy"] if rows else 0
    _sb_patch("users", {"user_id": f"eq.{uid}"},
              {"piggy": 0, "updated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())})
    return amount or 0

PROCESSED_FILE = "processed_transfers.txt"
_processed_cache = None
_processed_lock = threading.Lock()

def _load_processed():
    global _processed_cache
    if _processed_cache is None:
        try:
            with open(PROCESSED_FILE, "r") as f:
                _processed_cache = set(line.strip() for line in f if line.strip())
        except FileNotFoundError:
            _processed_cache = set()
    return _processed_cache

def is_processed(uid):
    with _processed_lock:
        return uid in _load_processed()

def mark_processed(uid):
    with _processed_lock:
        cache = _load_processed()
        if uid not in cache:
            cache.add(uid)
            with open(PROCESSED_FILE, "a") as f:
                f.write(uid + "\n")

# ─── Фри спины по играм ───────────────────────────────────────────────────────

SPIN_GAMES = ["баскет", "дартс", "боулинг", "слоты", "футбол"]
SPIN_EMOJI = {"баскет": "🏀", "дартс": "🎯", "боулинг": "🎳", "слоты": "🎰", "футбол": "⚽"}
SPIN_LABEL = {"баскет": "Баскетбол", "дартс": "Дартс", "боулинг": "Боулинг", "слоты": "Слоты", "футбол": "Футбол"}

def add_game_spins(user_id, qty):
    """Равномерно раздаём qty фри спинов по всем играм. Остаток — рандомно."""
    uid = str(user_id)
    per = qty // len(SPIN_GAMES)
    rem = qty % len(SPIN_GAMES)
    extra_games = random.sample(SPIN_GAMES, rem) if rem > 0 else []
    for game in SPIN_GAMES:
        give = per + (1 if game in extra_games else 0)
        if give > 0:
            rows = _sb_get("free_spins_game", {"user_id": f"eq.{uid}", "game": f"eq.{game}", "select": "qty"})
            if rows:
                _sb_patch("free_spins_game", {"user_id": f"eq.{uid}", "game": f"eq.{game}"},
                          {"qty": (rows[0]["qty"] or 0) + give})
            else:
                supabase_upsert("free_spins_game", {"user_id": uid, "game": game, "qty": give})
    rows = _sb_get("users", {"user_id": f"eq.{uid}", "select": "free_spins"})
    new_fs = ((rows[0]["free_spins"] or 0) if rows else 0) + qty
    _sb_patch("users", {"user_id": f"eq.{uid}"}, {"free_spins": new_fs,
              "updated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())})

def get_game_spins(user_id):
    uid = str(user_id)
    rows = _sb_get("free_spins_game", {"user_id": f"eq.{uid}", "qty": "gt.0", "select": "game,qty"})
    return {r["game"]: r["qty"] for r in rows} if rows else {}

def use_game_spin(user_id, game):
    uid = str(user_id)
    rows = _sb_get("free_spins_game", {"user_id": f"eq.{uid}", "game": f"eq.{game}", "select": "qty"})
    if not rows or (rows[0]["qty"] or 0) <= 0:
        return False
    _sb_patch("free_spins_game", {"user_id": f"eq.{uid}", "game": f"eq.{game}"},
              {"qty": rows[0]["qty"] - 1})
    urows = _sb_get("users", {"user_id": f"eq.{uid}", "select": "free_spins"})
    if urows:
        _sb_patch("users", {"user_id": f"eq.{uid}"},
                  {"free_spins": max(0, (urows[0]["free_spins"] or 0) - 1),
                   "updated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())})
    return True

# ─── Чеки ─────────────────────────────────────────────────────────────────────

def create_cheque(creator_id, ctype, amount, activations):
    cid = uuid.uuid4().hex[:12].upper()
    supabase_upsert("cheques", {
        "cheque_id": cid, "creator_id": str(creator_id), "type": ctype,
        "amount": amount, "activations": activations, "used": 0, "active": True,
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    })
    return cid

def deactivate_old_cheques(ctype, keep_id=None):
    """Деактивирует все активные чеки указанного типа кроме keep_id."""
    rows = _sb_get("cheques", {"type": f"eq.{ctype}", "active": "eq.true", "select": "cheque_id"})
    if rows:
        for row in rows:
            if keep_id and row["cheque_id"] == keep_id:
                continue
            _sb_patch("cheques", {"cheque_id": f"eq.{row['cheque_id']}"}, {"active": False})

def get_active_cheques():
    """Возвращает все активные чеки."""
    rows = _sb_get("cheques", {"active": "eq.true",
                               "select": "cheque_id,type,amount,activations,used",
                               "order": "created_at.desc"})
    return [(r["cheque_id"], r["type"], r["amount"], r["activations"], r["used"]) for r in rows] if rows else []

def claim_cheque(cheque_id, user_id):
    uid = str(user_id)
    rows = _sb_get("cheques", {"cheque_id": f"eq.{cheque_id}",
                               "select": "type,amount,activations,used,active"})
    if not rows: return "not_found"
    r = rows[0]
    ctype, amount, activations, used, active = r["type"], r["amount"], r["activations"], r["used"], r["active"]
    if not active: return "expired"
    if used >= activations: return "exhausted"
    claims = _sb_get("cheque_claims", {"cheque_id": f"eq.{cheque_id}", "user_id": f"eq.{uid}", "select": "cheque_id"})
    if claims: return "already_claimed"
    supabase_upsert("cheque_claims", {"cheque_id": cheque_id, "user_id": uid})
    new_used = used + 1
    update_data = {"used": new_used}
    if new_used >= activations:
        update_data["active"] = False
    _sb_patch("cheques", {"cheque_id": f"eq.{cheque_id}"}, update_data)
    get_user(user_id)
    if ctype == "spins":
        add_game_spins(user_id, int(amount))
    else:
        update_piggy(user_id, amount)
    return (ctype, amount, activations, new_used)

# ─── Статистика чатов ─────────────────────────────────────────────────────────

def record_chat_bet(chat_id, chat_title, amount):
    cid = str(chat_id)
    rows = _sb_get("chat_stats", {"chat_id": f"eq.{cid}", "select": "total_bets"})
    if rows:
        _sb_patch("chat_stats", {"chat_id": f"eq.{cid}"},
                  {"total_bets": (rows[0]["total_bets"] or 0) + amount,
                   "chat_title": chat_title or "Неизвестный чат"})
    else:
        supabase_upsert("chat_stats", {"chat_id": cid,
                                       "chat_title": chat_title or "Неизвестный чат",
                                       "total_bets": amount})
    register_chat(chat_id, chat_title)

def get_top_chats(limit=10):
    rows = _sb_get("chat_stats", {"select": "chat_title,total_bets", "order": "total_bets.desc", "limit": limit})
    return [(r["chat_title"], r["total_bets"]) for r in rows] if rows else []

def get_top_chats_with_id(limit=10):
    rows = _sb_get("chat_stats", {"select": "chat_id,chat_title,total_bets", "order": "total_bets.desc", "limit": limit})
    return [(int(r["chat_id"]), r["chat_title"], r["total_bets"]) for r in rows] if rows else []

def record_game_result(user_id, bet, win_amount):
    """Записываем результат игры в Supabase."""
    from datetime import date
    today = str(date.today())
    uid = str(user_id)
    rows = _sb_get("game_stats", {"user_id": f"eq.{uid}",
                                   "select": "stat_date,win_day,lose_day,max_win,risk_win"})
    if rows and rows[0]["stat_date"] == today:
        r = rows[0]
        win_day, lose_day, max_win, risk_win = r["win_day"], r["lose_day"], r["max_win"], r["risk_win"]
    else:
        win_day = lose_day = max_win = risk_win = 0
    net = win_amount - bet
    if net > 0:
        win_day += net
        if win_amount > max_win:
            max_win = win_amount
        risk = round((win_amount / bet) * 100) if bet > 0 else 0
        if risk > risk_win:
            risk_win = risk
    else:
        lose_day += bet
    supabase_upsert("game_stats", {
        "user_id": uid, "win_day": win_day, "lose_day": lose_day,
        "max_win": max_win, "risk_win": risk_win, "stat_date": today
    })
    threading.Thread(target=log_game_to_supabase,
        args=(user_id, "", bet, win_amount, win_amount), daemon=True).start()

def get_local_stats(user_id):
    from datetime import date
    today = str(date.today())
    uid = str(user_id)
    rows = _sb_get("game_stats", {"user_id": f"eq.{uid}",
                                   "select": "stat_date,win_day,lose_day,max_win,risk_win"})
    if rows and rows[0]["stat_date"] == today:
        r = rows[0]
        return r["win_day"], r["lose_day"], r["max_win"], r["risk_win"]
    return 0, 0, 0, 0

# ─── FoxCoin API ──────────────────────────────────────────────────────────────

def get_user_stat(user_id):
    try:
        r = requests.post(f"{API_BASE}/users/info",
                          json={"access_key": ACCESS_KEY, "user_ids": [user_id]}, timeout=10)
        return r.json()
    except Exception as e:
        return None

def get_service_history(offset=0, limit=50):
    try:
        r = requests.get(f"{API_BASE}/service/history/{ACCESS_KEY}",
                         params={"offset": offset, "limit": limit}, timeout=10)
        return r.json()
    except Exception as e:
        return None

# ─── Мониторинг пополнений ────────────────────────────────────────────────────

def preload_transfers():
    """
    Вызывается ОДИН РАЗ при старте — СИНХРОННО, до запуска monitor_transfers.
    Помечает все существующие переводы как обработанные БЕЗ зачисления.
    При повторном запуске — файл уже есть, preload просто пропускает уже известные ID.
    """
    loaded = 0
    try:
        data = get_service_history(offset=0, limit=200)
        if data and data.get("status") == "ok":
            with _processed_lock:
                cache = _load_processed()
                new_ids = []
                for t in data.get("data", []):
                    uid = t.get("unique_id")
                    if uid and uid not in cache:
                        cache.add(uid)
                        new_ids.append(uid)
                        loaded += 1
                if new_ids:
                    with open(PROCESSED_FILE, "a") as f:
                        for uid in new_ids:
                            f.write(uid + "\n")
    except Exception as e:
        pass

def monitor_transfers():
    while True:
        try:
            data = get_service_history(limit=50)
            if data and data.get("status") == "ok":
                for t in data.get("data", []):
                    uid    = t.get("unique_id")
                    usr_id = t.get("user_id")
                    side   = t.get("side")
                    amount = t.get("sum", 0)
                    if side == "to_service" and uid and not is_processed(uid):
                        mark_processed(uid)
                        get_user(usr_id)
                        update_piggy(usr_id, amount)
                        try:
                            bot.send_message(
                                usr_id,
                                f"✅ *Пополнение получено!*\n\n"
                                f"💰 *+{int(amount)} FC* зачислено в вашу копилку 🎁\n\n"
                                f"Напиши *Стата* чтобы увидеть баланс.",
                                parse_mode="Markdown"
                            )
                        except Exception:
                            pass
        except Exception as e:
            pass
        time.sleep(5)

# ─── Вспомогательные функции ──────────────────────────────────────────────────

def is_admin(user_id):
    return user_id in ADMIN_IDS

def user_mention(user):
    """Возвращает упоминание пользователя — всегда tg://user чтобы не было превью профиля."""
    name = user.first_name or "Игрок"
    return f"[{name}](tg://user?id={user.id})"

def safe_delete(chat_id, msg_id):
    try:
        bot.delete_message(chat_id, msg_id)
    except Exception:
        pass

def calc_delay(count):
    if count <= 1:  return 0
    elif count <= 5:  return 4
    elif count <= 10: return 5
    else: return 7

def time_str_for(count):
    delay = calc_delay(count)
    total = delay * (count - 1) + count * 5
    if total < 10:   return "прямо сейчас"
    elif total < 60: return f"примерно через {total} сек."
    else:            return f"примерно через {total // 60} мин."

# ─── Клавиатура статистики ────────────────────────────────────────────────────

def stats_markup(piggy, free_spins, owner_id=0):
    markup = types.InlineKeyboardMarkup(row_width=1)
    markup.add(types.InlineKeyboardButton(
        f"🎁 Копилка ({int(piggy)} FC)", callback_data=f"piggy_withdraw_{owner_id}"))
    markup.add(types.InlineKeyboardButton(
        f"🎮 FREE SPINS ({free_spins} шт.)", callback_data="spins_info"))
    markup.add(types.InlineKeyboardButton(
        "💎 Пополнить FC",
        url="https://t.me/foxcoingame_bot/app?startapp=service_8c2a55f9b26f"))
    markup.add(types.InlineKeyboardButton(
        "🪙 Купить FC",
        url="https://t.me/bytecoin_za_friends_bot"))
    return markup

# ─── Игровые таблицы результатов ──────────────────────────────────────────────
# (win_flag, multiplier, lose_text, win_text)

FOOTBALL_RESULTS = {
    1: (False, 0,    "😢 К сожалению, ты не попал в створ ворот",      None),
    2: (False, 0,    "😢 Удар в штангу — мяч отскочил!",               None),
    3: (False, 0,    "🧤 Вратарь поймал мяч!",                         None),
    4: (True,  1.25, None, "⚽ Ты забил гол! (x1.25)"),
    5: (True,  2.0,  None, "9️⃣⚽ Ты забил гол в девятку! (x2)"),
}

BASKET_RESULTS = {
    1: (False, 0,   "😢 К сожалению, ты не попал в кольцо",            None),
    2: (False, 0,   "😢 К сожалению, ты не попал в кольцо",            None),
    3: (True,  0.5, None, "❌🏀 После твоего броска мяч застрял! (x0.5)"),
    4: (True,  1.5, None, "🏀 Ты забил гол! (x1.5)"),
    5: (True,  2.5, None, "🔥🏀 Ты забил чистый гол! (x2.5)"),
}

BOWLING_RESULTS = {
    1: (False, 0,    "😢 К сожалению, не попал по кеглям",             None),
    2: (False, 0,    "😢 К сожалению, ты сбил недостаточно кеглей",    None),
    3: (False, 0,    "😢 К сожалению, ты сбил недостаточно кеглей",    None),
    4: (True,  1.5,  None, "4️⃣🎳 Ты сбил 4 кегли! (x1.5)"),
    5: (True,  1.88, None, "5️⃣🎳 Ты сбил 5 кеглей! (x1.88)"),
    6: (True,  2.2,  None, "🔥🎳 Страйк! (x2.2)"),
}

DARTS_RESULTS = {
    1: (False, 0,   "😢 К сожалению, твой дротик отрикошетил",         None),
    2: (False, 0,   "😢 К сожалению, ты не попал в нужное кольцо",     None),
    3: (False, 0,   "😢 К сожалению, ты не попал в нужное кольцо",     None),
    4: (True,  1.3, None, "🔴🎯 Ты попал в красное кольцо около центра! (x1.3)"),
    5: (True,  1.6, None, "⚪️🎯 Ты попал в белое кольцо около центра! (x1.6)"),
    6: (True,  2.5, None, "🔥🎯 Ты попал в центр! (x2.5)"),
}

def _get_slot_reels(value):
    """Возвращает три барабана [левый, средний, правый].
    Реальные символы Telegram слотов: 0=BAR, 1=🍇виноград, 2=🍋лимон, 3=7️⃣семёрка"""
    v = value - 1
    return [v % 4, (v // 4) % 4, (v // 16) % 4]

SLOT_ICONS = {0: "BAR", 1: "🍇", 2: "🍋", 3: "7️⃣"}
SLOT_NAMES = {0: "BAR", 1: "виноград", 2: "лимон", 3: "семёрка"}

def get_slots_result(value):
    """Точная таблица по реальным символам Telegram слот-машины."""
    reels = _get_slot_reels(value)
    icons = "".join(SLOT_ICONS[r] for r in reels)

    # Три одинаковых
    if reels[0] == reels[1] == reels[2]:
        sym = reels[0]
        if sym == 3:
            return (True, 12.0, f"🎰 Выпала комбинация: {icons} (x12)")   # 7️⃣7️⃣7️⃣
        elif sym == 2:
            return (True, 4.0,  f"🎰 Выпала комбинация: {icons} (x4)")    # 🍋🍋🍋
        elif sym == 1:
            return (True, 3.0,  f"🎰 Выпала комбинация: {icons} (x3)")    # 🍇🍇🍇
        elif sym == 0:
            return (True, 7.0,  f"🎰 Выпала комбинация: {icons} (x7)")    # BAR BAR BAR

    # Два 7️⃣
    if reels.count(3) == 2:
        return (True, 2.0, f"🎰 Выпала комбинация: {icons} (x2)")

    # Два BAR
    if reels.count(0) == 2:
        return (True, 1.5, f"🎰 Выпала комбинация: {icons} (x1.5)")

    return (False, 0, f"😢 К сожалению, никакая комбинация не выпала")

GAME_DICE_EMOJI = {
    "футбол":  "⚽",
    "баскет":  "🏀",
    "боулинг": "🎳",
    "дартс":   "🎯",
    "слоты":   "🎰",
    "кубик":   "🎲",
}

# ─── Одна игра ────────────────────────────────────────────────────────────────

def play_single_game(chat_id, user_id, mention, game_key, bet,
                     reply_to_id=None, chosen_number=None, is_free_spin=False):
    """
    Запускает одну игру и возвращает сумму к зачислению.
    reply_to_id — message_id сообщения «твоя ставка…», чтобы кидать dice в ответ.
    При is_free_spin=True добавляет метку 🎁 FREE SPIN в результат.
    """
    free_label = "🎁 FREE SPIN\n\n" if is_free_spin else ""

    def send_result(text):
        # Результат всегда отдельным сообщением, без reply
        bot.send_message(chat_id, text, parse_mode="Markdown")

    def send_dice(emoji):
        # Смайлик всегда в reply на объявление
        msg = bot.send_dice(chat_id, emoji=emoji,
                            reply_to_message_id=reply_to_id)
        time.sleep(4)
        return msg.dice.value

    # ── КУБИК ──
    if game_key == "кубик":
        value = send_dice("🎲")
        if chosen_number is not None and value == chosen_number:
            win = round(bet * 5.0, 2)
            send_result(f"{free_label}🎲 Выпало *{value}* — угадал!\n\n"
                        f"{mention} выиграл(а) *{int(win)} FC*")
            record_game_result(user_id, bet, win)
            return win
        else:
            hint = f" (загадано: {chosen_number})" if chosen_number else ""
            send_result(f"{free_label}🎲 Выпало *{value}*{hint} — мимо!\n\n"
                        f"{mention} проиграл(а) *{int(bet)} FC*")
            record_game_result(user_id, bet, 0)
            return 0

    # ── ФУТБОЛ ──
    elif game_key == "футбол":
        value = send_dice("⚽")
        win_flag, mult, lose_text, win_text = FOOTBALL_RESULTS[value]
        if win_flag:
            win = round(bet * mult, 2)
            send_result(f"{free_label}{win_text}\n\n{mention} выиграл(а) *{int(win)} FC*")
            record_game_result(user_id, bet, win)
            return win
        else:
            send_result(f"{free_label}{lose_text}\n\n{mention} проиграл(а) *{int(bet)} FC*")
            record_game_result(user_id, bet, 0)
            return 0

    # ── БАСКЕТ ──
    elif game_key == "баскет":
        value = send_dice("🏀")
        win_flag, mult, lose_text, win_text = BASKET_RESULTS[value]
        if win_flag:
            win = round(bet * mult, 2)
            send_result(f"{free_label}{win_text}\n\n{mention} выиграл(а) *{int(win)} FC*")
            record_game_result(user_id, bet, win)
            return win
        else:
            send_result(f"{free_label}{lose_text}\n\n{mention} проиграл(а) *{int(bet)} FC*")
            record_game_result(user_id, bet, 0)
            return 0

    # ── БОУЛИНГ ──
    elif game_key == "боулинг":
        value = send_dice("🎳")
        win_flag, mult, lose_text, win_text = BOWLING_RESULTS[value]
        if win_flag:
            win = round(bet * mult, 2)
            send_result(f"{free_label}{win_text}\n\n{mention} выиграл(а) *{int(win)} FC*")
            record_game_result(user_id, bet, win)
            return win
        else:
            send_result(f"{free_label}{lose_text}\n\n{mention} проиграл(а) *{int(bet)} FC*")
            record_game_result(user_id, bet, 0)
            return 0

    # ── ДАРТС ──
    elif game_key == "дартс":
        value = send_dice("🎯")
        win_flag, mult, lose_text, win_text = DARTS_RESULTS[value]
        if win_flag:
            win = round(bet * mult, 2)
            send_result(f"{free_label}{win_text}\n\n{mention} выиграл(а) *{int(win)} FC*")
            record_game_result(user_id, bet, win)
            return win
        else:
            send_result(f"{free_label}{lose_text}\n\n{mention} проиграл(а) *{int(bet)} FC*")
            record_game_result(user_id, bet, 0)
            return 0

    # ── СЛОТЫ ──
    elif game_key == "слоты":
        value = send_dice("🎰")
        win_flag, mult, desc = get_slots_result(value)
        if win_flag:
            win = round(bet * mult, 2)
            send_result(f"{free_label}{desc}\n\n{mention} выиграл(а) *{int(win)} FC*")
            record_game_result(user_id, bet, win)
            return win
        else:
            send_result(f"{free_label}{desc}\n\n{mention} проиграл(а) *{int(bet)} FC*")
            record_game_result(user_id, bet, 0)
            return 0

    return 0

# ─── Очередь игр ──────────────────────────────────────────────────────────────

def run_game_queue(chat_id, user_id, mention, game_key, bet, count,
                   reply_to_id=None, chosen_number=None):
    game_lock = get_chat_game_lock(chat_id)
    with game_lock:
        delay = calc_delay(count)
        total_returned = 0

        for i in range(count):
            if i > 0:
                time.sleep(delay)
            returned = play_single_game(
                chat_id, user_id, mention, game_key, bet,
                reply_to_id=reply_to_id, chosen_number=chosen_number
            )
            total_returned += returned
            if returned > 0:
                update_piggy(user_id, returned)

# ─── Парсинг команд ───────────────────────────────────────────────────────────

GAME_ALIASES = {
    "футбол": "футбол", "football": "футбол", "⚽": "футбол",
    "баскет": "баскет", "баскетбол": "баскет", "basketball": "баскет", "🏀": "баскет",
    "слоты": "слоты", "slots": "слоты", "казино": "слоты", "🎰": "слоты",
    "боулинг": "боулинг", "bowling": "боулинг", "🎳": "боулинг",
    "дартс": "дартс", "darts": "дартс", "🎯": "дартс",
}

# Алиасы для кубика — обрабатываются отдельно через handle_dice_special
DICE_ALIASES = {"кубик", "dice", "🎲"}

# Множитель победителя комнаты (2-5 игроков)
DICE_ROOM_MULTIPLIER = 4.75
# Множитель PvP дуэли (ответом на сообщение)
DICE_PVP_MULTIPLIER = 1.9

dice_rooms = {}
dice_rooms_lock = threading.Lock()

# Очередь игр по чатам — чтобы игры не перекрывались
chat_game_locks = {}
chat_game_locks_lock = threading.Lock()

def get_chat_game_lock(chat_id):
    with chat_game_locks_lock:
        if chat_id not in chat_game_locks:
            chat_game_locks[chat_id] = threading.Lock()
        return chat_game_locks[chat_id]

def parse_game_command(text, user_piggy):
    """
    Форматы:
      игра 1000       → bet=1000, count=1
      игра 1000 10    → bet=1000, count=10
      игра вб         → bet=весь баланс, count=1
      игра вб 10      → bet=баланс÷10, count=10  (делим на 10 ставок)
    Мин ставка: MIN_BET FC
    """
    parts = text.strip().lower().split()
    if not parts:
        return None
    game_key = GAME_ALIASES.get(parts[0])
    if not game_key:
        return None
    if len(parts) < 2:
        return None

    bet = None
    count = 1
    chosen_number = None

    if parts[1] in ("вб", "всебаланс", "all"):
        # Считываем count следующим
        if len(parts) >= 3:
            try:
                count = max(1, min(int(parts[2]), 50))
            except ValueError:
                pass
        if count > 1:
            if user_piggy <= 0:
                return None
            bet = round(user_piggy / count, 2)
        else:
            bet = user_piggy
    else:
        try:
            bet = float(parts[1])
        except ValueError:
            return None
        if len(parts) >= 3:
            try:
                count = max(1, min(int(parts[2]), 50))
            except ValueError:
                pass

    if bet is None:
        return "min_bet"

    # ✅ ИСПРАВЛЕНИЕ: Проверяем минимальную ставку для КАЖДОЙ отдельной ставки
    # Это работает как при нормальных ставках, так и при разбивке "вб"
    if bet < MIN_BET:
        return "min_bet"   # сигнал о минимальной ставке

    # Убеждаемся что хватает на все игры
    if bet * count > user_piggy:
        return "no_funds"

    # Кубик: ставка на число
    if game_key == "кубик" and len(parts) >= 4:
        try:
            n = int(parts[3])
            if 1 <= n <= 6:
                chosen_number = n
        except ValueError:
            pass

    return game_key, bet, count, chosen_number

# ─── Личный кабинет (ЛС) ─────────────────────────────────────────────────────

def private_main_markup():
    """Главная клавиатура в ЛС."""
    markup = types.InlineKeyboardMarkup(row_width=2)
    markup.add(
        types.InlineKeyboardButton("👤 Профиль", callback_data="pm_profile"),
        types.InlineKeyboardButton("🎮 Играть", url=GROUP_LINK),
    )
    markup.add(
        types.InlineKeyboardButton("💰 Пополнить", callback_data="pm_deposit"),
        types.InlineKeyboardButton("💸 Вывести", callback_data="pm_withdraw"),
    )
    markup.add(
        types.InlineKeyboardButton("🛒 Купить / Продать", url=SHOP_LINK),
        types.InlineKeyboardButton("❓ Помощь", callback_data="pm_help"),
    )
    markup.add(
        types.InlineKeyboardButton("📢 Канал", url=CHANNEL_URL),
        types.InlineKeyboardButton("🏆 Топ чатов", callback_data="top_chats"),
    )
    return markup

def _send_private_menu(chat_id, user_id):
    row = get_user(user_id)
    name = "Игрок"
    bot.send_message(
        chat_id,
        "🎰 *FOX CASINO*\n\n"
        "Добро пожаловать в личный кабинет!\n"
        "Выберите действие:",
        parse_mode="Markdown",
        reply_markup=private_main_markup()
    )

# ── Профиль ──
@bot.callback_query_handler(func=lambda c: c.data == "pm_profile")
def cb_pm_profile(call):
    user_id = call.from_user.id
    row = get_user(user_id, call.from_user.username)
    piggy      = row[2]
    free_spins = row[3]
    win_day, lose_day, max_win, risk_win = get_local_stats(user_id)
    name = call.from_user.first_name or "Игрок"
    username = f"@{call.from_user.username}" if call.from_user.username else "—"
    text = (
        f"👤 *Ваш профиль*\n\n"
        f"🏷 Имя: *{name}*\n"
        f"🔖 Username: {username}\n"
        f"🆔 ID: `{user_id}`\n\n"
        f"💰 Баланс копилки: *{int(piggy)} FC*\n"
        f"🎮 Free Spins: *{free_spins} шт.*\n\n"
        f"📊 *Статистика за сегодня:*\n"
        f"✅ Выиграно: *{int(win_day)} FC*\n"
        f"❌ Проиграно: *{int(lose_day)} FC*\n"
        f"🏆 Макс. выигрыш: *{int(max_win)} FC*\n"
        f"🎲 Самый рискованный: *{int(risk_win)}%*"
    )
    back = types.InlineKeyboardMarkup()
    back.add(types.InlineKeyboardButton("◀️ Назад", callback_data="pm_back"))
    bot.answer_callback_query(call.id)
    try:
        bot.edit_message_text(text, call.message.chat.id, call.message.message_id,
                              parse_mode="Markdown", reply_markup=back)
    except Exception:
        bot.send_message(call.message.chat.id, text, parse_mode="Markdown", reply_markup=back)

# ── Пополнить ──
@bot.callback_query_handler(func=lambda c: c.data == "pm_deposit")
def cb_pm_deposit(call):
    bot.answer_callback_query(call.id)
    text = (
        "💰 *Пополнение баланса*\n\n"
        "Чтобы пополнить копилку:\n\n"
        "1️⃣ Нажми кнопку ниже *«Перейти в FoxCoin»*\n"
        "2️⃣ Введи сумму которую хочешь пополнить\n"
        "3️⃣ Отправь перевод на сервис бота\n\n"
        "✅ Монеты зачислятся *автоматически* в течение нескольких секунд и появятся на балансе копилки."
    )
    markup = types.InlineKeyboardMarkup()
    markup.add(types.InlineKeyboardButton("💳 Перейти в FoxCoin", url="https://t.me/FoxCoinBot"))
    markup.add(types.InlineKeyboardButton("◀️ Назад", callback_data="pm_back"))
    try:
        bot.edit_message_text(text, call.message.chat.id, call.message.message_id,
                              parse_mode="Markdown", reply_markup=markup)
    except Exception:
        bot.send_message(call.message.chat.id, text, parse_mode="Markdown", reply_markup=markup)

# ── Вывести — шаг 1: показать баланс и попросить сумму ──
@bot.callback_query_handler(func=lambda c: c.data == "pm_withdraw")
def cb_pm_withdraw(call):
    user_id = call.from_user.id
    row = get_user(user_id)
    piggy = row[2]
    bot.answer_callback_query(call.id)
    if piggy <= 0:
        back = types.InlineKeyboardMarkup()
        back.add(types.InlineKeyboardButton("◀️ Назад", callback_data="pm_back"))
        try:
            bot.edit_message_text(
                "💸 *Вывод монет*\n\n❌ Копилка пуста — нечего выводить.",
                call.message.chat.id, call.message.message_id,
                parse_mode="Markdown", reply_markup=back)
        except Exception:
            pass
        return
    admin_states[user_id] = {"action": "pm_withdraw_amount"}
    text = (
        f"💸 *Вывод монет*\n\n"
        f"💰 Ваш баланс копилки: *{int(piggy)} FC*\n\n"
        f"Введите сумму для вывода\n"
        f"или напишите *вб* чтобы вывести всё:\n\n"
        f"_(или /cancel для отмены)_"
    )
    back = types.InlineKeyboardMarkup()
    back.add(types.InlineKeyboardButton("💸 Вывести всё ({} FC)".format(int(piggy)), callback_data="pm_withdraw_all"))
    back.add(types.InlineKeyboardButton("◀️ Назад", callback_data="pm_back"))
    try:
        bot.edit_message_text(text, call.message.chat.id, call.message.message_id,
                              parse_mode="Markdown", reply_markup=back)
    except Exception:
        bot.send_message(call.message.chat.id, text, parse_mode="Markdown", reply_markup=back)

# ── Вывести всё кнопкой ──
@bot.callback_query_handler(func=lambda c: c.data == "pm_withdraw_all")
def cb_pm_withdraw_all(call):
    user_id = call.from_user.id
    admin_states.pop(user_id, None)
    bot.answer_callback_query(call.id)
    _execute_pm_withdraw(call.message.chat.id, call.message.message_id, user_id, full=True)

# ── Вывести: ввод суммы текстом ──
@bot.message_handler(
    func=lambda m: m.chat.type == "private" and
                   admin_states.get(m.from_user.id, {}).get("action") == "pm_withdraw_amount"
)
def cb_pm_withdraw_input(message):
    user_id = message.from_user.id
    text = message.text.strip().lower()
    if text in ("вб", "all", "всё", "все"):
        admin_states.pop(user_id, None)
        _execute_pm_withdraw(message.chat.id, None, user_id, full=True)
        return
    try:
        amount = float(text)
        assert amount > 0
    except Exception:
        bot.send_message(message.chat.id, "❌ Введите положительное число или *вб*.", parse_mode="Markdown")
        return
    admin_states.pop(user_id, None)
    _execute_pm_withdraw(message.chat.id, None, user_id, amount=amount)

def _execute_pm_withdraw(chat_id, msg_id, user_id, full=False, amount=None):
    row = get_user(user_id)
    piggy = row[2]
    if full:
        amount = piggy
    if not amount or amount <= 0:
        bot.send_message(chat_id, "❌ Некорректная сумма.")
        return
    if amount > piggy:
        bot.send_message(chat_id,
            f"❌ Недостаточно средств.\nВаш баланс: *{int(piggy)} FC*", parse_mode="Markdown")
        return
    update_piggy(user_id, -amount)
    ok, result = fox_transfer(user_id, amount)
    if ok:
        text = (
            f"✅ *Вывод выполнен!*\n\n"
            f"💸 *{int(amount)} FC* отправлены на ваш баланс FoxCoin!\n"
            f"💰 Остаток в копилке: *{int(piggy - amount)} FC*"
        )
    else:
        update_piggy(user_id, amount)
        text = (
            f"❌ *Ошибка вывода*\n\n`{result}`\n\nМонеты возвращены в копилку."
        )
    back = types.InlineKeyboardMarkup()
    back.add(types.InlineKeyboardButton("◀️ В меню", callback_data="pm_back"))
    if msg_id:
        try:
            bot.edit_message_text(text, chat_id, msg_id, parse_mode="Markdown", reply_markup=back)
            return
        except Exception:
            pass
    bot.send_message(chat_id, text, parse_mode="Markdown", reply_markup=back)

# ── Помощь ──
@bot.callback_query_handler(func=lambda c: c.data == "pm_help")
def cb_pm_help(call):
    bot.answer_callback_query(call.id)
    text = (
        "❓ *Помощь — описание игр*\n\n"
        "⚽ *Футбол*\n"
        "  9️⃣⚽ Гол в девятку — x2\n"
        "  ⚽ Любой другой гол — x1.25\n\n"
        "🏀 *Баскет*\n"
        "  🔥 Чистый гол — x2.5\n"
        "  🏀 Обычный гол — x1.5\n"
        "  ❌ Застрял — x0.5\n\n"
        "🎯 *Дартс*\n"
        "  🎯 Центр — x2.5\n"
        "  ⚪️ Белое кольцо — x1.6\n"
        "  🔴 Красное кольцо — x1.3\n\n"
        "🎳 *Боулинг*\n"
        "  🔥 Страйк — x2.2\n"
        "  5️⃣ 5 кеглей — x1.88\n"
        "  4️⃣ 4 кегли — x1.5\n\n"
        "🎰 *Слоты*\n"
        "  7️⃣7️⃣7️⃣ — x12 | BAR BAR BAR — x7\n"
        "  🍋🍋🍋 — x4 | 🍇🍇🍇 — x3\n"
        "  два 7️⃣ — x2 | два BAR — x1.5\n\n"
        "🎲 *Кубик*\n"
        "  👥 *Комната* — создай, дождись 1-4 игроков, победитель до x4.75\n"
        "  ⚔️ *PvP дуэль* — вызов ответом на сообщение, победи → x1.9\n\n"
        "  Формат: `кубик 500`\n\n"
        f"📌 Мин. ставка: *{MIN_BET} FC* | Макс. игр за раз: *50*"
    )
    back = types.InlineKeyboardMarkup()
    back.add(types.InlineKeyboardButton("◀️ Назад", callback_data="pm_back"))
    try:
        bot.edit_message_text(text, call.message.chat.id, call.message.message_id,
                              parse_mode="Markdown", reply_markup=back)
    except Exception:
        bot.send_message(call.message.chat.id, text, parse_mode="Markdown", reply_markup=back)

# ── Назад в главное меню ЛС ──
@bot.callback_query_handler(func=lambda c: c.data == "pm_back")
def cb_pm_back(call):
    bot.answer_callback_query(call.id)
    try:
        bot.edit_message_text(
            "🎰 *FOX CASINO*\n\nДобро пожаловать в личный кабинет!\nВыберите действие:",
            call.message.chat.id, call.message.message_id,
            parse_mode="Markdown", reply_markup=private_main_markup()
        )
    except Exception:
        _send_private_menu(call.message.chat.id, call.from_user.id)

# ─── /start ───────────────────────────────────────────────────────────────────

@bot.message_handler(commands=["start"])
def cmd_start(message):
    get_user(message.from_user.id, message.from_user.username)
    parts = message.text.strip().split()

    # Deep link чека
    if len(parts) == 2 and parts[1].startswith("cheque_"):
        cheque_id = parts[1][len("cheque_"):]
        result = claim_cheque(cheque_id, message.from_user.id)
        if result == "not_found":
            bot.send_message(message.chat.id, "❌ Чек не найден.")
        elif result == "expired":
            bot.send_message(message.chat.id, "❌ Чек истёк.")
        elif result == "exhausted":
            bot.send_message(message.chat.id, "❌ Все активации израсходованы.")
        elif result == "already_claimed":
            bot.send_message(message.chat.id, "⚠️ Вы уже активировали этот чек.")
        else:
            ctype, amount, total_acts, used = result
            remaining = total_acts - used
            if ctype == "spins":
                msg = bot.send_message(message.chat.id,
                    f"✅ *Бонус активирован!*\n\n"
                    f"🎁 Вы получили *{int(amount)} FREE SPINS*\n"
                    f"Осталось активаций: {remaining}/{total_acts}\n\n"
                    f"Напиши *Стата* → нажми FREE SPINS чтобы сыграть!",
                    parse_mode="Markdown")
            else:
                msg = bot.send_message(message.chat.id,
                    f"✅ *Бонус активирован!*\n\n"
                    f"🎁 Вы получили *{int(amount)} FC* на копилку\n"
                    f"Осталось активаций: {remaining}/{total_acts}",
                    parse_mode="Markdown")
        return

    if message.chat.type == "private":
        _send_private_menu(message.chat.id, message.from_user.id)
    else:
        bot.send_message(message.chat.id,
            "👾 Привет! Напиши *Стата* чтобы увидеть свой профиль.\n\n"
            "🎮 *Доступные игры:*\n"
            "⚽ футбол | 🏀 баскет | 🎲 кубик | 🎰 слоты | 🎳 боулинг | 🎯 дартс\n\n"
            "📝 *Примеры:*\n"
            "`футбол 1000 10` — 1000 FC, 10 игр\n"
            "`боулинг вб` — весь баланс, 1 игра\n"
            "`кубик 500` — создать комнату (2-5 игроков)\n"
            "`кубик 500` _(ответом)_ — вызов игрока на дуэль\n"
            f"Минимальная ставка: *{MIN_BET} FC*",
            parse_mode="Markdown")

# ─── Стата ────────────────────────────────────────────────────────────────────

@bot.message_handler(func=lambda m: m.text and m.text.strip().lower() == "стата")
def cmd_stats(message):
    if message.chat.type == "private":
        bot.send_message(message.chat.id,
            "⚠️ *Стата доступна только в группе!*\n\n"
            "Отправь команду *Стата* в игровой чат.",
            parse_mode="Markdown")
        return
    user = message.from_user
    row = get_user(user.id, user.username)
    piggy      = row[2]
    free_spins = row[3]

    win_day, lose_day, max_win, risk_win = get_local_stats(user.id)

    mention = user_mention(user)
    text = (
        f"👤 Статус: *Обычный игрок*\n\n"
        f"📊 Статистика {mention}:\n\n"
        f"✅ Чистый выигрыш за день: *{int(win_day)} FC*\n"
        f"❌ Проиграл за день: *{int(lose_day)} FC*\n"
        f"🏆 Самый крупный выигрыш: *{int(max_win)} FC*\n"
        f"🎉 Самый рискованный выигрыш: *{int(risk_win)}%*"
    )
    bot.send_message(message.chat.id, text,
                     parse_mode="Markdown",
                     reply_markup=stats_markup(piggy, free_spins, owner_id=user.id))

# ─── Игры (справка) ───────────────────────────────────────────────────────────

@bot.message_handler(func=lambda m: m.text and m.text.strip().lower() == "игры")
def cmd_games(message):
    if message.chat.type == "private":
        bot.send_message(message.chat.id,
            "⚠️ *Игры доступны только в группе!*\n\n"
            "Добавь бота в свой чат и отправь команду там.",
            parse_mode="Markdown")
        return
    bot.send_message(message.chat.id,
        "🎮 *Игры в боте:*\n\n"
        "⚽ *Футбол* — `футбол ставка`\n"
        "  9️⃣⚽ Гол в девятку — x2\n"
        "  ⚽ Любой другой гол — x1.25\n\n"
        "🏀 *Баскет* — `баскет ставка`\n"
        "  🔥🏀 Чистый гол — x2.5\n"
        "  🏀 Любой другой гол — x1.5\n"
        "  ❌🏀 Мяч застрял — x0.5\n\n"
        "🎯 *Дартс* — `дартс ставка`\n"
        "  🔥🎯 Центр — x2.5\n"
        "  ⚪️🎯 Белое кольцо — x1.6\n"
        "  🔴🎯 Красное кольцо — x1.3\n\n"
        "🎳 *Боулинг* — `боулинг ставка`\n"
        "  🔥🎳 Страйк — x2.2\n"
        "  5️⃣🎳 5 кеглей — x1.88\n"
        "  4️⃣🎳 4 кегли — x1.5\n\n"
        "🎰 *Слоты* — `слоты ставка`\n"
        "  7️⃣7️⃣7️⃣ — x12 | BAR BAR BAR — x7\n"
        "  🍋🍋🍋 — x4 | 🍇🍇🍇 — x3\n"
        "  два 7️⃣ — x2 | два BAR — x1.5\n\n"
        "📝 *Форматы ставок:*\n"
        "`игра 1000` — 1 игра по 1000 FC\n"
        "`игра 1000 10` — 10 игр по 1000 FC\n"
        "`игра вб` — весь баланс, 1 игра\n"
        "`игра вб 10` — баланс÷10, 10 игр\n\n"
        "🎲 *Кубик — режимы:*\n\n"
        "  👥 *Комната:* `кубик 500`\n"
        "    Создай комнату, подожди 1-4 игроков (2-5 всего)\n"
        "    Победитель забирает до x4.75 от ставки\n"
        "    Можно удалить комнату до начала — ставки вернутся\n\n"
        "  ⚔️ *PvP дуэль:* `кубик 500` _(ответом на сообщение игрока)_\n"
        "    Кто выбросит больше — забирает x1.9\n"
        "    Можно отозвать пока не принято\n\n"
        f"📌 Макс. 50 игр за раз | Мин. ставка {MIN_BET} FC\n"
        "💡 Напиши *Стата* чтобы проверить баланс",
        parse_mode="Markdown")

# ─── Топ чатов ────────────────────────────────────────────────────────────────

@bot.message_handler(commands=["top"])
def cmd_top(message):
    text, markup = _build_top_text_and_markup()
    if not text:
        bot.send_message(message.chat.id, "📊 Пока нет данных о топе чатов.")
        return
    bot.send_message(message.chat.id, text, parse_mode="Markdown", reply_markup=markup)

def _build_top_text_and_markup():
    rows = get_top_chats_with_id(10)
    if not rows:
        return None, None
    medals = ["🥇", "🥈", "🥉"] + ["🔹"] * 7
    lines = ["🏆 *Топ чатов по ставкам за всё время:*\n"]
    markup = types.InlineKeyboardMarkup(row_width=1)
    for i, (chat_id, title, total) in enumerate(rows):
        lines.append(f"{medals[i]} {title} — *{int(total)} FC*")
        try:
            link = bot.export_chat_invite_link(chat_id)
            markup.add(types.InlineKeyboardButton(f"{medals[i]} {title}", url=link))
        except Exception:
            pass
    return "\n".join(lines), markup

@bot.callback_query_handler(func=lambda c: c.data == "top_chats")
def cb_top_chats(call):
    text, markup = _build_top_text_and_markup()
    if not text:
        bot.answer_callback_query(call.id, "Пока нет данных!", show_alert=True)
        return
    bot.answer_callback_query(call.id)
    bot.send_message(call.message.chat.id, text, parse_mode="Markdown", reply_markup=markup)

# ─── Регистрация чата ─────────────────────────────────────────────────────────

@bot.message_handler(func=lambda m: m.text and m.text.strip().lower() in ("рег", "/рег", "/reg"))
def cmd_reg_chat(message):
    if message.chat.type not in ("group", "supergroup"):
        bot.send_message(message.chat.id, "⚠️ Эта команда работает только в группах.")
        return
    register_chat(message.chat.id, message.chat.title)
    bot.send_message(
        message.chat.id,
        "✅ *Беседа зарегистрирована!*\n\n"
        "🎉 Теперь сюда будут приходить чеки и бонусы.",
        parse_mode="Markdown"
    )

# ─── Копилка (callback) ───────────────────────────────────────────────────────

@bot.callback_query_handler(func=lambda c: c.data.startswith("piggy_withdraw_"))
def cb_piggy_withdraw(call):
    caller_id = call.from_user.id
    try:
        owner_id = int(call.data.split("_")[-1])
    except Exception:
        owner_id = caller_id

    # Проверка: чужая копилка
    if owner_id != 0 and caller_id != owner_id:
        bot.answer_callback_query(
            call.id,
            "❌ Это не твоя копилка!",
            show_alert=True
        )
        return

    row = get_user(caller_id)
    piggy = row[2]
    if piggy <= 0:
        bot.answer_callback_query(call.id, "🎁 Копилка пуста!", show_alert=True)
        return

    # Снимаем с копилки
    amount = withdraw_piggy(caller_id)

    # Реальный вывод через Fox API
    ok, result = fox_transfer(caller_id, amount)

    if ok:
        # Обновляем кнопку
        try:
            bot.edit_message_reply_markup(
                call.message.chat.id, call.message.message_id,
                reply_markup=stats_markup(0, row[3], owner_id=caller_id)
            )
        except Exception:
            pass
        bot.answer_callback_query(
            call.id,
            f"✅ Выведено {int(amount)} FC на ваш баланс FoxCoin!",
            show_alert=True
        )
        msg = bot.send_message(
            call.message.chat.id,
            f"💸 *Выведено из копилки: {int(amount)} FC*\n"
            f"✅ Монеты зачислены на ваш баланс FoxCoin!",
            parse_mode="Markdown"
        )
    else:
        # Возвращаем монеты обратно в копилку если перевод не удался
        update_piggy(caller_id, amount)
        try:
            bot.edit_message_reply_markup(
                call.message.chat.id, call.message.message_id,
                reply_markup=stats_markup(amount, row[3], owner_id=caller_id)
            )
        except Exception:
            pass
        bot.answer_callback_query(
            call.id,
            f"❌ Ошибка вывода! Монеты возвращены в копилку.",
            show_alert=True
        )
        msg = bot.send_message(
            call.message.chat.id,
            f"❌ *Ошибка вывода {int(amount)} FC*\n`{result}`\n\nМонеты возвращены в копилку.",
            parse_mode="Markdown"
        )
    threading.Timer(7, lambda: safe_delete(call.message.chat.id, msg.message_id)).start()

# ─── FREE SPINS меню (callback) ───────────────────────────────────────────────

@bot.callback_query_handler(func=lambda c: c.data == "spins_info")
def cb_spins_info(call):
    user_id = call.from_user.id
    display = call.from_user.first_name or "Игрок"
    spins = get_game_spins(user_id)
    total = sum(spins.values())

    if total == 0:
        bot.answer_callback_query(call.id, "🎮 У вас нет Free Spins", show_alert=True)
        return
    bot.answer_callback_query(call.id)

    lines = [f"🎮 *{display}*, твои FREE SPINS ({total} шт.):\n"]
    for g in SPIN_GAMES:
        q = spins.get(g, 0)
        if q > 0:
            lines.append(f"{SPIN_EMOJI[g]} {SPIN_LABEL[g]} — {q} шт.")

    markup = types.InlineKeyboardMarkup(row_width=1)
    for g in SPIN_GAMES:
        if spins.get(g, 0) > 0:
            markup.add(types.InlineKeyboardButton(
                f"{SPIN_EMOJI[g]} {SPIN_LABEL[g]}",
                callback_data=f"play_spin_{g}"))
    markup.add(types.InlineKeyboardButton("🎮 Запустить все игры", callback_data="play_spin_all"))

    bot.send_message(call.message.chat.id, "\n".join(lines),
                     parse_mode="Markdown", reply_markup=markup)

@bot.callback_query_handler(func=lambda c: c.data.startswith("play_spin_"))
def cb_play_spin(call):
    user_id = call.from_user.id
    mention = user_mention(call.from_user)
    game_arg = call.data[len("play_spin_"):]

    spins = get_game_spins(user_id)
    if not spins:
        bot.answer_callback_query(call.id, "🎮 У вас нет Free Spins!", show_alert=True)
        return
    bot.answer_callback_query(call.id)

    # Удаляем меню выбора игр
    try:
        bot.delete_message(call.message.chat.id, call.message.message_id)
    except Exception:
        pass

    if game_arg == "all":
        to_play = [(g, spins[g]) for g in SPIN_GAMES if spins.get(g, 0) > 0]
    else:
        qty = spins.get(game_arg, 0)
        if qty == 0:
            bot.send_message(call.message.chat.id, "❌ Нет спинов для этой игры!")
            return
        to_play = [(game_arg, qty)]

    total_spins = sum(q for _, q in to_play)
    display = call.from_user.first_name or "Игрок"

    # Одно объявление на все спины
    games_list = ", ".join(
        f"{SPIN_EMOJI[g]} {SPIN_LABEL[g]} ({q} шт.)" for g, q in to_play
    )
    mention = f"[{display}](tg://user?id={call.from_user.id})"
    announce = bot.send_message(
        call.message.chat.id,
        f"🎁 {mention}, запускаем *{total_spins} FREE SPINS*!\n"
        f"Ставка: *{FREE_SPIN_BET} FC* за спин\n"
        f"{games_list}",
        parse_mode="Markdown"
    )

    def run_spins():
        for game, qty in to_play:
            for _ in range(qty):
                if not use_game_spin(user_id, game):
                    break
                result = play_single_game(
                    call.message.chat.id, user_id, mention, game,
                    FREE_SPIN_BET, reply_to_id=announce.message_id, is_free_spin=True
                )
                if result > 0:
                    update_piggy(user_id, result)
                time.sleep(calc_delay(2))

    threading.Thread(target=run_spins, daemon=True).start()

# ─── Обычные игры (handle_game) ───────────────────────────────────────────────

@bot.message_handler(func=lambda m: m.text and any(
    m.text.strip().lower().startswith(a) for a in DICE_ALIASES
))
def handle_dice_entry(message):
    if message.chat.type == "private":
        bot.send_message(message.chat.id,
            "⚠️ *Игры доступны только в группе!*\n\n"
            "Отправь эту команду в игровой чат.",
            parse_mode="Markdown")
        return
    handle_dice_special(message)

@bot.message_handler(func=lambda m: m.text and any(
    m.text.strip().lower().startswith(a) for a in GAME_ALIASES
))
def handle_game(message):
    if message.chat.type == "private":
        bot.send_message(message.chat.id,
            "⚠️ *Игры доступны только в группе!*\n\n"
            "Отправь эту команду в игровой чат.",
            parse_mode="Markdown")
        return
    user = message.from_user
    row = get_user(user.id, user.username)
    piggy = row[2]

    result = parse_game_command(message.text, piggy)

    if result == "min_bet":
        bot.send_message(message.chat.id,
            f"⚠️ Минимальная ставка: *{MIN_BET} FC*", parse_mode="Markdown")
        return
    if result == "no_funds":
        bot.send_message(message.chat.id,
            f"💸 Недостаточно средств! Ваш баланс: *{int(row[2])} FC*",
            parse_mode="Markdown")
        return
    if not result:
        bot.send_message(message.chat.id,
            "❓ Неверный формат. Пример: `футбол 1000 5` или `слоты вб`\n"
            "Напиши *Игры* для справки.", parse_mode="Markdown")
        return

    game_key, bet, count, chosen_number = result
    emoji = GAME_DICE_EMOJI[game_key]
    mention = user_mention(user)
    display = user.first_name or "Игрок"
    tstr = time_str_for(count)

    # Подтверждение с указанием времени
    if game_key == "кубик" and chosen_number:
        num_str = f" (ставка на число {chosen_number})"
    else:
        num_str = ""

    bet_display = int(bet) if bet >= 1 else round(bet, 2)
    if count > 1:
        announce_text = (
            f"{emoji} {mention}, ставка *{bet_display} FC* × {count} игр\n"
            f"⏳ Будет разыграно {tstr} _(небольшая задержка между розыгрышами чтобы не спамить)_"
        )
    else:
        announce_text = (
            f"{emoji} {mention}, твоя ставка *{bet_display} FC*{num_str} "
            f"будет разыграна прямо сейчас!"
        )

    announce = bot.send_message(message.chat.id, announce_text, parse_mode="Markdown")

    # Снимаем ставку
    update_piggy(user.id, -bet * count)

    if message.chat.type in ("group", "supergroup"):
        record_chat_bet(message.chat.id, message.chat.title, bet * count)

    threading.Thread(
        target=run_game_queue,
        args=(message.chat.id, user.id, mention, game_key, bet, count,
              announce.message_id, chosen_number),
        daemon=True
    ).start()

# ─── Кубик vs Бот / PvP ───────────────────────────────────────────────────────

def handle_dice_special(message):
    user = message.from_user
    row = get_user(user.id, user.username)
    piggy = row[2]
    display = user.first_name or "Игрок"
    mention = user_mention(user)
    text = message.text.strip().lower()
    parts = text.split()

    # Парсим ставку: "кубик 500" или "кубик вб"
    bet = piggy
    if len(parts) > 1:
        if parts[1] in ("вб", "all", "всебаланс"):
            bet = piggy
        else:
            try:
                bet = float(parts[1])
            except ValueError:
                bot.send_message(message.chat.id,
                    "❓ Неверный формат. Примеры:\n"
                    "`кубик 500` — создать комнату (2-5 игроков)\n"
                    "`кубик 500` _(ответом)_ — вызов игрока на дуэль",
                    parse_mode="Markdown")
                return

    if bet < MIN_BET:
        bot.send_message(message.chat.id,
            f"⚠️ Минимальная ставка: *{MIN_BET} FC*", parse_mode="Markdown")
        return
    if bet > piggy:
        bot.send_message(message.chat.id,
            f"💸 Недостаточно средств! Ваш баланс: *{int(piggy)} FC*",
            parse_mode="Markdown")
        return

    # ── Ответ на сообщение → PvP дуэль ──
    if message.reply_to_message and message.reply_to_message.from_user and \
            message.reply_to_message.from_user.id != user.id and \
            not message.reply_to_message.from_user.is_bot:
        rival = message.reply_to_message.from_user
        rival_row = get_user(rival.id, rival.username)
        rival_piggy = rival_row[2]
        if bet > rival_piggy:
            bot.send_message(message.chat.id,
                f"💸 У *{rival.first_name}* недостаточно средств для этой ставки!\n"
                f"Его баланс: *{int(rival_piggy)} FC*",
                parse_mode="Markdown")
            return
        room_id = f"pvp_{user.id}_{rival.id}_{int(time.time())}"
        # Снимаем ставку с вызывающего сразу
        if not is_admin(user.id):
            update_piggy(user.id, -bet)
        if message.chat.type in ("group", "supergroup"):
            record_chat_bet(message.chat.id, message.chat.title, bet)
        with dice_rooms_lock:
            dice_rooms[room_id] = {
                "type": "pvp",
                "creator_id": user.id, "creator_name": display,
                "joiner_id": rival.id, "joiner_name": rival.first_name or "Игрок",
                "bet": bet, "chat_id": message.chat.id,
                "expires": time.time() + 60
            }
        markup = types.InlineKeyboardMarkup()
        markup.add(
            types.InlineKeyboardButton("✅ Принять", callback_data=f"dice_accept_{room_id}"),
            types.InlineKeyboardButton("❌ Отклонить", callback_data=f"dice_decline_{room_id}")
        )
        rival_mention = f"[{rival.first_name}](tg://user?id={rival.id})"
        bot.send_message(message.chat.id,
            f"⚔️ {mention} вызывает {rival_mention} на дуэль!\n"
            f"💰 Ставка: *{int(bet)} FC* | 🏆 Победитель: x{DICE_PVP_MULTIPLIER}\n\n"
            f"⚠️ Ставка уже списана с баланса {mention}\n"
            f"⏳ {rival.first_name} должен принять в течение 60 сек.",
            parse_mode="Markdown", reply_markup=markup)
        # Запускаем таймер возврата если не примут
        def _pvp_expire(rid, cid, c_bet):
            time.sleep(62)
            with dice_rooms_lock:
                r = dice_rooms.pop(rid, None)
            if r:
                update_piggy(cid, c_bet)
                try:
                    bot.send_message(r["chat_id"],
                        f"⏰ Вызов истёк — ставка *{int(c_bet)} FC* возвращена.",
                        parse_mode="Markdown")
                except Exception:
                    pass
        threading.Thread(target=_pvp_expire,
            args=(room_id, user.id, bet), daemon=True).start()
        return

    # ── Создание комнаты (2-5 игроков) ──
    if not is_admin(user.id):
        update_piggy(user.id, -bet)
    if message.chat.type in ("group", "supergroup"):
        record_chat_bet(message.chat.id, message.chat.title, bet)

    room_id = f"room_{user.id}_{int(time.time())}"
    with dice_rooms_lock:
        dice_rooms[room_id] = {
            "type": "room",
            "creator_id": user.id, "creator_name": display,
            "players": [{"id": user.id, "name": display, "mention": mention}],
            "bet": bet, "chat_id": message.chat.id,
            "expires": time.time() + 300,
            "started": False
        }

    def _room_text(room):
        pl = room["players"]
        names = ", ".join(p["name"] for p in pl)
        return (
            f"🎲 *Комната кубика* — {len(pl)}/5 игроков\n"
            f"💰 Ставка: *{int(room['bet'])} FC* | 🏆 Победитель: x{DICE_ROOM_MULTIPLIER}\n\n"
            f"👥 Игроки: {names}\n\n"
            f"⏳ Ожидание игроков (5 мин.)"
        )

    def _room_markup(rid, room):
        m = types.InlineKeyboardMarkup(row_width=2)
        if len(room["players"]) < 5:
            m.add(types.InlineKeyboardButton("🎲 Войти в комнату", callback_data=f"dice_join_{rid}"))
        if len(room["players"]) >= 2:
            m.add(types.InlineKeyboardButton("▶️ Начать игру", callback_data=f"dice_start_{rid}"))
        m.add(types.InlineKeyboardButton("🗑 Удалить комнату", callback_data=f"dice_cancel_{rid}"))
        return m

    with dice_rooms_lock:
        room = dice_rooms[room_id]
    msg = bot.send_message(message.chat.id,
        _room_text(room),
        parse_mode="Markdown", reply_markup=_room_markup(room_id, room))

    with dice_rooms_lock:
        if room_id in dice_rooms:
            dice_rooms[room_id]["msg_id"] = msg.message_id

    # Автоудаление комнаты через 5 мин если не начата
    def _room_expire(rid):
        time.sleep(302)
        with dice_rooms_lock:
            r = dice_rooms.pop(rid, None)
        if r and not r.get("started"):
            # Возвращаем ставки всем игрокам
            for p in r["players"]:
                update_piggy(p["id"], r["bet"])
            try:
                bot.edit_message_text(
                    "⏰ Комната кубика закрыта — время вышло. Ставки возвращены.",
                    r["chat_id"], r["msg_id"])
            except Exception:
                pass
    threading.Thread(target=_room_expire, args=(room_id,), daemon=True).start()

def play_dice_pvp(chat_id, room_id, c_id, c_name, c_mention, j_id, j_name, j_mention, bet):
    c_msg = bot.send_dice(chat_id, emoji="🎲")
    time.sleep(4)
    c_val = c_msg.dice.value
    j_msg = bot.send_dice(chat_id, emoji="🎲")
    time.sleep(4)
    j_val = j_msg.dice.value
    win = round(bet * DICE_PVP_MULTIPLIER, 2)

    if c_val > j_val:
        update_piggy(c_id, win)
        bot.send_message(chat_id,
            f"🎲 {c_mention}: *{c_val}* | {j_mention}: *{j_val}*\n\n"
            f"🏆 {c_mention} победил! *+{int(win)} FC*",
            parse_mode="Markdown")
    elif j_val > c_val:
        update_piggy(j_id, win)
        bot.send_message(chat_id,
            f"🎲 {c_mention}: *{c_val}* | {j_mention}: *{j_val}*\n\n"
            f"🏆 {j_mention} победил! *+{int(win)} FC*",
            parse_mode="Markdown")
    else:
        update_piggy(c_id, bet)
        update_piggy(j_id, bet)
        bot.send_message(chat_id,
            f"🎲 {c_mention}: *{c_val}* | {j_mention}: *{j_val}*\n\n"
            f"🤝 Ничья! Ставки возвращены.",
            parse_mode="Markdown")
    with dice_rooms_lock:
        dice_rooms.pop(room_id, None)


def play_dice_room(chat_id, room_id, players, bet):
    """Разыгрываем комнату: каждый бросает кубик, победитель берёт всё x4.75."""
    results = []
    for p in players:
        msg = bot.send_dice(chat_id, emoji="🎲")
        time.sleep(4)
        results.append((p["id"], p["mention"], msg.dice.value))

    # Определяем победителя (максимум; при ничье — возврат)
    max_val = max(v for _, _, v in results)
    winners = [(pid, pm) for pid, pm, v in results if v == max_val]

    lines = ["🎲 *Результаты комнаты:*\n"]
    for pid, pm, v in results:
        lines.append(f"{pm}: *{v}*")

    total_pool = bet * len(players)
    win = round(bet * DICE_ROOM_MULTIPLIER, 2)

    if len(winners) == 1:
        w_id, w_mention = winners[0]
        update_piggy(w_id, win)
        lines.append(f"\n🏆 {w_mention} победил!\n💰 Выигрыш: *{int(win)} FC* (x{DICE_ROOM_MULTIPLIER})")
    else:
        # Ничья — возвращаем ставки
        for p in players:
            update_piggy(p["id"], bet)
        mentions = " и ".join(m for _, m in winners)
        lines.append(f"\n🤝 Ничья между {mentions}! Ставки возвращены.")

    bot.send_message(chat_id, "\n".join(lines), parse_mode="Markdown")
    with dice_rooms_lock:
        dice_rooms.pop(room_id, None)


def _room_text_from(room):
    pl = room["players"]
    names = ", ".join(p["name"] for p in pl)
    return (
        f"🎲 *Комната кубика* — {len(pl)}/5 игроков\n"
        f"💰 Ставка: *{int(room['bet'])} FC* | 🏆 Победитель: x{DICE_ROOM_MULTIPLIER}\n\n"
        f"👥 Игроки: {names}\n\n"
        f"⏳ Ожидание игроков (5 мин.)"
    )


def _room_markup_from(rid, room):
    m = types.InlineKeyboardMarkup(row_width=2)
    if len(room["players"]) < 5:
        m.add(types.InlineKeyboardButton("🎲 Войти в комнату", callback_data=f"dice_join_{rid}"))
    if len(room["players"]) >= 2:
        m.add(types.InlineKeyboardButton("▶️ Начать игру", callback_data=f"dice_start_{rid}"))
    m.add(types.InlineKeyboardButton("🗑 Удалить комнату", callback_data=f"dice_cancel_{rid}"))
    return m

@bot.callback_query_handler(func=lambda c: c.data.startswith("dice_join_"))
def cb_dice_join(call):
    room_id = call.data[len("dice_join_"):]
    joiner = call.from_user
    with dice_rooms_lock:
        room = dice_rooms.get(room_id)
    if not room:
        bot.answer_callback_query(call.id, "❌ Комната уже закрыта!", show_alert=True)
        return
    if room.get("type") != "room":
        bot.answer_callback_query(call.id, "❌ Некорректная комната!", show_alert=True)
        return
    if joiner.id == room["creator_id"]:
        bot.answer_callback_query(call.id, "Ты уже в комнате!", show_alert=True)
        return
    # Проверяем, не вошёл ли уже
    with dice_rooms_lock:
        already = any(p["id"] == joiner.id for p in room["players"])
    if already:
        bot.answer_callback_query(call.id, "Ты уже в комнате!", show_alert=True)
        return
    if time.time() > room["expires"]:
        bot.answer_callback_query(call.id, "⏰ Время вышло!", show_alert=True)
        with dice_rooms_lock:
            dice_rooms.pop(room_id, None)
        return
    bet = room["bet"]
    joiner_row = get_user(joiner.id, joiner.username)
    actual_piggy = joiner_row[2]
    if actual_piggy < bet:
        bot.answer_callback_query(call.id, f"💸 Нужно {int(bet)} FC для входа", show_alert=True)
        return

    j_mention = user_mention(joiner)
    if not is_admin(joiner.id):
        update_piggy(joiner.id, -bet)
    if room["chat_id"] and isinstance(room["chat_id"], int) and room["chat_id"] < 0:
        record_chat_bet(room["chat_id"], "", bet)

    with dice_rooms_lock:
        if room_id not in dice_rooms:
            bot.answer_callback_query(call.id, "❌ Комната закрыта!", show_alert=True)
            return
        dice_rooms[room_id]["players"].append({
            "id": joiner.id,
            "name": joiner.first_name or "Игрок",
            "mention": j_mention
        })
        room = dice_rooms[room_id]

    bot.answer_callback_query(call.id, f"✅ Ты вошёл в комнату! Ставка {int(bet)} FC списана.")
    # Обновляем сообщение комнаты
    try:
        bot.edit_message_text(
            _room_text_from(room),
            room["chat_id"], room["msg_id"],
            parse_mode="Markdown",
            reply_markup=_room_markup_from(room_id, room)
        )
    except Exception:
        pass

@bot.callback_query_handler(func=lambda c: c.data.startswith("dice_accept_"))
def cb_dice_accept(call):
    room_id = call.data[len("dice_accept_"):]
    with dice_rooms_lock:
        room = dice_rooms.get(room_id)
    if not room:
        bot.answer_callback_query(call.id, "❌ Вызов неактуален!", show_alert=True)
        return
    if call.from_user.id != room["joiner_id"]:
        bot.answer_callback_query(call.id, "Это не ваш вызов!", show_alert=True)
        return
    if time.time() > room["expires"]:
        bot.answer_callback_query(call.id, "⏰ Время вышло!", show_alert=True)
        # ставка уже списана с создателя, возвращаем
        update_piggy(room["creator_id"], room["bet"])
        with dice_rooms_lock:
            dice_rooms.pop(room_id, None)
        return
    joiner = call.from_user
    joiner_row = get_user(joiner.id, joiner.username)
    bet = room["bet"]
    actual_piggy = joiner_row[2]
    if actual_piggy < bet:
        bot.answer_callback_query(call.id, f"💸 Нужно {int(bet)} FC", show_alert=True)
        return
    with dice_rooms_lock:
        dice_rooms.pop(room_id, None)
    bot.answer_callback_query(call.id)
    if not is_admin(joiner.id):
        update_piggy(joiner.id, -bet)
    # Ставка создателя уже была списана при отправке вызова

    c_mention = f"[{room['creator_name']}](tg://user?id={room['creator_id']})"
    j_mention = user_mention(joiner)

    try:
        bot.edit_message_reply_markup(room["chat_id"],
            call.message.message_id, reply_markup=None)
    except Exception:
        pass

    threading.Thread(target=play_dice_pvp,
        args=(room["chat_id"], room_id,
              room["creator_id"], room["creator_name"], c_mention,
              joiner.id, joiner.first_name or "Игрок", j_mention, bet),
        daemon=True).start()


@bot.callback_query_handler(func=lambda c: c.data.startswith("dice_start_"))
def cb_dice_start(call):
    room_id = call.data[len("dice_start_"):]
    with dice_rooms_lock:
        room = dice_rooms.get(room_id)
    if not room:
        bot.answer_callback_query(call.id, "❌ Комната не найдена!", show_alert=True)
        return
    if call.from_user.id != room["creator_id"]:
        bot.answer_callback_query(call.id, "Начать может только создатель комнаты!", show_alert=True)
        return
    if len(room["players"]) < 2:
        bot.answer_callback_query(call.id, "Нужно минимум 2 игрока!", show_alert=True)
        return
    if room.get("started"):
        bot.answer_callback_query(call.id, "Игра уже началась!", show_alert=True)
        return

    with dice_rooms_lock:
        if room_id in dice_rooms:
            dice_rooms[room_id]["started"] = True
            room = dice_rooms[room_id]

    bot.answer_callback_query(call.id)
    try:
        bot.edit_message_text(
            f"🎲 *Игра началась!* {len(room['players'])} игроков\n"
            f"💰 Ставка: *{int(room['bet'])} FC* | 🏆 Победитель: x{DICE_ROOM_MULTIPLIER}\n\n"
            f"👥 {', '.join(p['name'] for p in room['players'])}\n\n"
            f"🎲 Бросаем кубики...",
            room["chat_id"], room["msg_id"],
            parse_mode="Markdown"
        )
    except Exception:
        pass

    players = room["players"][:]
    threading.Thread(target=play_dice_room,
        args=(room["chat_id"], room_id, players, room["bet"]),
        daemon=True).start()


@bot.callback_query_handler(func=lambda c: c.data.startswith("dice_cancel_"))
def cb_dice_cancel(call):
    room_id = call.data[len("dice_cancel_"):]
    with dice_rooms_lock:
        room = dice_rooms.get(room_id)
    if not room:
        bot.answer_callback_query(call.id, "❌ Комната не найдена!", show_alert=True)
        return
    if call.from_user.id != room["creator_id"]:
        bot.answer_callback_query(call.id, "Удалить может только создатель комнаты!", show_alert=True)
        return
    if room.get("started"):
        bot.answer_callback_query(call.id, "Игра уже началась — нельзя удалить!", show_alert=True)
        return

    with dice_rooms_lock:
        dice_rooms.pop(room_id, None)

    # Возвращаем ставки всем игрокам
    for p in room["players"]:
        update_piggy(p["id"], room["bet"])

    bot.answer_callback_query(call.id, "✅ Комната удалена, ставки возвращены.")
    try:
        names = ", ".join(p["name"] for p in room["players"])
        bot.edit_message_text(
            f"🗑 Комната удалена создателем.\n"
            f"💰 Ставки по *{int(room['bet'])} FC* возвращены: {names}",
            room["chat_id"], room["msg_id"],
            parse_mode="Markdown"
        )
    except Exception:
        pass

@bot.callback_query_handler(func=lambda c: c.data.startswith("dice_decline_"))
def cb_dice_decline(call):
    room_id = call.data[len("dice_decline_"):]
    with dice_rooms_lock:
        room = dice_rooms.pop(room_id, None)
    if room:
        if call.from_user.id == room.get("joiner_id") or call.from_user.id == room.get("creator_id"):
            # Возвращаем ставку создателю (она была списана при создании вызова)
            update_piggy(room["creator_id"], room["bet"])
            bot.answer_callback_query(call.id, "Вызов отклонён. Ставка возвращена.")
            try:
                bot.edit_message_text(
                    f"❌ Вызов отклонён.\n💰 Ставка *{int(room['bet'])} FC* возвращена.",
                    call.message.chat.id, call.message.message_id,
                    parse_mode="Markdown")
            except Exception:
                pass
        else:
            bot.answer_callback_query(call.id, "Это не ваш вызов!", show_alert=True)
    else:
        bot.answer_callback_query(call.id, "Вызов уже неактуален.")

# ─── Админ команды ────────────────────────────────────────────────────────────

def _broadcast_cheque(cheque_id, label, total_acts):
    """Рассылаем чек во все известные группы + в ЛС всем админам."""
    chats = get_all_chats()
    markup = types.InlineKeyboardMarkup()
    markup.add(types.InlineKeyboardButton(
        f"🎁 Получить {label}",
        callback_data=f"get_cheque_{cheque_id}"
    ))
    text = (
        f"🎉 *Успейте получить {label}!*\n"
        f"🎁 Осталось {total_acts}/{total_acts} активаций"
    )
    sent = 0
    for chat_id, chat_title in chats:
        try:
            msg = bot.send_message(chat_id, text, parse_mode="Markdown", reply_markup=markup)
            sent += 1
            # Сохраняем message_id для последующего обновления счётчика
            supabase_upsert("cheque_messages", {
                "cheque_id": cheque_id,
                "chat_id": str(chat_id),
                "message_id": msg.message_id
            })
        except Exception as e:
            pass
    if sent == 0:
        try:
            bot.send_message(MAIN_CHAT_ID, text, parse_mode="Markdown", reply_markup=markup)
        except Exception as e:
            pass
    admin_text = (
        f"🛠 *[АДМИН] Создан чек:*\n\n"
        f"🎁 {label}\n"
        f"🆔 ID: `{cheque_id}`\n"
        f"📤 Разослан в {sent} чат(ов)"
    )
    for admin_id in ADMIN_IDS:
        try:
            bot.send_message(admin_id, admin_text, parse_mode="Markdown", reply_markup=markup)
        except Exception as e:
            pass
        pass

def _broadcast_cheque_update(cheque_id, label, remaining, total_acts, exhausted=False):
    """Обновляет счётчик активаций чека во всех чатах где было разослано сообщение."""
    chats = get_all_chats()
    new_text = (
        f"🎉 *Успейте получить {label}!*\n"
        f"🎁 Осталось {remaining}/{total_acts} активаций"
    )
    markup = None
    if not exhausted:
        markup = types.InlineKeyboardMarkup()
        markup.add(types.InlineKeyboardButton(
            f"🎁 Получить {label}",
            callback_data=f"get_cheque_{cheque_id}"
        ))
    for chat_id, _ in chats:
        try:
            # Ищем сообщение с этим чеком в чате (через inline кнопку)
            # Обновляем через edit если сообщение недавнее — best effort
            pass
        except Exception:
            pass


@bot.callback_query_handler(func=lambda c: c.data.startswith("get_cheque_"))
def cb_get_cheque(call):
    cheque_id = call.data[len("get_cheque_"):]
    user = call.from_user
    get_user(user.id, user.username)
    result = claim_cheque(cheque_id, user.id)

    if result == "not_found":
        bot.answer_callback_query(call.id, "❌ Чек не найден.", show_alert=True)
    elif result == "expired":
        bot.answer_callback_query(call.id, "❌ Чек истёк.", show_alert=True)
    elif result == "exhausted":
        bot.answer_callback_query(call.id, "❌ Все активации израсходованы.", show_alert=True)
    elif result == "already_claimed":
        bot.answer_callback_query(call.id, "⚠️ Вы уже получили этот бонус.", show_alert=True)
    else:
        ctype, amount, total_acts, used = result
        remaining = total_acts - used
        exhausted = (remaining <= 0)
        if ctype == "spins":
            label = f"{int(amount)} FREE SPINS"
            bot.answer_callback_query(
                call.id,
                f"✅ Бонус активирован!\n\n"
                f"🎁 Вы получили {int(amount)} FREE SPINS!\n"
                f"Перейдите в бот чтобы сыграть.",
                show_alert=True
            )
        else:
            label = f"бонус {int(amount)} FC"
            bot.answer_callback_query(
                call.id,
                f"✅ Бонус активирован!\n\n"
                f"🎁 Вы получили {int(amount)} FC на копилку!\n"
                f"Осталось активаций: {remaining}/{total_acts}",
                show_alert=True
            )

        import re

        def make_new_markup():
            if exhausted:
                return None
            m = types.InlineKeyboardMarkup()
            m.add(types.InlineKeyboardButton(
                f"🎁 Получить {label}",
                callback_data=f"get_cheque_{cheque_id}"
            ))
            return m

        updated_text = (
            f"🎉 *Успейте получить {label}!*\n"
            f"🎁 Осталось {remaining}/{total_acts} активаций"
        )

        # Обновляем счётчик в текущем сообщении (чат откуда нажали)
        try:
            orig_text = call.message.text or ""
            new_text = re.sub(
                r"Осталось \d+/\d+ активаций",
                f"Осталось {remaining}/{total_acts} активаций",
                orig_text
            )
            if new_text != orig_text or exhausted:
                bot.edit_message_text(
                    new_text if new_text != orig_text else updated_text,
                    call.message.chat.id,
                    call.message.message_id,
                    parse_mode="Markdown",
                    reply_markup=make_new_markup()
                )
        except Exception:
            pass

        # Обновляем счётчик во всех остальных чатах
        def update_all_chats():
            chats = get_all_chats()
            for chat_id, _ in chats:
                if chat_id == call.message.chat.id:
                    continue  # уже обновили выше
                try:
                    rows = _sb_get("cheque_messages", {
                        "cheque_id": f"eq.{cheque_id}",
                        "chat_id": f"eq.{str(chat_id)}",
                        "select": "message_id"
                    })
                    if rows:
                        msg_id = rows[0]["message_id"]
                        bot.edit_message_text(
                            updated_text,
                            chat_id,
                            msg_id,
                            parse_mode="Markdown",
                            reply_markup=make_new_markup()
                        )
                except Exception:
                    pass

        threading.Thread(target=update_all_chats, daemon=True).start()

@bot.message_handler(commands=["Free", "free"])
def cmd_free(message):
    if not is_admin(message.from_user.id):
        bot.send_message(message.chat.id, "❌ Нет прав.")
        return
    parts = message.text.strip().split()
    if len(parts) < 3:
        bot.send_message(message.chat.id,
            "❓ Формат: `/Free [спины] [активации]`\nПример: `/Free 10 100`",
            parse_mode="Markdown")
        return
    try:
        spins = int(parts[1]); acts = int(parts[2])
        assert spins > 0 and acts > 0
    except Exception:
        bot.send_message(message.chat.id, "❌ Укажите положительные числа.")
        return

    cid = create_cheque(message.from_user.id, "spins", spins, acts)
    deactivate_old_cheques("spins", keep_id=cid)
    bot_info = bot.get_me()
    link = f"https://t.me/{bot_info.username}?start=cheque_{cid}"

    markup = types.InlineKeyboardMarkup()
    markup.add(types.InlineKeyboardButton(f"🎁 Получить {spins} FREE SPINS", url=link))
    bot.send_message(message.chat.id,
        f"🎉 *Успейте получить {spins} FREE SPINS!*\n"
        f"🎁 Осталось {acts}/{acts} активаций",
        parse_mode="Markdown", reply_markup=markup)

    # Отправляем в основной чат
    _broadcast_cheque(cid, f"{spins} FREE SPINS", acts)

@bot.message_handler(commands=["Coin", "coin"])
def cmd_coin(message):
    if not is_admin(message.from_user.id):
        bot.send_message(message.chat.id, "❌ Нет прав.")
        return
    parts = message.text.strip().split()
    if len(parts) < 3:
        bot.send_message(message.chat.id,
            "❓ Формат: `/Coin [сумма] [активации]`\nПример: `/Coin 1000 50`",
            parse_mode="Markdown")
        return
    try:
        amount = float(parts[1]); acts = int(parts[2])
        assert amount > 0 and acts > 0
    except Exception:
        bot.send_message(message.chat.id, "❌ Укажите положительные числа.")
        return

    cid = create_cheque(message.from_user.id, "coins", amount, acts)
    deactivate_old_cheques("coins", keep_id=cid)
    bot_info = bot.get_me()
    link = f"https://t.me/{bot_info.username}?start=cheque_{cid}"

    markup = types.InlineKeyboardMarkup()
    markup.add(types.InlineKeyboardButton(f"🎁 Получить бонус {int(amount)} FC", url=link))
    bot.send_message(message.chat.id,
        f"🎉 *Успейте получить бонус {int(amount)} FC!*\n"
        f"🎁 Осталось {acts}/{acts} активаций",
        parse_mode="Markdown", reply_markup=markup)

    # Отправляем в основной чат
    _broadcast_cheque(cid, f"бонус {int(amount)} FC", acts)

# Команда дать монеты конкретному игроку
@bot.message_handler(commands=["give"])
def cmd_give(message):
    if not is_admin(message.from_user.id):
        return
    parts = message.text.strip().split()
    if len(parts) < 3:
        bot.send_message(message.chat.id,
            "❓ Формат: `/give [user_id] [сумма]`", parse_mode="Markdown")
        return
    try:
        target_id = int(parts[1])
        amount = float(parts[2])
        assert amount > 0
    except Exception:
        bot.send_message(message.chat.id, "❌ Неверные параметры.")
        return
    get_user(target_id)
    update_piggy(target_id, amount)
    giver_name = message.from_user.first_name or "Админ"
    giver_mention = user_mention(message.from_user)

    # Уведомление в чат
    target_mention = f"[пользователь](tg://user?id={target_id})"
    bot.send_message(message.chat.id,
        f"✅ {giver_mention} дал *{int(amount)} FC* на баланс копилки {target_mention}!",
        parse_mode="Markdown")
    try:
        bot.send_message(target_id,
            f"✅ *{giver_name}* дал вам *{int(amount)} FC* на баланс копилки!",
            parse_mode="Markdown")
    except Exception:
        pass

# ─── Fox API: реальный перевод ФК пользователю ────────────────────────────────

def fox_transfer(user_id, amount):
    """
    Реальный перевод ФК с баланса сервиса на баланс пользователя через Fox API.
    Возвращает (True, unique_id) при успехе или (False, error_text) при ошибке.
    """
    try:
        r = requests.post(
            f"{API_BASE}/service/transfer",
            json={"access_key": ACCESS_KEY, "user_id": user_id, "sum": int(amount)},
            timeout=15
        )
        data = r.json()
        if data.get("status") == "ok":
            uid = data.get("data", {}).get("unique_id", "—")
            return True, uid
        else:
            return False, str(data)
    except Exception as e:
        return False, str(e)

# ─── Состояния для ввода данных в админ-панели ────────────────────────────────

admin_states = {}   # {user_id: {"action": str, ...}}

def admin_markup():
    """Главная клавиатура админ-панели."""
    markup = types.InlineKeyboardMarkup(row_width=2)
    markup.add(
        types.InlineKeyboardButton("💸 Вывести ФК игроку", callback_data="adm_transfer"),
        types.InlineKeyboardButton("🎁 Дать монеты (копилка)", callback_data="adm_give"),
    )
    markup.add(
        types.InlineKeyboardButton("🎰 Создать чек монеты", callback_data="adm_coin"),
        types.InlineKeyboardButton("🎮 Создать чек спины", callback_data="adm_free"),
    )
    markup.add(
        types.InlineKeyboardButton("💀 Забрать коины", callback_data="adm_take"),
        types.InlineKeyboardButton("🔇 Забрать без уведомления", callback_data="adm_take_silent"),
    )
    markup.add(
        types.InlineKeyboardButton("🗂 Активные чеки", callback_data="adm_cheques"),
        types.InlineKeyboardButton("📊 Статистика сервиса", callback_data="adm_stat"),
    )
    markup.add(
        types.InlineKeyboardButton("📋 История переводов", callback_data="adm_history"),
        types.InlineKeyboardButton("❌ Закрыть", callback_data="adm_close"),
    )
    return markup


# ─── Рассылка произвольных сообщений ─────────────────────────────────────────

# ─── /admin ───────────────────────────────────────────────────────────────────

@bot.message_handler(commands=["admin"])
def cmd_admin(message):
    if not is_admin(message.from_user.id):
        bot.send_message(message.chat.id, "❌ Нет прав.")
        return
    bot.send_message(
        message.chat.id,
        "🛠 *Админ-панель*\n\nВыберите действие:",
        parse_mode="Markdown",
        reply_markup=admin_markup()
    )

# ─── Callback: главные кнопки админ-панели ────────────────────────────────────

@bot.callback_query_handler(func=lambda c: c.data == "adm_close")
def adm_close(call):
    if not is_admin(call.from_user.id):
        bot.answer_callback_query(call.id, "❌ Нет прав.")
        return
    bot.answer_callback_query(call.id)
    try:
        bot.delete_message(call.message.chat.id, call.message.message_id)
    except Exception:
        pass

@bot.callback_query_handler(func=lambda c: c.data == "adm_stat")
def adm_stat(call):
    if not is_admin(call.from_user.id):
        bot.answer_callback_query(call.id, "❌ Нет прав.")
        return
    bot.answer_callback_query(call.id)
    try:
        r = requests.get(f"{API_BASE}/service/info/{ACCESS_KEY}", timeout=10)
        data = r.json()
        if data.get("status") == "ok":
            d = data["data"]
            text = (
                f"📊 *Статистика сервиса*\n\n"
                f"🏷 Название: *{d.get('name', '—')}*\n"
                f"💰 Баланс: *{d.get('balance', 0)} FC*\n"
                f"⏳ В холде: *{d.get('in_hold', 0)} FC*\n"
                f"🔧 Техработы: *{'Да' if d.get('maintenance') else 'Нет'}*\n"
                f"🆔 Service ID: `{d.get('service_id', '—')}`"
            )
        else:
            text = f"❌ Ошибка API: {data}"
    except Exception as e:
        text = f"❌ Ошибка запроса: {e}"

    back = types.InlineKeyboardMarkup()
    back.add(types.InlineKeyboardButton("◀️ Назад", callback_data="adm_back"))
    bot.edit_message_text(text, call.message.chat.id, call.message.message_id,
                          parse_mode="Markdown", reply_markup=back)

@bot.callback_query_handler(func=lambda c: c.data == "adm_history")
def adm_history(call):
    if not is_admin(call.from_user.id):
        bot.answer_callback_query(call.id, "❌ Нет прав.")
        return
    bot.answer_callback_query(call.id)
    try:
        r = requests.get(f"{API_BASE}/service/history/{ACCESS_KEY}",
                         params={"limit": 10}, timeout=10)
        data = r.json()
        if data.get("status") == "ok":
            rows = data.get("data", [])
            if not rows:
                text = "📋 *История переводов*\n\nПереводов нет."
            else:
                lines = ["📋 *Последние 10 переводов:*\n"]
                for t in rows:
                    side = "➡️ в сервис" if t.get("side") == "to_service" else "⬅️ из сервиса"
                    lines.append(
                        f"{side} | 👤 `{t.get('user_id')}` | 💰 *{t.get('sum')} FC*\n"
                        f"  🕐 {t.get('created_at', '')[:16]}"
                    )
                text = "\n".join(lines)
        else:
            text = f"❌ Ошибка API: {data}"
    except Exception as e:
        text = f"❌ Ошибка запроса: {e}"

    back = types.InlineKeyboardMarkup()
    back.add(types.InlineKeyboardButton("◀️ Назад", callback_data="adm_back"))
    bot.edit_message_text(text, call.message.chat.id, call.message.message_id,
                          parse_mode="Markdown", reply_markup=back)

@bot.callback_query_handler(func=lambda c: c.data == "adm_back")
def adm_back(call):
    if not is_admin(call.from_user.id):
        bot.answer_callback_query(call.id, "❌ Нет прав.")
        return
    bot.answer_callback_query(call.id)
    bot.edit_message_text(
        "🛠 *Админ-панель*\n\nВыберите действие:",
        call.message.chat.id, call.message.message_id,
        parse_mode="Markdown", reply_markup=admin_markup()
    )

# ─── Callback: запрос ввода данных ────────────────────────────────────────────

@bot.callback_query_handler(func=lambda c: c.data == "adm_transfer")
def adm_transfer_start(call):
    if not is_admin(call.from_user.id):
        bot.answer_callback_query(call.id, "❌ Нет прав.")
        return
    bot.answer_callback_query(call.id)
    admin_states[call.from_user.id] = {"action": "transfer_uid"}
    msg = bot.send_message(
        call.message.chat.id,
        "💸 *Реальный вывод ФК игроку*\n\n"
        "Введите *Telegram user\\_id* игрока:\n"
        "_(или /cancel для отмены)_",
        parse_mode="Markdown"
    )
    admin_states[call.from_user.id]["prompt_id"] = msg.message_id

@bot.callback_query_handler(func=lambda c: c.data == "adm_give")
def adm_give_start(call):
    if not is_admin(call.from_user.id):
        bot.answer_callback_query(call.id, "❌ Нет прав.")
        return
    bot.answer_callback_query(call.id)
    admin_states[call.from_user.id] = {"action": "give_uid"}
    bot.send_message(
        call.message.chat.id,
        "🎁 *Дать монеты в копилку*\n\n"
        "Введите *Telegram user\\_id* игрока:\n"
        "_(или /cancel для отмены)_",
        parse_mode="Markdown"
    )

@bot.callback_query_handler(func=lambda c: c.data == "adm_coin")
def adm_coin_start(call):
    if not is_admin(call.from_user.id):
        bot.answer_callback_query(call.id, "❌ Нет прав.")
        return
    bot.answer_callback_query(call.id)
    admin_states[call.from_user.id] = {"action": "coin_amount"}
    bot.send_message(
        call.message.chat.id,
        "🎰 *Создать чек монеты*\n\n"
        "Введите: *сумма активации* (пример: `1000 50`)\n"
        "_(сумма и количество активаций через пробел)_\n"
        "_(или /cancel для отмены)_",
        parse_mode="Markdown"
    )

@bot.callback_query_handler(func=lambda c: c.data == "adm_free")
def adm_free_start(call):
    if not is_admin(call.from_user.id):
        bot.answer_callback_query(call.id, "❌ Нет прав.")
        return
    bot.answer_callback_query(call.id)
    admin_states[call.from_user.id] = {"action": "free_amount"}
    bot.send_message(
        call.message.chat.id,
        "🎮 *Создать чек спины*\n\n"
        "Введите: *спины активации* (пример: `10 100`)\n"
        "_(количество спинов и число активаций через пробел)_\n"
        "_(или /cancel для отмены)_",
        parse_mode="Markdown"
    )

@bot.callback_query_handler(func=lambda c: c.data == "adm_take")
def adm_take_start(call):
    if not is_admin(call.from_user.id):
        bot.answer_callback_query(call.id, "❌ Нет прав.")
        return
    bot.answer_callback_query(call.id)
    admin_states[call.from_user.id] = {"action": "take_uid"}
    bot.send_message(
        call.message.chat.id,
        "💀 *Забрать коины из копилки*\n\n"
        "Введите *Telegram user\\_id* игрока:\n"
        "_(или /cancel для отмены)_",
        parse_mode="Markdown"
    )

@bot.callback_query_handler(func=lambda c: c.data == "adm_take_silent")
def adm_take_silent_start(call):
    if not is_admin(call.from_user.id):
        bot.answer_callback_query(call.id, "❌ Нет прав.")
        return
    bot.answer_callback_query(call.id)
    admin_states[call.from_user.id] = {"action": "take_silent_uid"}
    bot.send_message(
        call.message.chat.id,
        "🔇 *Забрать коины без уведомления*\n\n"
        "Введите *Telegram user\\_id* игрока:\n"
        "_(или /cancel для отмены)_",
        parse_mode="Markdown"
    )

@bot.callback_query_handler(func=lambda c: c.data == "adm_cheques")
def adm_cheques_list(call):
    if not is_admin(call.from_user.id):
        bot.answer_callback_query(call.id, "❌ Нет прав.")
        return
    bot.answer_callback_query(call.id)
    rows = get_active_cheques()
    if not rows:
        back = types.InlineKeyboardMarkup()
        back.add(types.InlineKeyboardButton("◀️ Назад", callback_data="adm_back"))
        bot.edit_message_text(
            "🗂 *Активные чеки*\n\nНет активных чеков.",
            call.message.chat.id, call.message.message_id,
            parse_mode="Markdown", reply_markup=back
        )
        return

    markup = types.InlineKeyboardMarkup(row_width=1)
    lines = ["🗂 *Активные чеки:*\n"]
    for cheque_id, ctype, amount, activations, used in rows:
        remaining = activations - used
        label = f"{'🎮 Спины' if ctype == 'spins' else '🎰 Монеты'} {int(amount)} × {remaining}/{activations}"
        lines.append(f"`{cheque_id}` — {label}")
        markup.add(types.InlineKeyboardButton(
            f"🗑 {cheque_id} ({label})",
            callback_data=f"adm_del_cheque_{cheque_id}"
        ))
    markup.add(
        types.InlineKeyboardButton("🗑 Удалить ВСЕ активные", callback_data="adm_del_all_cheques"),
        types.InlineKeyboardButton("◀️ Назад", callback_data="adm_back")
    )
    bot.edit_message_text(
        "\n".join(lines),
        call.message.chat.id, call.message.message_id,
        parse_mode="Markdown", reply_markup=markup
    )

@bot.callback_query_handler(func=lambda c: c.data.startswith("adm_del_cheque_"))
def adm_del_cheque(call):
    if not is_admin(call.from_user.id):
        bot.answer_callback_query(call.id, "❌ Нет прав.")
        return
    cheque_id = call.data[len("adm_del_cheque_"):]
    _sb_patch("cheques", {"cheque_id": f"eq.{cheque_id}"}, {"active": False})
    bot.answer_callback_query(call.id, f"✅ Чек {cheque_id} деактивирован.", show_alert=True)
    # Обновляем список
    adm_cheques_list(call)

@bot.callback_query_handler(func=lambda c: c.data == "adm_del_all_cheques")
def adm_del_all_cheques(call):
    if not is_admin(call.from_user.id):
        bot.answer_callback_query(call.id, "❌ Нет прав.")
        return
    rows_all = _sb_get("cheques", {"active": "eq.true", "select": "cheque_id"}) or []
    for row in rows_all:
        _sb_patch("cheques", {"cheque_id": f"eq.{row['cheque_id']}"}, {"active": False})
    bot.answer_callback_query(call.id, "✅ Все активные чеки деактивированы.", show_alert=True)
    back = types.InlineKeyboardMarkup()
    back.add(types.InlineKeyboardButton("◀️ Назад", callback_data="adm_back"))
    try:
        bot.edit_message_text(
            "🗂 *Активные чеки*\n\nВсе чеки деактивированы.",
            call.message.chat.id, call.message.message_id,
            parse_mode="Markdown", reply_markup=back
        )
    except Exception:
        pass

# ─── Обработка ввода текста для admin_states ──────────────────────────────────

@bot.message_handler(commands=["cancel"])
def cmd_cancel(message):
    if message.from_user.id in admin_states:
        del admin_states[message.from_user.id]
        bot.send_message(message.chat.id, "✅ Отменено.")

@bot.message_handler(func=lambda m: m.from_user.id in admin_states and m.text and not m.text.startswith("/"))
def adm_state_input(message):
    uid = message.from_user.id
    if not is_admin(uid):
        return
    state = admin_states.get(uid)
    if not state:
        return
    action = state.get("action")
    text = message.text.strip()

    # ── TRANSFER: шаг 1 — получаем user_id ──
    if action == "transfer_uid":
        try:
            target_id = int(text)
        except ValueError:
            bot.send_message(message.chat.id, "❌ Введите числовой user_id.")
            return
        admin_states[uid] = {"action": "transfer_amount", "target_id": target_id}
        bot.send_message(
            message.chat.id,
            f"💸 Игрок: `{target_id}`\n\nВведите *сумму* для вывода (в ФК):",
            parse_mode="Markdown"
        )

    # ── TRANSFER: шаг 2 — получаем сумму и делаем перевод ──
    elif action == "transfer_amount":
        try:
            amount = float(text)
            assert amount > 0
        except Exception:
            bot.send_message(message.chat.id, "❌ Введите положительное число.")
            return
        target_id = state["target_id"]
        del admin_states[uid]

        bot.send_message(message.chat.id, f"⏳ Отправляю *{int(amount)} ФК* игроку `{target_id}`...",
                         parse_mode="Markdown")

        ok, result = fox_transfer(target_id, amount)
        if ok:
            bot.send_message(
                message.chat.id,
                f"✅ *Перевод выполнен!*\n\n"
                f"👤 Игрок: `{target_id}`\n"
                f"💰 Сумма: *{int(amount)} ФК*\n"
                f"🆔 ID транзакции: `{result}`",
                parse_mode="Markdown"
            )
            # Уведомляем игрока
            try:
                bot.send_message(
                    target_id,
                    f"✅ *Администратор перевёл вам {int(amount)} ФК!*\n\n"
                    f"Монеты уже на вашем балансе в FoxCoin.",
                    parse_mode="Markdown"
                )
            except Exception:
                pass
        else:
            bot.send_message(
                message.chat.id,
                f"❌ *Ошибка перевода!*\n\n`{result}`",
                parse_mode="Markdown"
            )

    # ── GIVE: шаг 1 — user_id ──
    elif action == "give_uid":
        try:
            target_id = int(text)
        except ValueError:
            bot.send_message(message.chat.id, "❌ Введите числовой user_id.")
            return
        admin_states[uid] = {"action": "give_amount", "target_id": target_id}
        bot.send_message(
            message.chat.id,
            f"🎁 Игрок: `{target_id}`\n\nВведите *сумму* монет для копилки:",
            parse_mode="Markdown"
        )

    # ── GIVE: шаг 2 — сумма ──
    elif action == "give_amount":
        try:
            amount = float(text)
            assert amount > 0
        except Exception:
            bot.send_message(message.chat.id, "❌ Введите положительное число.")
            return
        target_id = state["target_id"]
        del admin_states[uid]
        get_user(target_id)
        update_piggy(target_id, amount)
        bot.send_message(
            message.chat.id,
            f"✅ *Дано {int(amount)} FC* в копилку игрока `{target_id}`!",
            parse_mode="Markdown"
        )
        try:
            bot.send_message(target_id,
                f"✅ Администратор дал вам *{int(amount)} FC* на баланс копилки!",
                parse_mode="Markdown")
        except Exception:
            pass

    # ── COIN чек ──
    elif action == "coin_amount":
        parts = text.split()
        try:
            amount = float(parts[0]); acts = int(parts[1])
            assert amount > 0 and acts > 0
        except Exception:
            bot.send_message(message.chat.id,
                "❌ Неверный формат. Пример: `1000 50`", parse_mode="Markdown")
            return
        del admin_states[uid]
        cid = create_cheque(uid, "coins", amount, acts)
        deactivate_old_cheques("coins", keep_id=cid)
        bot_info = bot.get_me()
        link = f"https://t.me/{bot_info.username}?start=cheque_{cid}"
        markup = types.InlineKeyboardMarkup()
        markup.add(types.InlineKeyboardButton(f"🎁 Получить бонус {int(amount)} FC", url=link))
        bot.send_message(message.chat.id,
            f"✅ Чек создан! Старые чеки монет деактивированы.\n\n"
            f"🎉 *Успейте получить бонус {int(amount)} FC!*\n"
            f"🎁 Осталось {acts}/{acts} активаций",
            parse_mode="Markdown", reply_markup=markup)
        _broadcast_cheque(cid, f"бонус {int(amount)} FC", acts)

    # ── FREE SPIN чек ──
    elif action == "free_amount":
        parts = text.split()
        try:
            spins = int(parts[0]); acts = int(parts[1])
            assert spins > 0 and acts > 0
        except Exception:
            bot.send_message(message.chat.id,
                "❌ Неверный формат. Пример: `10 100`", parse_mode="Markdown")
            return
        del admin_states[uid]
        cid = create_cheque(uid, "spins", spins, acts)
        deactivate_old_cheques("spins", keep_id=cid)
        bot_info = bot.get_me()
        link = f"https://t.me/{bot_info.username}?start=cheque_{cid}"
        markup = types.InlineKeyboardMarkup()
        markup.add(types.InlineKeyboardButton(f"🎁 Получить {spins} FREE SPINS", url=link))
        bot.send_message(message.chat.id,
            f"✅ Чек создан! Старые чеки спинов деактивированы.\n\n"
            f"🎉 *Успейте получить {spins} FREE SPINS!*\n"
            f"🎁 Осталось {acts}/{acts} активаций",
            parse_mode="Markdown", reply_markup=markup)
        _broadcast_cheque(cid, f"{spins} FREE SPINS", acts)

    # ── TAKE: шаг 1 — user_id ──
    elif action == "take_uid":
        try:
            target_id = int(text)
        except ValueError:
            bot.send_message(message.chat.id, "❌ Введите числовой user_id.")
            return
        admin_states[uid] = {"action": "take_amount", "target_id": target_id}
        row = get_user(target_id)
        bot.send_message(
            message.chat.id,
            f"💰 Игрок: `{target_id}` | Баланс копилки: *{int(row[2])} FC*\n\n"
            f"Введите *сумму* для снятия (или `вб` — весь баланс):",
            parse_mode="Markdown"
        )

    # ── TAKE: шаг 2 — сумма ──
    elif action == "take_amount":
        target_id = state["target_id"]
        row = get_user(target_id)
        current = row[2]
        if text.strip().lower() in ("вб", "all", "всё", "все"):
            amount = current
        else:
            try:
                amount = float(text)
                assert amount > 0
            except Exception:
                bot.send_message(message.chat.id, "❌ Введите положительное число или `вб`.")
                return
        if amount > current:
            bot.send_message(message.chat.id,
                f"❌ У игрока только *{int(current)} FC* в копилке.", parse_mode="Markdown")
            return
        del admin_states[uid]
        update_piggy(target_id, -amount)
        bot.send_message(
            message.chat.id,
            f"✅ *Снято {int(amount)} FC* из копилки игрока `{target_id}`.\n"
            f"Остаток: *{int(current - amount)} FC*",
            parse_mode="Markdown"
        )
    # ── TAKE SILENT: шаг 1 — user_id ──
    elif action == "take_silent_uid":
        try:
            target_id = int(text)
        except ValueError:
            bot.send_message(message.chat.id, "❌ Введите числовой user_id.")
            return
        admin_states[uid] = {"action": "take_silent_amount", "target_id": target_id}
        row = get_user(target_id)
        bot.send_message(
            message.chat.id,
            f"🔇 Игрок: `{target_id}` | Баланс копилки: *{int(row[2])} FC*\n\n"
            f"Введите *сумму* для снятия (или `вб` — весь баланс):",
            parse_mode="Markdown"
        )

    # ── TAKE SILENT: шаг 2 — сумма (без уведомления игрока) ──
    elif action == "take_silent_amount":
        target_id = state["target_id"]
        row = get_user(target_id)
        current = row[2]
        if text.strip().lower() in ("вб", "all", "всё", "все"):
            amount = current
        else:
            try:
                amount = float(text)
                assert amount > 0
            except Exception:
                bot.send_message(message.chat.id, "❌ Введите положительное число или `вб`.")
                return
        if amount > current:
            bot.send_message(message.chat.id,
                f"❌ У игрока только *{int(current)} FC* в копилке.", parse_mode="Markdown")
            return
        del admin_states[uid]
        update_piggy(target_id, -amount)
        bot.send_message(
            message.chat.id,
            f"🔇 *Тихо снято {int(amount)} FC* из копилки игрока `{target_id}`.\n"
            f"Остаток: *{int(current - amount)} FC*\n"
            f"_(игрок не получил уведомление)_",
            parse_mode="Markdown"
        )



# ─── Автоочистка старых данных ───────────────────────────────────────────────

def cleanup_old_data():
    """Чистит устаревшие данные каждые 24 часа."""
    while True:
        try:
            from datetime import date, timedelta
            week_ago = str(date.today() - timedelta(days=7))
            month_ago = str(date.today() - timedelta(days=30))

            # ── Чистим SQLite ──
            conn = sqlite3.connect("bot.db")
            c = conn.cursor()

            # game_logs старше 7 дней
            c.execute("DELETE FROM game_logs WHERE played_at < ?", (week_ago,)) if \
                any(row[0] == "game_logs" for row in c.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()) else None

            # game_stats старше 30 дней (там дневная статистика)
            c.execute("DELETE FROM game_stats WHERE stat_date < ?", (month_ago,)) if \
                any(row[0] == "game_stats" for row in c.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()) else None

            # processed_transfers в SQLite старше 30 дней — если таблица есть
            tables = {row[0] for row in c.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
            deleted_pt = 0
            if "processed_transfers" in tables:
                c.execute("SELECT COUNT(*) FROM processed_transfers")
                deleted_pt = c.fetchone()[0]
                # Оставляем только последние 5000 записей
                if deleted_pt > 5000:
                    c.execute("""DELETE FROM processed_transfers WHERE unique_id NOT IN
                        (SELECT unique_id FROM processed_transfers ORDER BY rowid DESC LIMIT 5000)""")
                    deleted_pt = deleted_pt - 5000
                else:
                    deleted_pt = 0

            conn.commit()
            conn.close()

            # ── Чистим processed_transfers.txt ──
            # Оставляем только последние 5000 строк чтобы файл не рос бесконечно
            trimmed_file = 0
            try:
                with open(PROCESSED_FILE, "r") as f:
                    lines = [l.strip() for l in f if l.strip()]
                if len(lines) > 5000:
                    keep = lines[-5000:]
                    with open(PROCESSED_FILE, "w") as f:
                        f.write("\n".join(keep) + "\n")
                    # Обновляем кэш
                    global _processed_cache
                    with _processed_lock:
                        _processed_cache = set(keep)
                    trimmed_file = len(lines) - 5000
            except FileNotFoundError:
                pass

            # ── Деактивируем исчерпанные чеки в Supabase ──
            rows_ch = _sb_get("cheques", {"active": "eq.true", "select": "cheque_id,used,activations"}) or []
            deact_cheques = 0
            for ch in rows_ch:
                if (ch["used"] or 0) >= (ch["activations"] or 1):
                    _sb_patch("cheques", {"cheque_id": f"eq.{ch['cheque_id']}"}, {"active": False})
                    deact_cheques += 1

            for admin_id in ADMIN_IDS:
                try:
                    bot.send_message(admin_id,
                        f"🧹 *Автоочистка выполнена*\n\n"
                        f"🔒 Чеков деактивировано: {deact_cheques}\n"
                        f"🗂 Строк переводов обрезано: {trimmed_file}\n"
                        f"📦 БД очищена (логи старше 7 дней)",
                        parse_mode="Markdown")
                except Exception:
                    pass
        except Exception as e:
            pass

        time.sleep(86400)  # раз в 24 часа


if __name__ == "__main__":
    init_db()
    # Гарантируем что все чаты в списке известных
    register_chat(MAIN_CHAT_ID, "Основной чат")
    for cid in EXTRA_CHAT_IDS:
        register_chat(cid, f"Чат {cid}")
    preload_transfers()  # ← сначала помечаем старые переводы без зачисления
    threading.Thread(target=monitor_transfers, daemon=True).start()
    threading.Thread(target=cleanup_old_data, daemon=True).start()
    bot.infinity_polling()
