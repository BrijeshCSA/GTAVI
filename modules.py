import random, json, time, datetime, threading, shutil, os
from database import conn, cur

def user_dict(vk_id):
    cur.execute("SELECT * FROM users WHERE vk_id=?", (vk_id,))
    row = cur.fetchone()
    if not row:
        cur.execute("INSERT INTO users (vk_id) VALUES (?)", (vk_id,))
        conn.commit()
        cur.execute("SELECT * FROM users WHERE vk_id=?", (vk_id,))
        row = cur.fetchone()
    return dict(zip([d[0] for d in cur.description], row))

def upd(vk_id, **kw):
    if not kw: return
    cur.execute(f"UPDATE users SET {', '.join(k+'=?' for k in kw)} WHERE vk_id=?",
                list(kw.values())+[vk_id])
    conn.commit()

def balance(vk_id, delta):
    u = user_dict(vk_id)
    upd(vk_id, balance=max(0, u['balance']+delta))
    cur.execute("INSERT INTO transactions (vk_id,amount,reason,ts) VALUES (?,?,?,?)",
                (vk_id, delta, 'auto', int(time.time())))
    conn.commit()

def log(vk_id, action, data=""):
    cur.execute("INSERT INTO logs (vk_id,action,data,ts) VALUES (?,?,?,?)",
                (vk_id, action, str(data)[:200], int(time.time())))
    conn.commit()

def achievements_def():
    return {
        'first_crime':   ('Первая кража', 500, 50),
        'first_kill':    ('Первое убийство', 500, 50),
        'millionaire':   ('Миллионер', 5000, 200),
        'bank_robber':   ('Грабитель банка', 2000, 100),
        'heist_master':  ('Мастер ограблений', 5000, 300),
        'clan_leader':   ('Лидер клана', 1000, 100),
        'married':       ('Женат/Замужем', 1000, 100),
        'lvl_10':        ('10 уровень', 1000, 0),
        'lvl_25':        ('25 уровень', 5000, 0),
        'lvl_50':        ('50 уровень', 20000, 0),
        'wanted_6':      ('6 звёзд розыска', 1500, 100),
        'survived':      ('Выжил после больницы', 300, 20),
        'trader':        ('Биржевой трейдер', 1000, 50),
        'crypto_bro':    ('ViceCoin холдер', 800, 30),
        'premium':       ('Premium-подписка', 0, 0),
        'quest_master':  ('100 квестов', 5000, 200),
        'collector':     ('Коллекционер', 2000, 100),
    }

def unlock_ach(vk_id, ach_id):
    defs = achievements_def()
    if ach_id not in defs: return False
    cur.execute("SELECT 1 FROM achievements WHERE vk_id=? AND ach_id=?", (vk_id, ach_id))
    if cur.fetchone(): return False
    cur.execute("INSERT INTO achievements (vk_id,ach_id,unlocked_at) VALUES (?,?,?)",
                (vk_id, ach_id, int(time.time())))
    conn.commit()
    name, money, xp = defs[ach_id]
    balance(vk_id, money)
    u = user_dict(vk_id)
    upd(vk_id, xp=u['xp']+xp)
    return True

# ---------- PVP ДУЭЛИ ----------
PENDING_DUELS = {}

def cmd_duel(vk_id, peer_id, args, send, *a):
    if len(args) < 2 or not args[1].isdigit():
        send(peer_id, "/duel <id> <ставка>"); return
    try: target = int(args[0].replace('id','').strip())
    except: send(peer_id, "Неверный ID."); return
    bet = int(args[1])
    if target == vk_id: send(peer_id, "Нельзя с собой."); return
    u, t = user_dict(vk_id), user_dict(target)
    if u['balance'] < bet: send(peer_id, "Мало денег."); return
    if t['balance'] < bet: send(peer_id, "У цели мало денег."); return
    if target in PENDING_DUELS: send(peer_id, "Уже есть вызов."); return
    PENDING_DUELS[target] = (vk_id, bet, int(time.time()))
    send(peer_id, f"⚔️ Вызов отправлен {t['nick']} на {bet}$")
    try:
        __import__('bot').vk.messages.send(peer_id=target, random_id=random.randint(1,2**31),
            message=f"⚔️ {u['nick']} вызывает тебя на дуэль! Ставка {bet}$\n/duel_accept или /duel_decline")
    except: pass

def cmd_duel_accept(vk_id, peer_id, args, send, *a):
    if vk_id not in PENDING_DUELS: send(peer_id, "Нет вызовов."); return
    challenger, bet, ts = PENDING_DUELS.pop(vk_id)
    if time.time()-ts > 60: send(peer_id, "Вызов истёк."); return
    u, t = user_dict(vk_id), user_dict(challenger)
    def power(x):
        w = json.loads(x['weapons'] or '{}')
        wpow = sum({'пистолет':5,'smg':10,'дробовик':15,'винтовка':20,'рпг':30}.get(k,0)*v for k,v in w.items())
        return x['health']+x['armor']+wpow+x['level']*2+random.randint(0,40)
    if power(u) >= power(t):
        balance(challenger, -bet); balance(vk_id, bet)
        upd(challenger, health=max(0, t['health']-30))
        send(peer_id, f"🏆 Ты победил {t['nick']}! +{bet}$")
        try:
            __import__('bot').vk.messages.send(peer_id=challenger, random_id=random.randint(1,2**31),
                message=f"💀 Ты проиграл дуэль {u['nick']}. -{bet}$")
        except: pass
    else:
        balance(vk_id, -bet); balance(challenger, bet)
        upd(vk_id, health=max(0, u['health']-30))
        send(peer_id, f"💀 Проиграл {t['nick']}. -{bet}$")

def cmd_duel_decline(vk_id, peer_id, args, send, *a):
    if vk_id in PENDING_DUELS: del PENDING_DUELS[vk_id]
    send(peer_id, "Вызов отклонён.")

# ---------- БОЛЬНИЦА ----------
def hospital_check(vk_id):
    cur.execute("SELECT until, reason FROM hospital WHERE vk_id=?", (vk_id,))
    r = cur.fetchone()
    if not r: return 0, ""
    if r[0] > int(time.time()): return r[0]-int(time.time()), r[1]
    cur.execute("DELETE FROM hospital WHERE vk_id=?", (vk_id,))
    conn.commit(); return 0, ""

def check_death(vk_id, peer_id=None):
    u = user_dict(vk_id)
    if u['health'] > 0: return True
    penalty = int(u['balance'] * 0.1)
    balance(vk_id, -penalty)
    upd(vk_id, health=50, armor=0, stars=0,
        car=u['car'] if random.random()<0.5 else None)
    cur.execute("INSERT OR REPLACE INTO hospital (vk_id,until,reason) VALUES (?,?,?)",
                (vk_id, int(time.time())+600, 'тяжёлое ранение'))
    conn.commit()
    if peer_id:
        __import__('bot').send(peer_id,
            f"💀 ТЫ УМЕР! Штраф: {penalty}$, 10 мин больницы.")
    return False

def cmd_hospital(vk_id, peer_id, args, send, *a):
    sec, reason = hospital_check(vk_id)
    if sec: send(peer_id, f"🏥 В больнице ещё {sec//60}м {sec%60}с ({reason}).")
    else: send(peer_id, "✅ Ты здоров.")

def cmd_revive(vk_id, peer_id, args, send, *a):
    if not args: send(peer_id, "/revive <id> — 500$"); return
    try: t = int(args[0].replace('id','').strip())
    except: send(peer_id, "Неверный ID."); return
    sec, _ = hospital_check(t)
    if not sec: send(peer_id, "Не в больнице."); return
    u = user_dict(vk_id)
    if u['balance'] < 500: send(peer_id, "500$."); return
    balance(vk_id, -500)
    cur.execute("DELETE FROM hospital WHERE vk_id=?", (t,))
    upd(t, health=100); conn.commit()
    send(peer_id, f"✅ Воскресил {t}.")

# ---------- ЧЁРНЫЙ РЫНОК ----------
def _update_bm():
    now = int(time.time())
    cur.execute("SELECT item, price, updated_at FROM black_market")
    for item, price, ts in cur.fetchall():
        if now - ts > 7200:
            cur.execute("UPDATE black_market SET price=?, updated_at=? WHERE item=?",
                        (max(10, int(price*random.uniform(0.7,1.3))), now, item))
    conn.commit()

def cmd_market(vk_id, peer_id, args, send, *a):
    _update_bm()
    cur.execute("SELECT item, price FROM black_market ORDER BY price")
    txt = "🕶️ ЧЁРНЫЙ РЫНОК:\n"
    for it, p in cur.fetchall(): txt += f"• {it} — {p}$\n"
    txt += "\n/buy_black <предмет>"
    send(peer_id, txt)

def cmd_buy_black(vk_id, peer_id, args, send, *a):
    if not args: send(peer_id, "/buy_black <предмет>"); return
    name = ' '.join(args).lower()
    cur.execute("SELECT price FROM black_market WHERE item=?", (name,))
    r = cur.fetchone()
    if not r: send(peer_id, "Нет такого."); return
    u = user_dict(vk_id)
    if u['balance'] < r[0]: send(peer_id, f"Нужно {r[0]}$."); return
    balance(vk_id, -r[0])
    if name in ('наркотики','отмычка'):
        upd(vk_id, reputation=u['reputation']+1)
    else:
        w = json.loads(u['weapons'] or '{}'); w[name] = w.get(name,0)+1
        upd(vk_id, weapons=json.dumps(w))
    send(peer_id, f"✅ Куплено: {name}")

def cmd_sell_drugs(vk_id, peer_id, args, send, *a):
    u = user_dict(vk_id)
    if u['reputation'] < 1: send(peer_id, "Нет товара."); return
    cur.execute("SELECT price FROM black_market WHERE item='наркотики'")
    profit = int(cur.fetchone()[0]*random.uniform(1.0,1.8))
    balance(vk_id, profit)
    upd(vk_id, reputation=u['reputation']-1)
    send(peer_id, f"💰 Продал на {profit}$")

# ---------- КВЕСТЫ ----------
QUEST_POOL = [
    ('steal','Соверши 5 краж',5,500,50),
    ('hack','Взломай 3 раза',3,800,80),
    ('work','Поработай 4 раза',4,400,40),
    ('rob','Ограбь 2 магазина',2,1000,100),
    ('race','Победи в 2 гонках',2,600,60),
    ('feed','Поешь 3 раза',3,200,20),
    ('kill','Убей 3 раза',3,700,70),
    ('slots','Сыграй в слоты 5 раз',5,500,50),
]

def _today(): return datetime.date.today().isoformat()

def get_quests(vk_id):
    d = _today()
    cur.execute("SELECT quests, progress, claimed FROM daily_quests WHERE vk_id=? AND date=?", (vk_id,d))
    r = cur.fetchone()
    if r: return json.loads(r[0]), json.loads(r[1]), set(json.loads(r[2]))
    q = random.sample(QUEST_POOL, 3)
    cur.execute("INSERT INTO daily_quests (vk_id,date,quests,progress,claimed) VALUES (?,?,?,?,?)",
                (vk_id,d,json.dumps(q),json.dumps([0,0,0]),json.dumps([])))
    conn.commit(); return q, [0,0,0], set()

def progress_quest(vk_id, action):
    q, p, c = get_quests(vk_id)
    changed = False
    for i, item in enumerate(q):
        if item[0] == action and i not in c and p[i] < item[2]:
            p[i] += 1; changed = True
    if changed:
        cur.execute("UPDATE daily_quests SET progress=? WHERE vk_id=? AND date=?",
                    (json.dumps(p),vk_id,_today()))
        conn.commit()

def cmd_quests(vk_id, peer_id, args, send, *a):
    q, p, c = get_quests(vk_id)
    txt = f"📋 КВЕСТЫ ({_today()}):\n\n"
    for i, item in enumerate(q):
        mark = "✅" if i in c else ("🎁" if p[i] >= item[2] else "⬜")
        txt += f"{mark} {item[1]} — {p[i]}/{item[2]} ({item[3]}$+{item[4]}XP)\n"
    txt += "\n/claim_quest <1-3>"
    send(peer_id, txt)

def cmd_claim_quest(vk_id, peer_id, args, send, *a):
    if not args or not args[0].isdigit(): send(peer_id, "/claim_quest <1-3>"); return
    i = int(args[0])-1
    q, p, c = get_quests(vk_id)
    if i < 0 or i >= len(q): send(peer_id, "Неверный номер."); return
    if i in c: send(peer_id, "Уже забрано."); return
    item = q[i]
    if p[i] < item[2]: send(peer_id, f"Не выполнено ({p[i]}/{item[2]})."); return
    c.add(i)
    cur.execute("UPDATE daily_quests SET claimed=? WHERE vk_id=? AND date=?",
                (json.dumps(list(c)),vk_id,_today()))
    balance(vk_id, item[3])
    u = user_dict(vk_id)
    upd(vk_id, xp=u['xp']+item[4], quest_streak=u['quest_streak']+1)
    conn.commit()
    send(peer_id, f"🎁 +{item[3]}$, +{item[4]} XP")

# ---------- ПОЛИЦИЯ ----------
def police_raid(vk_id, peer_id, send):
    u = user_dict(vk_id)
    if u['stars'] < 3: return
    if random.random() > 0.10 + (u['stars']-3)*0.10: return
    if u['stars'] >= 5:
        fine = u['stars']*300
        if u['balance'] >= fine:
            balance(vk_id, -fine); upd(vk_id, stars=0, jail_until=int(time.time())+300)
            send(peer_id, f"🚔 ОБЛАВА! Арест. Штраф {fine}$, 5 мин.")
        else:
            upd(vk_id, stars=0, health=20)
            send(peer_id, "🚔 ОБЛАВА! Избит.")
    else:
        dmg = random.randint(20,40)
        upd(vk_id, health=max(0,u['health']-dmg), stars=min(u['stars']+1,6))
        send(peer_id, f"🚔 Облава! -{dmg} HP, +1⭐")

def cmd_hide(vk_id, peer_id, args, send, *a):
    u = user_dict(vk_id)
    if u['stars'] == 0: send(peer_id, "Не в розыске."); return
    upd(vk_id, stars=0)
    send(peer_id, "🤫 Спрятался. Розыск сброшен.")
    if random.random() < 0.3:
        upd(vk_id, stars=u['stars'])
        send(peer_id, "❌ Нашли! Розыск возвращён.")

def cmd_bribe(vk_id, peer_id, args, send, *a):
    if not args or not args[0].isdigit(): send(peer_id, "/bribe <сумма> (мин 500$)"); return
    s = int(args[0])
    if s < 500: send(peer_id, "Минимум 500$."); return
    u = user_dict(vk_id)
    if u['balance'] < s: send(peer_id, "Мало."); return
    if u['stars'] == 0: send(peer_id, "Не в розыске."); return
    balance(vk_id, -s)
    upd(vk_id, stars=max(0, u['stars']-max(1, s//500)))
    send(peer_id, f"💰 Подкупил: -{max(1,s//500)}⭐")

# ---------- ДОСТИЖЕНИЯ ----------
def cmd_achievements(vk_id, peer_id, args, send, *a):
    defs = achievements_def()
    cur.execute("SELECT ach_id FROM achievements WHERE vk_id=?", (vk_id,))
    unlocked = {r[0] for r in cur.fetchall()}
    txt = f"🏆 ДОСТИЖЕНИЯ ({len(unlocked)}/{len(defs)}):\n\n"
    for aid, (name, money, xp) in defs.items():
        mark = "✅" if aid in unlocked else "⬜"
        txt += f"{mark} {name} — {money}$\n"
    send(peer_id, txt)

# ---------- БИРЖА ----------
def _update_stocks():
    now = int(time.time())
    cur.execute("SELECT ticker, price, updated_at FROM stock_prices")
    for t, p, ts in cur.fetchall():
        if now - ts > 1800:
            cur.execute("UPDATE stock_prices SET price=?, updated_at=? WHERE ticker=?",
                        (max(10, p*random.uniform(0.8,1.2)), now, t))
    conn.commit()

def cmd_stocks(vk_id, peer_id, args, send, *a):
    _update_stocks()
    cur.execute("SELECT ticker, price FROM stock_prices")
    txt = "📈 АКЦИИ (±20% каждые 30 мин):\n"
    for t, p in cur.fetchall():
        cur.execute("SELECT amount FROM stock_holdings WHERE vk_id=? AND ticker=?", (vk_id,t))
        r = cur.fetchone()
        txt += f"• {t} — {p:.0f}$ (у тебя: {r[0] if r else 0})\n"
    txt += "\n/stock_buy <ticker> <n>\n/stock_sell <ticker> <n>"
    send(peer_id, txt)

def cmd_stock_buy(vk_id, peer_id, args, send, *a):
    if len(args)<2 or not args[1].isdigit(): send(peer_id, "/stock_buy <ticker> <n>"); return
    t = args[0].upper(); n = int(args[1])
    cur.execute("SELECT price FROM stock_prices WHERE ticker=?", (t,))
    r = cur.fetchone()
    if not r: send(peer_id, "Нет тикера."); return
    cost = int(r[0]*n)
    u = user_dict(vk_id)
    if u['balance'] < cost: send(peer_id, f"Нужно {cost}$."); return
    balance(vk_id, -cost)
    cur.execute("INSERT OR IGNORE INTO stock_holdings (vk_id,ticker,amount) VALUES (?,?,0)", (vk_id,t))
    cur.execute("UPDATE stock_holdings SET amount=amount+? WHERE vk_id=? AND ticker=?", (n,vk_id,t))
    conn.commit(); unlock_ach(vk_id, 'trader')
    send(peer_id, f"📈 Куплено {n}×{t} за {cost}$")

def cmd_stock_sell(vk_id, peer_id, args, send, *a):
    if len(args)<2 or not args[1].isdigit(): send(peer_id, "/stock_sell <ticker> <n>"); return
    t = args[0].upper(); n = int(args[1])
    cur.execute("SELECT amount FROM stock_holdings WHERE vk_id=? AND ticker=?", (vk_id,t))
    r = cur.fetchone()
    if not r or r[0] < n: send(peer_id, "Мало акций."); return
    cur.execute("SELECT price FROM stock_prices WHERE ticker=?", (t,))
    income = int(cur.fetchone()[0]*n)
    balance(vk_id, income)
    cur.execute("UPDATE stock_holdings SET amount=amount-? WHERE vk_id=? AND ticker=?", (n,vk_id,t))
    conn.commit(); send(peer_id, f"💵 Продано за {income}$")

# ---------- ЭКОНОМИКА ----------
def cmd_pay_tax(vk_id, peer_id, args, send, *a):
    u = user_dict(vk_id)
    if u['balance'] <= 50000: send(peer_id, "Налог только >50k$.")
    else: send(peer_id, f"Налог ~{int(u['balance']*0.05)}$.")

def cmd_interest(vk_id, peer_id, args, send, *a):
    u = user_dict(vk_id)
    bonus = min(1000, int(u['bank']*0.02))
    if bonus <= 0: send(peer_id, "Нет вклада."); return
    balance(vk_id, bonus)
    send(peer_id, f"🏦 +{bonus}$ (2%)")

def cmd_mine(vk_id, peer_id, args, send, *a):
    if random.random()<0.4:
        gain = random.randint(20,100); balance(vk_id, gain)
        send(peer_id, f"⛏️ +{gain}$")
        if gain >= 80: unlock_ach(vk_id, 'crypto_bro')
    else: send(peer_id, "⛏️ Пусто.")

# ---------- АУКЦИОН ----------
def cmd_auction(vk_id, peer_id, args, send, *a):
    cur.execute("SELECT id,seller_id,item,price,bidder_id,until FROM auctions WHERE until>?",
                (int(time.time()),))
    rows = cur.fetchall()
    if not rows: send(peer_id, "Нет лотов.\n/auction_add <предмет> <цена>"); return
    txt = "🔨 АУКЦИОН:\n"
    for r in rows:
        txt += f"#{r[0]} {r[2]} — {r[3]}$ ({r[4] or 'нет'}, {(r[5]-int(time.time()))//60}м)\n"
    txt += "/bid <id> <сумма>"
    send(peer_id, txt)

def cmd_auction_add(vk_id, peer_id, args, send, *a):
    if len(args)<2 or not args[-1].isdigit(): send(peer_id, "/auction_add <предмет> <цена>"); return
    item = ' '.join(args[:-1]); price = int(args[-1])
    if price < 100: send(peer_id, "Мин. 100$."); return
    cur.execute("INSERT INTO auctions (seller_id,item,price,until) VALUES (?,?,?,?)",
                (vk_id,item,price,int(time.time())+3600))
    conn.commit(); send(peer_id, f"🔨 Лот: {item} — {price}$ (1ч)")

def cmd_bid(vk_id, peer_id, args, send, *a):
    if len(args)<2 or not args[1].isdigit(): send(peer_id, "/bid <id> <сумма>"); return
    aid = int(args[0]); bid = int(args[1])
    cur.execute("SELECT seller_id,price,bidder_id,until FROM auctions WHERE id=?", (aid,))
    r = cur.fetchone()
    if not r: send(peer_id, "Нет лота."); return
    if bid <= r[1]: send(peer_id, f"> {r[1]}$."); return
    u = user_dict(vk_id)
    if u['balance'] < bid: send(peer_id, "Мало."); return
    if r[2]: balance(r[2], r[1])
    balance(vk_id, -bid)
    cur.execute("UPDATE auctions SET price=?, bidder_id=? WHERE id=?", (bid,vk_id,aid))
    conn.commit(); send(peer_id, f"🔨 Ставка {bid}$.")

# ---------- МИР ----------
def cmd_time(vk_id, peer_id, args, send, *a):
    h = datetime.datetime.now().hour
    phase = '🌙 Ночь' if (h<6 or h>=22) else ('🌅 Утро' if h<12 else '☀️ День' if h<18 else '🌇 Вечер')
    bonus = " (x2 кражи)" if 'Ночь' in phase else ""
    send(peer_id, f"🕐 {phase}{bonus}")

def cmd_events(vk_id, peer_id, args, send, *a):
    now = int(time.time())
    cur.execute("SELECT event_type, ends_at FROM world_events WHERE ends_at>?", (now,))
    rows = cur.fetchall()
    if not rows: send(peer_id, "🌍 Нет событий."); return
    txt = "🌍 СОБЫТИЯ:\n"
    for t, e in rows: txt += f"• {t} — {(e-now)//60}м\n"
    send(peer_id, txt)

def cmd_event_start(vk_id, peer_id, args, send, owner, *a):
    if not owner: send(peer_id, "⛔ Владелец."); return
    if not args: send(peer_id, "/event_start <парад|гроза|облавы>"); return
    cur.execute("INSERT INTO world_events (event_type,started_at,ends_at) VALUES (?,?,?)",
                (args[0], int(time.time()), int(time.time())+1800))
    conn.commit(); send(peer_id, f"🌍 {args[0]} (30 мин)")

# ---------- МАШИНЫ ----------
def cmd_refuel(vk_id, peer_id, args, send, *a):
    u = user_dict(vk_id)
    if not u['car']: send(peer_id, "Нет машины."); return
    if u['balance'] < 50: send(peer_id, "50$."); return
    balance(vk_id, -50); upd(vk_id, car_fuel=100)
    send(peer_id, "⛽ Полный бак.")

def cmd_repair(vk_id, peer_id, args, send, *a):
    u = user_dict(vk_id)
    if not u['car']: send(peer_id, "Нет машины."); return
    if u['balance'] < 500: send(peer_id, "500$."); return
    balance(vk_id, -500); upd(vk_id, car_health=100)
    send(peer_id, "🔧 Отремонтировано.")

# ---------- ПИТОМЦЫ, ДРУЗЬЯ, БРАК ----------
def cmd_pet(vk_id, peer_id, args, send, *a):
    cur.execute("SELECT * FROM pets WHERE vk_id=?", (vk_id,))
    r = cur.fetchone()
    if not r:
        if not args or args[0] != 'buy':
            send(peer_id, "🐕 /pet buy dog — 1000$"); return
        u = user_dict(vk_id)
        if u['balance'] < 1000: send(peer_id, "1000$."); return
        balance(vk_id, -1000)
        cur.execute("INSERT INTO pets (vk_id,pet_type,name) VALUES (?,?,?)", (vk_id,'dog','Рекс'))
        conn.commit(); send(peer_id, "🐕 Рекс куплен!")
    else:
        send(peer_id, f"🐕 {r[2]} ур.{r[3]}")

def cmd_friend(vk_id, peer_id, args, send, *a):
    if not args:
        cur.execute("SELECT friend_id FROM friends WHERE vk_id=?", (vk_id,))
        ids = [str(r[0]) for r in cur.fetchall()]
        send(peer_id, f"👥 {len(ids)}: {', '.join(ids) or '—'}\n/friend add <id>"); return
    if args[0]=='add' and len(args)>=2:
        try: t = int(args[1].replace('id','').strip())
        except: send(peer_id, "Неверный ID."); return
        cur.execute("INSERT OR IGNORE INTO friends (vk_id,friend_id,since) VALUES (?,?,?)",
                    (vk_id,t,int(time.time())))
        cur.execute("INSERT OR IGNORE INTO friends (vk_id,friend_id,since) VALUES (?,?,?)",
                    (t,vk_id,int(time.time())))
        conn.commit(); send(peer_id, f"👥 +{t}")

def cmd_marry(vk_id, peer_id, args, send, *a):
    if not args: send(peer_id, "/marry <id>"); return
    try: t = int(args[0].replace('id','').strip())
    except: send(peer_id, "Неверный ID."); return
    cur.execute("SELECT vk_id FROM marriages WHERE partner_id=?", (vk_id,))
    if cur.fetchone(): send(peer_id, "Уже в браке."); return
    cur.execute("INSERT OR REPLACE INTO marriages (vk_id,partner_id,since) VALUES (?,?,?)",(vk_id,t,int(time.time())))
    cur.execute("INSERT OR REPLACE INTO marriages (vk_id,partner_id,since) VALUES (?,?,?)",(t,vk_id,int(time.time())))
    conn.commit(); unlock_ach(vk_id, 'married')
    send(peer_id, f"💍 Брак с {t}")

# ---------- КЛАН ----------
def cmd_clan_roles(vk_id, peer_id, args, send, *a):
    send(peer_id, "👑 Лидер / Офицер / Боец / Новобранец")

def cmd_clan_kick(vk_id, peer_id, args, send, *a):
    if not args: send(peer_id, "/clan_kick <id>"); return
    u = user_dict(vk_id)
    if not u['clan']: send(peer_id, "Не в клане."); return
    cur.execute("SELECT leader_id, members FROM clans WHERE name=?", (u['clan'],))
    r = cur.fetchone()
    if r[0] != vk_id: send(peer_id, "Только лидер."); return
    try: t = int(args[0].replace('id','').strip())
    except: send(peer_id, "Неверный ID."); return
    members = json.loads(r[1])
    if t in members: members.remove(t)
    cur.execute("UPDATE clans SET members=? WHERE name=?", (json.dumps(members), u['clan']))
    upd(t, clan=None)
    conn.commit(); send(peer_id, f"✅ Кикнут {t}")

def cmd_clan_chat(vk_id, peer_id, args, send, *a):
    if not args: send(peer_id, "/clan_chat <сообщение>"); return
    u = user_dict(vk_id)
    if not u['clan']: send(peer_id, "Не в клане."); return
    msg = ' '.join(args)
    cur.execute("SELECT members FROM clans WHERE name=?", (u['clan'],))
    for m in json.loads(cur.fetchone()[0]):
        if m == vk_id: continue
        try:
            __import__('bot').vk.messages.send(peer_id=m, random_id=random.randint(1,2**31),
                message=f"💬 [{u['clan']}] {u['nick']}: {msg}")
        except: pass
    send(peer_id, "✅ Отправлено.")

def cmd_clan_top(vk_id, peer_id, args, send, *a):
    cur.execute("SELECT name, bank, wars_won FROM clans ORDER BY wars_won DESC, bank DESC LIMIT 10")
    txt = "🏆 ТОП КЛАНОВ:\n"
    for i,(n,b,w) in enumerate(cur.fetchall(),1):
        txt += f"{i}. {n} — победы:{w} казна:{b}$\n"
    send(peer_id, txt)

# ---------- ПОБОЧКИ ----------
def cmd_side_quests(vk_id, peer_id, args, send, *a):
    send(peer_id, "🎯 Побочки: собери 5 пакетов / угон 3 машин / 3 гонки / 5 убийств / 3 ограбления")

def cmd_search(vk_id, peer_id, args, send, *a):
    if random.random() < 0.3:
        gain = random.randint(50,500); balance(vk_id, gain)
        send(peer_id, f"🔍 +{gain}$")
    else: send(peer_id, "🔍 Пусто.")

def cmd_explore(vk_id, peer_id, args, send, *a):
    ev = random.choice([
        ("🚶 NPC с подарком", 'money', 200),
        ("🚶 Банда: -20 HP", 'hp', -20),
        ("🚶 Заблудился", 'none', 0),
        ("🚶 Нашёл сумку", 'money', 100),
        ("🚶 Полиция: +1⭐", 'stars', 1),
    ])
    send(peer_id, ev[0])
    if ev[1]=='money': balance(vk_id, ev[2])
    elif ev[1]=='hp':
        u = user_dict(vk_id); upd(vk_id, health=max(0,u['health']+ev[2]))
    elif ev[1]=='stars':
        u = user_dict(vk_id); upd(vk_id, stars=min(u['stars']+1,6))

# ---------- РЕФЕРАЛКА ----------
def cmd_ref(vk_id, peer_id, args, send, *a):
    u = user_dict(vk_id)
    if not u['ref_code']:
        code = f"ref{vk_id}"; upd(vk_id, ref_code=code); u['ref_code'] = code
    send(peer_id, f"🎁 Код: {u['ref_code']}\n/ref_use {u['ref_code']}")

def cmd_ref_use(vk_id, peer_id, args, send, *a):
    if not args: send(peer_id, "/ref_use <код>"); return
    u = user_dict(vk_id)
    if u['ref_by']: send(peer_id, "Уже использовал."); return
    try: inviter = int(args[0].replace('ref',''))
    except: send(peer_id, "Неверный код."); return
    if inviter == vk_id: send(peer_id, "Свой нельзя."); return
    user_dict(inviter)
    upd(vk_id, ref_by=inviter)
    balance(inviter, 500); balance(vk_id, 100)
    send(peer_id, "🎁 +100$")

def cmd_history(vk_id, peer_id, args, send, *a):
    cur.execute("SELECT amount, reason, ts FROM transactions WHERE vk_id=? ORDER BY ts DESC LIMIT 10", (vk_id,))
    txt = "📜 ИСТОРИЯ:\n"
    for a_, r, ts in cur.fetchall():
        d = datetime.datetime.fromtimestamp(ts).strftime('%d.%m %H:%M')
        txt += f"{'+' if a_>=0 else ''}{a_}$ — {r} ({d})\n"
    send(peer_id, txt or "Пусто.")

# ---------- БЕЗОПАСНОСТЬ ----------
SPAM_COUNT = {}

def check_spam(vk_id):
    now = time.time()
    if vk_id in SPAM_COUNT and now - SPAM_COUNT[vk_id] < 2:
        cur.execute("INSERT OR REPLACE INTO mute (vk_id, until) VALUES (?,?)",
                    (vk_id, int(now)+30))
        conn.commit(); return False
    SPAM_COUNT[vk_id] = now; return True

def is_muted(vk_id):
    cur.execute("SELECT until FROM mute WHERE vk_id=?", (vk_id,))
    r = cur.fetchone()
    return bool(r and r[0] > int(time.time()))

def is_banned(vk_id):
    cur.execute("SELECT 1 FROM bans WHERE vk_id=?", (vk_id,))
    return bool(cur.fetchone())

def cmd_ban(vk_id, peer_id, args, send, owner, *a):
    if not owner: send(peer_id, "⛔ Владелец."); return
    if not args: send(peer_id, "/ban <id> [причина]"); return
    try: t = int(args[0].replace('id','').strip())
    except: send(peer_id, "Неверный ID."); return
    reason = ' '.join(args[1:]) or 'без причины'
    cur.execute("INSERT OR REPLACE INTO bans (vk_id,reason,ts) VALUES (?,?,?)",
                (t,reason,int(time.time())))
    conn.commit(); send(peer_id, f"⛔ {t}: {reason}")

def cmd_mute_admin(vk_id, peer_id, args, send, owner, *a):
    if not owner: send(peer_id, "⛔ Владелец."); return
    if len(args)<2 or not args[1].isdigit(): send(peer_id, "/mute_admin <id> <мин>"); return
    t = int(args[0].replace('id','').strip()); m = int(args[1])
    cur.execute("INSERT OR REPLACE INTO mute (vk_id,until) VALUES (?,?)",
                (t,int(time.time())+m*60))
    conn.commit(); send(peer_id, f"🔇 {t} на {m}м.")

# ---------- PREMIUM ----------
def cmd_premium(vk_id, peer_id, args, send, *a):
    cur.execute("SELECT until FROM premium WHERE vk_id=?", (vk_id,))
    r = cur.fetchone()
    if r and r[0] > int(time.time()):
        send(peer_id, f"💎 Premium: {(r[0]-int(time.time()))//86400} дней"); return
    if not args or args[0]!='buy':
        send(peer_id, "💎 /premium buy — 5000$/30 дней"); return
    u = user_dict(vk_id)
    if u['balance'] < 5000: send(peer_id, "5000$."); return
    balance(vk_id, -5000)
    cur.execute("INSERT OR REPLACE INTO premium (vk_id,until) VALUES (?,?)",
                (vk_id, int(time.time())+30*86400))
    conn.commit(); unlock_ach(vk_id, 'premium')
    send(peer_id, "💎 Premium активен!")

def has_premium(vk_id):
    cur.execute("SELECT until FROM premium WHERE vk_id=?", (vk_id,))
    r = cur.fetchone()
    return bool(r and r[0] > int(time.time()))

# ---------- ФРАКЦИИ ----------
def cmd_faction(vk_id, peer_id, args, send, *a):
    u = user_dict(vk_id)
    if not args:
        send(peer_id, f"🎭 Твоя: {u['faction'] or 'нет'}\nФракции: Картель / Мафия / Полиция"); return
    f = ' '.join(args).title()
    if f not in ['Картель','Мафия','Полиция']: send(peer_id, "Нет такой."); return
    upd(vk_id, faction=f)
    send(peer_id, f"🎭 Ты в: {f}")

# ---------- БЭКАП ----------
def backup_loop():
    while True:
        try:
            os.makedirs('backups', exist_ok=True)
            if os.path.exists('gta_bot.db'):
                shutil.copy('gta_bot.db', f'backups/gta_bot_{int(time.time())}.db')
                for f in sorted(os.listdir('backups'))[:-5]:
                    os.remove(f'backups/{f}')
        except: pass
        time.sleep(21600)

def start_backup():
    threading.Thread(target=backup_loop, daemon=True).start()

# ---------- РЕГИСТРАЦИЯ ----------
COMMANDS_EXT = {
    'duel': cmd_duel, 'duel_accept': cmd_duel_accept, 'duel_decline': cmd_duel_decline,
    'hospital': cmd_hospital, 'revive': cmd_revive,
    'market': cmd_market, 'buy_black': cmd_buy_black, 'sell_drugs': cmd_sell_drugs,
    'quests': cmd_quests, 'claim_quest': cmd_claim_quest,
    'hide': cmd_hide, 'bribe': cmd_bribe,
    'achievements': cmd_achievements,
    'stocks': cmd_stocks, 'stock_buy': cmd_stock_buy, 'stock_sell': cmd_stock_sell,
    'pay_tax': cmd_pay_tax, 'interest': cmd_interest, 'mine': cmd_mine,
    'auction': cmd_auction, 'auction_add': cmd_auction_add, 'bid': cmd_bid,
    'time': cmd_time, 'events': cmd_events, 'event_start': cmd_event_start,
    'refuel': cmd_refuel, 'repair': cmd_repair,
    'pet': cmd_pet, 'friend': cmd_friend, 'marry': cmd_marry,
    'clan_roles': cmd_clan_roles, 'clan_kick': cmd_clan_kick,
    'clan_chat': cmd_clan_chat, 'clan_top': cmd_clan_top,
    'side_quests': cmd_side_quests, 'search': cmd_search, 'explore': cmd_explore,
    'ref': cmd_ref, 'ref_use': cmd_ref_use, 'history': cmd_history,
    'ban': cmd_ban, 'mute_admin': cmd_mute_admin,
    'premium': cmd_premium, 'faction': cmd_faction,
}

GAME_ACTIONS_TO_QUEST = {
    'steal':'steal','hack':'hack','work':'work','rob':'rob',
    'race':'race','feed':'feed','kill':'kill','slots':'slots',
    'bank_rob':'heist','heist':'heist',
}

CRIME_ACTIONS = {'steal','hack','rob','kill','drugs','atm_hack','bank_rob','heist'}
