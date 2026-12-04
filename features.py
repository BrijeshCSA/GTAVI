import random, json, time, threading
from database import conn, cur

# ============================================================
#                    ЭНЕРГИЯ
# ============================================================
ENERGY_MAX = 100
ENERGY_REGEN_PER_MIN = 1

def _user(vk_id):
    cur.execute("SELECT * FROM users WHERE vk_id=?", (vk_id,))
    row = cur.fetchone()
    if not row:
        cur.execute("INSERT INTO users (vk_id) VALUES (?)", (vk_id,))
        conn.commit()
        cur.execute("SELECT * FROM users WHERE vk_id=?", (vk_id,))
        row = cur.fetchone()
    return dict(row)

def _upd(vk_id, **kw):
    if not kw: return
    cur.execute(f"UPDATE users SET {', '.join(k+'=?' for k in kw)} WHERE vk_id=?", list(kw.values()) + [vk_id])
    conn.commit()

def regen_energy(vk_id):
    u = _user(vk_id)
    now = int(time.time())
    if u['energy_updated'] == 0:
        _upd(vk_id, energy=ENERGY_MAX, energy_updated=now)
        return ENERGY_MAX
    delta_min = (now - u['energy_updated']) // 60
    if delta_min <= 0:
        return u['energy']
    new_e = min(ENERGY_MAX, u['energy'] + delta_min * ENERGY_REGEN_PER_MIN)
    if new_e != u['energy']:
        _upd(vk_id, energy=new_e, energy_updated=now)
    return new_e

def spend_energy(vk_id, amount):
    e = regen_energy(vk_id)
    if e < amount: return False
    _upd(vk_id, energy=e - amount, energy_updated=int(time.time()))
    return True

def cmd_energy(vk_id, peer_id, args, send, *a):
    e = regen_energy(vk_id)
    bars = int(e / ENERGY_MAX * 10)
    bar = "▓" * bars + "░" * (10 - bars)
    send(peer_id, f"⚡ ЭНЕРГИЯ\n{bar} {e}/{ENERGY_MAX}\nВосстановление: +1 ед/мин.\nКриминал тратит энергию!")

def cmd_rest(vk_id, peer_id, args, send, *a):
    u = _user(vk_id)
    if u['balance'] < 100: send(peer_id, "❌ Нужно 100 $ (мотель)."); return
    _upd(vk_id, balance=u['balance'] - 100, energy=ENERGY_MAX, energy_updated=int(time.time()))
    send(peer_id, "😴 Отдохнул в мотеле (−100 $)\n⚡ Энергия: 100/100")

def cmd_drink(vk_id, peer_id, args, send, *a):
    u = _user(vk_id)
    if u['balance'] < 50: send(peer_id, "❌ Нужно 50 $."); return
    e = regen_energy(vk_id)
    new_e = min(ENERGY_MAX, e + 30)
    _upd(vk_id, balance=u['balance'] - 50, energy=new_e, energy_updated=int(time.time()))
    send(peer_id, f"🥤 Энергетик\n⚡ +{new_e - e} энергии → {new_e}/{ENERGY_MAX}")

# ============================================================
#                    ФРАКЦИИ
# ============================================================
FACTIONS = {
    "Картель":   {"emoji": "💊", "bonus": "+20% к продаже наркотиков"},
    "Мафия":     {"emoji": "🎩", "bonus": "−30% к штрафам полиции"},
    "Полиция":   {"emoji": "🚔", "bonus": "+50% к зарплате работ"},
    "Байкеры":   {"emoji": "🏍️", "bonus": "+15% к скорости гонок"},
}

def cmd_faction(vk_id, peer_id, args, send, *a):
    u = _user(vk_id)
    if not args:
        txt = f"🎭 ТВОЯ ФРАКЦИЯ: {u.get('faction') or 'нет'}\n─────────────\n"
        for name, info in FACTIONS.items():
            txt += f"{info['emoji']} {name} — {info['bonus']}\n"
        txt += "\n/faction <название>"
        send(peer_id, txt); return
    name = ' '.join(args).title()
    if name not in FACTIONS: send(peer_id, "❌ Нет такой фракции."); return
    if u.get('faction'): send(peer_id, "❌ Ты уже во фракции."); return
    _upd(vk_id, faction=name)
    send(peer_id, f"🎭 Ты вступил в «{name}»\n{FACTIONS[name]['bonus']}")

# ============================================================
#              СЛУЧАЙНЫЕ СОБЫТИЯ МИРА
# ============================================================
EVENTS = [
    ("Парад в Вайс-Сити", "🎉", "Все кражи +50%", 1800),
    ("Облава полиции", "🚨", "Шанс ареста ×2", 1800),
    ("Чёрная пятница", "🛒", "Скидки в магазинах 20%", 1800),
    ("Ночь карнавала", "🎭", "Гонки +30%", 1800),
    ("Кризис на бирже", "📉", "Акции −30%", 900),
    ("Бум на бирже", "📈", "Акции +30%", 900),
]

def _event_loop():
    while True:
        time.sleep(random.randint(1800, 3600))
        try:
            name, emoji, desc, dur = random.choice(EVENTS)
            cur.execute("INSERT INTO world_events (event_type,started_at,ends_at) VALUES (?,?,?)",
                        (name, int(time.time()), int(time.time()) + dur))
            conn.commit()
        except: pass

def start_events(): threading.Thread(target=_event_loop, daemon=True).start()

def cmd_events(vk_id, peer_id, args, send, *a):
    now = int(time.time())
    cur.execute("SELECT event_type, ends_at FROM world_events WHERE ends_at>?", (now,))
    rows = cur.fetchall()
    if not rows: send(peer_id, "🌍 Сейчас нет активных событий."); return
    txt = "🌍 АКТИВНЫЕ СОБЫТИЯ:\n─────────────\n"
    for ev, ends in rows: txt += f"• {ev} — ещё {(ends - now)//60} мин\n"
    send(peer_id, txt)

def cmd_event_start(vk_id, peer_id, args, send, is_owner_func, *a):
    if not is_owner_func(vk_id): send(peer_id, "⛔ Только владелец."); return
    if not args: send(peer_id, "Доступные: " + ", ".join([e[0] for e in EVENTS])); return
    name = ' '.join(args)
    cur.execute("INSERT INTO world_events (event_type,started_at,ends_at) VALUES (?,?,?)",
                (name, int(time.time()), int(time.time()) + 1800))
    conn.commit()
    send(peer_id, f"🌍 Событие «{name}» запущено (30 мин)")

# ============================================================
#              ПОДПОЛЬНЫЕ БОИ
# ============================================================
def cmd_fight(vk_id, peer_id, args, send, *a):
    if len(args) < 2 or not args[1].isdigit(): send(peer_id, "/fight <id> <ставка>"); return
    try: target = int(args[0].replace('id', '').strip())
    except: send(peer_id, "❌ Неверный ID."); return
    bet = int(args[1])
    if target == vk_id: send(peer_id, "❌ Нельзя с собой."); return
    u = _user(vk_id); t = _user(target)
    if u['balance'] < bet or t['balance'] < bet: send(peer_id, "❌ У кого-то мало денег."); return
    p1 = u['level'] * 5 + random.randint(1, 30)
    p2 = t['level'] * 5 + random.randint(1, 30)
    if p1 > p2:
        _upd(vk_id, balance=u['balance'] + bet); _upd(target, balance=t['balance'] - bet)
        cur.execute("INSERT INTO fight_log (winner_id,loser_id,bet,ts) VALUES (?,?,?,?)", (vk_id, target, bet, int(time.time())))
        conn.commit(); send(peer_id, f"🥊 Ты победил {t['nick']}!\n💰 +{bet} $")
    else:
        _upd(vk_id, balance=u['balance'] - bet); _upd(target, balance=t['balance'] + bet)
        cur.execute("INSERT INTO fight_log (winner_id,loser_id,bet,ts) VALUES (?,?,?,?)", (target, vk_id, bet, int(time.time())))
        conn.commit(); send(peer_id, f"💀 Ты проиграл {t['nick']}.\n💰 -{bet} $")

# ============================================================
#              КОЛЛЕКЦИИ
# ============================================================
def cmd_collect_pack(vk_id, peer_id, args, send, *a):
    u = _user(vk_id)
    cur.execute("SELECT location FROM player_location WHERE vk_id=?", (vk_id,))
    r = cur.fetchone(); loc = r[0] if r else "Хэмлет"
    cur.execute("SELECT id FROM packs_map WHERE location=? AND taken_by=0 LIMIT 1", (loc,))
    p = cur.fetchone()
    if not p: send(peer_id, f"🔍 В локации «{loc}» нет пакетов."); return
    cur.execute("UPDATE packs_map SET taken_by=? WHERE id=?", (vk_id, p[0]))
    new_count = (u.get('packs_collected') or 0) + 1
    _upd(vk_id, packs_collected=new_count); conn.commit()
    send(peer_id, f"📦 Нашёл пакет!\n📊 Собрано: {new_count}/50")

def cmd_collection(vk_id, peer_id, args, send, *a):
    u = _user(vk_id); cnt = u.get('packs_collected') or 0
    bars = int(cnt / 50 * 10); bar = "▓" * bars + "░" * (10 - bars)
    txt = f"📦 КОЛЛЕКЦИЯ ПАКЕТОВ\n{bar} {cnt}/50\n─────────────\n"
    if cnt >= 50 and not u.get('packs_claimed'): txt += "🎁 ДЖЕКПОТ ДОСТУПЕН! /claim_collection"
    elif cnt >= 50: txt += "✅ Коллекция собрана."
    else: txt += f"Осталось: {50 - cnt} пакетов"
    send(peer_id, txt)

def cmd_claim_collection(vk_id, peer_id, args, send, *a):
    u = _user(vk_id)
    if (u.get('packs_collected') or 0) < 50: send(peer_id, "❌ Собери все 50 пакетов."); return
    if u.get('packs_claimed'): send(peer_id, "❌ Уже забрано."); return
    _upd(vk_id, packs_claimed=1, balance=u['balance'] + 100000)
    send(peer_id, "🏆 ДЖЕКПОТ КОЛЛЕКЦИИ!\n💰 +100 000 $")

# ============================================================
#              ТЮРЬМА
# ============================================================
JAIL_TIME = 1800

def jail_left(vk_id):
    cur.execute("SELECT until FROM hospital WHERE vk_id=?", (vk_id,))
    r = cur.fetchone()
    if r and r[0] > int(time.time()): return r[0] - int(time.time())
    return 0

def jail_sentence(vk_id):
    u = _user(vk_id)
    if u['stars'] < 6: return 0
    _upd(vk_id, stars=0, jail_until=int(time.time()) + JAIL_TIME, jail_escape_attempts=0)
    cur.execute("INSERT OR REPLACE INTO hospital (vk_id,until,reason) VALUES (?,?,?)",
                (vk_id, int(time.time()) + JAIL_TIME, 'тюрьма'))
    conn.commit(); return JAIL_TIME

def cmd_jail(vk_id, peer_id, args, send, *a):
    left = jail_left(vk_id)
    if left == 0: send(peer_id, "✅ Ты не в тюрьме."); return
    u = _user(vk_id)
    send(peer_id, f"🚔 ТЮРЬМА\n⏳ Осталось: {left//60}м {left%60}с\nПопыток побега: {u.get('jail_escape_attempts', 0)}/3\n\n/escape — побег (30%)\n/bail — залог 5000 $")

def cmd_escape(vk_id, peer_id, args, send, *a):
    left = jail_left(vk_id)
    if left == 0: send(peer_id, "✅ Ты не в тюрьме."); return
    u = _user(vk_id); attempts = u.get('jail_escape_attempts') or 0
    if attempts >= 3: send(peer_id, "❌ Больше нет попыток."); return
    _upd(vk_id, jail_escape_attempts=attempts + 1)
    if random.random() < 0.30:
        cur.execute("DELETE FROM hospital WHERE vk_id=?", (vk_id,)); conn.commit()
        send(peer_id, "🏃 ПОБЕГ УДАЧЕН! Ты на свободе.")
    else:
        cur.execute("UPDATE hospital SET until=until+? WHERE vk_id=?", (600, vk_id)); conn.commit()
        send(peer_id, "❌ Побег не удался.\n⏳ +10 мин")

def cmd_bail(vk_id, peer_id, args, send, *a):
    u = _user(vk_id); left = jail_left(vk_id)
    if left == 0: send(peer_id, "✅ Ты не в тюрьме."); return
    cost = 5000
    if u['balance'] < cost: send(peer_id, f"❌ Нужно {cost} $."); return
    cur.execute("DELETE FROM hospital WHERE vk_id=?", (vk_id,))
    _upd(vk_id, balance=u['balance'] - cost); conn.commit()
    send(peer_id, f"💰 Залог {cost} $ оплачен. Ты на свободе.")

# ============================================================
#              ViceCoin
# ============================================================
def cmd_vice(vk_id, peer_id, args, send, *a):
    u = _user(vk_id); vc = u.get('vicecoin') or 0
    rate = 10 + (int(time.time()) // 3600 % 20)
    send(peer_id, f"🪙 VICECOIN\n─────────────\n💰 У тебя: {vc} VC\n📈 Курс: 1 VC = {rate} $\n💵 Всего: {vc * rate} $\n\n/mine_vice — намайнить\n/sell_vice <n> — продать")

def cmd_mine_vice(vk_id, peer_id, args, send, *a):
    if not spend_energy(vk_id, 20): send(peer_id, "❌ Нужно 20 энергии."); return
    gain = random.randint(1, 5); u = _user(vk_id)
    _upd(vk_id, vicecoin=(u.get('vicecoin') or 0) + gain)
    send(peer_id, f"⛏️ Намайнил: +{gain} VC")

def cmd_sell_vice(vk_id, peer_id, args, send, *a):
    if not args or not args[0].isdigit(): send(peer_id, "/sell_vice <n>"); return
    n = int(args[0]); u = _user(vk_id)
    if (u.get('vicecoin') or 0) < n: send(peer_id, "❌ Мало VC."); return
    rate = 10 + (int(time.time()) // 3600 % 20)
    money = n * rate
    _upd(vk_id, vicecoin=u['vicecoin'] - n, balance=u['balance'] + money)
    send(peer_id, f"💵 Продал {n} VC → +{money} $")

# ============================================================
#              АРЕНДА
# ============================================================
def cmd_rent(vk_id, peer_id, args, send, *a):
    if len(args) < 2 or not args[1].isdigit(): send(peer_id, "/rent <дом> <цена_за_час>"); return
    house = args[0].lower(); price = int(args[1]); u = _user(vk_id)
    if u['house'] != house: send(peer_id, f"❌ У тебя нет дома «{house}»."); return
    cur.execute("INSERT INTO rentals (owner_id,house,rent) VALUES (?,?,?)", (vk_id, house, price))
    conn.commit(); send(peer_id, f"🏠 Дом «{house}» выставлен в аренду за {price} $/ч")

def cmd_rentals(vk_id, peer_id, args, send, *a):
    cur.execute("SELECT id,owner_id,house,rent,tenant_id,until FROM rentals")
    rows = cur.fetchall()
    if not rows: send(peer_id, "🏠 Нет активных аренд."); return
    txt = "🏠 АРЕНДА:\n─────────────\n"
    for r in rows:
        status = "занят" if r['tenant_id'] else "свободен"
        txt += f"#{r['id']} {r['house']} — {r['rent']} $/ч ({status})\n"
    txt += "\n/rent_take <id>"
    send(peer_id, txt)

def cmd_rent_take(vk_id, peer_id, args, send, *a):
    if not args or not args[0].isdigit(): send(peer_id, "/rent_take <id>"); return
    rid = int(args[0]); cur.execute("SELECT * FROM rentals WHERE id=?", (rid,))
    r = cur.fetchone()
    if not r: send(peer_id, "❌ Нет такой аренды."); return
    if r['tenant_id']: send(peer_id, "❌ Уже занято."); return
    u = _user(vk_id)
    if u['balance'] < r['rent']: send(peer_id, f"❌ Нужно {r['rent']} $."); return
    _upd(vk_id, balance=u['balance'] - r['rent'])
    owner = _user(r['owner_id']); _upd(r['owner_id'], balance=owner['balance'] + r['rent'])
    cur.execute("UPDATE rentals SET tenant_id=?, until=? WHERE id=?", (vk_id, int(time.time()) + 3600, rid))
    conn.commit(); send(peer_id, f"🏠 Снял «{r['house']}» на 1 час за {r['rent']} $")

# ============================================================
#              ПИТОМЦЫ
# ============================================================
PET_EFFECTS = {'dog': ('🐕', 'Защита от краж −50%'), 'cat': ('🐈', '+10% к бонусу'), 'parrot': ('🦜', '−1 ⭐ к розыску раз в час')}

def cmd_pet(vk_id, peer_id, args, send, *a):
    cur.execute("SELECT * FROM pets WHERE vk_id=?", (vk_id,)); r = cur.fetchone()
    if not r:
        if not args or args[0] != 'buy':
            txt = "🐾 ПИТОМЦЫ:\n─────────────\n"
            for k, v in PET_EFFECTS.items(): txt += f"{v[0]} {k} — {v[1]} (1000 $)\n"
            txt += "\n/pet buy <dog|cat|parrot>"
            send(peer_id, txt); return
        if len(args) < 2: send(peer_id, "/pet buy <dog|cat|parrot>"); return
        typ = args[1].lower()
        if typ not in PET_EFFECTS: send(peer_id, "❌ Нет такого."); return
        u = _user(vk_id)
        if u['balance'] < 1000: send(peer_id, "❌ 1000 $."); return
        _upd(vk_id, balance=u['balance'] - 1000, pet_effect=typ)
        cur.execute("INSERT INTO pets (vk_id,pet_type,name) VALUES (?,?,?)", (vk_id, typ, typ.capitalize()))
        conn.commit(); send(peer_id, f"{PET_EFFECTS[typ][0]} Питомец куплен!\n{PET_EFFECTS[typ][1]}"); return
    e = PET_EFFECTS.get(r['pet_type'], ('🐾', ''))
    send(peer_id, f"{e[0]} {r['name']}\nЭффект: {e[1]}")

# ============================================================
#              ТРАНСПОРТ
# ============================================================
BOATS = {'лодка': 5000, 'яхта': 50000, 'катер': 200000}
PLANES = {'cessna': 100000, 'jet': 500000, 'cargo': 2000000}

def cmd_boats(vk_id, peer_id, args, send, *a):
    txt = "🚤 ЛОДКИ:\n─────────────\n"
    for n, p in BOATS.items(): txt += f"• {n} — {p} $\n"
    txt += "\n/buy_boat <n>"; send(peer_id, txt)

def cmd_buy_boat(vk_id, peer_id, args, send, *a):
    if not args: send(peer_id, "/buy_boat <n>"); return
    n = ' '.join(args).lower()
    if n not in BOATS: send(peer_id, "❌ Нет такой."); return
    u = _user(vk_id)
    if u['balance'] < BOATS[n]: send(peer_id, f"❌ {BOATS[n]} $."); return
    boats = json.loads(u.get('boats') or '[]'); boats.append(n)
    _upd(vk_id, balance=u['balance'] - BOATS[n], boats=json.dumps(boats))
    send(peer_id, f"🚤 Куплена: {n}")

def cmd_planes(vk_id, peer_id, args, send, *a):
    txt = "✈️ САМОЛЁТЫ:\n─────────────\n"
    for n, p in PLANES.items(): txt += f"• {n} — {p} $\n"
    txt += "\n/buy_plane <n>"; send(peer_id, txt)

def cmd_buy_plane(vk_id, peer_id, args, send, *a):
    if not args: send(peer_id, "/buy_plane <n>"); return
    n = ' '.join(args).lower()
    if n not in PLANES: send(peer_id, "❌ Нет такого."); return
    u = _user(vk_id)
    if u['balance'] < PLANES[n]: send(peer_id, f"❌ {PLANES[n]} $."); return
    planes = json.loads(u.get('planes') or '[]'); planes.append(n)
    _upd(vk_id, balance=u['balance'] - PLANES[n], planes=json.dumps(planes))
    send(peer_id, f"✈️ Куплен: {n}")

# ============================================================
#              АУДИТ
# ============================================================
def cmd_audit(vk_id, peer_id, args, send, is_owner_func, *a):
    if not is_owner_func(vk_id): send(peer_id, "⛔ Только владелец."); return
    if not args: send(peer_id, "/audit <id>"); return
    try: t = int(args[0].replace('id', '').strip())
    except: send(peer_id, "❌ Неверный ID."); return
    u = _user(t)
    cur.execute("SELECT amount, reason, ts FROM transactions WHERE vk_id=? ORDER BY ts DESC LIMIT 20", (t,))
    rows = cur.fetchall()
    txt = f"🔍 АУДИТ {u['nick']} (id{t})\n💰 Баланс: {u['balance']} $ | Банк: {u['bank']} $\n─────────────\nПоследние транзакции:\n"
    for r in rows:
        import datetime
        d = datetime.datetime.fromtimestamp(r['ts']).strftime('%d.%m %H:%M')
        sign = '+' if r['amount'] >= 0 else ''
        txt += f"{sign}{r['amount']}$ — {r['reason']} ({d})\n"
    send(peer_id, txt[:3800])

# ============================================================
#              РЕГИСТРАЦИЯ
# ============================================================
COMMANDS_FEATURES = {
    'energy': cmd_energy, 'rest': cmd_rest, 'drink': cmd_drink,
    'faction': cmd_faction, 'events': cmd_events, 'event_start': cmd_event_start,
    'fight': cmd_fight, 'collect_pack': cmd_collect_pack,
    'collection': cmd_collection, 'claim_collection': cmd_claim_collection,
    'jail': cmd_jail, 'escape': cmd_escape, 'bail': cmd_bail,
    'vice': cmd_vice, 'mine_vice': cmd_mine_vice, 'sell_vice': cmd_sell_vice,
    'rent': cmd_rent, 'rentals': cmd_rentals, 'rent_take': cmd_rent_take,
    'pet': cmd_pet, 'boats': cmd_boats, 'buy_boat': cmd_buy_boat,
    'planes': cmd_planes, 'buy_plane': cmd_buy_plane, 'audit': cmd_audit,
}

ENERGY_COST = {'steal': 10, 'hack': 15, 'rob': 20, 'kill': 25, 'drugs': 15, 'atm_hack': 30, 'bank_rob': 50, 'heist': 80, 'fight': 15}
