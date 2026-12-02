import random, json, time, datetime
import inspect
import vk_api
from vk_api.longpoll import VkLongPoll, VkEventType
from vk_api.keyboard import VkKeyboard, VkKeyboardColor
from database import conn, cur
from config import TOKEN, GROUP_ID, OWNER_ID
from story_data import STORY, MANDATORY_START
from map_data import DISTRICTS, LOCATION_DESC
from weather import get_weather_text
import modules
from modules import (
    user_dict, check_death, hospital_check, police_raid,
    progress_quest, check_spam, is_muted, is_banned, has_premium,
    start_backup, CRIME_ACTIONS, GAME_ACTIONS_TO_QUEST,
)

vk_session = vk_api.VkApi(token=TOKEN)
vk = vk_session.get_api()
longpoll = VkLongPoll(vk_session)

# ---------- СТАРТ ----------
def check_token():
    if not TOKEN:
        print("[Bothost] ❌ TOKEN не задан!"); return False
    try:
        vk.groups.getById(group_id=GROUP_ID)
        print(f"[Bothost] ✅ OK. GROUP={GROUP_ID} OWNER={OWNER_ID}")
        return True
    except Exception as e:
        print(f"[Bothost] ❌ {e}"); return False

if not check_token(): raise SystemExit(1)
start_backup()

# ---------- HELPERS ----------
def send(peer_id, text, kb=None):
    vk.messages.send(peer_id=peer_id, message=text,
                     random_id=random.randint(1,2**31),
                     keyboard=kb.get_keyboard() if kb else None)

def get_user(vk_id):
    cur.execute("SELECT * FROM users WHERE vk_id=?", (vk_id,))
    u = cur.fetchone()
    if not u:
        cur.execute("INSERT INTO users (vk_id) VALUES (?)", (vk_id,))
        conn.commit()
        cur.execute("SELECT * FROM users WHERE vk_id=?", (vk_id,))
        u = cur.fetchone()
    return u

def update_user(vk_id, **kw):
    cur.execute(f"UPDATE users SET {', '.join(k+'=?' for k in kw)} WHERE vk_id=?",
                list(kw.values())+[vk_id]); conn.commit()

def add_balance(vk_id, amount):
    u = get_user(vk_id)
    update_user(vk_id, balance=max(0, u[2]+amount))

def add_xp(vk_id, amount):
    u = get_user(vk_id)
    xp = u[12]+amount; lvl = u[11]
    while xp >= lvl*100:
        xp -= lvl*100; lvl += 1; add_balance(vk_id, lvl*50)
    update_user(vk_id, xp=xp, level=lvl)

def game_is_open():
    cur.execute("SELECT value FROM settings WHERE key='game_open'")
    return cur.fetchone()[0] == '1'

def get_release_date():
    cur.execute("SELECT value FROM settings WHERE key='release_date'")
    return cur.fetchone()[0]

# ---------- ДОЛЖНОСТИ И ТЕСТ ----------
def get_rank(vk_id):
    u = get_user(vk_id); return u[27] if len(u)>27 else 0

def has_test_access(vk_id):
    u = get_user(vk_id); return len(u)>28 and u[28]==1

def is_owner(vk_id):
    return vk_id == OWNER_ID and OWNER_ID != 0

def is_admin(vk_id):
    if is_owner(vk_id): return True
    u = get_user(vk_id)
    return u[7] in ('Администратор','Модератор')

def can_grant_test(vk_id):
    if is_owner(vk_id): return True
    return 20 <= get_rank(vk_id) <= 100

def can_access_game(vk_id):
    u = get_user(vk_id)
    if len(u)>28 and u[28]==1: return True, "tester"
    if not game_is_open(): return False, "closed"
    if not (u[4] and u[5] and u[6]): return False, "purchases"
    return True, "ok"

PRE_RELEASE_COMMANDS = {
    'start','help','profile','nick','release',
    'buy_ps5','buy_gta6','register_psn',
    'staff','roles','role','set_role','set_rank',
    'grant_test','revoke_test','test_list','test_access',
    'set_release','open_game','close_game','give_money',
    'time','events','history','achievements',
}

def is_command_allowed(vk_id, cmd):
    if is_owner(vk_id) or has_test_access(vk_id): return True
    if cmd in PRE_RELEASE_COMMANDS: return True
    return game_is_open()

def require_game_open(handler):
    def w(vk_id, peer_id, args):
        ok, reason = can_access_game(vk_id)
        if ok: return handler(vk_id, peer_id, args)
        if reason=="closed":
            send(peer_id, f"🔒 GTA 6 закрыта. {get_release_date() or 'дата не назначена'}")
        else:
            send(peer_id, "Нужны: PS5 + PSN + GTA 6.")
    return w

# ---------- KEYBOARDS ----------
def kb_main():
    k = VkKeyboard()
    k.add_button('🛒 Магазин', color=VkKeyboardColor.PRIMARY)
    k.add_button('👤 Профиль', color=VkKeyboardColor.SECONDARY)
    k.add_button('🎮 Играть', color=VkKeyboardColor.POSITIVE)
    k.add_line()
    k.add_button('💼 Работа', color=VkKeyboardColor.SECONDARY)
    k.add_button('🚗 Машины', color=VkKeyboardColor.SECONDARY)
    k.add_button('🏠 Дома', color=VkKeyboardColor.SECONDARY)
    k.add_line()
    k.add_button('👥 Кланы', color=VkKeyboardColor.SECONDARY)
    k.add_button('🎰 Казино', color=VkKeyboardColor.SECONDARY)
    k.add_button('ℹ️ Помощь', color=VkKeyboardColor.SECONDARY)
    return k

def kb_shop():
    k = VkKeyboard()
    k.add_button('Купить PS5 (150$)', color=VkKeyboardColor.PRIMARY)
    k.add_button('Купить GTA 6 (50$)', color=VkKeyboardColor.PRIMARY)
    k.add_line(); k.add_button('Назад', color=VkKeyboardColor.SECONDARY)
    return k

def kb_game():
    k = VkKeyboard()
    k.add_button('🕵️ Украсть', color=VkKeyboardColor.NEGATIVE)
    k.add_button('💻 Взломать', color=VkKeyboardColor.NEGATIVE)
    k.add_button('🔫 Убить', color=VkKeyboardColor.NEGATIVE)
    k.add_line()
    k.add_button('🚨 Розыск', color=VkKeyboardColor.SECONDARY)
    k.add_button('🏥 Лечиться', color=VkKeyboardColor.POSITIVE)
    k.add_button('Назад', color=VkKeyboardColor.SECONDARY)
    return k

# ---------- БАЗОВЫЕ ----------
def cmd_start(vk_id, peer_id, args):
    u = get_user(vk_id)
    send(peer_id,
         f"🎮 GTA VI VK BOT\n\n💰 {u[2]}$\n"
         f"📅 Релиз: {get_release_date() or 'не назначен'}\n"
         f"🎮 Статус: {'🟢 ОТКРЫТА' if game_is_open() else '🔴 ЗАКРЫТА'}",
         kb_main())

def cmd_release(vk_id, peer_id, args):
    send(peer_id,
         f"📅 Релиз: {get_release_date() or 'не назначен'}\n"
         f"🎮 {'🟢 ОТКРЫТА' if game_is_open() else '🔴 ЗАКРЫТА'}\n\n"
         f"/buy_ps5 → /register_psn → /buy_gta6")

def cmd_help(vk_id, peer_id, args):
    if not game_is_open() and not has_test_access(vk_id) and not is_owner(vk_id):
        send(peer_id, "📖 До релиза:\n/buy_ps5 /register_psn /buy_gta6 /release /profile")
        return
    send(peer_id,
         "📖 КОМАНДЫ:\n"
         "/profile /nick /top /daily /achievements /history /ref\n"
         "/buy_ps5 /register_psn /buy_gta6\n"
         "/steal /hack /rob /kill /drugs /atm_hack /bank_rob /heist\n"
         "/work /jobs /job\n"
         "/cars /buy_car /garage /race /refuel /repair\n"
         "/houses /buy_house /business /buy_business /collect\n"
         "/clan /clan_create /clan_join /clan_top /clan_chat\n"
         "/casino /slots /roulette /blackjack /lottery\n"
         "/bank /deposit /withdraw /interest /mine\n"
         "/stocks /stock_buy /stock_sell /auction /bid\n"
         "/market /buy_black /sell_drugs\n"
         "/quests /claim_quest /search /explore\n"
         "/duel /hospital /revive /wanted /hide /bribe\n"
         "/time /events /travel /map /weather\n"
         "/premium /faction /pet /friend /marry\n"
         "/story /story_chapter /mission /story_progress\n"
         "/play\n\n"
         "🛠️ /staff /roles /set_role /set_rank /grant_test /revoke_test\n"
         "/set_release /open_game /close_game /give_money /event_start /ban /mute_admin")

def cmd_profile(vk_id, peer_id, args):
    u = get_user(vk_id)
    rank = u[27] if len(u)>27 else 0
    test = "✅" if (len(u)>28 and u[28]) else "❌"
    cur.execute("SELECT COUNT(*) FROM story_progress WHERE vk_id=? AND completed=1", (vk_id,))
    story_done = cur.fetchone()[0]
    cur.execute("SELECT location FROM player_location WHERE vk_id=?", (vk_id,))
    lr = cur.fetchone(); loc = lr[0] if lr else "Хэмлет"
    send(peer_id,
         f"👤 {u[1]} [{u[7]}]\n"
         f"💰 {u[2]}$ (банк {u[3]}$)\n"
         f"⭐ Ур.{u[11]} ({u[12]}/{u[11]*100})\n"
         f"❤️ {u[9]}/100 🛡️ {u[10]}/100 🚨 {u[8]}⭐\n"
         f"🎮 PS5:{'✅' if u[4] else '❌'} PSN:{'✅' if u[5] else '❌'} GTA6:{'✅' if u[6] else '❌'}\n"
         f"🚗 {u[14] or '—'} 🏠 {u[16] or '—'}\n"
         f"👥 {u[20] or '—'} 💼 {u[21] or '—'}\n"
         f"🛠️ Должность: {rank} | 🧪 Тест: {test}\n"
         f"📖 Сюжет: {story_done}/91 | 📍 {loc}\n"
         f"🌦️ {get_weather_text()}")

def cmd_nick(vk_id, peer_id, args):
    if not args: send(peer_id, "/nick <ник>"); return
    update_user(vk_id, nick=' '.join(args)[:20])
    send(peer_id, f"✅ Ник: {' '.join(args)[:20]}")

def cmd_daily(vk_id, peer_id, args):
    u = get_user(vk_id); now = int(time.time())
    if now - u[23] < 86400:
        send(peer_id, f"⏳ {(86400-(now-u[23]))//3600}ч"); return
    bonus = 100 + u[11]*20
    add_balance(vk_id, bonus); update_user(vk_id, last_daily=now); add_xp(vk_id, 20)
    send(peer_id, f"🎁 +{bonus}$")

def cmd_top(vk_id, peer_id, args):
    cur.execute("SELECT nick, balance, level FROM users ORDER BY balance DESC LIMIT 10")
    txt = "🏆 ТОП-10:\n"
    for i, r in enumerate(cur.fetchall(), 1):
        txt += f"{i}. {r[0]} — {r[1]}$ (ур.{r[2]})\n"
    send(peer_id, txt)

# ---------- МАГАЗИН ----------
def cmd_shop(vk_id, peer_id, args): send(peer_id, "🛒 Магазин:", kb_shop())

def cmd_buy_ps5(vk_id, peer_id, args):
    u = get_user(vk_id)
    if u[4]: send(peer_id, "Уже есть PS5."); return
    if u[2] < 150: send(peer_id, "150$."); return
    update_user(vk_id, balance=u[2]-150, ps5=1)
    send(peer_id, "✅ PS5! /register_psn")

def cmd_buy_gta6(vk_id, peer_id, args):
    u = get_user(vk_id)
    if not u[4]: send(peer_id, "/buy_ps5"); return
    if not u[5]: send(peer_id, "/register_psn"); return
    if u[6]: send(peer_id, "Уже есть GTA 6."); return
    if u[2] < 50: send(peer_id, "50$."); return
    update_user(vk_id, balance=u[2]-50, gta6_bought=1)
    send(peer_id, f"✅ GTA 6! Жди: {get_release_date() or '—'}")

def cmd_register_psn(vk_id, peer_id, args):
    u = get_user(vk_id)
    if not u[4]: send(peer_id, "/buy_ps5"); return
    if u[5]: send(peer_id, "Уже в PSN."); return
    update_user(vk_id, psn_registered=1)
    send(peer_id, "✅ PSN!")

# ---------- ОРУЖИЕ / ЕДА ----------
WEAPONS = {'пистолет':(100,10),'smg':(500,20),'дробовик':(1000,40),'винтовка':(2500,60),'рпг':(10000,100)}
FOOD = {'бургер':(10,20),'пицца':(25,40),'аптечка':(50,100)}

def cmd_weapons(vk_id, peer_id, args):
    send(peer_id, "🔫 Оружие:\n" + "\n".join(f"/buy_weapon {n} — {p}$" for n,(p,d) in WEAPONS.items()))

def cmd_buy_weapon(vk_id, peer_id, args):
    if not args: send(peer_id, "/buy_weapon <n>"); return
    n = ' '.join(args).lower()
    if n not in WEAPONS: send(peer_id, "Нет такого."); return
    p, d = WEAPONS[n]; u = get_user(vk_id)
    if u[2] < p: send(peer_id, f"{p}$."); return
    w = json.loads(u[19] or '{}'); w[n] = w.get(n,0)+1
    update_user(vk_id, balance=u[2]-p, weapons=json.dumps(w))
    send(peer_id, f"✅ {n}")

def cmd_food(vk_id, peer_id, args):
    send(peer_id, "🍔 Еда:\n" + "\n".join(f"/buy_food {n} — {p}$" for n,(p,h) in FOOD.items()))

def cmd_buy_food(vk_id, peer_id, args):
    if not args: send(peer_id, "/buy_food <n>"); return
    n = ' '.join(args).lower()
    if n not in FOOD: send(peer_id, "Нет."); return
    p, h = FOOD[n]; u = get_user(vk_id)
    if u[2] < p: send(peer_id, f"{p}$."); return
    f = json.loads(u[20] or '{}'); f[n] = f.get(n,0)+1
    update_user(vk_id, balance=u[2]-p, food=json.dumps(f))
    send(peer_id, f"✅ {n}")

def cmd_feed(vk_id, peer_id, args):
    u = get_user(vk_id)
    f = json.loads(u[20] or '{}')
    if not f: send(peer_id, "/food"); return
    n = list(f.keys())[0]; f[n] -= 1
    if f[n] <= 0: del f[n]
    hp = FOOD[n][1]
    update_user(vk_id, food=json.dumps(f), health=min(100, u[9]+hp))
    send(peer_id, f"🍔 {n}. HP {min(100,u[9]+hp)}")

def cmd_armor(vk_id, peer_id, args):
    u = get_user(vk_id)
    if u[2] < 500: send(peer_id, "500$."); return
    update_user(vk_id, balance=u[2]-500, armor=100)
    send(peer_id, "🛡️ Броня 100.")

# ---------- РАБОТЫ ----------
JOBS = {'курьер':(50,150,300),'таксист':(100,300,600),'строитель':(200,500,900),
        'программист':(300,800,1800),'хакер':(500,1500,3600)}

def cmd_jobs(vk_id, peer_id, args):
    send(peer_id, "💼 Работы:\n" + "\n".join(f"{n}: {mn}-{mx}$" for n,(mn,mx,cd) in JOBS.items()))

def cmd_job(vk_id, peer_id, args):
    if not args:
        u = get_user(vk_id); send(peer_id, f"Работа: {u[22] or 'нет'}"); return
    n = ' '.join(args).lower()
    if n not in JOBS: send(peer_id, "Нет."); return
    update_user(vk_id, job=n); send(peer_id, f"✅ {n}")

def cmd_work(vk_id, peer_id, args):
    u = get_user(vk_id)
    if not u[22]: send(peer_id, "/jobs"); return
    mn, mx, cd = JOBS[u[22]]; now = int(time.time())
    if has_premium(vk_id): cd = cd // 2
    if now - u[24] < cd:
        send(peer_id, f"⏳ {(cd-(now-u[24]))//60}м"); return
    s = random.randint(mn, mx); add_balance(vk_id, s)
    update_user(vk_id, last_work=now); add_xp(vk_id, 15)
    send(peer_id, f"💼 +{s}$")

# ---------- КРИМИНАЛ ----------
@require_game_open
def cmd_steal(vk_id, peer_id, args):
    u = get_user(vk_id)
    if u[8] >= 6: send(peer_id, "🚨 Розыск!"); return
    if random.random() < 0.6:
        loot = random.randint(20,100); add_balance(vk_id, loot)
        update_user(vk_id, stars=min(u[8]+1,6)); add_xp(vk_id, 10)
        send(peer_id, f"🕵️ +{loot}$ ({min(u[8]+1,6)}⭐)")
    else:
        update_user(vk_id, stars=min(u[8]+2,6))
        send(peer_id, f"❌ {min(u[8]+2,6)}⭐")

@require_game_open
def cmd_hack(vk_id, peer_id, args):
    u = get_user(vk_id)
    if u[8] >= 6: send(peer_id, "🚨"); return
    if random.random() < 0.4:
        loot = random.randint(50,200); add_balance(vk_id, loot)
        update_user(vk_id, stars=min(u[8]+2,6))
        send(peer_id, f"💻 +{loot}$")
    else:
        update_user(vk_id, stars=min(u[8]+3,6))
        send(peer_id, "❌")

@require_game_open
def cmd_rob(vk_id, peer_id, args):
    u = get_user(vk_id)
    if u[8] >= 5: send(peer_id, "🚨"); return
    if random.random() < 0.5:
        loot = random.randint(100,400); add_balance(vk_id, loot)
        update_user(vk_id, stars=min(u[8]+2,6))
        send(peer_id, f"🏪 +{loot}$")
    else:
        update_user(vk_id, stars=min(u[8]+3,6)); send(peer_id, "❌ +3⭐")

@require_game_open
def cmd_kill(vk_id, peer_id, args):
    u = get_user(vk_id)
    if u[8] >= 6: send(peer_id, "🚨"); return
    if random.random() < 0.5:
        update_user(vk_id, stars=min(u[8]+2,6))
        send(peer_id, "🔫 +2⭐")
    else:
        update_user(vk_id, health=max(0,u[9]-30), stars=min(u[8]+1,6))
        send(peer_id, "💥 -30HP")
    check_death(vk_id, peer_id)

@require_game_open
def cmd_drugs(vk_id, peer_id, args):
    u = get_user(vk_id)
    if u[8] >= 5: send(peer_id, "🚨"); return
    if random.random() < 0.5:
        loot = random.randint(200,600); add_balance(vk_id, loot)
        update_user(vk_id, stars=min(u[8]+2,6))
        send(peer_id, f"💊 +{loot}$")
    else:
        update_user(vk_id, stars=min(u[8]+2,6)); send(peer_id, "❌")

@require_game_open
def cmd_atm_hack(vk_id, peer_id, args):
    u = get_user(vk_id)
    if u[8] >= 5: send(peer_id, "🚨"); return
    if random.random() < 0.35:
        loot = random.randint(300,900); add_balance(vk_id, loot)
        update_user(vk_id, stars=min(u[8]+3,6))
        send(peer_id, f"🏧 +{loot}$")
    else:
        update_user(vk_id, stars=min(u[8]+4,6)); send(peer_id, "❌")

@require_game_open
def cmd_bank_rob(vk_id, peer_id, args):
    u = get_user(vk_id)
    if u[8] >= 6: send(peer_id, "🚨"); return
    if u[2] < 1000: send(peer_id, "1000$."); return
    add_balance(vk_id, -1000)
    if random.random() < 0.3:
        loot = random.randint(3000,8000); add_balance(vk_id, loot)
        update_user(vk_id, stars=5)
        send(peer_id, f"🏦 +{loot}$")
    else:
        update_user(vk_id, stars=6, health=max(0,u[9]-50))
        send(peer_id, "❌ 6⭐ -50HP")
    check_death(vk_id, peer_id)

@require_game_open
def cmd_heist(vk_id, peer_id, args):
    u = get_user(vk_id)
    if u[11] < 5: send(peer_id, "Нужен 5+ ур."); return
    if u[2] < 5000: send(peer_id, "5000$."); return
    add_balance(vk_id, -5000)
    if random.random() < 0.4:
        loot = random.randint(10000,25000); add_balance(vk_id, loot)
        update_user(vk_id, stars=6); add_xp(vk_id, 200)
        send(peer_id, f"💎 +{loot}$")
    else:
        update_user(vk_id, stars=6, health=max(0,u[9]-80))
        send(peer_id, "❌")
    check_death(vk_id, peer_id)

# ---------- РОЗЫСК ----------
def cmd_wanted(vk_id, peer_id, args):
    u = get_user(vk_id); send(peer_id, f"🚨 {u[8]}/6⭐, штраф {u[8]*200}$")

def cmd_surrender(vk_id, peer_id, args):
    u = get_user(vk_id); fine = u[8]*200
    if u[2] < fine: send(peer_id, f"{fine}$."); return
    update_user(vk_id, balance=u[2]-fine, stars=0, jail_until=int(time.time())+300)
    send(peer_id, f"🚔 -{fine}$, 5 мин.")

def cmd_bail(vk_id, peer_id, args):
    u = get_user(vk_id); fine = u[8]*300
    if u[2] < fine: send(peer_id, f"{fine}$."); return
    update_user(vk_id, balance=u[2]-fine, stars=0, jail_until=0)
    send(peer_id, f"✅ -{fine}$")

def cmd_pay_fine(vk_id, peer_id, args): cmd_bail(vk_id, peer_id, args)

# ---------- ТРАНСПОРТ ----------
CARS = {'sedan':(500,1),'coupe':(2000,2),'sport':(10000,3),'super':(50000,4),'hyper':(200000,5)}

def cmd_cars(vk_id, peer_id, args):
    send(peer_id, "🚗:\n" + "\n".join(f"/buy_car {n} — {p}$" for n,(p,s) in CARS.items()))

def cmd_buy_car(vk_id, peer_id, args):
    if not args: send(peer_id, "/buy_car <n>"); return
    n = ' '.join(args).lower()
    if n not in CARS: send(peer_id, "Нет."); return
    p, _ = CARS[n]; u = get_user(vk_id)
    if u[2] < p: send(peer_id, f"{p}$."); return
    cars = json.loads(u[16] or '[]'); cars.append(n)
    update_user(vk_id, balance=u[2]-p, cars=json.dumps(cars), car=n)
    send(peer_id, f"🚗 {n}")

def cmd_garage(vk_id, peer_id, args):
    u = get_user(vk_id); cars = json.loads(u[16] or '[]')
    send(peer_id, f"🏎️ {len(cars)}: {', '.join(cars) or '—'}")

def cmd_sell_car(vk_id, peer_id, args):
    if not args: send(peer_id, "/sell_car <n>"); return
    n = ' '.join(args).lower(); u = get_user(vk_id)
    cars = json.loads(u[16] or '[]')
    if n not in cars: send(peer_id, "Нет."); return
    cars.remove(n); refund = CARS[n][0]//2
    add_balance(vk_id, refund)
    update_user(vk_id, cars=json.dumps(cars), car=cars[-1] if cars else None)
    send(peer_id, f"💰 {refund}$")

@require_game_open
def cmd_race(vk_id, peer_id, args):
    u = get_user(vk_id)
    if not u[14]: send(peer_id, "/cars"); return
    if u[2] < 100: send(peer_id, "100$."); return
    add_balance(vk_id, -100)
    speed = CARS.get(u[14], (0,1))[1]
    if random.random() < 0.4 + speed*0.1:
        loot = 200 + speed*150; add_balance(vk_id, loot); add_xp(vk_id, 25)
        send(peer_id, f"🏁 +{loot}$")
    else: send(peer_id, "🏁 Проиграл.")

# ---------- НЕДВИЖИМОСТЬ ----------
HOUSES = {'квартира':(5000,10),'дом':(20000,50),'вилла':(100000,200),'особняк':(500000,1000)}
BUSINESSES = {'ларёк':(10000,100),'магазин':(50000,500),'завод':(200000,2000),'корпорация':(1000000,10000)}

def cmd_houses(vk_id, peer_id, args):
    send(peer_id, "🏠:\n" + "\n".join(f"/buy_house {n} — {p}$" for n,(p,i) in HOUSES.items()))

def cmd_buy_house(vk_id, peer_id, args):
    if not args: send(peer_id, "/buy_house <n>"); return
    n = ' '.join(args).lower()
    if n not in HOUSES: send(peer_id, "Нет."); return
    p, _ = HOUSES[n]; u = get_user(vk_id)
    if u[2] < p: send(peer_id, f"{p}$."); return
    update_user(vk_id, balance=u[2]-p, house=n); send(peer_id, f"🏠 {n}")

def cmd_business(vk_id, peer_id, args):
    send(peer_id, "💼:\n" + "\n".join(f"/buy_business {n} — {p}$" for n,(p,i) in BUSINESSES.items()))

def cmd_buy_business(vk_id, peer_id, args):
    if not args: send(peer_id, "/buy_business <n>"); return
    n = ' '.join(args).lower()
    if n not in BUSINESSES: send(peer_id, "Нет."); return
    p, _ = BUSINESSES[n]; u = get_user(vk_id)
    if u[2] < p: send(peer_id, f"{p}$."); return
    bs = json.loads(u[18] or '[]'); bs.append(n)
    update_user(vk_id, balance=u[2]-p, businesses=json.dumps(bs))
    send(peer_id, f"💼 {n}")

def cmd_collect(vk_id, peer_id, args):
    u = get_user(vk_id); now = int(time.time())
    if now - u[26] < 3600:
        send(peer_id, f"⏳ {(3600-(now-u[26]))//60}м"); return
    total = 0
    if u[17]: total += HOUSES[u[17]][1]
    for b in json.loads(u[18] or '[]'): total += BUSINESSES[b][1]
    if total == 0: send(peer_id, "Нет недвижимости."); return
    add_balance(vk_id, total); update_user(vk_id, last_collect=now)
    send(peer_id, f"💰 +{total}$")

# ---------- КЛАНЫ ----------
def cmd_clan_create(vk_id, peer_id, args):
    if not args: send(peer_id, "/clan_create <название>"); return
    n = ' '.join(args)[:20]; u = get_user(vk_id)
    if u[21]: send(peer_id, "Уже в клане."); return
    if u[2] < 5000: send(peer_id, "5000$."); return
    cur.execute("SELECT name FROM clans WHERE name=?", (n,))
    if cur.fetchone(): send(peer_id, "Существует."); return
    add_balance(vk_id, -5000)
    cur.execute("INSERT INTO clans (name,leader_id,members) VALUES (?,?,?)",
                (n,vk_id,json.dumps([vk_id])))
    update_user(vk_id, clan=n)
    conn.commit(); send(peer_id, f"👥 «{n}» создан!")

def cmd_clan_join(vk_id, peer_id, args):
    if not args: send(peer_id, "/clan_join <n>"); return
    n = ' '.join(args); u = get_user(vk_id)
    if u[21]: send(peer_id, "Уже в клане."); return
    cur.execute("SELECT members FROM clans WHERE name=?", (n,))
    r = cur.fetchone()
    if not r: send(peer_id, "Нет."); return
    m = json.loads(r[0]); m.append(vk_id)
    cur.execute("UPDATE clans SET members=? WHERE name=?", (json.dumps(m),n))
    update_user(vk_id, clan=n); conn.commit()
    send(peer_id, f"✅ В «{n}»")

def cmd_clan_leave(vk_id, peer_id, args):
    u = get_user(vk_id)
    if not u[21]: send(peer_id, "Не в клане."); return
    cur.execute("SELECT members FROM clans WHERE name=?", (u[21],))
    m = json.loads(cur.fetchone()[0])
    if vk_id in m: m.remove(vk_id)
    cur.execute("UPDATE clans SET members=? WHERE name=?", (json.dumps(m),u[21]))
    update_user(vk_id, clan=None); conn.commit()
    send(peer_id, "Вышел.")

def cmd_clan(vk_id, peer_id, args):
    u = get_user(vk_id)
    if not u[21]:
        send(peer_id, "/clan_create <n>\n/clan_join <n>"); return
    cur.execute("SELECT * FROM clans WHERE name=?", (u[21],))
    c = cur.fetchone()
    send(peer_id, f"👥 «{c[0]}»\nУчастников: {len(json.loads(c[2]))}\nКазна: {c[3]}$\nПобед: {c[5]}")

def cmd_clan_war(vk_id, peer_id, args):
    if not args: send(peer_id, "/clan_war <клан>"); return
    n = ' '.join(args); u = get_user(vk_id)
    if not u[21]: send(peer_id, "Нет клана."); return
    cur.execute("SELECT members FROM clans WHERE name IN (?,?)", (u[21], n))
    rs = cur.fetchall()
    if len(rs) < 2: send(peer_id, "Нет."); return
    a, b = len(json.loads(rs[0][0])), len(json.loads(rs[1][0]))
    if random.random() < a/(a+b):
        cur.execute("UPDATE clans SET wars_won=wars_won+1 WHERE name=?", (u[21],))
        conn.commit(); send(peer_id, f"🏆 «{u[21]}» победил!")
    else: send(peer_id, f"💀 «{n}» победил.")

# ---------- КАЗИНО ----------
@require_game_open
def cmd_slots(vk_id, peer_id, args):
    u = get_user(vk_id); bet = int(args[0]) if args and args[0].isdigit() else 100
    if u[2] < bet: send(peer_id, "Мало."); return
    add_balance(vk_id, -bet)
    s = [random.choice(['🍒','🍋','🍊','💎','7️⃣']) for _ in range(3)]
    if s[0]==s[1]==s[2]:
        win = bet*(10 if s[0]=='7️⃣' else 5); add_balance(vk_id, win)
        send(peer_id, f"🎰 {' '.join(s)} ДЖЕКПОТ +{win}$")
    elif s[0]==s[1] or s[1]==s[2]:
        add_balance(vk_id, bet*2); send(peer_id, f"🎰 {' '.join(s)} +{bet}$")
    else: send(peer_id, f"🎰 {' '.join(s)} -{bet}$")

@require_game_open
def cmd_roulette(vk_id, peer_id, args):
    u = get_user(vk_id); bet = int(args[0]) if args and args[0].isdigit() else 100
    if u[2] < bet: send(peer_id, "Мало."); return
    add_balance(vk_id, -bet); n = random.randint(0,36)
    if n == 0: send(peer_id, "🎡 0 -" + str(bet) + "$")
    elif n % 2 == 0:
        add_balance(vk_id, bet*2); send(peer_id, f"🎡 {n} +{bet}$")
    else: send(peer_id, f"🎡 {n} -{bet}$")

@require_game_open
def cmd_blackjack(vk_id, peer_id, args):
    u = get_user(vk_id); bet = int(args[0]) if args and args[0].isdigit() else 100
    if u[2] < bet: send(peer_id, "Мало."); return
    add_balance(vk_id, -bet)
    you, dealer = random.randint(15,21), random.randint(15,21)
    if you > dealer:
        add_balance(vk_id, bet*2); send(peer_id, f"🃏 {you}/{dealer} +{bet}$")
    elif you == dealer:
        add_balance(vk_id, bet); send(peer_id, f"🃏 Ничья {you}")
    else: send(peer_id, f"🃏 {you}/{dealer} -{bet}$")

@require_game_open
def cmd_lottery(vk_id, peer_id, args):
    u = get_user(vk_id)
    if u[2] < 50: send(peer_id, "50$."); return
    add_balance(vk_id, -50)
    if random.random() < 0.05:
        add_balance(vk_id, 10000); send(peer_id, "🎟️ +10000$")
    else: send(peer_id, "🎟️ Пусто.")

@require_game_open
def cmd_casino(vk_id, peer_id, args):
    send(peer_id, "🎰 /slots /roulette /blackjack /lottery <ставка>")

# ---------- БАНК ----------
def cmd_bank(vk_id, peer_id, args):
    u = get_user(vk_id)
    send(peer_id, f"🏦 Наличные {u[2]}$ | Банк {u[3]}$\n/deposit /withdraw")

def cmd_deposit(vk_id, peer_id, args):
    if not args or not args[0].isdigit(): send(peer_id, "/deposit <сумма>"); return
    s = int(args[0]); u = get_user(vk_id)
    if u[2] < s: send(peer_id, "Мало."); return
    update_user(vk_id, balance=u[2]-s, bank=u[3]+s)
    send(peer_id, f"✅ +{s}$")

def cmd_withdraw(vk_id, peer_id, args):
    if not args or not args[0].isdigit(): send(peer_id, "/withdraw <сумма>"); return
    s = int(args[0]); u = get_user(vk_id)
    if u[3] < s: send(peer_id, "Мало в банке."); return
    update_user(vk_id, balance=u[2]+s, bank=u[3]-s)
    send(peer_id, f"✅ -{s}$")

# ---------- ЗДОРОВЬЕ ----------
def cmd_heal(vk_id, peer_id, args):
    u = get_user(vk_id)
    if u[2] < 50: send(peer_id, "50$."); return
    update_user(vk_id, balance=u[2]-50, health=100)
    send(peer_id, "🏥 HP 100.")

# ---------- ИГРА ----------
def cmd_play(vk_id, peer_id, args):
    ok, reason = can_access_game(vk_id)
    if not ok:
        if reason == "closed":
            send(peer_id, f"🔒 {get_release_date() or 'дата не назначена'}")
        else: send(peer_id, "Нужны PS5 + PSN + GTA 6.")
        return
    cur.execute("SELECT COUNT(*) FROM story_progress WHERE vk_id=? AND completed=1", (vk_id,))
    if cur.fetchone()[0] < len(MANDATORY_START):
        send(peer_id, "⚠️ Сначала стартовые миссии:\n" +
             "\n".join("/mission "+m for m in MANDATORY_START))
        return
    tag = " 🧪 ТЕСТ" if reason == "tester" else ""
    send(peer_id, f"🎮 Меню{tag}:", kb_game())

# ---------- СЮЖЕТ ----------
def check_mandatory(vk_id):
    cur.execute("SELECT COUNT(*) FROM story_progress WHERE vk_id=? AND completed=1", (vk_id,))
    return cur.fetchone()[0] >= len(MANDATORY_START)

def cmd_story(vk_id, peer_id, args):
    if not game_is_open() and not has_test_access(vk_id) and not is_owner(vk_id):
        send(peer_id, "🔒 После релиза."); return
    txt = "📖 СЮЖЕТ (5 глав, 91 миссия):\n\n"
    for c, d in STORY.items():
        txt += f"{d['title']}\n📍 {d['location']} | {len(d['missions'])} миссий\n\n"
    txt += "/story_chapter <1-5>"
    send(peer_id, txt)

def cmd_story_chapter(vk_id, peer_id, args):
    if not game_is_open() and not has_test_access(vk_id) and not is_owner(vk_id):
        send(peer_id, "🔒"); return
    if not args: send(peer_id, "/story_chapter <1-5>"); return
    c = args[0]
    if c not in STORY: send(peer_id, "1-5."); return
    d = STORY[c]
    cur.execute("SELECT mission_id, completed FROM story_progress WHERE vk_id=?", (vk_id,))
    done = dict(cur.fetchall())
    txt = f"{d['title']}\n\n"
    for m in d['missions']:
        mark = "✅" if done.get(m['id']) else "⬜"
        txt += f"{mark} {m['name']}\n"
    txt += f"\n/mission <id>"
    send(peer_id, txt)

def cmd_mission(vk_id, peer_id, args):
    if not game_is_open() and not has_test_access(vk_id) and not is_owner(vk_id):
        send(peer_id, "🔒"); return
    if not args: send(peer_id, "/mission <id>"); return
    mid = args[0]; found = None
    for c, d in STORY.items():
        for m in d['missions']:
            if m['id'] == mid: found = (c, m, d); break
        if found: break
    if not found: send(peer_id, "Не найдено."); return
    c, m, d = found
    if not check_mandatory(vk_id) and mid not in MANDATORY_START:
        send(peer_id, "Сначала стартовые: " + ", ".join(MANDATORY_START)); return
    idx = d['missions'].index(m)
    if idx > 0:
        prev = d['missions'][idx-1]['id']
        cur.execute("SELECT completed FROM story_progress WHERE vk_id=? AND mission_id=?", (vk_id,prev))
        r = cur.fetchone()
        if not r or not r[0]:
            send(peer_id, f"Сначала: /mission {prev}"); return
    cur.execute("INSERT OR REPLACE INTO story_progress (vk_id,mission_id,completed,completed_at) VALUES (?,?,1,?)",
                (vk_id,mid,int(time.time())))
    conn.commit(); add_balance(vk_id, 200); add_xp(vk_id, 50)
    send(peer_id, f"✅ «{m['name']}» +200$ +50XP")

def cmd_story_progress(vk_id, peer_id, args):
    cur.execute("SELECT COUNT(*) FROM story_progress WHERE vk_id=? AND completed=1", (vk_id,))
    total = sum(len(d['missions']) for d in STORY.values())
    send(peer_id, f"📊 {cur.fetchone()[0]}/{total}")

# ---------- КАРТА / ПОГОДА ----------
def cmd_map(vk_id, peer_id, args):
    if not game_is_open() and not has_test_access(vk_id) and not is_owner(vk_id):
        send(peer_id, "🔒"); return
    cur.execute("SELECT location, district FROM player_location WHERE vk_id=?", (vk_id,))
    r = cur.fetchone(); loc, dist = (r[0], r[1]) if r else ("Хэмлет", "Мариана")
    txt = f"🗺️ КАРТА\n📍 {loc} ({dist})\n\n"
    for d, locs in DISTRICTS.items():
        txt += f"🏙️ {d}: {', '.join(locs[:3])}...\n"
    txt += "\n/travel <локация>"
    send(peer_id, txt)

def cmd_travel(vk_id, peer_id, args):
    if not game_is_open() and not has_test_access(vk_id) and not is_owner(vk_id):
        send(peer_id, "🔒"); return
    if not args: send(peer_id, "/travel <локация>"); return
    dest = ' '.join(args).title(); fd = None
    for d, locs in DISTRICTS.items():
        if dest in locs or dest == d: fd = d; break
    if not fd: send(peer_id, "Не найдено. /map"); return
    cur.execute("INSERT OR REPLACE INTO player_location (vk_id,location,district) VALUES (?,?,?)",
                (vk_id,dest,fd))
    conn.commit()
    send(peer_id, f"🚗 {dest} ({fd})\n{LOCATION_DESC.get(dest,'')}\n\n{get_weather_text()}")

def cmd_weather(vk_id, peer_id, args):
    if not game_is_open() and not has_test_access(vk_id) and not is_owner(vk_id):
        send(peer_id, "🔒"); return
    cur.execute("SELECT location FROM player_location WHERE vk_id=?", (vk_id,))
    r = cur.fetchone(); loc = r[0] if r else "Леонида"
    send(peer_id, f"🌦️ {loc}: {get_weather_text()}")

# ---------- АДМИН ----------
def cmd_set_release(vk_id, peer_id, args):
    if not is_owner(vk_id): send(peer_id, "⛔"); return
    cur.execute("UPDATE settings SET value=? WHERE key='release_date'", (' '.join(args),))
    conn.commit(); send(peer_id, f"✅ {' '.join(args)}")

def cmd_open_game(vk_id, peer_id, args):
    if not is_owner(vk_id): send(peer_id, "⛔"); return
    cur.execute("UPDATE settings SET value='1' WHERE key='game_open'")
    conn.commit(); send(peer_id, "🎉 GTA 6 ОТКРЫТА!")

def cmd_close_game(vk_id, peer_id, args):
    if not is_owner(vk_id): send(peer_id, "⛔"); return
    cur.execute("UPDATE settings SET value='0' WHERE key='game_open'")
    conn.commit(); send(peer_id, "🔒 Закрыта.")

def cmd_staff(vk_id, peer_id, args):
    cur.execute("SELECT nick, role, vk_id, rank, test_access FROM users WHERE role!='Игрок' OR rank>0 ORDER BY rank DESC")
    rows = cur.fetchall()
    if not rows: send(peer_id, "Пусто."); return
    txt = "🛠️ Состав:\n"
    for r in rows:
        mark = "🧪" if r[3] >= 20 else ""
        t = " [ТЕСТ]" if r[4] else ""
        txt += f"• {r[0]} — {r[1]} (должность {r[3]}) {mark}{t}\n"
    send(peer_id, txt)

def cmd_roles(vk_id, peer_id, args):
    send(peer_id, "📋 Игрок / Модератор / Администратор / Владелец")

def cmd_role(vk_id, peer_id, args):
    u = get_user(vk_id); send(peer_id, f"Твоя: {u[7]}")

def cmd_set_role(vk_id, peer_id, args):
    if not is_owner(vk_id): send(peer_id, "⛔"); return
    if len(args)<2: send(peer_id, "/set_role <id> <роль>"); return
    t = int(args[0].replace('id','').strip()); role = ' '.join(args[1:])
    if role not in ['Игрок','Модератор','Администратор','Владелец']:
        send(peer_id, "Неверная."); return
    get_user(t); update_user(t, role=role)
    send(peer_id, f"✅ {t} → {role}")

def cmd_set_rank(vk_id, peer_id, args):
    if not is_owner(vk_id): send(peer_id, "⛔"); return
    if len(args)<2 or not args[1].lstrip('-').isdigit():
        send(peer_id, "/set_rank <id> <0-100>"); return
    t = int(args[0].replace('id','').strip()); rk = int(args[1])
    if not 0 <= rk <= 100: send(peer_id, "0-100."); return
    get_user(t); update_user(t, rank=rk)
    note = " ✅ может выдавать тест" if 20 <= rk <= 100 else " ❌"
    send(peer_id, f"✅ {t} → {rk}{note}")

def cmd_grant_test(vk_id, peer_id, args):
    if not can_grant_test(vk_id): send(peer_id, "⛔ Нужна должность 20–100."); return
    if not args: send(peer_id, "/grant_test <id>"); return
    t = int(args[0].replace('id','').strip())
    get_user(t)
    update_user(t, test_access=1, test_granted_by=vk_id, test_granted_at=int(time.time()))
    send(peer_id, f"🧪 Тест выдан {t}.")

def cmd_revoke_test(vk_id, peer_id, args):
    if not can_grant_test(vk_id): send(peer_id, "⛔"); return
    if not args: send(peer_id, "/revoke_test <id>"); return
    t = int(args[0].replace('id','').strip())
    update_user(t, test_access=0, test_granted_by=0, test_granted_at=0)
    send(peer_id, f"✅ Отозван у {t}.")

def cmd_test_list(vk_id, peer_id, args):
    cur.execute("SELECT vk_id, nick, test_granted_by, test_granted_at FROM users WHERE test_access=1 ORDER BY test_granted_at DESC")
    rows = cur.fetchall()
    if not rows: send(peer_id, "Нет тестеров."); return
    txt = f"🧪 Тестеров: {len(rows)}\n"
    for r in rows:
        ts = datetime.datetime.fromtimestamp(r[3]).strftime('%d.%m') if r[3] else "—"
        txt += f"• {r[1]} (id{r[0]}) — выдал id{r[2]}, {ts}\n"
    send(peer_id, txt)

def cmd_test_access(vk_id, peer_id, args):
    u = get_user(vk_id)
    if len(u)>28 and u[28]:
        ts = datetime.datetime.fromtimestamp(u[30]).strftime('%d.%m %H:%M') if u[30] else "—"
        send(peer_id, f"🧪 ✅ Выдал id{u[29]}, {ts}")
    else: send(peer_id, "🧪 ❌")

def cmd_give_money(vk_id, peer_id, args):
    if not is_owner(vk_id): send(peer_id, "⛔"); return
    if len(args)<2: send(peer_id, "/give_money <id> <сумма>"); return
    t = int(args[0].replace('id','').strip()); s = int(args[1])
    get_user(t); add_balance(t, s)
    send(peer_id, f"✅ +{s}$ → {t}")

# ---------- DISPATCH ----------
COMMANDS = {
    'start': cmd_start, 'help': cmd_help, 'profile': cmd_profile, 'nick': cmd_nick,
    'daily': cmd_daily, 'top': cmd_top, 'level': cmd_profile, 'release': cmd_release,
    'shop': cmd_shop, 'buy_ps5': cmd_buy_ps5, 'buy_gta6': cmd_buy_gta6,
    'register_psn': cmd_register_psn,
    'weapons': cmd_weapons, 'buy_weapon': cmd_buy_weapon,
    'food': cmd_food, 'buy_food': cmd_buy_food, 'feed': cmd_feed, 'armor': cmd_armor,
    'jobs': cmd_jobs, 'job': cmd_job, 'work': cmd_work,
    'steal': cmd_steal, 'hack': cmd_hack, 'rob': cmd_rob, 'kill': cmd_kill,
    'drugs': cmd_drugs, 'atm_hack': cmd_atm_hack,
    'bank_rob': cmd_bank_rob, 'heist': cmd_heist,
    'wanted': cmd_wanted, 'surrender': cmd_surrender, 'bail': cmd_bail, 'pay_fine': cmd_pay_fine,
    'cars': cmd_cars, 'buy_car': cmd_buy_car, 'garage': cmd_garage,
    'sell_car': cmd_sell_car, 'race': cmd_race,
    'houses': cmd_houses, 'buy_house': cmd_buy_house,
    'business': cmd_business, 'buy_business': cmd_buy_business, 'collect': cmd_collect,
    'clan': cmd_clan, 'clan_create': cmd_clan_create, 'clan_join': cmd_clan_join,
    'clan_leave': cmd_clan_leave, 'clan_war': cmd_clan_war,
    'casino': cmd_casino, 'slots': cmd_slots, 'roulette': cmd_roulette,
    'blackjack': cmd_blackjack, 'lottery': cmd_lottery,
    'bank': cmd_bank, 'deposit': cmd_deposit, 'withdraw': cmd_withdraw,
    'heal': cmd_heal, 'play': cmd_play,
    'story': cmd_story, 'story_chapter': cmd_story_chapter,
    'mission': cmd_mission, 'story_progress': cmd_story_progress,
    'map': cmd_map, 'travel': cmd_travel, 'weather': cmd_weather,
    'set_release': cmd_set_release, 'open_game': cmd_open_game, 'close_game': cmd_close_game,
    'staff': cmd_staff, 'roles': cmd_roles, 'role': cmd_role, 'set_role': cmd_set_role,
    'set_rank': cmd_set_rank, 'grant_test': cmd_grant_test, 'revoke_test': cmd_revoke_test,
    'test_list': cmd_test_list, 'test_access': cmd_test_access,
    'give_money': cmd_give_money,
}
COMMANDS.update(modules.COMMANDS_EXT)

BUTTON_MAP = {
    '🛒 Магазин': '/shop', '👤 Профиль': '/profile', '🎮 Играть': '/play',
    '💼 Работа': '/jobs', '🚗 Машины': '/cars', '🏠 Дома': '/houses',
    '👥 Кланы': '/clan', '🎰 Казино': '/casino', 'ℹ️ Помощь': '/help',
    'Купить PS5 (150$)': '/buy_ps5', 'Купить GTA 6 (50$)': '/buy_gta6',
    'Назад': '/start',
    '🕵️ Украсть': '/steal', '💻 Взломать': '/hack', '🔫 Убить': '/kill',
    '🚨 Розыск': '/wanted', '🏥 Лечиться': '/heal',
}

def dispatch(vk_id, peer_id, text):
    text = text.strip()

    if is_banned(vk_id): return
    if is_muted(vk_id): return
    if not check_spam(vk_id):
        send(peer_id, "⏳ Мут 30 сек."); return

    if text in BUTTON_MAP: text = BUTTON_MAP[text]
    if not text.startswith('/'):
        send(peer_id, "Неизвестно. /help"); return

    parts = text[1:].split()
    cmd = parts[0].lower(); args = parts[1:]

    sec, _ = hospital_check(vk_id)
    if sec and cmd not in ('hospital','revive','help','start'):
        send(peer_id, f"🏥 {sec//60}м {sec%60}с. /hospital"); return

    handler = COMMANDS.get(cmd)
    if not handler:
        send(peer_id, f"❌ /{cmd}. /help"); return

    if not is_command_allowed(vk_id, cmd):
        send(peer_id, f"🔒 /{cmd} до открытия.\n{get_release_date() or ''}"); return

    try:
        sig = inspect.signature(handler).parameters
        if len(sig) >= 5:
            handler(vk_id, peer_id, args, send, is_owner(vk_id), has_test_access(vk_id))
        else:
            handler(vk_id, peer_id, args)
    except Exception as e:
        print(f"[ERR] /{cmd}: {e}")
        send(peer_id, f"⚠️ {e}")

    if cmd in GAME_ACTIONS_TO_QUEST:
        progress_quest(vk_id, GAME_ACTIONS_TO_QUEST[cmd])
    if cmd in CRIME_ACTIONS:
        police_raid(vk_id, peer_id, send)

# ---------- START ----------
print("[BOT] Запуск...")
for event in longpoll.listen():
    if event.type == VkEventType.MESSAGE_NEW and event.to_me:
        dispatch(event.user_id, event.peer_id, event.text)
