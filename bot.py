"""
Daily plans bot: каждое утро берёт из Google Таблицы задачи на сегодня
и публикует их в Slack с упоминанием ответственных.

Запуск:
    python bot.py --dry-run              # только показать сообщение в консоли, ничего не отправлять
    python bot.py                        # отправить в Slack (с учётом TEST_MODE)
    python bot.py --date 22.12.2026      # сделать вид, что сегодня другая дата
"""

import argparse
import json
import os
import sys
from datetime import date, datetime
from zoneinfo import ZoneInfo

try:
    from dotenv import load_dotenv
    _here = os.path.dirname(os.path.abspath(__file__))
    load_dotenv(os.path.join(_here, "settings.env"))
    load_dotenv(os.path.join(_here, ".env"))
except ImportError:
    pass

# ---------------------------------------------------------------------------
# НАСТРОЙКИ ТАБЛИЦЫ
# Буквы столбцов. Проверьте по своей таблице и поправьте, если не совпадают.
# ---------------------------------------------------------------------------
COLUMNS = {
    "date": "C",      # 15.12.2026
    "done": "E",      # чекбокс "сделано"
    "task": "G",      # "Пинг по рефералке декабрь"
    "audience": "H",  # "агенты + сф"
    "comment": "I",   # "пришлю в тред"
    "owner": "K",     # "Lera", "Zosia", ...
}

# Имя в таблице -> Slack user ID (Профиль человека в Slack -> ⋮ -> Copy member ID)
USERS = {
    "Zosia": "U045LGWH1DL",   # Sofia Koretnikova
    "Albina": "U057SPR6THQ",
    "Yulia": "U07A17907S6",
    "Lera": "U07AMB39LMB",
    "Max": "U0BUNDWTY2J",
    "Sonia": "U00000000",     # TODO: вписать ID
}

SKIP_DONE = False         # True — не показывать задачи, где уже стоит галочка
POST_IF_EMPTY = False     # True — писать "на сегодня планов нет", если задач нет

WEEKDAYS_RU = ["ПН", "ВТ", "СР", "ЧТ", "ПТ", "СБ", "ВС"]

# Пожелание в конце сообщения. Каждый день выбирается одно (без повторов два дня подряд).
# Можно дописывать свои строки — просто в кавычках и с запятой в конце.
GREETINGS = [
    "Хорошего дня, команда! :sunny:",
    "Пусть сегодня всё получается легко :sparkles:",
    "Вы лучшие, не забывайте об этом :heart:",
    "Отличного настроения и вкусного кофе :coffee:",
    "Маленькие шаги — большие результаты. Вперёд! :rocket:",
    "Пусть задачи закрываются, а идеи приходят сами :bulb:",
    "Улыбнитесь — сегодня будет хороший день :blush:",
    "Берегите себя и не забывайте делать перерывы :herb:",
    "Спасибо, что вы такие классные :raised_hands:",
    "Продуктивного и спокойного дня :four_leaf_clover:",
    "Сегодня отличный день, чтобы гордиться собой :star2:",
    "Всё получится! Мы в вас верим :muscle:",
]
MONDAY_GREETINGS = [
    "С началом недели! Пусть она будет лёгкой :seedling:",
    "Новая неделя — новые победы :trophy:",
]
FRIDAY_GREETINGS = [
    "Последний рывок — и выходные! :tada:",
    "Пятница! Доделываем и идём отдыхать :sunglasses:",
    "Хорошей пятницы и классных выходных :confetti_ball:",
]


def pick_greeting(day: date) -> str:
    if day.weekday() == 0:
        pool = MONDAY_GREETINGS
    elif day.weekday() == 4:
        pool = FRIDAY_GREETINGS
    else:
        pool = GREETINGS
    # выбор зависит от даты: один и тот же день — одно пожелание, соседние дни — разные
    return pool[day.toordinal() % len(pool)]


# ---------------------------------------------------------------------------
def env(name, default=None, required=False):
    value = os.environ.get(name, default)
    if required and not value:
        sys.exit(f"Не задана переменная окружения {name}")
    return value


def col_index(letter: str) -> int:
    n = 0
    for ch in letter.upper():
        n = n * 26 + (ord(ch) - ord("A") + 1)
    return n - 1


def cell(row, key):
    i = col_index(COLUMNS[key])
    return row[i].strip() if i < len(row) else ""


def parse_date(text: str):
    for fmt in ("%d.%m.%Y", "%d.%m.%y", "%Y-%m-%d"):
        try:
            return datetime.strptime(text.strip(), fmt).date()
        except ValueError:
            continue
    return None


def load_rows():
    import gspread

    creds_json = env("GOOGLE_CREDENTIALS_JSON")
    if creds_json:
        gc = gspread.service_account_from_dict(json.loads(creds_json))
    else:
        cred = env("GOOGLE_CREDENTIALS_FILE", "credentials.json")
        if not os.path.isabs(cred):
            cred = os.path.join(os.path.dirname(os.path.abspath(__file__)), cred)
        gc = gspread.service_account(filename=cred)

    sh = gc.open_by_key(env("GOOGLE_SHEET_ID", required=True))
    sheet_name = env("SHEET_NAME")
    ws = sh.worksheet(sheet_name) if sheet_name else sh.sheet1
    return ws.get_all_values()


def tasks_for(rows, day: date):
    tasks = []
    for row in rows:
        if parse_date(cell(row, "date")) != day:
            continue
        done = cell(row, "done").upper() == "TRUE"
        if SKIP_DONE and done:
            continue
        task = cell(row, "task")
        if not task:
            continue
        owners = [o.strip() for o in cell(row, "owner").replace(";", ",").split(",") if o.strip()]
        tasks.append({
            "task": task,
            "audience": cell(row, "audience"),
            "comment": cell(row, "comment"),
            "owners": owners,
            "done": done,
        })
    return tasks


def mention(name: str, test_mode: bool) -> str:
    user_id = USERS.get(name)
    if test_mode or not user_id or user_id == "U00000000":
        return f"*@{name}*"          # обычный текст — уведомление никому не придёт
    return f"<@{user_id}>"           # настоящий тег


def build_message(tasks, day: date, test_mode: bool) -> str:
    header = f":sunrise: *Планы на {day.strftime('%d.%m.%Y')} ({WEEKDAYS_RU[day.weekday()]})*"
    if test_mode:
        header = ":test_tube: _тестовый режим, никого не тегаю_\n" + header
    if not tasks:
        return header + "\nНа сегодня планов нет :relaxed:\n\n" + pick_greeting(day)

    lines = [header, ""]
    for t in tasks:
        line = ("✅ " if t["done"] else "• ") + f"*{t['task']}*"
        if t["audience"]:
            line += f" — {t['audience']}"
        if t["comment"]:
            line += f" _({t['comment']})_"
        if t["owners"]:
            line += " → " + ", ".join(mention(o, test_mode) for o in t["owners"])
        lines.append(line)
    lines += ["", pick_greeting(day)]
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true", help="не отправлять, только напечатать")
    parser.add_argument("--date", help="дата вместо сегодняшней, например 22.12.2026")
    args = parser.parse_args()

    test_mode = env("TEST_MODE", "true").lower() in ("1", "true", "yes")
    tz = ZoneInfo(env("TIMEZONE", "Asia/Almaty"))
    day = parse_date(args.date) if args.date else datetime.now(tz).date()
    if day is None:
        sys.exit("Не понял дату, используйте формат ДД.ММ.ГГГГ")

       rows = load_rows()
    print(f"[лог] вкладка={os.environ.get('SHEET_NAME')!r}, строк={len(rows)}, ищу дату {day.strftime('%d.%m.%Y')}")
    print(f"[лог] последние даты в столбце C: {[cell(r, 'date') for r in rows[-5:]]}")
    tasks = tasks_for(rows, day)
    print(f"[лог] найдено задач: {len(tasks)}")
    text = build_message(tasks, day, test_mode)

    if args.dry_run:
        print(text)
        return
    if not tasks and not POST_IF_EMPTY:
        print("Задач на сегодня нет, ничего не отправляю.")
        return

    # Проверка, что в коде остались ненастроенные ID (только в боевом режиме)
    if not test_mode:
        missing = {o for t in tasks for o in t["owners"]
                   if USERS.get(o, "U00000000") == "U00000000"}
        if missing:
            print(f"Внимание: нет Slack ID для {', '.join(sorted(missing))} — они будут без тега")

    from slack_sdk import WebClient
    client = WebClient(token=env("SLACK_BOT_TOKEN", required=True))
    client.chat_postMessage(
        channel=env("SLACK_CHANNEL", required=True),
        text=text,
        unfurl_links=False,
    )
    print("Отправлено.")


if __name__ == "__main__":
    main()
