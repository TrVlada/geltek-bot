#!/usr/bin/env python3
"""
Проверка свободных мест на консультацию в Центре Гельтек (Минск).

Скрипт спрашивает те же данные, что и окно «Записаться» на
https://гельтек.бел/skin-diagnostic-center/ — ничего не бронирует,
только читает расписание.

Запуск:
    python3 geltek_slots.py              # проверить один раз
    python3 geltek_slots.py --loop 10    # проверять каждые 10 минут

    python3 geltek_slots.py --setup-telegram   # один раз настроить Telegram
    python3 geltek_slots.py --test-telegram    # прислать пробное уведомление

Уведомления:
    - на Mac — системное уведомление со звуком (работает само);
    - в Telegram — после --setup-telegram (настройки в ~/.geltek_telegram.json).
"""
import argparse
import http.cookiejar
import json
import os
import re
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime

try:
    from zoneinfo import ZoneInfo
    MINSK = ZoneInfo("Europe/Minsk")
except Exception:  # нет базы часовых поясов — берём местное время
    MINSK = None


def now():
    return datetime.now(MINSK) if MINSK else datetime.now()

HOST = "https://xn--c1aeaud6b4d.xn--90ais"  # гельтек.бел
PAGE = HOST + "/skin-diagnostic-center/"
API = HOST + "/local/ajax/minsk-booking.php"
COMPANY_ID = 2381535
SERVICE_ID = 33175315
UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131 Safari/537.36"


class Client:
    def __init__(self):
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar())
        )
        self.sessid = None

    def _open(self, url, data=None):
        req = urllib.request.Request(url, data=data, headers={
            "User-Agent": UA,
            "Referer": PAGE,
            "X-Requested-With": "XMLHttpRequest",
        })
        with self.opener.open(req, timeout=60) as r:
            return r.read().decode("utf-8")

    def start(self):
        html = self._open(PAGE)
        m = re.search(r'"bitrix_sessid":"([a-f0-9]+)"', html)
        if not m:
            raise RuntimeError("Не нашла sessid на странице — сайт мог измениться.")
        self.sessid = m.group(1)

    def schedule(self, date=None):
        params = {
            "action": "getScheduleBranch",
            "sessid": self.sessid,
            "companyId": COMPANY_ID,
            "serviceId": SERVICE_ID,
            "serviceType": "minsk",
        }
        if date:
            params["date"] = date
        body = urllib.parse.urlencode(params).encode()
        data = json.loads(self._open(API, body))
        if not data.get("success"):
            raise RuntimeError("Сайт ответил ошибкой: " + str(data.get("message")))
        token = data.get("_sessionToken") or ""
        if re.fullmatch(r"[a-f0-9]{32}", token):
            self.sessid = token
        return data


def _as_list(x):
    if isinstance(x, dict):
        return list(x.values())
    return x if isinstance(x, list) else []


def slots_from(data, date_hint=None):
    """{(дата, специалист): [время, ...]} — та же логика, что у виджета на сайте."""
    found = {}
    for item in (data.get("items") or {}).values():
        emp = item.get("employee") or {}
        name = emp.get("name", "?")
        sched = item.get("schedule")
        if name == "Лист ожидания" or not sched or isinstance(sched, str):
            continue
        times = []
        for s in _as_list(sched):
            if isinstance(s, dict):
                times.append(s.get("time") or s.get("datetime") or str(s))
            else:
                times.append(str(s))
        if times:
            found[(date_hint or "?", name)] = times
    return found


def check():
    c = Client()
    c.start()
    first = c.schedule()
    dates = [d for d in _as_list(first.get("dates")) if isinstance(d, str)]
    dates += [d for d in _as_list(first.get("recording_dates")) if isinstance(d, str) and d not in dates]

    result = slots_from(first)
    for d in sorted(set(dates))[:62]:
        time.sleep(0.5)  # не нагружаем сайт
        result.update(slots_from(c.schedule(d), d))
    return dates, result


TG_CONFIG = os.path.expanduser("~/.geltek_telegram.json")


def tg_call(token, method, params=None):
    body = urllib.parse.urlencode(params or {}).encode()
    with urllib.request.urlopen(f"https://api.telegram.org/bot{token}/{method}", body, timeout=30) as r:
        return json.loads(r.read().decode("utf-8"))


def tg_settings():
    token, chat = os.environ.get("TG_TOKEN"), os.environ.get("TG_CHAT_ID")
    if token and chat:
        return token, chat
    try:
        with open(TG_CONFIG, encoding="utf-8") as f:
            cfg = json.load(f)
        return cfg["token"], cfg["chat_id"]
    except Exception:
        return None, None


def setup_telegram():
    import getpass
    print("Настройка уведомлений в Telegram.\n")
    print("1. В Telegram откройте @BotFather, отправьте /newbot и придумайте имя боту.")
    print("2. BotFather пришлёт токен вида 123456789:AA... — скопируйте его.\n")
    token = getpass.getpass("Вставьте токен (символы не будут видны) и нажмите Enter: ").strip()
    try:
        me = tg_call(token, "getMe")
    except Exception:
        me = {}
    if not me.get("ok"):
        print("\nТокен не подошёл. Проверьте, что скопировали его целиком, и запустите настройку ещё раз.")
        return
    bot = me["result"].get("username", "")
    print(f"\nТокен подошёл, бот @{bot}.")
    print(f"3. Откройте https://t.me/{bot} , нажмите «Старт» (или отправьте боту любое сообщение).")
    input("   Когда отправите — нажмите здесь Enter... ")

    chat_id = None
    for _ in range(3):
        upd = tg_call(token, "getUpdates")
        for u in reversed(upd.get("result", [])):
            msg = u.get("message") or u.get("my_chat_member") or {}
            chat = msg.get("chat") or {}
            if chat.get("id"):
                chat_id = chat["id"]
                break
        if chat_id:
            break
        input("   Сообщение пока не видно. Отправьте боту ещё одно и нажмите Enter... ")
    if not chat_id:
        print("\nНе удалось найти ваш чат с ботом. Запустите настройку ещё раз.")
        return

    fd = os.open(TG_CONFIG, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump({"token": token, "chat_id": chat_id}, f)
    tg_call(token, "sendMessage", {"chat_id": chat_id,
            "text": "Готово! Сюда придёт сообщение, когда в Центре Гельтек появятся свободные места."})
    print("\nГотово: бот прислал вам тестовое сообщение. Настройки сохранены, вводить токен снова не нужно.")
    print(f"Ваш chat id: {chat_id} (понадобится, если будете запускать проверку в GitHub Actions).")


def tg_send(text, silent=False):
    token, chat = tg_settings()
    if not (token and chat):
        return
    try:
        tg_call(token, "sendMessage", {"chat_id": chat, "text": text,
                                       "disable_notification": "true" if silent else "false"})
    except Exception as e:
        print("Не удалось отправить в Telegram:", e, file=sys.stderr)


def _as_text(s):
    """Строка для AppleScript в кавычках (с русскими буквами)."""
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def notify(text):
    title = "Гельтек: есть места!"
    try:
        subprocess.run(["osascript", "-e",
                        f'display notification {_as_text(text[:200])} with title {_as_text(title)} sound name "Glass"'],
                       check=False, timeout=10)
    except Exception:
        pass
    tg_send(f"{title}\n{text}\n{PAGE}?booking=1")


def format_result(dates, result):
    if not result and not dates:
        return None
    lines = []
    if result:
        for (d, name), times in sorted(result.items()):
            lines.append(f"{d} — {name}: {', '.join(times)}")
    else:
        lines.append("Открылись даты: " + ", ".join(sorted(dates)))
    return "\n".join(lines)


def run_once():
    stamp = now().strftime("%d.%m %H:%M")
    dates, result = check()
    text = format_result(dates, result)
    if text:
        print(f"[{stamp}] ЕСТЬ СВОБОДНЫЕ МЕСТА:\n{text}\nЗаписаться: {PAGE}?booking=1")
    else:
        print(f"[{stamp}] Свободных мест нет.")
    return text


def main():
    ap = argparse.ArgumentParser(description="Проверка свободных мест в Центре Гельтек (Минск)")
    ap.add_argument("--loop", type=float, metavar="МИНУТ",
                    help="проверять постоянно с этим интервалом (не меньше 2 минут)")
    ap.add_argument("--background", action="store_true",
                    help="одна проверка для фонового запуска: уведомлять только о новых местах")
    ap.add_argument("--report", action="store_true",
                    help="вместе с --background: присылать в Telegram итог каждой проверки (без звука)")
    ap.add_argument("--setup-telegram", action="store_true", help="настроить уведомления в Telegram")
    ap.add_argument("--test-telegram", action="store_true", help="прислать пробное уведомление")
    args = ap.parse_args()

    if args.setup_telegram:
        setup_telegram()
        return
    if args.test_telegram:
        if not tg_settings()[0]:
            print("Telegram ещё не настроен: запустите python3 geltek_slots.py --setup-telegram")
            return
        notify("Это пробное уведомление: 20.12 — Специалист: 10:00, 10:30")
        print("Пробное уведомление отправлено.")
        return

    if args.background:
        state = os.environ.get("GELTEK_STATE") or os.path.expanduser("~/.geltek_last.txt")
        try:
            with open(state, encoding="utf-8") as f:
                last = f.read()
        except OSError:
            last = ""
        try:
            text = run_once() or ""
        except Exception as e:
            print(f"[{now():%d.%m %H:%M}] Ошибка проверки: {e}", file=sys.stderr)
            if args.report:
                tg_send(f"⚠️ {now():%d.%m %H:%M} — проверка не удалась: {e}", silent=True)
            sys.exit(1)
        if text and text != last:
            notify(text)
        elif args.report:
            if text:
                tg_send(f"🔎 {now():%d.%m %H:%M} — места по-прежнему есть:\n{text}\n{PAGE}?booking=1", silent=True)
            else:
                tg_send(f"🔎 {now():%d.%m %H:%M} — проверка выполнена, свободных мест нет.", silent=True)
        os.makedirs(os.path.dirname(os.path.abspath(state)), exist_ok=True)
        with open(state, "w", encoding="utf-8") as f:
            f.write(text)
        return

    if not args.loop:
        text = run_once()
        if text:
            notify(text)
        return

    interval = max(args.loop, 2) * 60
    last = None
    while True:
        try:
            text = run_once()
            if text and text != last:  # уведомляем только о новых местах
                notify(text)
            last = text
        except Exception as e:
            print(f"[{now():%d.%m %H:%M}] Ошибка проверки: {e}", file=sys.stderr)
        time.sleep(interval)


if __name__ == "__main__":
    main()
