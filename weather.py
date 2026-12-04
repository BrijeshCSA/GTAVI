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

def get_weather_text():
    cur.execute("SELECT weather, temperature, updated_at FROM world_weather WHERE id=1")
    row = cur.fetchone()
    w, t, ts = row[0], row[1], row[2]
    now = int(time.time())
    if now - ts > 1800:
        w = random.choice(list(WEATHERS.keys()))
        t = random.randint(*WEATHERS[w]["temp"])
        cur.execute("UPDATE world_weather SET weather=?, temperature=?, updated_at=? WHERE id=1", (w, t, now))
        conn.commit()
    e = WEATHERS.get(w, {}).get("emoji", "🌡️")
    return f"{e} {w}, {t}°C"
