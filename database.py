import sqlite3

conn = sqlite3.connect('gta_bot.db', check_same_thread=False)
conn.row_factory = sqlite3.Row
cur = conn.cursor()

cur.execute('''CREATE TABLE IF NOT EXISTS users (
    vk_id INTEGER PRIMARY KEY, nick TEXT DEFAULT 'Игрок',
    balance INTEGER DEFAULT 200, bank INTEGER DEFAULT 0,
    ps5 INTEGER DEFAULT 0, psn_registered INTEGER DEFAULT 0, gta6_bought INTEGER DEFAULT 0,
    role TEXT DEFAULT 'Игрок', stars INTEGER DEFAULT 0,
    health INTEGER DEFAULT 100, armor INTEGER DEFAULT 0,
    level INTEGER DEFAULT 1, xp INTEGER DEFAULT 0, reputation INTEGER DEFAULT 0,
    car TEXT DEFAULT NULL, cars TEXT DEFAULT '[]',
    house TEXT DEFAULT NULL, businesses TEXT DEFAULT '[]',
    weapons TEXT DEFAULT '{}', food TEXT DEFAULT '{}',
    clan TEXT DEFAULT NULL, job TEXT DEFAULT NULL,
    jail_until INTEGER DEFAULT 0, last_daily INTEGER DEFAULT 0,
    last_work INTEGER DEFAULT 0, last_collect INTEGER DEFAULT 0,
    achievements TEXT DEFAULT '[]'
)''')

cur.execute('''CREATE TABLE IF NOT EXISTS clans (
    name TEXT PRIMARY KEY, leader_id INTEGER,
    members TEXT DEFAULT '[]', bank INTEGER DEFAULT 0, wars_won INTEGER DEFAULT 0
)''')

cur.execute('''CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT)''')
cur.execute("INSERT OR IGNORE INTO settings VALUES ('release_date', '')")
cur.execute("INSERT OR IGNORE INTO settings VALUES ('game_open', '0')")

cur.execute('''CREATE TABLE IF NOT EXISTS story_progress (
    vk_id INTEGER, mission_id TEXT, completed INTEGER DEFAULT 0,
    completed_at INTEGER DEFAULT 0, PRIMARY KEY (vk_id, mission_id))''')

cur.execute('''CREATE TABLE IF NOT EXISTS player_location (
    vk_id INTEGER PRIMARY KEY, location TEXT DEFAULT 'Хэмлет', district TEXT DEFAULT 'Мариана')''')

cur.execute('''CREATE TABLE IF NOT EXISTS world_weather (
    id INTEGER PRIMARY KEY CHECK (id = 1), weather TEXT DEFAULT 'Ясно',
    temperature INTEGER DEFAULT 26, updated_at INTEGER DEFAULT 0)''')
cur.execute("INSERT OR IGNORE INTO world_weather (id) VALUES (1)")

cur.execute('''CREATE TABLE IF NOT EXISTS hospital (vk_id INTEGER PRIMARY KEY, until INTEGER DEFAULT 0, reason TEXT)''')
cur.execute('''CREATE TABLE IF NOT EXISTS daily_quests (
    vk_id INTEGER, date TEXT, quests TEXT, progress TEXT, claimed TEXT, PRIMARY KEY (vk_id, date))''')
cur.execute('''CREATE TABLE IF NOT EXISTS achievements (
    vk_id INTEGER, ach_id TEXT, unlocked_at INTEGER, PRIMARY KEY (vk_id, ach_id))''')
cur.execute('''CREATE TABLE IF NOT EXISTS transactions (
    id INTEGER PRIMARY KEY AUTOINCREMENT, vk_id INTEGER, amount INTEGER, reason TEXT, ts INTEGER)''')
cur.execute('''CREATE TABLE IF NOT EXISTS black_market (item TEXT PRIMARY KEY, price INTEGER, updated_at INTEGER)''')
cur.execute('''CREATE TABLE IF NOT EXISTS stock_prices (ticker TEXT PRIMARY KEY, price REAL DEFAULT 100, updated_at INTEGER)''')
cur.execute('''CREATE TABLE IF NOT EXISTS stock_holdings (vk_id INTEGER, ticker TEXT, amount INTEGER DEFAULT 0, PRIMARY KEY (vk_id, ticker))''')
cur.execute('''CREATE TABLE IF NOT EXISTS mute (vk_id INTEGER PRIMARY KEY, until INTEGER)''')
cur.execute('''CREATE TABLE IF NOT EXISTS bans (vk_id INTEGER PRIMARY KEY, reason TEXT, ts INTEGER)''')
cur.execute('''CREATE TABLE IF NOT EXISTS logs (id INTEGER PRIMARY KEY AUTOINCREMENT, vk_id INTEGER, action TEXT, data TEXT, ts INTEGER)''')
cur.execute('''CREATE TABLE IF NOT EXISTS friends (vk_id INTEGER, friend_id INTEGER, since INTEGER, PRIMARY KEY (vk_id, friend_id))''')
cur.execute('''CREATE TABLE IF NOT EXISTS marriages (vk_id INTEGER PRIMARY KEY, partner_id INTEGER, since INTEGER)''')
cur.execute('''CREATE TABLE IF NOT EXISTS pets (vk_id INTEGER PRIMARY KEY, pet_type TEXT, name TEXT, level INTEGER DEFAULT 1)''')
cur.execute('''CREATE TABLE IF NOT EXISTS auctions (id INTEGER PRIMARY KEY AUTOINCREMENT, seller_id INTEGER, item TEXT, price INTEGER, bidder_id INTEGER, until INTEGER)''')
cur.execute('''CREATE TABLE IF NOT EXISTS premium (vk_id INTEGER PRIMARY KEY, until INTEGER)''')
cur.execute('''CREATE TABLE IF NOT EXISTS world_events (id INTEGER PRIMARY KEY AUTOINCREMENT, event_type TEXT, started_at INTEGER, ends_at INTEGER)''')
cur.execute('''CREATE TABLE IF NOT EXISTS referrals (vk_id INTEGER PRIMARY KEY, ref_by INTEGER, bonus_paid INTEGER DEFAULT 0)''')
cur.execute('''CREATE TABLE IF NOT EXISTS packs_map (
    id INTEGER PRIMARY KEY AUTOINCREMENT, location TEXT, x INTEGER, y INTEGER, taken_by INTEGER DEFAULT 0)''')
cur.execute('''CREATE TABLE IF NOT EXISTS rentals (
    id INTEGER PRIMARY KEY AUTOINCREMENT, owner_id INTEGER, house TEXT, rent INTEGER, tenant_id INTEGER DEFAULT 0, until INTEGER DEFAULT 0)''')
cur.execute('''CREATE TABLE IF NOT EXISTS fight_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT, winner_id INTEGER, loser_id INTEGER, bet INTEGER, ts INTEGER)''')

# Миграции users
for col, typ in [
    ('rank', 'INTEGER DEFAULT 0'), ('test_access', 'INTEGER DEFAULT 0'),
    ('test_granted_by', 'INTEGER DEFAULT 0'), ('test_granted_at', 'INTEGER DEFAULT 0'),
    ('car_fuel', 'INTEGER DEFAULT 100'), ('car_health', 'INTEGER DEFAULT 100'),
    ('quest_streak', 'INTEGER DEFAULT 0'), ('energy', 'INTEGER DEFAULT 100'),
    ('energy_updated', 'INTEGER DEFAULT 0'), ('jail_escape_attempts', 'INTEGER DEFAULT 0'),
    ('vicecoin', 'INTEGER DEFAULT 0'), ('faction', 'TEXT DEFAULT NULL'),
    ('pet_effect', 'TEXT DEFAULT NULL'), ('pet_cooldown', 'INTEGER DEFAULT 0'),
    ('packs_collected', 'INTEGER DEFAULT 0'), ('packs_claimed', 'INTEGER DEFAULT 0'),
    ('boats', 'TEXT DEFAULT "[]"'), ('planes', 'TEXT DEFAULT "[]"'),
]:
    try: cur.execute(f"ALTER TABLE users ADD COLUMN {col} {typ}")
    except sqlite3.OperationalError: pass

for t, p in [('LCN', 250), ('VIC', 500), ('GEL', 120), ('CAR', 800), ('HEI', 300)]:
    cur.execute("INSERT OR IGNORE INTO stock_prices (ticker, price, updated_at) VALUES (?,?,0)", (t, p))
for n, p in [('пистолет', 150), ('smg', 700), ('дробовик', 1400), ('винтовка', 3500),
             ('рпг', 14000), ('наркотики', 200), ('отмычка', 100)]:
    cur.execute("INSERT OR IGNORE INTO black_market (item, price, updated_at) VALUES (?,?,0)", (n, p))

import random as _r
cur.execute("SELECT COUNT(*) FROM packs_map")
if cur.fetchone()[0] == 0:
    _loc = ['Хэмлет', 'Вайс-Сити', 'Оушен-Бич', 'Порт-Геллхорн', 'Леонида-Кей', 'Болота Келли', 'Озеро Леонида', 'Белвилл']
    for _ in range(50):
        cur.execute("INSERT INTO packs_map (location, x, y) VALUES (?,?,?)",
                    (_r.choice(_loc), _r.randint(0, 1000), _r.randint(0, 1000)))

try: cur.execute("CREATE INDEX IF NOT EXISTS idx_transactions_ts ON transactions(ts)")
except: pass

conn.commit()
