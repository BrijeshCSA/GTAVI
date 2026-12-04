import random, json, time, datetime, inspect
import vk_api
from vk_api.longpoll import VkLongPoll, VkEventType
from vk_api.keyboard import VkKeyboard, VkKeyboardColor
from database import conn, cur
from config import TOKEN, GROUP_ID, OWNER_ID
from story_data import STORY, MANDATORY_START
from map_data import DISTRICTS, LOCATION_DESC
from weather import get_weather_text
from ranks import get_rank_title, can_grant_test_rank
import features

vk_session = vk_api.VkApi(token=TOKEN)
vk = vk_session.get_api()
longpoll = VkLongPoll(vk_session)

# ============================================================
#                       КОНТЕКСТ REPLY
# ============================================================
_REPLY = {}  # vk_id → from_id пользователя, на чьё сообщение ответили

def _get_reply(vk_id):
    return _REPLY.get(vk_id)

def resolve_target(vk_id, args, skip=0):
    """Возвращает (target_id, оставшиеся_аргументы). Если reply — берём оттуда."""
    reply = _get_reply(vk_id)
    if reply:
        return reply, args[skip:]
    if len(args) > skip:
        try:
            t = int(args[skip].replace('id', '').strip())
            return t, args[skip + 1:]
        except ValueError:
            return None, args[skip:]
    return None, args[skip:]

# ============================================================
#                       UI HELPERS
# ============================================================
SEP = "─────────────────────"

def bar(cur, mx, w=10):
    p = int(cur / mx * w) if mx else 0
    p = max(0, min(w, p))
    return "▓" * p + "░" * (w - p)

def frame(title):
    return f"╭{'─'*22}╮\n│ {title.center(20)} │\n╰{'─'*22}╯"

def send(peer_id, text, kb=None):
    try:
        vk.messages.send(
            peer_id=peer_id, message=text,
            random_id=random.randint(1, 2**31 - 1),
            keyboard=kb.get_keyboard() if kb else None,
        )
    except vk_api.exceptions.ApiError:
        try:
            vk.messages.send(peer_id=peer_id, message=text,
                             random_id=random.randint(1, 2**31 - 1))
        except Exception:
            pass
    except Exception:
        pass

# ============================================================
#                       DB HELPERS
# ============================================================
def get_user(vk_id):
    cur.execute("SELECT * FROM users WHERE vk_id=?", (vk_id,))
    row = cur.fetchone()
    if not row:
        cur.execute("INSERT INTO users (vk_id) VALUES (?)", (vk_id,))
        conn.commit()
        cur.execute("SELECT * FROM users WHERE vk_id=?", (vk_id,))
        row = cur.fetchone()
    return dict(row)

def upd(vk_id, **kw):
    if not kw: return
    q = ", ".join(f"{k}=?" for k in kw)
    cur.execute(f"UPDATE users SET {q} WHERE vk_id=?", list(kw.values()) + [vk_id])
    conn.commit()

def add_money(vk_id, delta):
    u = get_user(vk_id)
    upd(vk_id, balance=max(0, u['balance'] + delta))

def add_xp(vk_id, amount):
    u = get_user(vk_id)
    xp, lvl = u['xp'] + amount, u['level']
    while xp >= lvl * 100:
        xp -= lvl * 100
        lvl += 1
        add_money(vk_id, lvl * 50)
    upd(vk_id, xp=xp, level=lvl)

def game_open():
    cur.execute("SELECT value FROM settings WHERE key='game_open'")
    return cur.fetchone()[0] == '1'

def release_date():
    cur.execute("SELECT value FROM settings WHERE key='release_date'")
    return (cur.fetchone()[0] or '').strip()

def world_ready():
    """Мир готов, только если дата задана И игра открыта."""
    return bool(release_date()) and game_open()

def is_owner(vk_id): return vk_id == OWNER_ID and OWNER_ID != 0
def has_test(vk_id): return bool(get_user(vk_id).get('test_access'))
def get_rank(vk_id): return get_user(vk_id).get('rank', 0)
def get_role(vk_id): return get_user(vk_id).get('role', 'Игрок')

def is_admin(vk_id):
    """Админ = владелец или роль Администратор/Владелец."""
    return is_owner(vk_id) or get_role(vk_id) in ('Администратор', 'Владелец')

def is_banned(vk_id):
    cur.execute("SELECT 1 FROM bans WHERE vk_id=?", (vk_id,))
    return bool(cur.fetchone())

def is_muted(vk_id):
    cur.execute("SELECT until FROM mute WHERE vk_id=?", (vk_id,))
    r = cur.fetchone()
    return bool(r and r[0] > int(time.time()))

def hospital_left(vk_id):
    cur.execute("SELECT until, reason FROM hospital WHERE vk_id=?", (vk_id,))
    r = cur.fetchone()
    if r and r[0] > int(time.time()):
        return r[0] - int(time.time()), r[1]
    if r:
        cur.execute("DELETE FROM hospital WHERE vk_id=?", (vk_id,))
        conn.commit()
    return 0, ""

def process_death(vk_id):
    u = get_user(vk_id)
    if u['health'] > 0: return ""
    penalty = int(u['balance'] * 0.1)
    add_money(vk_id, -penalty)
    upd(vk_id, health=50, armor=0, stars=0)
    cur.execute("INSERT OR REPLACE INTO hospital (vk_id,until,reason) VALUES (?,?,?)",
                (vk_id, int(time.time()) + 600, "тяжёлое ранение"))
    conn.commit()
    return f"\n{SEP}\n💀 Ты потерял сознание!\n💸 Штраф: {penalty} $\n🏥 Больница: 10 мин"

def get_quests(vk_id):
    today = datetime.date.today().isoformat()
    cur.execute("SELECT quests, progress, claimed FROM daily_quests WHERE vk_id=? AND date=?",
                (vk_id, today))
    r = cur.fetchone()
    if r: return json.loads(r[0]), json.loads(r[1]), set(json.loads(r[2]))
    pool = [
        ('steal', 'Соверши 5 краж', 5, 500, 50),
        ('hack', 'Взломай 3 раза', 3, 800, 80),
        ('work', 'Поработай 4 раза', 4, 400, 40),
        ('rob', 'Ограбь 2 магазина', 2, 1000, 100),
        ('race', 'Победи в 2 гонках', 2, 600, 60),
        ('feed', 'Поешь 3 раза', 3, 200, 20),
    ]
    q = random.sample(pool, 3)
    cur.execute("INSERT INTO daily_quests (vk_id,date,quests,progress,claimed) VALUES (?,?,?,?,?)",
                (vk_id, today, json.dumps(q), json.dumps([0, 0, 0]), json.dumps([])))
    conn.commit()
    return q, [0, 0, 0], set()

def progress_quest(vk_id, action):
    q, p, c = get_quests(vk_id)
    changed = False
    for i, item in enumerate(q):
        if item[0] == action and i not in c and p[i] < item[2]:
            p[i] += 1
            changed = True
    if changed:
        cur.execute("UPDATE daily_quests SET progress=? WHERE vk_id=? AND date=?",
                    (json.dumps(p), vk_id, datetime.date.today().isoformat()))
        conn.commit()

# ============================================================
#                       DATA
# ============================================================
WEAPONS = {'пистолет': (100, 10), 'smg': (500, 20), 'дробовик': (1000, 40),
           'винтовка': (2500, 60), 'рпг': (10000, 100)}
FOOD = {'бургер': (10, 20), 'пицца': (25, 40), 'аптечка': (50, 100)}
CARS = {'sedan': (500, 1), 'coupe': (2000, 2), 'sport': (10000, 3),
        'super': (50000, 4), 'hyper': (200000, 5)}
HOUSES = {'квартира': (5000, 10), 'дом': (20000, 50),
          'вилла': (100000, 200), 'особняк': (500000, 1000)}
BUSINESSES = {'ларёк': (10000, 100), 'магазин': (50000, 500),
              'завод': (200000, 2000), 'корпорация': (1000000, 10000)}
JOBS = {'курьер': (50, 150, 300), 'таксист': (100, 300, 600),
        'строитель': (200, 500, 900), 'программист': (300, 800, 1800),
        'хакер': (500, 1500, 3600)}

# ============================================================
#                       KEYBOARDS
# ============================================================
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
    k.add_button('📺 Купить PS5 (150$)', color=VkKeyboardColor.PRIMARY)
    k.add_button('💿 Купить GTA 6 (50$)', color=VkKeyboardColor.PRIMARY)
    k.add_line()
    k.add_button('🔙 Назад', color=VkKeyboardColor.SECONDARY)
    return k

def kb_game():
    k = VkKeyboard()
    k.add_button('🕵️ Украсть', color=VkKeyboardColor.NEGATIVE)
    k.add_button('💻 Взломать', color=VkKeyboardColor.NEGATIVE)
    k.add_button('🔫 Убить', color=VkKeyboardColor.NEGATIVE)
    k.add_line()
    k.add_button('💊 Наркотики', color=VkKeyboardColor.NEGATIVE)
    k.add_button('🏧 Банкомат', color=VkKeyboardColor.NEGATIVE)
    k.add_button('🏦 Банк', color=VkKeyboardColor.NEGATIVE)
    k.add_line()
    k.add_button('🚨 Розыск', color=VkKeyboardColor.SECONDARY)
    k.add_button('🏥 Лечиться', color=VkKeyboardColor.POSITIVE)
    k.add_button('🔙 Назад', color=VkKeyboardColor.SECONDARY)
    return k

BUTTON_MAP = {
    '🛒 Магазин': '/shop', '👤 Профиль': '/profile', '🎮 Играть': '/play',
    '💼 Работа': '/jobs', '🚗 Машины': '/cars', '🏠 Дома': '/houses',
    '👥 Кланы': '/clan', '🎰 Казино': '/casino', 'ℹ️ Помощь': '/help',
    '📺 Купить PS5 (150$)': '/buy_ps5', '💿 Купить GTA 6 (50$)': '/buy_gta6',
    '🔙 Назад': '/start',
    '🕵️ Украсть': '/steal', '💻 Взломать': '/hack', '🔫 Убить': '/kill',
    '💊 Наркотики': '/drugs', '🏧 Банкомат': '/atm_hack', '🏦 Банк': '/bank',
    '🚨 Розыск': '/wanted', '🏥 Лечиться': '/heal',
}

# ============================================================
#                       HELP (КРАСИВЫЙ)
# ============================================================
def full_help_text():
    return (
        "╭────────────────────────────╮\n"
        "│  🎮 GTA VI — СПИСОК КОМАНД │\n"
        "╰────────────────────────────╯\n\n"
        "👤 ПРОФИЛЬ И ОСНОВЫ\n"
        "├ /profile — твой профиль\n"
        "├ /nick <имя> — сменить ник\n"
        "├ /daily — ежедневный бонус\n"
        "├ /top — топ-10 игроков\n"
        "├ /achievements — достижения\n"
        "├ /release — дата релиза\n"
        "└ /time — время и погода\n\n"
        "🛒 МАГАЗИН\n"
        "├ /shop — магазин\n"
        "├ /weapons — оружие\n"
        "├ /food — еда\n"
        "├ /armor — броня (500$)\n"
        "└ /buy_weapon, /buy_food — купить\n\n"
        "💼 РАБОТА\n"
        "├ /jobs — список работ\n"
        "├ /job <название> — устроиться\n"
        "└ /work — заработать\n\n"
        "🕵️ КРИМИНАЛ\n"
        "├ /steal — украсть\n"
        "├ /hack — взломать\n"
        "├ /rob — ограбить магазин\n"
        "├ /kill — убить\n"
        "├ /drugs — наркотики\n"
        "├ /atm_hack — взлом банкомата\n"
        "├ /bank_rob — ограбить банк\n"
        "└ /heist — крупный налёт\n\n"
        "🚨 РОЗЫСК\n"
        "├ /wanted — уровень розыска\n"
        "├ /surrender — сдаться\n"
        "├ /hide — спрятаться\n"
        "└ /bribe <сумма> — подкупить\n\n"
        "🏥 БОЛЬНИЦА / ТЮРЬМА\n"
        "├ /heal — лечиться (50$)\n"
        "├ /hospital — статус\n"
        "├ /revive <id> — воскресить (500$)\n"
        "├ /jail — тюрьма\n"
        "├ /escape — побег (30%)\n"
        "└ /bail — залог (5000$)\n\n"
        "🚗 ТРАНСПОРТ\n"
        "├ /cars — машины\n"
        "├ /buy_car <n> — купить\n"
        "├ /garage — гараж\n"
        "├ /sell_car <n> — продать\n"
        "├ /race — гонка (100$)\n"
        "├ /refuel — заправить (50$)\n"
        "├ /repair — ремонт (500$)\n"
        "├ /boats, /buy_boat <n> — лодки\n"
        "└ /planes, /buy_plane <n> — самолёты\n\n"
        "🏠 НЕДВИЖИМОСТЬ\n"
        "├ /houses, /buy_house <n>\n"
        "├ /business, /buy_business <n>\n"
        "├ /collect — собрать доход\n"
        "├ /rent <дом> <цена> — сдать\n"
        "├ /rentals — аренда\n"
        "└ /rent_take <id> — снять\n\n"
        "👥 КЛАНЫ\n"
        "├ /clan — инфо\n"
        "├ /clan_create <название> — 5000$\n"
        "├ /clan_join <название>\n"
        "├ /clan_leave — выйти\n"
        "├ /clan_war <клан> — война\n"
        "├ /clan_top — топ кланов\n"
        "├ /clan_chat <текст>\n"
        "└ /clan_kick <id> — кикнуть (лидер)\n\n"
        "🎰 КАЗИНО\n"
        "├ /slots <ставка>\n"
        "├ /roulette <ставка>\n"
        "├ /blackjack <ставка>\n"
        "└ /lottery — лотерея (50$)\n\n"
        "🏦 БАНК И ЭКОНОМИКА\n"
        "├ /bank — инфо\n"
        "├ /deposit <сумма> / /withdraw <сумма>\n"
        "├ /interest — 2% в сутки\n"
        "├ /stocks / /stock_buy / /stock_sell\n"
        "├ /market / /buy_black <товар>\n"
        "├ /sell_drugs — продать\n"
        "└ /vice / /mine_vice / /sell_vice\n\n"
        "⚡ ЭНЕРГИЯ\n"
        "├ /energy — энергия\n"
        "├ /rest — отдых (100$)\n"
        "└ /drink — энергетик (50$)\n\n"
        "🎭 ФРАКЦИИ\n"
        "└ /faction — выбрать фракцию\n\n"
        "🌍 МИР\n"
        "├ /events — события\n"
        "├ /map — карта\n"
        "├ /travel <локация>\n"
        "└ /weather — погода\n\n"
        "📋 КВЕСТЫ\n"
        "├ /quests — квесты дня\n"
        "├ /claim_quest <1-3> — забрать\n"
        "├ /collect_pack — найти пакет\n"
        "├ /collection — коллекция\n"
        "└ /claim_collection — джекпот\n\n"
        "📖 СЮЖЕТ\n"
        "├ /story — главы\n"
        "├ /story_chapter <1-5>\n"
        "├ /mission <id> — выполнить\n"
        "└ /story_progress — прогресс\n\n"
        "⚔️ ПВП\n"
        "├ /duel <id> <ставка>\n"
        "├ /duel_accept / /duel_decline\n"
        "└ /fight <id> <ставка>\n\n"
        "🐾 ПИТОМЦЫ\n"
        "├ /pet — инфо\n"
        "└ /pet buy <dog|cat|parrot>\n\n"
        "🎮 /play — меню игры\n\n"
        "🛠️ АДМИН (по правам)\n"
        "├ /staff — состав\n"
        "├ /roles — список ролей\n"
        "├ /set_role <роль> (ответом) — 👑\n"
        "├ /set_rank <0-100> (ответом) — 👑\n"
        "├ /grant_test (ответом) — ранг 20+\n"
        "├ /revoke_test (ответом) — ранг 20+\n"
        "├ /test_list / /test_access\n"
        "├ /set_release <дата> — 👑\n"
        "├ /open_game / /close_game — 👑\n"
        "├ /give_money <сумма> (ответом) — 👑\n"
        "├ /ban (ответом) — 👑\n"
        "├ /mute_admin <мин> (ответом) — 👑\n"
        "├ /audit (ответом) — 👑\n"
        "└ /event_start <название> — 👑"
    )

def cmd_help(vk_id, peer_id, args):
    date = release_date()
    if not date:
        send(peer_id,
             f"{frame('ПОМОЩЬ')}\n\n"
             f"⏳ Мир ещё НЕ открыт!\n"
             f"📅 Дата релиза: ❌ не назначена\n\n"
             f"🛒 ДОСТУПНО СЕЙЧАС:\n"
             f"├ /buy_ps5 — PlayStation 5 (150$)\n"
             f"├ /register_psn — PSN регистрация\n"
             f"├ /buy_gta6 — GTA 6 (50$)\n"
             f"├ /release — статус\n"
             f"├ /profile — профиль\n"
             f"├ /nick <имя> — ник\n"
             f"└ /daily — ежедневный бонус\n\n"
             f"📌 Владелец должен задать:\n"
             f"/set_release 19 ноября 2026, 00:00")
        return
    if not game_open() and not is_owner(vk_id) and not has_test(vk_id):
        send(peer_id,
             f"{frame('ПОМОЩЬ')}\n\n"
             f"📅 Релиз: {date}\n"
             f"🔴 Мир ещё закрыт.\n\n"
             f"🛒 Доступно:\n"
             f"/shop /buy_ps5 /register_psn /buy_gta6\n"
             f"/profile /nick /daily /top /achievements\n"
             f"/release — дата и статус\n\n"
             f"⏳ Жди открытия мира владельцем.")
        return
    send(peer_id, full_help_text())

# ============================================================
#                       BASE COMMANDS
# ============================================================
def cmd_start(vk_id, peer_id, args):
    u = get_user(vk_id)
    date = release_date()
    status = "🟢 ОТКРЫТА" if game_open() else "🔴 ЗАКРЫТА"
    if not date:
        send(peer_id,
             f"{frame('GTA VI BOT')}\n\n"
             f"🌴 Добро пожаловать в Леониду!\n{SEP}\n"
             f"💰 Баланс: {u['balance']} $\n"
             f"⭐ Уровень: {u['level']}\n"
             f"📅 Дата релиза: ❌ не назначена\n"
             f"🎮 Статус: {status}\n{SEP}\n"
             f"⏳ Мир ждёт, когда владелец укажет дату.\n"
             f"🛒 Пока можно:\n"
             f"/buy_ps5 — купить PS5 (150$)\n"
             f"/help — все доступные команды\n\n"
             f"📌 Пример для владельца:\n"
             f"/set_release 19 ноября 2026, 00:00")
        return
    send(peer_id,
         f"{frame('GTA VI BOT')}\n\n"
         f"🌴 Добро пожаловать в Леониду!\n{SEP}\n"
         f"💰 Баланс: {u['balance']} $\n"
         f"⭐ Уровень: {u['level']}\n"
         f"📅 Релиз: {date}\n"
         f"🎮 Статус: {status}\n{SEP}\n"
         f"🛒 /buy_ps5 → /register_psn → /buy_gta6\n"
         f"📖 /help — все команды",
         kb_main())

def cmd_release(vk_id, peer_id, args):
    date = release_date()
    status = "🟢 ОТКРЫТА" if game_open() else "🔴 ЗАКРЫТА"
    if not date:
        send(peer_id,
             f"{frame('РЕЛИЗ')}\n\n"
             f"📅 Дата: ❌ не назначена\n"
             f"🎮 Статус: {status}\n{SEP}\n"
             f"⏳ Мир ещё не открыт.\n\n"
             f"📌 Владелец должен указать:\n"
             f"/set_release 19 ноября 2026, 00:00")
        return
    send(peer_id,
         f"{frame('РЕЛИЗ')}\n\n"
         f"📅 Дата: {date}\n"
         f"🎮 Статус: {status}\n{SEP}\n"
         f"🛒 /buy_ps5 → /register_psn → /buy_gta6")

def cmd_profile(vk_id, peer_id, args):
    u = get_user(vk_id)
    cur.execute("SELECT COUNT(*) FROM story_progress WHERE vk_id=? AND completed=1", (vk_id,))
    done = cur.fetchone()[0]
    total = sum(len(d['missions']) for d in STORY.values())
    cur.execute("SELECT location FROM player_location WHERE vk_id=?", (vk_id,))
    r = cur.fetchone()
    loc = r[0] if r else "Хэмлет"
    stars = "⭐" * u['stars'] + "☆" * (6 - u['stars'])
    rank = get_rank(vk_id)
    energy = features.regen_energy(vk_id)
    send(peer_id,
         f"{frame('ПРОФИЛЬ')}\n"
         f"👤 {u['nick']}\n"
         f"🎖 {u['role']}\n{SEP}\n"
         f"📊 Ур. {u['level']} ({u['xp']}/{u['level']*100} XP)\n"
         f"💰 {u['balance']} $ | 🏦 {u['bank']} $\n"
         f"❤️ [{bar(u['health'], 100)}] {u['health']}\n"
         f"🛡 [{bar(u['armor'], 100)}] {u['armor']}\n"
         f"🚨 {stars}\n{SEP}\n"
         f"🎮 PS5 {'✅' if u['ps5'] else '❌'} | "
         f"PSN {'✅' if u['psn_registered'] else '❌'} | "
         f"GTA6 {'✅' if u['gta6_bought'] else '❌'}\n"
         f"🚗 {u['car'] or '—'} | 🏠 {u['house'] or '—'}\n"
         f"👥 {u['clan'] or '—'} | 💼 {u['job'] or '—'}\n"
         f"📍 {loc}\n🌦 {get_weather_text()}\n{SEP}\n"
         f"📖 Сюжет: [{bar(done, total)}] {done}/{total}\n"
         f"🛠 Должность: {rank} ({get_rank_title(rank)})\n"
         f"🧪 Тест: {'✅' if u.get('test_access') else '❌'}\n"
         f"🎭 Фракция: {u.get('faction') or '—'}\n"
         f"⚡ Энергия: {energy}/100\n"
         f"🐾 Питомец: {u.get('pet_effect') or '—'}")

def cmd_nick(vk_id, peer_id, args):
    if not args:
        send(peer_id, f"{frame('НИК')}\nℹ️ /nick <новый_ник>\nПример: /nick Tommy")
        return
    nick = ' '.join(args)[:20]
    upd(vk_id, nick=nick)
    send(peer_id, f"✅ Ник изменён: {nick}")

def cmd_daily(vk_id, peer_id, args):
    u = get_user(vk_id)
    now = int(time.time())
    if now - u['last_daily'] < 86400:
        left = 86400 - (now - u['last_daily'])
        send(peer_id, f"⏳ Бонус через {left//3600}ч {(left%3600)//60}м")
        return
    bonus = 100 + u['level'] * 20
    add_money(vk_id, bonus)
    upd(vk_id, last_daily=now)
    add_xp(vk_id, 20)
    send(peer_id, f"🎁 Ежедневный бонус\n{SEP}\n💰 +{bonus} $\n⭐ +20 XP")

def cmd_top(vk_id, peer_id, args):
    cur.execute("SELECT nick, balance, level FROM users ORDER BY balance DESC LIMIT 10")
    rows = cur.fetchall()
    txt = f"{frame('ТОП-10')}\n"
    for i, r in enumerate(rows, 1):
        medal = "🥇" if i == 1 else "🥈" if i == 2 else "🥉" if i == 3 else f"{i}."
        txt += f"{medal} {r[0]} — {r[1]} $ (ур.{r[2]})\n"
    send(peer_id, txt)

def cmd_time(vk_id, peer_id, args):
    h = datetime.datetime.now().hour
    if h < 6 or h >= 22: phase = "🌙 Ночь (x2 кражи)"
    elif h < 12: phase = "🌅 Утро"
    elif h < 18: phase = "☀️ День"
    else: phase = "🌇 Вечер"
    send(peer_id, f"🕐 {phase}\n🌦 {get_weather_text()}")

# ============================================================
#                       SHOP
# ============================================================
def cmd_shop(vk_id, peer_id, args):
    send(peer_id, f"{frame('МАГАЗИН')}\nВыбери действие:", kb_shop())

def cmd_buy_ps5(vk_id, peer_id, args):
    u = get_user(vk_id)
    if u['ps5']:
        send(peer_id, "✅ У тебя уже есть PS5.")
        return
    if u['balance'] < 150:
        send(peer_id, "❌ Нужно 150 $.")
        return
    upd(vk_id, balance=u['balance'] - 150, ps5=1)
    send(peer_id, "✅ PlayStation 5 куплена!\n📝 /register_psn — регистрация")

def cmd_register_psn(vk_id, peer_id, args):
    u = get_user(vk_id)
    if not u['ps5']:
        send(peer_id, "❌ Сначала /buy_ps5")
        return
    if u['psn_registered']:
        send(peer_id, "✅ Уже зарегистрирован в PSN.")
        return
    upd(vk_id, psn_registered=1)
    send(peer_id, "✅ PSN аккаунт создан!\n💿 /buy_gta6 — купить игру")

def cmd_buy_gta6(vk_id, peer_id, args):
    u = get_user(vk_id)
    if not u['ps5']:
        send(peer_id, "❌ Сначала /buy_ps5")
        return
    if not u['psn_registered']:
        send(peer_id, "❌ Сначала /register_psn")
        return
    if u['gta6_bought']:
        send(peer_id, "✅ GTA 6 уже куплена.")
        return
    if u['balance'] < 50:
        send(peer_id, "❌ Нужно 50 $.")
        return
    upd(vk_id, balance=u['balance'] - 50, gta6_bought=1)
    send(peer_id, f"✅ GTA 6 куплена!\n📅 Жди: {release_date() or 'дату релиза'}")

def cmd_weapons(vk_id, peer_id, args):
    txt = f"{frame('ОРУЖИЕ')}\n"
    for n, (p, d) in WEAPONS.items():
        txt += f"🔫 {n} — {p} $ (урон {d})\n"
    txt += "\n/buy_weapon <название>"
    send(peer_id, txt)

def cmd_buy_weapon(vk_id, peer_id, args):
    if not args:
        send(peer_id, "ℹ️ /buy_weapon <название>")
        return
    n = ' '.join(args).lower()
    if n not in WEAPONS:
        send(peer_id, "❌ Нет такого оружия.")
        return
    p, _ = WEAPONS[n]
    u = get_user(vk_id)
    if u['balance'] < p:
        send(peer_id, f"❌ Нужно {p} $.")
        return
    w = json.loads(u['weapons'] or '{}')
    w[n] = w.get(n, 0) + 1
    upd(vk_id, balance=u['balance'] - p, weapons=json.dumps(w))
    send(peer_id, f"✅ Куплено: {n}")

def cmd_food(vk_id, peer_id, args):
    txt = f"{frame('ЕДА')}\n"
    for n, (p, h) in FOOD.items():
        txt += f"🍔 {n} — {p} $ (+{h} HP)\n"
    txt += "\n/buy_food <название>"
    send(peer_id, txt)

def cmd_buy_food(vk_id, peer_id, args):
    if not args:
        send(peer_id, "ℹ️ /buy_food <название>")
        return
    n = ' '.join(args).lower()
    if n not in FOOD:
        send(peer_id, "❌ Нет такой еды.")
        return
    p, _ = FOOD[n]
    u = get_user(vk_id)
    if u['balance'] < p:
        send(peer_id, f"❌ Нужно {p} $.")
        return
    f = json.loads(u['food'] or '{}')
    f[n] = f.get(n, 0) + 1
    upd(vk_id, balance=u['balance'] - p, food=json.dumps(f))
    send(peer_id, f"✅ Куплено: {n}")

def cmd_feed(vk_id, peer_id, args):
    u = get_user(vk_id)
    f = json.loads(u['food'] or '{}')
    if not f:
        send(peer_id, "❌ Нет еды. /food")
        return
    n = list(f.keys())[0]
    f[n] -= 1
    if f[n] <= 0: del f[n]
    hp = FOOD[n][1]
    upd(vk_id, food=json.dumps(f), health=min(100, u['health'] + hp))
    send(peer_id, f"🍔 {n}\n❤️ +{hp} HP")

def cmd_armor(vk_id, peer_id, args):
    u = get_user(vk_id)
    if u['balance'] < 500:
        send(peer_id, "❌ Нужно 500 $.")
        return
    upd(vk_id, balance=u['balance'] - 500, armor=100)
    send(peer_id, "🛡️ Броня 100/100")

# ============================================================
#                       WORK
# ============================================================
def cmd_jobs(vk_id, peer_id, args):
    txt = f"{frame('РАБОТЫ')}\n"
    for n, (mn, mx, cd) in JOBS.items():
        txt += f"💼 {n}: {mn}-{mx} $ (кд {cd//60}м)\n"
    txt += "\n/job <название>"
    send(peer_id, txt)

def cmd_job(vk_id, peer_id, args):
    if not args:
        u = get_user(vk_id)
        send(peer_id, f"💼 Текущая работа: {u['job'] or 'нет'}\n/jobs — список")
        return
    n = ' '.join(args).lower()
    if n not in JOBS:
        send(peer_id, "❌ Нет такой работы. /jobs")
        return
    upd(vk_id, job=n)
    send(peer_id, f"✅ Работа: {n}")

def cmd_work(vk_id, peer_id, args):
    u = get_user(vk_id)
    if not u['job']:
        send(peer_id, "❌ Сначала /jobs и /job <название>")
        return
    mn, mx, cd = JOBS[u['job']]
    now = int(time.time())
    if now - u['last_work'] < cd:
        left = cd - (now - u['last_work'])
        send(peer_id, f"⏳ Отдых: {left//60}м {left%60}с")
        return
    s = random.randint(mn, mx)
    add_money(vk_id, s)
    upd(vk_id, last_work=now)
    add_xp(vk_id, 15)
    send(peer_id, f"💼 Работа\n{SEP}\n💰 +{s} $\n⭐ +15 XP")

# ============================================================
#                       CRIME
# ============================================================
def cmd_steal(vk_id, peer_id, args):
    u = get_user(vk_id)
    if u['stars'] >= 6:
        send(peer_id, "🚨 Розыск 6⭐! Сначала /hide или /surrender")
        return
    if random.random() < 0.6:
        loot = random.randint(20, 100)
        add_money(vk_id, loot)
        upd(vk_id, stars=min(u['stars'] + 1, 6))
        add_xp(vk_id, 10)
        text = f"🕵️ Кража\n{SEP}\n💰 +{loot} $\n🚨 {min(u['stars']+1, 6)} ⭐"
    else:
        upd(vk_id, stars=min(u['stars'] + 2, 6))
        text = f"❌ Провал\n{SEP}\n🚨 {min(u['stars']+2, 6)} ⭐"
    send(peer_id, text + process_death(vk_id))

def cmd_hack(vk_id, peer_id, args):
    u = get_user(vk_id)
    if u['stars'] >= 6:
        send(peer_id, "🚨 6⭐")
        return
    if random.random() < 0.4:
        loot = random.randint(50, 200)
        add_money(vk_id, loot)
        upd(vk_id, stars=min(u['stars'] + 2, 6))
        text = f"💻 Взлом\n{SEP}\n💰 +{loot} $\n🚨 {min(u['stars']+2, 6)} ⭐"
    else:
        upd(vk_id, stars=min(u['stars'] + 3, 6))
        text = f"❌ Провал\n{SEP}\n🚨 {min(u['stars']+3, 6)} ⭐"
    send(peer_id, text + process_death(vk_id))

def cmd_rob(vk_id, peer_id, args):
    u = get_user(vk_id)
    if u['stars'] >= 5:
        send(peer_id, "🚨 Слишком высокий розыск.")
        return
    if random.random() < 0.5:
        loot = random.randint(100, 400)
        add_money(vk_id, loot)
        upd(vk_id, stars=min(u['stars'] + 2, 6))
        text = f"🏪 Ограбление\n{SEP}\n💰 +{loot} $\n🚨 {min(u['stars']+2, 6)} ⭐"
    else:
        upd(vk_id, stars=min(u['stars'] + 3, 6))
        text = f"❌ Провал\n{SEP}\n🚨 {min(u['stars']+3, 6)} ⭐"
    send(peer_id, text + process_death(vk_id))

def cmd_kill(vk_id, peer_id, args):
    u = get_user(vk_id)
    if u['stars'] >= 6:
        send(peer_id, "🚨 6⭐")
        return
    if random.random() < 0.5:
        upd(vk_id, stars=min(u['stars'] + 2, 6))
        text = f"🔫 Убийство\n{SEP}\n🚨 +2 ⭐"
    else:
        upd(vk_id, health=max(0, u['health'] - 30), stars=min(u['stars'] + 1, 6))
        text = f"💥 Ранен\n{SEP}\n❤️ -30 HP\n🚨 +1 ⭐"
    send(peer_id, text + process_death(vk_id))

def cmd_drugs(vk_id, peer_id, args):
    u = get_user(vk_id)
    if u['stars'] >= 5:
        send(peer_id, "🚨 5+⭐")
        return
    if random.random() < 0.5:
        loot = random.randint(200, 600)
        add_money(vk_id, loot)
        upd(vk_id, stars=min(u['stars'] + 2, 6))
        text = f"💊 Наркотики\n{SEP}\n💰 +{loot} $\n🚨 {min(u['stars']+2, 6)} ⭐"
    else:
        upd(vk_id, stars=min(u['stars'] + 2, 6))
        text = f"❌ Облава\n{SEP}\n🚨 +2 ⭐"
    send(peer_id, text + process_death(vk_id))

def cmd_atm_hack(vk_id, peer_id, args):
    u = get_user(vk_id)
    if u['stars'] >= 5:
        send(peer_id, "🚨 5+⭐")
        return
    if random.random() < 0.35:
        loot = random.randint(300, 900)
        add_money(vk_id, loot)
        upd(vk_id, stars=min(u['stars'] + 3, 6))
        text = f"🏧 Банкомат\n{SEP}\n💰 +{loot} $\n🚨 {min(u['stars']+3, 6)} ⭐"
    else:
        upd(vk_id, stars=min(u['stars'] + 4, 6))
        text = f"❌ Провал\n{SEP}\n🚨 {min(u['stars']+4, 6)} ⭐"
    send(peer_id, text + process_death(vk_id))

def cmd_bank_rob(vk_id, peer_id, args):
    u = get_user(vk_id)
    if u['stars'] >= 6:
        send(peer_id, "🚨 6⭐")
        return
    if u['balance'] < 1000:
        send(peer_id, "❌ Подготовка 1000 $.")
        return
    add_money(vk_id, -1000)
    if random.random() < 0.3:
        loot = random.randint(3000, 8000)
        add_money(vk_id, loot)
        upd(vk_id, stars=5)
        text = f"🏦 ОГРАБЛЕНИЕ БАНКА!\n{SEP}\n💰 +{loot} $\n🚨 5 ⭐"
    else:
        upd(vk_id, stars=6, health=max(0, u['health'] - 50))
        text = f"❌ Провал\n{SEP}\n🚨 6 ⭐\n❤️ -50 HP"
        features.jail_sentence(vk_id)
    send(peer_id, text + process_death(vk_id))

def cmd_heist(vk_id, peer_id, args):
    u = get_user(vk_id)
    if u['level'] < 5:
        send(peer_id, "❌ Нужен 5+ уровень.")
        return
    if u['balance'] < 5000:
        send(peer_id, "❌ Подготовка 5000 $.")
        return
    add_money(vk_id, -5000)
    if random.random() < 0.4:
        loot = random.randint(10000, 25000)
        add_money(vk_id, loot)
        upd(vk_id, stars=6)
        add_xp(vk_id, 200)
        text = f"💎 ОГРАБЛЕНИЕ!\n{SEP}\n💰 +{loot} $\n🚨 6 ⭐"
    else:
        upd(vk_id, stars=6, health=max(0, u['health'] - 80))
        text = f"❌ Провал\n{SEP}\n🚨 6 ⭐\n❤️ -80 HP"
        features.jail_sentence(vk_id)
    send(peer_id, text + process_death(vk_id))

# ============================================================
#                       WANTED
# ============================================================
def cmd_wanted(vk_id, peer_id, args):
    u = get_user(vk_id)
    stars = "⭐" * u['stars'] + "☆" * (6 - u['stars'])
    send(peer_id,
         f"{frame('РОЗЫСК')}\n"
         f"🚨 {stars}\n{SEP}\n"
         f"💸 Штраф сдачи: {u['stars']*200} $\n"
         f"🚔 /surrender — сдаться\n"
         f"🤫 /hide — спрятаться\n"
         f"💰 /bribe <сумма> — подкупить")

def cmd_surrender(vk_id, peer_id, args):
    u = get_user(vk_id)
    fine = u['stars'] * 200
    if u['balance'] < fine:
        send(peer_id, f"❌ Нужно {fine} $.")
        return
    upd(vk_id, balance=u['balance'] - fine, stars=0)
    send(peer_id, f"🚔 Сдался\n{SEP}\n💸 -{fine} $")

def cmd_hide(vk_id, peer_id, args):
    u = get_user(vk_id)
    if u['stars'] == 0:
        send(peer_id, "🤷 Ты не в розыске.")
        return
    if random.random() < 0.7:
        upd(vk_id, stars=0)
        send(peer_id, "🤫 Спрятался\n🚨 Розыск сброшен")
    else:
        upd(vk_id, stars=min(u['stars'] + 1, 6))
        send(peer_id, f"❌ Нашли!\n🚨 {min(u['stars']+1, 6)} ⭐")

def cmd_bribe(vk_id, peer_id, args):
    if not args or not args[0].isdigit():
        send(peer_id, "ℹ️ /bribe <сумма> (мин 500 $)")
        return
    s = int(args[0])
    if s < 500:
        send(peer_id, "❌ Минимум 500 $.")
        return
    u = get_user(vk_id)
    if u['balance'] < s:
        send(peer_id, "❌ Мало денег.")
        return
    if u['stars'] == 0:
        send(peer_id, "🤷 Не в розыске.")
        return
    drop = max(1, s // 500)
    upd(vk_id, balance=u['balance'] - s, stars=max(0, u['stars'] - drop))
    send(peer_id, f"💰 Подкуп\n{SEP}\n💸 -{s} $\n🚨 -{drop} ⭐")

# ============================================================
#                       HOSPITAL
# ============================================================
def cmd_hospital(vk_id, peer_id, args):
    left, reason = hospital_left(vk_id)
    if left:
        send(peer_id, f"🏥 {reason or 'больница'}\n⏳ {left//60}м {left%60}с")
    else:
        send(peer_id, "✅ Ты здоров.\n🏥 /heal — 50 $")

def cmd_revive(vk_id, peer_id, args):
    target = None
    if args and args[0]:
        try: target = int(args[0].replace('id', '').strip())
        except: pass
    if not target:
        send(peer_id, "ℹ️ /revive <id> — 500 $")
        return
    left, _ = hospital_left(target)
    if not left:
        send(peer_id, "🤷 Игрок не в больнице.")
        return
    u = get_user(vk_id)
    if u['balance'] < 500:
        send(peer_id, "❌ Нужно 500 $.")
        return
    add_money(vk_id, -500)
    cur.execute("DELETE FROM hospital WHERE vk_id=?", (target,))
    upd(target, health=100)
    conn.commit()
    send(peer_id, f"✅ Воскресил id{target}")

def cmd_heal(vk_id, peer_id, args):
    u = get_user(vk_id)
    if u['balance'] < 50:
        send(peer_id, "❌ Нужно 50 $.")
        return
    upd(vk_id, balance=u['balance'] - 50, health=100)
    send(peer_id, "🏥 HP восстановлено (100/100)")

# ============================================================
#                       TRANSPORT
# ============================================================
def cmd_cars(vk_id, peer_id, args):
    txt = f"{frame('МАШИНЫ')}\n"
    for n, (p, s) in CARS.items():
        txt += f"🚗 {n} — {p} $ (скорость {s})\n"
    txt += "\n/buy_car <название>"
    send(peer_id, txt)

def cmd_buy_car(vk_id, peer_id, args):
    if not args:
        send(peer_id, "ℹ️ /buy_car <название>")
        return
    n = ' '.join(args).lower()
    if n not in CARS:
        send(peer_id, "❌ Нет такой машины. /cars")
        return
    p, _ = CARS[n]
    u = get_user(vk_id)
    if u['balance'] < p:
        send(peer_id, f"❌ Нужно {p} $.")
        return
    cars = json.loads(u['cars'] or '[]')
    cars.append(n)
    upd(vk_id, balance=u['balance'] - p, cars=json.dumps(cars), car=n,
        car_fuel=100, car_health=100)
    send(peer_id, f"✅ Куплена: {n}")

def cmd_garage(vk_id, peer_id, args):
    u = get_user(vk_id)
    cars = json.loads(u['cars'] or '[]')
    if not cars:
        send(peer_id, "🅿️ Гараж пуст.")
        return
    send(peer_id,
         f"{frame('ГАРАЖ')}\n"
         + "\n".join(f"🚗 {c}" for c in cars)
         + f"\n{SEP}\n⛽ {u['car_fuel']}/100 | 🔧 {u['car_health']}/100")

def cmd_sell_car(vk_id, peer_id, args):
    if not args:
        send(peer_id, "ℹ️ /sell_car <название>")
        return
    n = ' '.join(args).lower()
    u = get_user(vk_id)
    cars = json.loads(u['cars'] or '[]')
    if n not in cars:
        send(peer_id, "❌ Нет такой машины.")
        return
    cars.remove(n)
    refund = CARS[n][0] // 2
    add_money(vk_id, refund)
    upd(vk_id, cars=json.dumps(cars), car=cars[-1] if cars else None)
    send(peer_id, f"💰 Продано за {refund} $")

def cmd_race(vk_id, peer_id, args):
    u = get_user(vk_id)
    if not u['car']:
        send(peer_id, "❌ Нужна машина. /cars")
        return
    if u['balance'] < 100:
        send(peer_id, "❌ Ставка 100 $.")
        return
    add_money(vk_id, -100)
    sp = CARS.get(u['car'], (0, 1))[1]
    if random.random() < 0.4 + sp * 0.1:
        loot = 200 + sp * 150
        add_money(vk_id, loot)
        add_xp(vk_id, 25)
        send(peer_id, f"🏁 ПОБЕДА!\n{SEP}\n💰 +{loot} $")
    else:
        send(peer_id, "🏁 Проиграл гонку.")

def cmd_refuel(vk_id, peer_id, args):
    u = get_user(vk_id)
    if not u['car']:
        send(peer_id, "❌ Нет машины.")
        return
    if u['balance'] < 50:
        send(peer_id, "❌ Нужно 50 $.")
        return
    upd(vk_id, balance=u['balance'] - 50, car_fuel=100)
    send(peer_id, "⛽ Бак полный (100/100)")

def cmd_repair(vk_id, peer_id, args):
    u = get_user(vk_id)
    if not u['car']:
        send(peer_id, "❌ Нет машины.")
        return
    if u['balance'] < 500:
        send(peer_id, "❌ Нужно 500 $.")
        return
    upd(vk_id, balance=u['balance'] - 500, car_health=100)
    send(peer_id, "🔧 Отремонтировано (100/100)")

# ============================================================
#                       REALTY
# ============================================================
def cmd_houses(vk_id, peer_id, args):
    txt = f"{frame('ДОМА')}\n"
    for n, (p, inc) in HOUSES.items():
        txt += f"🏠 {n} — {p} $ (доход {inc}/ч)\n"
    txt += "\n/buy_house <название>"
    send(peer_id, txt)

def cmd_buy_house(vk_id, peer_id, args):
    if not args:
        send(peer_id, "ℹ️ /buy_house <название>")
        return
    n = ' '.join(args).lower()
    if n not in HOUSES:
        send(peer_id, "❌ Нет такого дома. /houses")
        return
    p, _ = HOUSES[n]
    u = get_user(vk_id)
    if u['balance'] < p:
        send(peer_id, f"❌ Нужно {p} $.")
        return
    upd(vk_id, balance=u['balance'] - p, house=n)
    send(peer_id, f"🏠 Куплен: {n}")

def cmd_business(vk_id, peer_id, args):
    txt = f"{frame('БИЗНЕС')}\n"
    for n, (p, inc) in BUSINESSES.items():
        txt += f"💼 {n} — {p} $ (доход {inc}/ч)\n"
    txt += "\n/buy_business <название>"
    send(peer_id, txt)

def cmd_buy_business(vk_id, peer_id, args):
    if not args:
        send(peer_id, "ℹ️ /buy_business <название>")
        return
    n = ' '.join(args).lower()
    if n not in BUSINESSES:
        send(peer_id, "❌ Нет такого бизнеса. /business")
        return
    p, _ = BUSINESSES[n]
    u = get_user(vk_id)
    if u['balance'] < p:
        send(peer_id, f"❌ Нужно {p} $.")
        return
    bs = json.loads(u['businesses'] or '[]')
    bs.append(n)
    upd(vk_id, balance=u['balance'] - p, businesses=json.dumps(bs))
    send(peer_id, f"💼 Куплен бизнес: {n}")

def cmd_collect(vk_id, peer_id, args):
    u = get_user(vk_id)
    now = int(time.time())
    if now - u['last_collect'] < 3600:
        left = 3600 - (now - u['last_collect'])
        send(peer_id, f"⏳ Доход через {left//60}м")
        return
    total = 0
    if u['house']: total += HOUSES[u['house']][1]
    for b in json.loads(u['businesses'] or '[]'):
        total += BUSINESSES[b][1]
    if total == 0:
        send(peer_id, "❌ Нет недвижимости.")
        return
    add_money(vk_id, total)
    upd(vk_id, last_collect=now)
    send(peer_id, f"💰 Собрано доходов\n{SEP}\n💵 +{total} $")

# ============================================================
#                       CLANS
# ============================================================
def cmd_clan(vk_id, peer_id, args):
    u = get_user(vk_id)
    if not u['clan']:
        send(peer_id,
             f"{frame('КЛАН')}\n"
             f"Ты без клана.\n{SEP}\n"
             f"🔨 /clan_create <название> — 5000 $\n"
             f"🚪 /clan_join <название>")
        return
    cur.execute("SELECT * FROM clans WHERE name=?", (u['clan'],))
    c = cur.fetchone()
    if not c:
        upd(vk_id, clan=None)
        send(peer_id, "❌ Клан удалён.")
        return
    members = json.loads(c['members'])
    send(peer_id,
         f"{frame('КЛАН')}\n"
         f"👥 «{c['name']}»\n{SEP}\n"
         f"👑 Лидер: id{c['leader_id']}\n"
         f"👤 Участников: {len(members)}\n"
         f"💰 Казна: {c['bank']} $\n"
         f"🏆 Побед: {c['wars_won']}")

def cmd_clan_create(vk_id, peer_id, args):
    if not args:
        send(peer_id, "ℹ️ /clan_create <название>")
        return
    name = ' '.join(args)[:20]
    u = get_user(vk_id)
    if u['clan']:
        send(peer_id, "❌ Уже в клане.")
        return
    if u['balance'] < 5000:
        send(peer_id, "❌ Нужно 5000 $.")
        return
    cur.execute("SELECT name FROM clans WHERE name=?", (name,))
    if cur.fetchone():
        send(peer_id, "❌ Имя занято.")
        return
    add_money(vk_id, -5000)
    cur.execute("INSERT INTO clans (name,leader_id,members) VALUES (?,?,?)",
                (name, vk_id, json.dumps([vk_id])))
    upd(vk_id, clan=name)
    conn.commit()
    send(peer_id, f"👥 Клан «{name}» создан!")

def cmd_clan_join(vk_id, peer_id, args):
    if not args:
        send(peer_id, "ℹ️ /clan_join <название>")
        return
    name = ' '.join(args)
    u = get_user(vk_id)
    if u['clan']:
        send(peer_id, "❌ Уже в клане.")
        return
    cur.execute("SELECT members FROM clans WHERE name=?", (name,))
    r = cur.fetchone()
    if not r:
        send(peer_id, "❌ Клана нет.")
        return
    m = json.loads(r[0])
    m.append(vk_id)
    cur.execute("UPDATE clans SET members=? WHERE name=?", (json.dumps(m), name))
    upd(vk_id, clan=name)
    conn.commit()
    send(peer_id, f"✅ Вступил в «{name}»")

def cmd_clan_leave(vk_id, peer_id, args):
    u = get_user(vk_id)
    if not u['clan']:
        send(peer_id, "❌ Не в клане.")
        return
    cur.execute("SELECT members FROM clans WHERE name=?", (u['clan'],))
    m = json.loads(cur.fetchone()[0])
    if vk_id in m: m.remove(vk_id)
    cur.execute("UPDATE clans SET members=? WHERE name=?", (json.dumps(m), u['clan']))
    upd(vk_id, clan=None)
    conn.commit()
    send(peer_id, "🚪 Вышел из клана.")

def cmd_clan_war(vk_id, peer_id, args):
    if not args:
        send(peer_id, "ℹ️ /clan_war <название>")
        return
    n = ' '.join(args)
    u = get_user(vk_id)
    if not u['clan']:
        send(peer_id, "❌ Нет клана.")
        return
    cur.execute("SELECT members FROM clans WHERE name IN (?,?)", (u['clan'], n))
    rs = cur.fetchall()
    if len(rs) < 2:
        send(peer_id, "❌ Клана нет.")
        return
    a, b = len(json.loads(rs[0][0])), len(json.loads(rs[1][0]))
    if random.random() < a / (a + b):
        cur.execute("UPDATE clans SET wars_won=wars_won+1 WHERE name=?", (u['clan'],))
        conn.commit()
        send(peer_id, f"🏆 «{u['clan']}» побеждает!")
    else:
        send(peer_id, f"💀 «{n}» побеждает.")

def cmd_clan_top(vk_id, peer_id, args):
    cur.execute("SELECT name, bank, wars_won FROM clans ORDER BY wars_won DESC, bank DESC LIMIT 10")
    rows = cur.fetchall()
    if not rows:
        send(peer_id, "Пусто.")
        return
    txt = f"{frame('ТОП КЛАНОВ')}\n"
    for i, r in enumerate(rows, 1):
        txt += f"{i}. {r[0]} — {r[2]} побед, {r[1]} $\n"
    send(peer_id, txt)

def cmd_clan_chat(vk_id, peer_id, args):
    if not args:
        send(peer_id, "ℹ️ /clan_chat <сообщение>")
        return
    u = get_user(vk_id)
    if not u['clan']:
        send(peer_id, "❌ Нет клана.")
        return
    msg = ' '.join(args)
    cur.execute("SELECT members FROM clans WHERE name=?", (u['clan'],))
    for m in json.loads(cur.fetchone()[0]):
        if m == vk_id: continue
        try:
            vk.messages.send(peer_id=m, random_id=random.randint(1, 2**31 - 1),
                             message=f"💬 [{u['clan']}] {u['nick']}: {msg}")
        except Exception:
            pass
    send(peer_id, "✅ Отправлено клану.")

def cmd_clan_kick(vk_id, peer_id, args):
    u = get_user(vk_id)
    if not u['clan']:
        send(peer_id, "❌ Нет клана.")
        return
    cur.execute("SELECT leader_id, members FROM clans WHERE name=?", (u['clan'],))
    r = cur.fetchone()
    if r[0] != vk_id:
        send(peer_id, "❌ Только лидер может кикать.")
        return
    target, _ = resolve_target(vk_id, args)
    if not target:
        send(peer_id, "ℹ️ /clan_kick — ответом на сообщение\nИли: /clan_kick <id>")
        return
    m = json.loads(r[1])
    if target in m: m.remove(target)
    cur.execute("UPDATE clans SET members=? WHERE name=?", (json.dumps(m), u['clan']))
    upd(target, clan=None)
    conn.commit()
    send(peer_id, f"✅ Кикнут id{target}")

# ============================================================
#                       CASINO
# ============================================================
def cmd_casino(vk_id, peer_id, args):
    send(peer_id, f"{frame('КАЗИНО')}\n"
         f"🎰 /slots <ставка>\n"
         f"🎡 /roulette <ставка>\n"
         f"🃏 /blackjack <ставка>\n"
         f"🎟️ /lottery")

def cmd_slots(vk_id, peer_id, args):
    u = get_user(vk_id)
    bet = int(args[0]) if args and args[0].isdigit() else 100
    if u['balance'] < bet:
        send(peer_id, "❌ Мало денег.")
        return
    add_money(vk_id, -bet)
    s = [random.choice(['🍒', '🍋', '🍊', '💎', '7️⃣']) for _ in range(3)]
    if s[0] == s[1] == s[2]:
        win = bet * (10 if s[0] == '7️⃣' else 5)
        add_money(vk_id, win)
        send(peer_id, f"🎰 {' '.join(s)}\n{SEP}\n🎉 ДЖЕКПОТ +{win} $")
    elif s[0] == s[1] or s[1] == s[2]:
        add_money(vk_id, bet * 2)
        send(peer_id, f"🎰 {' '.join(s)}\n{SEP}\n✅ x2 (+{bet} $)")
    else:
        send(peer_id, f"🎰 {' '.join(s)}\n{SEP}\n❌ -{bet} $")

def cmd_roulette(vk_id, peer_id, args):
    u = get_user(vk_id)
    bet = int(args[0]) if args and args[0].isdigit() else 100
    if u['balance'] < bet:
        send(peer_id, "❌ Мало.")
        return
    add_money(vk_id, -bet)
    n = random.randint(0, 36)
    if n == 0:
        send(peer_id, f"🎡 0\n❌ -{bet} $")
    elif n % 2 == 0:
        add_money(vk_id, bet * 2)
        send(peer_id, f"🎡 {n} (чёт)\n✅ +{bet} $")
    else:
        send(peer_id, f"🎡 {n} (нечёт)\n❌ -{bet} $")

def cmd_blackjack(vk_id, peer_id, args):
    u = get_user(vk_id)
    bet = int(args[0]) if args and args[0].isdigit() else 100
    if u['balance'] < bet:
        send(peer_id, "❌ Мало.")
        return
    add_money(vk_id, -bet)
    you, dealer = random.randint(15, 21), random.randint(15, 21)
    if you > dealer:
        add_money(vk_id, bet * 2)
        send(peer_id, f"🃏 Ты:{you} | Дилер:{dealer}\n✅ +{bet} $")
    elif you == dealer:
        add_money(vk_id, bet)
        send(peer_id, f"🃏 Ничья ({you})")
    else:
        send(peer_id, f"🃏 Ты:{you} | Дилер:{dealer}\n❌ -{bet} $")

def cmd_lottery(vk_id, peer_id, args):
    u = get_user(vk_id)
    if u['balance'] < 50:
        send(peer_id, "❌ Нужно 50 $.")
        return
    add_money(vk_id, -50)
    if random.random() < 0.05:
        add_money(vk_id, 10000)
        send(peer_id, "🎟️ ДЖЕКПОТ! +10000 $")
    else:
        send(peer_id, "🎟️ Пусто. -50 $")

# ============================================================
#                       BANK
# ============================================================
def cmd_bank(vk_id, peer_id, args):
    u = get_user(vk_id)
    send(peer_id,
         f"{frame('БАНК')}\n"
         f"💵 Наличные: {u['balance']} $\n"
         f"🏦 Вклад: {u['bank']} $\n{SEP}\n"
         f"/deposit <сумма> — положить\n"
         f"/withdraw <сумма> — снять\n"
         f"/interest — 2% в сутки")

def cmd_deposit(vk_id, peer_id, args):
    if not args or not args[0].isdigit():
        send(peer_id, "ℹ️ /deposit <сумма>")
        return
    s = int(args[0])
    u = get_user(vk_id)
    if u['balance'] < s:
        send(peer_id, "❌ Мало наличных.")
        return
    upd(vk_id, balance=u['balance'] - s, bank=u['bank'] + s)
    send(peer_id, f"✅ +{s} $ в банк")

def cmd_withdraw(vk_id, peer_id, args):
    if not args or not args[0].isdigit():
        send(peer_id, "ℹ️ /withdraw <сумма>")
        return
    s = int(args[0])
    u = get_user(vk_id)
    if u['bank'] < s:
        send(peer_id, "❌ Мало в банке.")
        return
    upd(vk_id, balance=u['balance'] + s, bank=u['bank'] - s)
    send(peer_id, f"✅ -{s} $ из банка")

def cmd_interest(vk_id, peer_id, args):
    u = get_user(vk_id)
    bonus = min(1000, int(u['bank'] * 0.02))
    if bonus <= 0:
        send(peer_id, "❌ Нет вклада.")
        return
    add_money(vk_id, bonus)
    send(peer_id, f"🏦 Проценты\n{SEP}\n💰 +{bonus} $ (2%)")

# ============================================================
#                       MARKET / STOCKS
# ============================================================
def cmd_market(vk_id, peer_id, args):
    now = int(time.time())
    cur.execute("SELECT item, price, updated_at FROM black_market")
    txt = f"{frame('ЧЁРНЫЙ РЫНОК')}\n"
    for it, p, ts in cur.fetchall():
        if now - ts > 7200:
            newp = max(10, int(p * random.uniform(0.7, 1.3)))
            cur.execute("UPDATE black_market SET price=?, updated_at=? WHERE item=?",
                        (newp, now, it))
            p = newp
        txt += f"🕶️ {it} — {p} $\n"
    conn.commit()
    txt += "\n/buy_black <название>"
    send(peer_id, txt)

def cmd_buy_black(vk_id, peer_id, args):
    if not args:
        send(peer_id, "ℹ️ /buy_black <название>")
        return
    n = ' '.join(args).lower()
    cur.execute("SELECT price FROM black_market WHERE item=?", (n,))
    r = cur.fetchone()
    if not r:
        send(peer_id, "❌ Нет такого товара. /market")
        return
    u = get_user(vk_id)
    if u['balance'] < r[0]:
        send(peer_id, f"❌ Нужно {r[0]} $.")
        return
    add_money(vk_id, -r[0])
    if n in ('наркотики', 'отмычка'):
        upd(vk_id, reputation=u['reputation'] + 1)
    else:
        w = json.loads(u['weapons'] or '{}')
        w[n] = w.get(n, 0) + 1
        upd(vk_id, weapons=json.dumps(w))
    send(peer_id, f"🕶️ Куплено: {n}")

def cmd_sell_drugs(vk_id, peer_id, args):
    u = get_user(vk_id)
    if u['reputation'] < 1:
        send(peer_id, "❌ Нет товара.")
        return
    cur.execute("SELECT price FROM black_market WHERE item='наркотики'")
    profit = int(cur.fetchone()[0] * random.uniform(1.0, 1.8))
    add_money(vk_id, profit)
    upd(vk_id, reputation=u['reputation'] - 1)
    send(peer_id, f"💰 Продал\n{SEP}\n+{profit} $")

def cmd_stocks(vk_id, peer_id, args):
    now = int(time.time())
    cur.execute("SELECT ticker, price, updated_at FROM stock_prices")
    txt = f"{frame('АКЦИИ')}\n"
    for t, p, ts in cur.fetchall():
        if now - ts > 1800:
            newp = max(10, p * random.uniform(0.8, 1.2))
            cur.execute("UPDATE stock_prices SET price=?, updated_at=? WHERE ticker=?",
                        (newp, now, t))
            p = newp
        cur.execute("SELECT amount FROM stock_holdings WHERE vk_id=? AND ticker=?", (vk_id, t))
        r = cur.fetchone()
        txt += f"📈 {t} — {p:.0f} $ (у тебя: {r[0] if r else 0})\n"
    conn.commit()
    txt += "\n/stock_buy <ticker> <n>\n/stock_sell <ticker> <n>"
    send(peer_id, txt)

def cmd_stock_buy(vk_id, peer_id, args):
    if len(args) < 2 or not args[1].isdigit():
        send(peer_id, "ℹ️ /stock_buy <ticker> <кол-во>")
        return
    t = args[0].upper()
    n = int(args[1])
    cur.execute("SELECT price FROM stock_prices WHERE ticker=?", (t,))
    r = cur.fetchone()
    if not r:
        send(peer_id, "❌ Нет тикера. /stocks")
        return
    cost = int(r[0] * n)
    u = get_user(vk_id)
    if u['balance'] < cost:
        send(peer_id, f"❌ Нужно {cost} $.")
        return
    add_money(vk_id, -cost)
    cur.execute("INSERT OR IGNORE INTO stock_holdings (vk_id,ticker,amount) VALUES (?,?,0)",
                (vk_id, t))
    cur.execute("UPDATE stock_holdings SET amount=amount+? WHERE vk_id=? AND ticker=?",
                (n, vk_id, t))
    conn.commit()
    send(peer_id, f"📈 Куплено {n}×{t} за {cost} $")

def cmd_stock_sell(vk_id, peer_id, args):
    if len(args) < 2 or not args[1].isdigit():
        send(peer_id, "ℹ️ /stock_sell <ticker> <кол-во>")
        return
    t = args[0].upper()
    n = int(args[1])
    cur.execute("SELECT amount FROM stock_holdings WHERE vk_id=? AND ticker=?", (vk_id, t))
    r = cur.fetchone()
    if not r or r[0] < n:
        send(peer_id, "❌ Мало акций.")
        return
    cur.execute("SELECT price FROM stock_prices WHERE ticker=?", (t,))
    income = int(cur.fetchone()[0] * n)
    add_money(vk_id, income)
    cur.execute("UPDATE stock_holdings SET amount=amount-? WHERE vk_id=? AND ticker=?",
                (n, vk_id, t))
    conn.commit()
    send(peer_id, f"💵 Продано {n}×{t} за {income} $")

# ============================================================
#                       QUESTS / ACHIEVEMENTS
# ============================================================
def cmd_quests(vk_id, peer_id, args):
    q, p, c = get_quests(vk_id)
    txt = f"{frame('КВЕСТЫ')}\n"
    for i, item in enumerate(q, 1):
        mark = "✅" if (i - 1) in c else ("🎁" if p[i - 1] >= item[2] else "⬜")
        txt += f"{mark} {item[1]}\n   {p[i-1]}/{item[2]} — {item[3]} $ +{item[4]} XP\n"
    txt += "\n/claim_quest <1-3>"
    send(peer_id, txt)

def cmd_claim_quest(vk_id, peer_id, args):
    if not args or not args[0].isdigit():
        send(peer_id, "ℹ️ /claim_quest <1-3>")
        return
    i = int(args[0]) - 1
    q, p, c = get_quests(vk_id)
    if i < 0 or i >= len(q):
        send(peer_id, "❌ Неверный номер.")
        return
    if i in c:
        send(peer_id, "❌ Уже забрано.")
        return
    item = q[i]
    if p[i] < item[2]:
        send(peer_id, f"❌ Не выполнено ({p[i]}/{item[2]}).")
        return
    c.add(i)
    cur.execute("UPDATE daily_quests SET claimed=? WHERE vk_id=? AND date=?",
                (json.dumps(list(c)), vk_id, datetime.date.today().isoformat()))
    add_money(vk_id, item[3])
    u = get_user(vk_id)
    upd(vk_id, xp=u['xp'] + item[4])
    conn.commit()
    send(peer_id, f"🎁 Награда\n{SEP}\n💰 +{item[3]} $\n⭐ +{item[4]} XP")

ACHIEVEMENTS = {
    'first_crime': 'Первая кража', 'first_kill': 'Первое убийство',
    'millionaire': 'Миллионер', 'bank_robber': 'Грабитель банка',
    'heist_master': 'Мастер ограблений', 'clan_leader': 'Лидер клана',
    'lvl_10': '10 уровень', 'lvl_25': '25 уровень', 'lvl_50': '50 уровень',
    'wanted_6': '6 звёзд розыска', 'married': 'Женат/Замужем',
}

def cmd_achievements(vk_id, peer_id, args):
    cur.execute("SELECT ach_id FROM achievements WHERE vk_id=?", (vk_id,))
    unlocked = {r[0] for r in cur.fetchall()}
    txt = f"{frame('ДОСТИЖЕНИЯ')}\nОткрыто: {len(unlocked)}/{len(ACHIEVEMENTS)}\n{SEP}\n"
    for aid, name in ACHIEVEMENTS.items():
        mark = "✅" if aid in unlocked else "⬜"
        txt += f"{mark} {name}\n"
    send(peer_id, txt)

# ============================================================
#                       DUELS
# ============================================================
PENDING_DUELS = {}

def cmd_duel(vk_id, peer_id, args):
    if len(args) < 2 or not args[1].isdigit():
        send(peer_id, "ℹ️ /duel <id> <ставка>")
        return
    try:
        target = int(args[0].replace('id', '').strip())
    except Exception:
        send(peer_id, "❌ Неверный ID.")
        return
    bet = int(args[1])
    if target == vk_id:
        send(peer_id, "❌ Нельзя дуэль с собой.")
        return
    u, t = get_user(vk_id), get_user(target)
    if u['balance'] < bet:
        send(peer_id, "❌ Мало денег.")
        return
    if t['balance'] < bet:
        send(peer_id, "❌ У цели мало денег.")
        return
    if target in PENDING_DUELS:
        send(peer_id, "❌ Уже есть вызов.")
        return
    PENDING_DUELS[target] = (vk_id, bet, int(time.time()))
    send(peer_id, f"⚔️ Вызов отправлен {t['nick']}\n💰 Ставка: {bet} $")
    try:
        vk.messages.send(peer_id=target, random_id=random.randint(1, 2**31 - 1),
                         message=f"⚔️ {u['nick']} вызывает на дуэль!\n💰 Ставка: {bet} $\n\n/duel_accept\n/duel_decline")
    except Exception:
        pass

def cmd_duel_accept(vk_id, peer_id, args):
    if vk_id not in PENDING_DUELS:
        send(peer_id, "❌ Нет вызовов.")
        return
    challenger, bet, ts = PENDING_DUELS.pop(vk_id)
    if time.time() - ts > 60:
        send(peer_id, "❌ Вызов истёк.")
        return
    u, t = get_user(vk_id), get_user(challenger)
    def power(x):
        w = json.loads(x['weapons'] or '{}')
        wp = sum({'пистолет': 5, 'smg': 10, 'дробовик': 15, 'винтовка': 20, 'рпг': 30}.get(k, 0) * v
                 for k, v in w.items())
        return x['health'] + x['armor'] + wp + x['level'] * 2 + random.randint(0, 40)
    if power(u) >= power(t):
        add_money(challenger, -bet)
        add_money(vk_id, bet)
        upd(challenger, health=max(0, t['health'] - 30))
        send(peer_id, f"🏆 Победа над {t['nick']}\n💰 +{bet} $")
        try:
            vk.messages.send(peer_id=challenger, random_id=random.randint(1, 2**31 - 1),
                             message=f"💀 Проиграл дуэль {u['nick']}\n💰 -{bet} $")
        except Exception:
            pass
    else:
        add_money(vk_id, -bet)
        add_money(challenger, bet)
        upd(vk_id, health=max(0, u['health'] - 30))
        send(peer_id, f"💀 Проиграл {t['nick']}\n💰 -{bet} $")

def cmd_duel_decline(vk_id, peer_id, args):
    if vk_id in PENDING_DUELS: del PENDING_DUELS[vk_id]
    send(peer_id, "🚫 Вызов отклонён.")

# ============================================================
#                       STORY
# ============================================================
def check_mandatory(vk_id):
    cur.execute("SELECT COUNT(*) FROM story_progress WHERE vk_id=? AND completed=1", (vk_id,))
    return cur.fetchone()[0] >= len(MANDATORY_START)

def cmd_story(vk_id, peer_id, args):
    txt = f"{frame('СЮЖЕТ')}\n"
    for c, d in STORY.items():
        txt += f"📖 {d['title']}\n📍 {d['location']}\n🎯 {len(d['missions'])} миссий\n{SEP}\n"
    txt += "/story_chapter <1-5>"
    send(peer_id, txt)

def cmd_story_chapter(vk_id, peer_id, args):
    if not args:
        send(peer_id, "ℹ️ /story_chapter <1-5>")
        return
    c = args[0]
    if c not in STORY:
        send(peer_id, "❌ Доступно 1-5.")
        return
    d = STORY[c]
    cur.execute("SELECT mission_id, completed FROM story_progress WHERE vk_id=?", (vk_id,))
    done = dict(cur.fetchall())
    txt = f"{frame(d['title'][:22])}\n📍 {d['location']}\n{SEP}\n"
    for m in d['missions']:
        mark = "✅" if done.get(m['id']) else "⬜"
        txt += f"{mark} {m['id']} — {m['name']}\n"
    txt += "\n/mission <id>"
    send(peer_id, txt)

def cmd_mission(vk_id, peer_id, args):
    if not args:
        send(peer_id, "ℹ️ /mission <id>\nПример: /mission 1_01")
        return
    mid = args[0]
    found = None
    for c, d in STORY.items():
        for m in d['missions']:
            if m['id'] == mid:
                found = (d, m)
                break
        if found: break
    if not found:
        send(peer_id, "❌ Миссия не найдена.")
        return
    d, m = found
    if not check_mandatory(vk_id) and mid not in MANDATORY_START:
        send(peer_id, "⚠️ Сначала стартовые:\n" + "\n".join("/mission " + x for x in MANDATORY_START))
        return
    idx = d['missions'].index(m)
    if idx > 0:
        prev = d['missions'][idx - 1]['id']
        cur.execute("SELECT completed FROM story_progress WHERE vk_id=? AND mission_id=?", (vk_id, prev))
        r = cur.fetchone()
        if not r or not r[0]:
            send(peer_id, f"⚠️ Сначала /mission {prev}")
            return
    cur.execute("INSERT OR REPLACE INTO story_progress (vk_id,mission_id,completed,completed_at) VALUES (?,?,1,?)",
                (vk_id, mid, int(time.time())))
    conn.commit()
    add_money(vk_id, 200)
    add_xp(vk_id, 50)
    send(peer_id, f"✅ Миссия выполнена\n{SEP}\n📖 {m['name']}\n💰 +200 $\n⭐ +50 XP")

def cmd_story_progress(vk_id, peer_id, args):
    cur.execute("SELECT COUNT(*) FROM story_progress WHERE vk_id=? AND completed=1", (vk_id,))
    done = cur.fetchone()[0]
    total = sum(len(d['missions']) for d in STORY.values())
    send(peer_id, f"📊 Сюжет\n{SEP}\n[{bar(done, total, 15)}]\n{done}/{total} миссий")

# ============================================================
#                       MAP / WEATHER / PLAY
# ============================================================
def cmd_map(vk_id, peer_id, args):
    cur.execute("SELECT location, district FROM player_location WHERE vk_id=?", (vk_id,))
    r = cur.fetchone()
    loc, dist = (r[0], r[1]) if r else ("Хэмлет", "Мариана")
    txt = f"{frame('КАРТА')}\n📍 Ты здесь: {loc} ({dist})\n{SEP}\n"
    for d, locs in DISTRICTS.items():
        txt += f"🏙️ {d}: {', '.join(locs[:3])}...\n"
    txt += "\n/travel <локация>"
    send(peer_id, txt)

def cmd_travel(vk_id, peer_id, args):
    if not args:
        send(peer_id, "ℹ️ /travel <локация>\nСписок: /map")
        return
    dest = ' '.join(args).title()
    fd = None
    for d, locs in DISTRICTS.items():
        if dest in locs or dest == d:
            fd = d
            break
    if not fd:
        send(peer_id, "❌ Локация не найдена. /map")
        return
    cur.execute("INSERT OR REPLACE INTO player_location (vk_id,location,district) VALUES (?,?,?)",
                (vk_id, dest, fd))
    conn.commit()
    send(peer_id,
         f"🚗 Прибытие\n{SEP}\n📍 {dest} ({fd})\n"
         f"{LOCATION_DESC.get(dest, '')}\n🌦 {get_weather_text()}")

def cmd_weather(vk_id, peer_id, args):
    cur.execute("SELECT location FROM player_location WHERE vk_id=?", (vk_id,))
    r = cur.fetchone()
    loc = r[0] if r else "Леонида"
    send(peer_id, f"🌦 Погода в {loc}\n{SEP}\n{get_weather_text()}")

def cmd_play(vk_id, peer_id, args):
    u = get_user(vk_id)
    if not (has_test(vk_id) or is_owner(vk_id)):
        if not world_ready():
            date = release_date()
            if not date:
                send(peer_id, "🔒 Владелец не назначил дату релиза.\n📅 Пример: /set_release 19 ноября 2026, 00:00")
            else:
                send(peer_id, f"🔒 Мир закрыт. Релиз: {date}")
            return
        if not (u['ps5'] and u['psn_registered'] and u['gta6_bought']):
            send(peer_id, "❌ Нужны: PS5 + PSN + GTA 6")
            return
    if not check_mandatory(vk_id):
        send(peer_id, "⚠️ Сначала стартовые миссии:\n" + "\n".join("/mission " + x for x in MANDATORY_START))
        return
    tag = " 🧪 ТЕСТ" if has_test(vk_id) and not game_open() else ""
    send(peer_id, f"{frame('ИГРА' + tag)}\nВыбирай действие:", kb_game())

# ============================================================
#                       ADMIN
# ============================================================
def cmd_staff(vk_id, peer_id, args):
    cur.execute("SELECT nick, role, vk_id, rank, test_access FROM users WHERE role!='Игрок' OR rank>0 ORDER BY rank DESC")
    rows = cur.fetchall()
    if not rows:
        send(peer_id, "🤷 Администрации нет.")
        return
    txt = f"{frame('СОСТАВ')}\n"
    for r in rows:
        mark = "🧪" if r['rank'] >= 20 else "  "
        t = " [ТЕСТ]" if r['test_access'] else ""
        txt += f"• {r['nick']} — {r['role']} (должность {r['rank']}) {mark}{t}\n"
    send(peer_id, txt)

def cmd_roles(vk_id, peer_id, args):
    send(peer_id,
         f"{frame('РОЛИ')}\n"
         f"👤 Игрок — только игры\n"
         f"🛡 Модератор — модерация\n"
         f"🛠 Администратор — помощь\n"
         f"👑 Владелец — всё\n\n"
         f"Должности 0-100 — для тест-доступа\n"
         f"📋 /staff — состав")

def cmd_set_role(vk_id, peer_id, args):
    if not is_owner(vk_id):
        send(peer_id, "⛔ Только владелец может менять роли.")
        return
    target, rest = resolve_target(vk_id, args)
    if not target:
        send(peer_id,
             "ℹ️ Как назначить роль:\n"
             "1. Ответь на сообщение игрока: /set_role Администратор\n"
             "2. Или напрямую: /set_role <id> Администратор\n\n"
             "Доступные роли:\n"
             "• Игрок\n• Модератор\n• Администратор\n• Владелец")
        return
    role = ' '.join(rest)
    if role not in ['Игрок', 'Модератор', 'Администратор', 'Владелец']:
        send(peer_id, "❌ Неверная роль.\nДоступно: Игрок, Модератор, Администратор, Владелец")
        return
    get_user(target)
    upd(target, role=role)
    send(peer_id, f"✅ Пользователь id{target} → роль «{role}»")

def cmd_set_rank(vk_id, peer_id, args):
    if not is_owner(vk_id):
        send(peer_id, "⛔ Только владелец.")
        return
    target, rest = resolve_target(vk_id, args)
    if not target or not rest or not rest[0].lstrip('-').isdigit():
        send(peer_id,
             "ℹ️ Как установить должность:\n"
             "1. Ответом: /set_rank 50\n"
             "2. Или: /set_rank <id> 50\n\n"
             "Диапазон 0-100. С 20+ можно выдавать тест-доступ.")
        return
    rk = int(rest[0])
    if not 0 <= rk <= 100:
        send(peer_id, "❌ Должность 0-100.")
        return
    get_user(target)
    upd(target, rank=rk)
    note = " ✅ может выдавать тест" if can_grant_test_rank(rk) else " ❌"
    send(peer_id, f"✅ id{target} → должность {rk}\n🎖 {get_rank_title(rk)}{note}")

def cmd_grant_test(vk_id, peer_id, args):
    if not (is_owner(vk_id) or can_grant_test_rank(get_rank(vk_id))):
        send(peer_id, "⛔ Нужна должность 20-100 или владелец.")
        return
    target, _ = resolve_target(vk_id, args)
    if not target:
        send(peer_id, "ℹ️ /grant_test — ответом на сообщение\nИли: /grant_test <id>")
        return
    get_user(target)
    upd(target, test_access=1, test_granted_by=vk_id, test_granted_at=int(time.time()))
    send(peer_id, f"🧪 Тест-доступ выдан id{target}")

def cmd_revoke_test(vk_id, peer_id, args):
    if not (is_owner(vk_id) or can_grant_test_rank(get_rank(vk_id))):
        send(peer_id, "⛔ Нужна должность 20-100 или владелец.")
        return
    target, _ = resolve_target(vk_id, args)
    if not target:
        send(peer_id, "ℹ️ /revoke_test — ответом на сообщение\nИли: /revoke_test <id>")
        return
    upd(target, test_access=0, test_granted_by=0, test_granted_at=0)
    send(peer_id, f"✅ Тест-доступ отозван у id{target}")

def cmd_test_list(vk_id, peer_id, args):
    cur.execute("SELECT vk_id, nick, test_granted_by, test_granted_at FROM users WHERE test_access=1 ORDER BY test_granted_at DESC")
    rows = cur.fetchall()
    if not rows:
        send(peer_id, "🧪 Нет активных тестеров.")
        return
    txt = f"{frame('ТЕСТЕРЫ')}\n"
    for r in rows:
        ts = datetime.datetime.fromtimestamp(r['test_granted_at']).strftime('%d.%m %H:%M') if r['test_granted_at'] else "—"
        txt += f"• {r['nick']} (id{r['vk_id']}) — {ts}\n"
    send(peer_id, txt)

def cmd_test_access(vk_id, peer_id, args):
    u = get_user(vk_id)
    if u.get('test_access'):
        ts = datetime.datetime.fromtimestamp(u['test_granted_at']).strftime('%d.%m %H:%M') if u['test_granted_at'] else "—"
        send(peer_id, f"🧪 ✅ Тест-доступ активен\nВыдал: id{u['test_granted_by']}\nКогда: {ts}")
    else:
        send(peer_id, "🧪 ❌ Нет тест-доступа.")

def cmd_set_release(vk_id, peer_id, args):
    if not is_owner(vk_id):
        send(peer_id, "⛔ Только владелец.")
        return
    if not args:
        send(peer_id,
             "ℹ️ Как установить дату релиза:\n"
             "/set_release <дата и время>\n\n"
             "📅 Пример:\n"
             "/set_release 19 ноября 2026, 00:00")
        return
    date = ' '.join(args)
    cur.execute("UPDATE settings SET value=? WHERE key='release_date'", (date,))
    conn.commit()
    send(peer_id, f"✅ Дата релиза установлена:\n📅 {date}")

def cmd_open_game(vk_id, peer_id, args):
    if not is_owner(vk_id):
        send(peer_id, "⛔ Только владелец.")
        return
    if not release_date():
        send(peer_id, "⚠️ Сначала задай дату:\n/set_release 19 ноября 2026, 00:00")
        return
    cur.execute("UPDATE settings SET value='1' WHERE key='game_open'")
    conn.commit()
    send(peer_id, "🎉 GTA 6 ОТКРЫТА!\nИгровые команды доступны всем.")

def cmd_close_game(vk_id, peer_id, args):
    if not is_owner(vk_id):
        send(peer_id, "⛔ Только владелец.")
        return
    cur.execute("UPDATE settings SET value='0' WHERE key='game_open'")
    conn.commit()
    send(peer_id, "🔒 GTA 6 ЗАКРЫТА.")

def cmd_give_money(vk_id, peer_id, args):
    if not is_owner(vk_id):
        send(peer_id, "⛔ Только владелец.")
        return
    target, rest = resolve_target(vk_id, args)
    if not target or not rest or not rest[0].isdigit():
        send(peer_id, "ℹ️ /give_money <сумма> — ответом\nИли: /give_money <id> <сумма>")
        return
    s = int(rest[0])
    get_user(target)
    add_money(target, s)
    send(peer_id, f"✅ +{s} $ → id{target}")

def cmd_ban(vk_id, peer_id, args):
    if not is_owner(vk_id):
        send(peer_id, "⛔ Только владелец.")
        return
    target, rest = resolve_target(vk_id, args)
    if not target:
        send(peer_id, "ℹ️ /ban [причина] — ответом\nИли: /ban <id> [причина]")
        return
    reason = ' '.join(rest) or 'без причины'
    cur.execute("INSERT OR REPLACE INTO bans (vk_id,reason,ts) VALUES (?,?,?)",
                (target, reason, int(time.time())))
    conn.commit()
    send(peer_id, f"⛔ id{target} забанен: {reason}")

def cmd_mute_admin(vk_id, peer_id, args):
    if not is_owner(vk_id):
        send(peer_id, "⛔ Только владелец.")
        return
    target, rest = resolve_target(vk_id, args)
    if not target or not rest or not rest[0].isdigit():
        send(peer_id, "ℹ️ /mute_admin <минут> — ответом\nИли: /mute_admin <id> <минут>")
        return
    m = int(rest[0])
    cur.execute("INSERT OR REPLACE INTO mute (vk_id, until) VALUES (?,?)",
                (target, int(time.time()) + m * 60))
    conn.commit()
    send(peer_id, f"🔇 id{target} замучен на {m} мин.")

def cmd_audit(vk_id, peer_id, args):
    if not is_owner(vk_id):
        send(peer_id, "⛔ Только владелец.")
        return
    target, _ = resolve_target(vk_id, args)
    if not target:
        send(peer_id, "ℹ️ /audit — ответом на сообщение\nИли: /audit <id>")
        return
    u = get_user(target)
    cur.execute("SELECT amount, reason, ts FROM transactions WHERE vk_id=? ORDER BY ts DESC LIMIT 20", (target,))
    rows = cur.fetchall()
    txt = (f"{frame('АУДИТ')}\n"
           f"👤 {u['nick']} (id{target})\n"
           f"💰 Баланс: {u['balance']} $ | Банк: {u['bank']} $\n"
           f"{SEP}\n")
    if not rows:
        txt += "Транзакций нет."
    else:
        for r in rows:
            d = datetime.datetime.fromtimestamp(r['ts']).strftime('%d.%m %H:%M')
            sign = '+' if r['amount'] >= 0 else ''
            txt += f"{sign}{r['amount']}$ — {r['reason']} ({d})\n"
    send(peer_id, txt[:3800])

# ============================================================
#                       DISPATCH
# ============================================================
COMMANDS = {
    'start': cmd_start, 'help': cmd_help, 'profile': cmd_profile, 'nick': cmd_nick,
    'daily': cmd_daily, 'top': cmd_top, 'release': cmd_release, 'time': cmd_time,
    'shop': cmd_shop, 'buy_ps5': cmd_buy_ps5, 'register_psn': cmd_register_psn, 'buy_gta6': cmd_buy_gta6,
    'weapons': cmd_weapons, 'buy_weapon': cmd_buy_weapon, 'food': cmd_food, 'buy_food': cmd_buy_food, 'feed': cmd_feed, 'armor': cmd_armor,
    'jobs': cmd_jobs, 'job': cmd_job, 'work': cmd_work,
    'steal': cmd_steal, 'hack': cmd_hack, 'rob': cmd_rob, 'kill': cmd_kill, 'drugs': cmd_drugs, 'atm_hack': cmd_atm_hack, 'bank_rob': cmd_bank_rob, 'heist': cmd_heist,
    'wanted': cmd_wanted, 'surrender': cmd_surrender, 'hide': cmd_hide, 'bribe': cmd_bribe,
    'hospital': cmd_hospital, 'revive': cmd_revive, 'heal': cmd_heal,
    'cars': cmd_cars, 'buy_car': cmd_buy_car, 'garage': cmd_garage, 'sell_car': cmd_sell_car, 'race': cmd_race, 'refuel': cmd_refuel, 'repair': cmd_repair,
    'houses': cmd_houses, 'buy_house': cmd_buy_house, 'business': cmd_business, 'buy_business': cmd_buy_business, 'collect': cmd_collect,
    'clan': cmd_clan, 'clan_create': cmd_clan_create, 'clan_join': cmd_clan_join, 'clan_leave': cmd_clan_leave,
    'clan_war': cmd_clan_war, 'clan_top': cmd_clan_top, 'clan_chat': cmd_clan_chat, 'clan_kick': cmd_clan_kick,
    'casino': cmd_casino, 'slots': cmd_slots, 'roulette': cmd_roulette, 'blackjack': cmd_blackjack, 'lottery': cmd_lottery,
    'bank': cmd_bank, 'deposit': cmd_deposit, 'withdraw': cmd_withdraw, 'interest': cmd_interest,
    'market': cmd_market, 'buy_black': cmd_buy_black, 'sell_drugs': cmd_sell_drugs,
    'stocks': cmd_stocks, 'stock_buy': cmd_stock_buy, 'stock_sell': cmd_stock_sell,
    'quests': cmd_quests, 'claim_quest': cmd_claim_quest, 'achievements': cmd_achievements,
    'duel': cmd_duel, 'duel_accept': cmd_duel_accept, 'duel_decline': cmd_duel_decline,
    'story': cmd_story, 'story_chapter': cmd_story_chapter, 'mission': cmd_mission, 'story_progress': cmd_story_progress,
    'map': cmd_map, 'travel': cmd_travel, 'weather': cmd_weather,
    'play': cmd_play,
    'staff': cmd_staff, 'roles': cmd_roles, 'set_role': cmd_set_role, 'set_rank': cmd_set_rank,
    'grant_test': cmd_grant_test, 'revoke_test': cmd_revoke_test, 'test_list': cmd_test_list, 'test_access': cmd_test_access,
    'set_release': cmd_set_release, 'open_game': cmd_open_game, 'close_game': cmd_close_game,
    'give_money': cmd_give_money, 'ban': cmd_ban, 'mute_admin': cmd_mute_admin, 'audit': cmd_audit,
}
COMMANDS.update(features.COMMANDS_FEATURES)
COMMANDS['audit'] = cmd_audit  # переопределяем с поддержкой reply

# Команды, доступные ДО открытия мира (база + админка)
PRE_RELEASE_COMMANDS = {
    # базовое
    'start', 'help', 'profile', 'nick', 'release', 'daily', 'top', 'time', 'achievements',
    # магазин
    'shop', 'buy_ps5', 'register_psn', 'buy_gta6',
    # админка (там свои проверки is_owner/rank)
    'staff', 'roles', 'set_role', 'set_rank',
    'grant_test', 'revoke_test', 'test_list', 'test_access',
    'set_release', 'open_game', 'close_game',
    'give_money', 'ban', 'mute_admin', 'audit', 'event_start',
}

def is_command_allowed(vk_id, cmd):
    # Владелец и тестеры — могут всё
    if is_owner(vk_id) or has_test(vk_id):
        return True
    # Инфо/магазин/админка — всегда
    if cmd in PRE_RELEASE_COMMANDS:
        return True
    # Всё остальное — только если мир открыт (дата задана + open_game=1)
    return world_ready()

GAME_ACTIONS_TO_QUEST = {
    'steal': 'steal', 'hack': 'hack', 'work': 'work', 'rob': 'rob',
    'race': 'race', 'feed': 'feed', 'kill': 'kill', 'slots': 'slots',
    'bank_rob': 'heist', 'heist': 'heist',
}

def dispatch(user_id, peer_id, text, reply_id=None):
    text = (text or '').strip()
    if not text:
        return

    is_chat = peer_id >= 2000000000

    if text in BUTTON_MAP:
        text = BUTTON_MAP[text]
    elif not text.startswith('/'):
        # В личке подсказываем, в беседе молчим
        if is_chat:
            return
        send(peer_id, "🤔 Используй /help, чтобы увидеть команды.")
        return

    if is_banned(user_id):
        return
    if is_muted(user_id):
        return

    parts = text[1:].split()
    if not parts:
        return
    cmd = parts[0].lower()
    args = parts[1:]

    handler = COMMANDS.get(cmd)
    if not handler:
        if is_chat:
            return
        send(peer_id, f"❌ Команда /{cmd} не найдена.\n/help — список команд")
        return

    # Проверка тюрьмы/больницы
    left, reason = hospital_left(user_id)
    if left:
        if reason == 'тюрьма':
            if cmd not in ('jail', 'escape', 'bail', 'help', 'start'):
                send(peer_id, f"🚔 Ты в тюрьме. Осталось: {left//60}м {left%60}с\n/escape — побег\n/bail — залог")
                return
        else:
            if cmd not in ('hospital', 'revive', 'help', 'start'):
                send(peer_id, f"🏥 Больница: {left//60}м {left%60}с")
                return

    # Заблокировано?
    if not is_command_allowed(user_id, cmd):
        if not release_date():
            send(peer_id,
                 f"🔒 Владелец ещё не назначил дату релиза.\n\n"
                 f"📅 Пример для владельца:\n"
                 f"/set_release 19 ноября 2026, 00:00\n\n"
                 f"🛒 Пока доступно:\n"
                 f"/shop /buy_ps5 /register_psn /buy_gta6\n"
                 f"/profile /help")
        else:
            send(peer_id, f"🔒 /{cmd} недоступна до открытия GTA 6.\n📅 Релиз: {release_date()}")
        return

    # Энергия
    cost = features.ENERGY_COST.get(cmd, 0)
    if cost > 0 and not features.spend_energy(user_id, cost):
        send(peer_id, f"⚡ Мало энергии! Нужно {cost}.\n/rest — отдохнуть\n/drink — энергетик")
        return

    # Вызов
    _REPLY[user_id] = reply_id
    try:
        sig = inspect.signature(handler).parameters
        if len(sig) >= 5:
            handler(user_id, peer_id, args, send, is_owner, has_test)
        else:
            handler(user_id, peer_id, args)
    except Exception as e:
        print(f"[ERR /{cmd}] {e}")
        if not is_chat:
            send(peer_id, "⚠️ Ошибка выполнения. Сообщи администрации.")
    finally:
        _REPLY.pop(user_id, None)

    # Прогресс квестов
    if cmd in GAME_ACTIONS_TO_QUEST:
        progress_quest(user_id, GAME_ACTIONS_TO_QUEST[cmd])

# ============================================================
#                       MAIN
# ============================================================
print("[BOT] GTA VI bot запущен.")
print(f"[BOT] GROUP={GROUP_ID} OWNER={OWNER_ID}")

if not TOKEN:
    print("[BOT] ❌ TOKEN не задан!")
    raise SystemExit(1)

features.start_events()

for event in longpoll.listen():
    if event.type == VkEventType.MESSAGE_NEW and event.to_me:
        reply_id = None
        rm = getattr(event, 'reply_message', None)
        if rm:
            try:
                reply_id = rm.get('from_id') if isinstance(rm, dict) else getattr(rm, 'from_id', None)
            except Exception:
                reply_id = None
        try:
            dispatch(event.user_id, event.peer_id, event.text, reply_id)
        except Exception as e:
            print(f"[DISPATCH ERR] {e}")
