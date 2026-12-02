# 🎮 GTA VI VK Bot

RPG-бот в стиле GTA VI для ВКонтакте: 91 миссия, карта Леониды, погода,
криминал, кланы, казино, экономика, дуэли, достижения.

## Запуск на Bothost
1. Fork/клонируй репозиторий.
2. В панели Bothost укажи переменные: `TOKEN`, `GROUP_ID`, `OWNER_ID`.
3. Точка входа: `bot.py`.

## Локально
```bash
pip install -r requirements.txt
export TOKEN="vk1.a..."
export GROUP_ID=123456789
export OWNER_ID=1
python bot.py
