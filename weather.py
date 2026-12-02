import random, time
from database import conn, cur

WEATHERS = {
    "Ясно": {"emoji": "☀️", "temp": (24, 32)},
    "Облачно": {"emoji": "☁️", "temp": (20, 28)},
    "Дождь": {"emoji": "🌧️", "temp": (18, 24)},
    "Гроза": {"emoji": "⛈️", "temp": (16, 22)},
    "Туман": {"emoji": "🌫️", "temp": (14, 20)},
    "Ураган": {"emoji": "🌀", "temp": (22, 30)},
}

def update_weather(force=None):
    cur.execute("SELECT updated_at FROM world_weather WHERE id=1")
    last = cur.fetchone()[0]
    now = int(time.time())
    if force or now - last > 1800:
        w = force or random.choice(list(WEATHERS.keys()))
        t = random.randint(*WEATHERS[w]["temp"])
        cur.execute("UPDATE world_weather SET weather=?, temperature=?, updated_at=? WHERE id=1",
                    (w, t, now))
        conn.commit()
        return w, t
    cur.execute("SELECT weather, temperature FROM world_weather WHERE id=1")
    return cur.fetchone()

def get_weather_text():
    w, t = update_weather()
    e = WEATHERS.get(w, {}).get("emoji", "🌡️")
    return f"{e} {w}, {t}°C"
