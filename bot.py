#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
«چشم استیم» — ربات تلگرامی رصد دوستان استیم

هر `check_interval_seconds` ثانیه وضعیت دوستانت را با Steam Web API چک می‌کند و
وقتی یکی آنلاین شود یا بازی‌ای را باز کند، در تلگرام به تو پیام می‌دهد.

اجرا:              python bot.py
اجرای یک‌باره:      python bot.py --once        (مناسب cron و زمان‌بندها مثل GitHub Actions)

تنظیمات: فایل config.json کنار همین فایل (نمونه: config.example.json)
دستورهای ربات در تلگرام: /start (فعال‌سازی و ثبت chat_id) و /online (لیست دوستان آنلاین)
"""

import argparse
import datetime
import html
import json
import os
import re
import subprocess
import sys
import threading
import time

import requests

# تا فارسی روی ترمینال ویندوز هم درست چاپ شود
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(BASE_DIR, "config.json")
STATE_PATH = os.path.join(BASE_DIR, "state.json")

STEAM_API = "https://api.steampowered.com"
TELEGRAM_API = "https://api.telegram.org"

REQUIRED_FIELDS = ["telegram_bot_token", "steam_api_key", "my_steam_id"]

# راهنمای خطاهای رایج تلگرام؛ کنار خطای اصلی چاپ می‌شود تا علت و درمان روشن باشد
TELEGRAM_ERROR_HINTS = {
    401: "  توکن ربات قبول نشد → Secret با نام TELEGRAM_BOT_TOKEN را در Settings مخزن گیت‌هاب با توکن جدید @BotFather عوض کن.",
    403: "  این چت قابل ارسال نیست → در تلگرام به همین ربات /start بده (و اگر بلاکش کرده بودی unblock کن) و Secret تلگرام CHAT_ID را درست کن.",
    400: "  chat_id اشتباه به نظر می‌رسد → Secret تلگرام CHAT_ID باید عدد چت خودت باشد (مثل 6649109154) و تو باید قبلا به ربات /start داده باشی.",
}


def log(msg: str) -> None:
    now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    print(f"[{now}] {msg}", flush=True)


# ----------------------------------------------------------------------------
# پیکربندی و وضعیت
# ----------------------------------------------------------------------------

FIELD_GUIDES = {
    "telegram_bot_token": (
        "توکن ربات تلگرام در config.json خالی است.\n"
        "  ۱) در تلگرام به @BotFather پیام بده و دستور /newbot را بزن\n"
        "  ۲) یک اسم و یک یوزرنیم (مثلا myname_steam_watch_bot) بهش بده\n"
        "  ۳) BotFather یک توکن شبیه 123456789:AA... می‌دهد؛ همان را در config.json بگذار"
    ),
    "steam_api_key": (
        "کلید Steam Web API در config.json خالی است.\n"
        "  ۱) با اکانت استیم به این آدرس برو: https://steamcommunity.com/dev/apikey\n"
        "  ۲) در فرم، قسمت Domain هر چیزی بنویس (مثلا localhost) و ثبت کن\n"
        "  ۳) کلید ۳۲ کاراکتری را در config.json بگذار"
    ),
    "my_steam_id": (
        "استیم‌آی‌دی خودت (SteamID64) در config.json خالی است.\n"
        "  هر کدوم از این‌ها را می‌توانی بگذاری — خودِ ربات تبدیل می‌کند:\n"
        "  - عدد ۱۷ رقمی SteamID64 (مثل 7656119...)\n"
        "  - آدرس کامل پروفایلت (مثل https://steamcommunity.com/id/AliTokio_6831/)\n"
        "  - یا فقط یوزرنیم سفارشی پروفایلت (قسمت بعد از /id/)"
    ),
}


def print_missing_config_guide() -> None:
    line = "=" * 62
    print(line)
    print("فایل config.json کنار bot.py پیدا نشد.")
    print("مراحل راه‌اندازی:")
    print("  ۱) فایل config.example.json را با نام config.json کپی کن")
    print("  ۲) سه مقدار telegram_bot_token و steam_api_key و my_steam_id را پر کن")
    print("  ۳) دوباره اجرا کن:  python bot.py")
    print(line)


def env_overrides() -> dict:
    """خواندن تنظیمات از متغیرهای محیطی (برای اجرا روی سرور/Docker/هاست ابری)."""
    cfg = {}
    mapping = {
        "telegram_bot_token": "TELEGRAM_BOT_TOKEN",
        "steam_api_key": "STEAM_API_KEY",
        "my_steam_id": "MY_STEAM_ID",
        "chat_id": "CHAT_ID",
        "check_interval_seconds": "CHECK_INTERVAL_SECONDS",
        "proxy": "PROXY",
    }
    for field, env_name in mapping.items():
        v = os.environ.get(env_name)
        if v is not None and str(v).strip() != "":
            cfg[field] = v.strip()
    only_watch = os.environ.get("ONLY_WATCH")
    if only_watch and only_watch.strip():
        cfg["only_watch"] = [s.strip() for s in only_watch.split(",") if s.strip()]
    return cfg


def load_config() -> dict:
    cfg = {}
    if os.path.exists(CONFIG_PATH):
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            cfg = json.load(f)
    overrides = env_overrides()
    if overrides:
        # متغیرهای محیطی اولویت دارند (مناسب سرور و هاست ابری)
        cfg.update(overrides)
        log(f"{len(overrides)} تنظیم از متغیرهای محیطی خوانده شد.")
    return cfg


def save_config(cfg: dict) -> None:
    """ذخیره تنظیمات در config.json.

    در محیط عمومی (CI_SCRUB=1 مثل گیت‌هاب اکشنز) توکن‌ها هرگز داخل فایل نوشته
    نمی‌شوند تا با کامیتِ config.json به مخزن عمومی نریزند؛ هر دور از متغیرهای
    محیطی (Secret ها) تزریق می‌شوند. فقط chat_id و تنظیمات بی‌خطر ذخیره می‌شود.
    """
    data = dict(cfg)
    if os.environ.get("CI_SCRUB", "").strip() == "1":
        for k in ("telegram_bot_token", "steam_api_key"):
            data.pop(k, None)
    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def check_config(cfg: dict) -> list:
    """فهرست فیلدهای اجباری که خالی مانده‌اند."""
    return [k for k in REQUIRED_FIELDS if not str(cfg.get(k) or "").strip()]


def get_interval(cfg: dict) -> int:
    try:
        sec = int(cfg.get("check_interval_seconds", 60))
    except (TypeError, ValueError):
        sec = 60
    return max(15, sec)


def load_state() -> dict:
    if os.path.exists(STATE_PATH):
        try:
            with open(STATE_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data.get("friends"), dict):
                    return data
        except (ValueError, OSError):
            log("فایل state.json خراب بود؛ وضعیت از صفر ساخته می‌شود.")
    return {"friends": {}}


def save_state(state: dict) -> None:
    with open(STATE_PATH, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)


def maybe_commit_state(changed: bool) -> None:
    """در حالت رصد پیوسته (AUTO_COMMIT_STATE=1، مثل GitHub Actions با چک هر ۱۰ ثانیه)،
    هر بار وضعیت دوستانی تغییر کند state.json بلافاصله کامیت و push می‌شود.

    چون هر اجرا ممکن است نیمه‌کاره لغو شود، بدون این کار رویدادهای همان پنجره
    دوباره توسط اجرای بعدی کشف می‌شد و اعلان تکراری می‌آمد؛ با کامیت فوری،
    وضعیت همیشه همان لحظه در مخزن ذخیره می‌شود.
    """
    if not changed:
        return
    if os.environ.get("AUTO_COMMIT_STATE", "").strip() != "1":
        return
    if not os.path.exists(STATE_PATH):
        return

    def git(*args):
        return subprocess.run(["git", *args], cwd=BASE_DIR,
                              capture_output=True, text=True)

    try:
        git("add", "-f", "state.json")
        staged = git("diff", "--cached", "--quiet")
        if staged.returncode != 0:  # تغییر واقعی برای کامیت هست
            git("commit", "-m", "state update: "
                + datetime.datetime.now().strftime("%Y-%m-%d %H:%M") + " (auto)")
            git("pull", "--rebase", "origin", "main")
            r = git("push")
            if r.returncode == 0:
                log("state.json در همان لحظه در مخزن ذخیره شد.")
            else:
                log(f"push وضعیت ناموفق بود: {(r.stderr or r.stdout).strip()[:160]}")
    except Exception as e:
        log(f"کامیت خودکار وضعیت ناموفق: {e}")


# ----------------------------------------------------------------------------
# شبکه (Steam و Telegram)
# ----------------------------------------------------------------------------

def make_session(cfg: dict) -> requests.Session:
    s = requests.Session()
    s.headers.update({"User-Agent": "steam-telegram-notifier/1.0"})
    proxy = str(cfg.get("proxy") or "").strip()
    if proxy:
        s.proxies = {"http": proxy, "https": proxy}
    return s


def check_proxy_support(cfg: dict) -> None:
    proxy = str(cfg.get("proxy") or "").strip()
    if proxy and proxy.lower().startswith("socks"):
        try:
            import socks  # noqa: F401
        except ImportError:
            log("برای پروکسی SOCKS باید PySocks نصب باشد:  pip install requests[socks]")
            sys.exit(1)


def steam_get(session, path: str, params: dict, tries: int = 3) -> requests.Response:
    """درخواست GET به Steam API با چند بار تلاش دوباره."""
    url = f"{STEAM_API}{path}"
    last_err = None
    for i in range(tries):
        try:
            return session.get(url, params=params, timeout=15)
        except requests.RequestException as e:
            last_err = e
            time.sleep(2 * (i + 1))
    raise last_err


def get_friend_ids(session, key: str, steam_id: str):
    """لیست استیم‌آی‌دی دوستان؛ اگر لیست دوستان خصوصی باشد None برمی‌گرداند."""
    r = steam_get(session, "/ISteamUser/GetFriendList/v1/",
                  {"key": key, "steamid": steam_id, "relationship": "friend"})
    if r.status_code == 403:
        return None
    r.raise_for_status()
    try:
        data = r.json()
    except ValueError:
        return None
    friends = data.get("friendslist", {}).get("friends", [])
    return [f["steamid"] for f in friends if f.get("relationship") == "friend"]


def get_summaries(session, key: str, steam_ids) -> dict:
    """وضعیت هر بازیکن: آنلاین/آفلاین، بازی در حال اجرا، اسم و آدرس پروفایل.

    Steam در هر درخواست حداکثر ۱۰۰ شناسه می‌پذیرد؛ به همین دلیل تکه‌تکه می‌فرستیم.
    """
    out = {}
    ids = list(steam_ids)
    for i in range(0, len(ids), 100):
        chunk = ids[i:i + 100]
        r = steam_get(session, "/ISteamUser/GetPlayerSummaries/v2/",
                      {"key": key, "steamids": ",".join(chunk)})
        r.raise_for_status()
        for p in r.json().get("response", {}).get("players", []):
            sid = p["steamid"]
            out[sid] = {
                "ps": int(p.get("personastate", 0)),
                "gid": p.get("gameid") or None,
                "game": p.get("gameextrainfo") or None,
                "name": p.get("personaname") or sid,
                "url": p.get("profileurl") or f"https://steamcommunity.com/profiles/{sid}",
            }
    return out


def resolve_steam_id(session, key: str, value):
    """هر ورودی را به SteamID64 عددی تبدیل می‌کند.

    می‌پذیرد: عدد SteamID64، آدرس کامل پروفایل (profiles/... یا id/...)،
    یا فقط یوزرنیم سفارشی. اگر نتوانست تبدیل کند None برمی‌گرداند.
    """
    value = str(value or "").strip()
    if re.fullmatch(r"\d{15,20}", value):
        return value
    m = re.search(r"/profiles/(\d{15,20})", value)
    if m:
        return m.group(1)
    # آدرس سفارشی (/id/alias) یا فقط یوزرنیم
    vanity = None
    m = re.search(r"/id/([^/?#]+)", value)
    if m:
        vanity = m.group(1)
    elif value and "/" not in value and "." not in value and " " not in value:
        vanity = value
    if not vanity:
        return None
    try:
        r = steam_get(session, "/ISteamUser/ResolveVanityURL/v1/",
                      {"key": key, "vanityurl": vanity})
        r.raise_for_status()
        resp = r.json().get("response", {})
        if resp.get("success") == 1 and resp.get("steamid"):
            return resp["steamid"]
        log(f"پروفایلی با یوزرنیم «{vanity}» پیدا نشد.")
    except requests.RequestException as e:
        log(f"تبدیل آدرس پروفایل به SteamID64 ناموفق بود: {e}")
    return None


def tg_call(session, token: str, method: str, payload: dict, tries: int = 3):
    """فراخوانی متد تلگرام.

    فقط وقتی تلگرام ok:true برگرداند داده برمی‌گرداند؛ در خطا None.
    """
    url = f"{TELEGRAM_API}/bot{token}/{method}"
    for i in range(tries):
        try:
            r = session.post(url, json=payload, timeout=20)
            data = r.json()
            if data.get("ok"):
                return data
            retry_after = data.get("parameters", {}).get("retry_after")
            if retry_after:
                time.sleep(min(int(retry_after), 30))
                continue
            log(f"خطای تلگرام ({method}): {data.get('description', '')} (HTTP {r.status_code})")
            hint = TELEGRAM_ERROR_HINTS.get(r.status_code)
            if hint:
                log(hint)
            return None
        except (requests.RequestException, ValueError) as e:
            log(f"ارتباط با تلگرام قطع شد ({method}): {e}")
            time.sleep(2 * (i + 1))
    return None


def send_message(session, cfg: dict, text: str) -> bool:
    chat_id = cfg.get("chat_id")
    if not chat_id:
        log("پیام ارسال نشد: chat_id در دسترس نیست.\n"
            "  در گیت‌هاب/هاست: Secret تلگرام CHAT_ID را بساز/درست کن.\n"
            "  در اجرای دستی: در تلگرام به ربات پیام /start بده تا ذخیره شود.")
        return False
    payload = {
        "chat_id": chat_id,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }
    ok = tg_call(session, cfg["telegram_bot_token"], "sendMessage", payload) is not None
    if not ok:
        log("ارسال پیام تلگرام ناموفق بود.")
    return ok


# ----------------------------------------------------------------------------
# منطق اعلان‌ها
# ----------------------------------------------------------------------------

def profile_link(name: str, url: str) -> str:
    return f'<a href="{html.escape(url or "", quote=True)}">{html.escape(name or "")}</a>'


def compute_events(old: dict, new: dict) -> list:
    """مقایسه وضعیت قبلی و جدید هر دوست و تولید فهرست رویدادها.

    انواع اعلان:
      - آنلاین شدن (آفلاین -> آنلاین)
      - باز کردن بازی (شروع بازی یا تعویض بازی)
      - آفلاین شدن (آنلاین -> آفلاین)
    بستن بازی بدون آفلاین شدن اعلان نمی‌گیرد.
    خروجی: لیستی از (steamid, event)
    """
    events = []
    for sid, n in new.items():
        o = old.get(sid)
        if o is None:
            continue  # دوست تازه‌وارد؛ در این دور فقط به‌عنوان وضعیت پایه ثبت می‌شود
        gid_new, gid_old = n.get("gid"), o.get("gid")
        if n["ps"] == 0:
            # آفلاین یا حالت نامرئی
            if gid_new and gid_new != gid_old:
                # در حالت نامرئی بازی عوض کرد
                events.append((sid, {"type": "game_change",
                                     "game": n.get("game") or gid_new,
                                     "prev": o.get("game") or gid_old}))
            elif o["ps"] != 0:
                # آنلاین -> آفلاین
                events.append((sid, {"type": "offline"}))
            continue
        was_online = o["ps"] != 0
        if not was_online:
            if gid_new:
                events.append((sid, {"type": "online_playing",
                                     "game": n.get("game") or gid_new}))
            else:
                events.append((sid, {"type": "online"}))
        elif gid_new and gid_new != gid_old:
            events.append((sid, {"type": "game_change",
                                 "game": n.get("game") or gid_new,
                                 "prev": o.get("game") or gid_old}))
    return events


def format_event(name: str, url: str, ev: dict) -> str:
    who = profile_link(name, url)
    if ev["type"] == "online":
        return f"{who} آنلاین شد."
    if ev["type"] == "online_playing":
        return f"{who} آنلاین شد و الان {html.escape(str(ev['game']))} بازی می‌کنه."
    if ev["type"] == "offline":
        return f"{who} آفلاین شد."
    if ev["type"] == "game_change":
        if ev.get("prev"):
            return (f"{who} بازی رو عوض کرد: از {html.escape(str(ev['prev']))} "
                    f"به {html.escape(str(ev['game']))} رفت.")
        return f"{who} شروع به بازی {html.escape(str(ev['game']))} کرد."
    return f"{who} وضعیتش عوض شد."


def build_online_list(state: dict) -> str:
    """متن پاسخ دستور /online؛ بازیکن‌ها اول، بقیه بعد، هر دو بر اساس اسم."""
    friends = state.get("friends", {})
    rows = [f for f in friends.values() if f.get("ps", 0) != 0]
    playing = sorted((f for f in rows if f.get("gid")),
                     key=lambda f: (str(f.get("game") or ""), str(f.get("name") or "")))
    others = sorted((f for f in rows if not f.get("gid")),
                    key=lambda f: str(f.get("name") or ""))
    if not rows:
        return "الان هیچ‌کدوم از دوستات آنلاین نیستن."
    lines = []
    for f in playing:
        lines.append(f"{profile_link(f.get('name', ''), f.get('url', ''))} "
                     f"— در حال بازی {html.escape(str(f['game']))}")
    for f in others:
        lines.append(f"{profile_link(f.get('name', ''), f.get('url', ''))} — آنلاین")
    head = f"دوستان آنلاین ({len(rows)} نفر):"
    last = state.get("last_check")
    tail = f"\n\nبر اساس آخرین بررسی: {last}" if last else ""
    return head + "\n" + "\n".join(lines) + tail


def welcome_text(cfg: dict, n_friends: int) -> str:
    return (f"ربات روشن شد و الان {n_friends} دوستت رو هر {get_interval(cfg)} ثانیه چک می‌کنه.\n"
            "از این به بعد وقتی یکی از دوستات آنلاین بشه یا بازی‌ای رو باز کنه، "
            "همین‌جا خبرت می‌کنم.\n\n"
            "دستورها:\n"
            "/online — دوستایی که همین الان آنلاین‌ن")


def strip_html(text: str) -> str:
    return re.sub(r"<[^>]+>", "", text)


def start_http_server(port: int) -> None:
    """یک صفحه وضعیت ساده روشن می‌کند؛ برای مانیتورینگ و زنده نگه داشتن
    ربات روی هاست‌های ابری (مثل Hugging Face Spaces) لازم است."""
    from http.server import BaseHTTPRequestHandler, HTTPServer

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            body = "چشم استیم روشنه!"
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(body.encode("utf-8"))))
            self.end_headers()
            self.wfile.write(body.encode("utf-8"))

        def log_message(self, *args):
            pass  # لاگ هر درخواست مانیتور بی‌صدا رد شود

    try:
        server = HTTPServer(("0.0.0.0", port), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        log(f"صفحه وضعیت روی پورت {port} روشن شد.")
    except OSError as e:
        log(f"صفحه وضعیت روی پورت {port} روشن نشد: {e}")


def one_round(session, cfg: dict, state: dict, first_run: bool = False) -> int:
    """یک دور کامل: گرفتن لیست دوستان، گرفتن وضعیت، مقایسه، اعلان، ذخیره.

    تعداد اعلان‌های تحویل‌نشده را برمی‌گرداند تا حالت یک‌باره (CI) بتواند
    با کد خروجی غیرصفر خودش را نشان دهد و مشکل دیده شود.
    """
    key = cfg["steam_api_key"]
    my_id = str(cfg["my_steam_id"]).strip()

    try:
        friend_ids = get_friend_ids(session, key, my_id)
    except requests.HTTPError as e:
        code = getattr(e.response, "status_code", None)
        if code == 400:
            log("استیم خطای ۴۰۰ داد: مقدار my_steam_id در config.json معتبر نیست؛\n"
                "  باید SteamID64 عددی یا آدرس پروفایلت باشد، مثل https://steamcommunity.com/id/AliTokio_6831/")
        else:
            log(f"دریافت لیست دوستان ناموفق: {e}")
        return
    except requests.RequestException as e:
        log(f"دریافت لیست دوستان ناموفق: {e}")
        return

    if friend_ids is None:
        if not state.get("private_warned"):
            msg = ("لیست دوستانِ پروفایل استیم تو خصوصیه و API اجازه خوندنش رو نمی‌ده.\n"
                   "توی استیم برو: پروفایل → Privacy Settings → Friends List → Public")
            log(strip_html(msg).replace("\n", " "))
            send_message(session, cfg, msg)
            state["private_warned"] = True
            save_state(state)
        return

    watched = cfg.get("only_watch") or []
    if watched:
        wanted = set(str(s) for s in watched)
        friend_ids = [s for s in friend_ids if s in wanted]

    try:
        summaries = get_summaries(session, key, friend_ids) if friend_ids else {}
    except requests.RequestException as e:
        log(f"دریافت وضعیت بازیکن‌ها ناموفق: {e}")
        return

    # حالت CI (مثل GitHub Actions با CI_SCRUB=1): چون مخزن و لاگ اجرا عمومی‌اند،
    # اسم و لینک دوستان در state ذخیره و در لاگ نوشته نمی‌شود؛ اسم‌ها هر دور
    # مستقیم از خود API برای متن پیام تلگرام گرفته می‌شود.
    scrub = os.environ.get("CI_SCRUB", "").strip() == "1"

    old_state = state.get("friends", {})
    new_state = {}
    for sid in friend_ids:
        p = summaries.get(sid)
        if p:
            new_state[sid] = {"ps": p["ps"], "gid": p["gid"], "game": p["game"]}
            if not scrub:
                new_state[sid].update({"name": p["name"], "url": p["url"]})
        elif sid in old_state:
            new_state[sid] = old_state[sid]  # در این پاسخ نیامد؛ وضعیت قبلی نگه داشته می‌شود

    events = compute_events(old_state, new_state)
    failed_sids = []
    for sid, ev in events:
        f = new_state[sid]
        p = summaries.get(sid) or {}
        name = f.get("name") or p.get("name") or sid
        url = f.get("url") or p.get("url") or f"https://steamcommunity.com/profiles/{sid}"
        text = format_event(name, url, ev)
        if send_message(session, cfg, text):
            if scrub:
                # لاگ اجرای گیت‌هاب عمومی است؛ اسم و بازی دوستان در لاگ نمی‌آید
                log(f"اعلان فرستاده شد (نوع: {ev['type']}).")
            else:
                log(f"اعلان: {strip_html(text)}")
        else:
            # اعلان به دست تو نرسید؛ وضعیت این دوست عقب می‌ماند تا دور بعدِ
            # چک همان رویداد دوباره کشف و تلاش شود (رویداد از دست نمی‌رود)
            failed_sids.append(sid)
            log("در نتیجه وضعیت قبلی این دوست حفظ می‌شود تا اعلانش بعدا دوباره تلاش شود.")
    for sid in failed_sids:
        if sid in old_state:
            new_state[sid] = old_state[sid]

    state["friends"] = new_state
    state["last_check"] = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
    save_state(state)
    # در حالت رصد پیوسته، تغییر وضعیت همان لحظه در مخزن ذخیره می‌شود
    maybe_commit_state(old_state != new_state)

    if first_run:
        log(f"وضعیت پایه ذخیره شد ({len(new_state)} دوست).")

    return len(failed_sids)


# ----------------------------------------------------------------------------
# شنوندهٔ پیام‌های تلگرام (دستور /start و /online)
# ----------------------------------------------------------------------------

def handle_command(session, cfg: dict, state: dict, chat_id: str, text: str) -> None:
    cmd = text.strip().split()[0].split("@")[0].lower() if text.strip() else ""
    if cmd == "/start":
        if str(cfg.get("chat_id") or "") != chat_id:
            cfg["chat_id"] = chat_id
            save_config(cfg)
            log(f"chat_id ذخیره شد: {chat_id}")
        send_message(session, cfg, welcome_text(cfg, len(state.get("friends", {}))))
    elif cmd == "/online":
        if cfg.get("chat_id") and chat_id != str(cfg.get("chat_id")):
            return  # فقط صاحب ربات اجازه دارد
        send_message(session, cfg, build_online_list(state))
    else:
        if not cfg.get("chat_id") or chat_id == str(cfg.get("chat_id")):
            send_message(session, cfg,
                         "دستورها:\n/online — دوستایی که همین الان آنلاین‌ن")


def test_telegram(session, cfg: dict) -> bool:
    """تست سلامت مسیر تلگرام: اعتبارسنجی توکن (getMe) و ارسال پیام آزمایشی."""
    token = cfg.get("telegram_bot_token")
    if not token:
        log("TELEGRAM_BOT_TOKEN در تنظیمات نیست؛ توکن ربات را تنظیم کن.")
        return False
    try:
        r = session.get(f"{TELEGRAM_API}/bot{token}/getMe", timeout=20)
        data = r.json()
    except (requests.RequestException, ValueError) as e:
        log(f"دریافت پاسخ getMe ناموفق بود: {e}")
        return False
    if not data.get("ok"):
        log(f"توکن رد شد: {data.get('description', '')} (HTTP {r.status_code})")
        hint = TELEGRAM_ERROR_HINTS.get(r.status_code)
        if hint:
            log(hint)
        return False
    bot = data.get("result", {})
    log(f"توکن معتبر است؛ ربات: @{bot.get('username', '?')}")
    if not cfg.get("chat_id"):
        log("CHAT_ID تنظیم نشده؛ فقط توکن بررسی شد. برای تست ارسال، chat_id لازم است.")
        return False
    ok = send_message(session, cfg,
                      "پیام آزمایشی «چشم استیم» — اگر این را دیدی، مسیر اعلان‌ها سالم است.")
    if ok:
        log("پیام آزمایشی رسید؛ مسیر تلگرام کاملا سالم است.")
    return ok


def start_update_listener(cfg: dict, state: dict) -> None:
    token = cfg["telegram_bot_token"]
    offset = [0]

    def worker():
        # جلسه جدا برای نخ مجزا تا هم‌زمانی با حلقه اصلی مشکلی نسازد
        session = make_session(cfg)
        while True:
            try:
                r = session.get(
                    f"{TELEGRAM_API}/bot{token}/getUpdates",
                    params={"timeout": 25, "offset": offset[0],
                            "allowed_updates": '["message"]'},
                    timeout=35)
                data = r.json()
                for upd in data.get("result", []):
                    offset[0] = upd["update_id"] + 1
                    msg = upd.get("message") or {}
                    chat = msg.get("chat") or {}
                    text = msg.get("text") or ""
                    if chat.get("id") and text:
                        try:
                            handle_command(session, cfg, state,
                                           str(chat["id"]), text)
                        except Exception as e:
                            log(f"خطا در پردازش پیام: {e}")
            except (requests.RequestException, ValueError) as e:
                log(f"خطا در دریافت پیام‌های تلگرام: {e}")
                time.sleep(5)

    t = threading.Thread(target=worker, daemon=True)
    t.start()


# ----------------------------------------------------------------------------
# حالت یک‌باره (cron و GitHub Actions): پاسخ به پیام‌های معوقه تلگرام
# ----------------------------------------------------------------------------

def refresh_names_for_display(session, cfg: dict, state: dict) -> None:
    """فقط برای نمایش: اسم و لینک دوستانِ آنلاینِ بی‌نام را از API می‌گیرد.

    در حالت CI اسم‌ها در state ذخیره نمی‌شوند؛ این تابع آن‌ها را فقط در حافظه
    برمی‌گرداند تا دستور /online درست نمایش داده شود، ولی ذخیره نمی‌کند.
    """
    if not cfg.get("steam_api_key"):
        return
    sids = [sid for sid, f in state.get("friends", {}).items()
            if f.get("ps", 0) != 0 and not f.get("name")]
    if not sids:
        return
    try:
        summaries = get_summaries(session, cfg["steam_api_key"], sids)
    except requests.RequestException as e:
        log(f"گرفتن اسم دوستان برای نمایش ناموفق بود: {e}")
        return
    for sid, p in summaries.items():
        f = state.get("friends", {}).get(sid)
        if f is not None:
            f["name"] = p["name"]
            f["url"] = p["url"]


def drain_updates(session, cfg: dict, state: dict, wait: int = 3) -> None:
    """پیام‌های در انتظار تلگرام را در حالت یک‌باره پردازش می‌کند.

    چون در این حالت شنوندهٔ دائمی روشن نیست، در پایان هر دور یک خواندن کوتاه
    می‌کنیم تا دستورهای /start و /online هم (با تأخیرِ فاصلهٔ بین دورها) جواب بگیرند.
    """
    token = cfg.get("telegram_bot_token")
    if not token:
        return
    try:
        r = session.get(
            f"{TELEGRAM_API}/bot{token}/getUpdates",
            params={"timeout": wait, "offset": 0, "allowed_updates": '["message"]'},
            timeout=wait + 20)
        data = r.json()
    except (requests.RequestException, ValueError) as e:
        log(f"خواندن پیام‌های تلگرام ناموفق بود: {e}")
        return
    if not isinstance(data, dict) or not data.get("ok"):
        # مثلا وقتی ربات دیگری با همین توکن هم‌زمان getUpdates می‌زند (Conflict)
        return
    updates = data.get("result") or []
    pending = []
    last_id = 0
    for upd in updates:
        last_id = max(last_id, int(upd.get("update_id") or 0))
        msg = upd.get("message") or {}
        chat = msg.get("chat") or {}
        text = msg.get("text") or ""
        if chat.get("id") and text:
            pending.append((str(chat["id"]), text))
    if not pending:
        return
    if os.environ.get("CI_SCRUB", "").strip() == "1" and any(
            t.startswith("/online") for _, t in pending):
        refresh_names_for_display(session, cfg, state)
    for chat_id, text in pending:
        try:
            handle_command(session, cfg, state, chat_id, text)
        except Exception as e:
            log(f"خطا در پردازش پیام: {e}")
    if last_id:
        try:  # تأیید پردازش تا همین پیام‌ها در دور بعد دوباره تحویل نشوند
            session.get(
                f"{TELEGRAM_API}/bot{token}/getUpdates",
                params={"timeout": 0, "offset": last_id + 1,
                        "allowed_updates": '["message"]'},
                timeout=20)
        except requests.RequestException:
            pass


# ----------------------------------------------------------------------------
# شروع برنامه
# ----------------------------------------------------------------------------

def main() -> None:
    parser = argparse.ArgumentParser(description="ربات تلگرامی رصد دوستان استیم")
    parser.add_argument("--once", action="store_true",
                        help="فقط یک بار چک کن و خارج شو (مناسب cron و زمان‌بند)")
    parser.add_argument("--max-minutes", type=float, default=0.0,
                        help="در حالت دائم: بعد از این مدت (دقیقه) تمیز خارج شو؛ 0 = همیشه "
                             "(برای اجرای طولانی روی Actions که چند دقیقه هر ۱۰ ثانیه چک می‌کند)")
    parser.add_argument("--test-telegram", action="store_true",
                        help="سلامت مسیر تلگرام را تست کن (اعتبارسنجی توکن + پیام آزمایشی)")
    parser.add_argument("--http-port", type=int, default=0,
                        help="صفحه وضعیت HTTP روی این پورت (برای هاست ابری مثل Hugging Face)")
    args = parser.parse_args()

    cfg = load_config()
    missing = check_config(cfg)
    if missing:
        if not os.path.exists(CONFIG_PATH):
            print_missing_config_guide()
        for field in missing:
            print("-" * 62)
            print(FIELD_GUIDES[field])
        print("-" * 62)
        sys.exit(1)
    check_proxy_support(cfg)

    if args.test_telegram:
        session = make_session(cfg)
        sys.exit(0 if test_telegram(session, cfg) else 1)

    http_port = args.http_port or int(os.environ.get("HTTP_PORT") or 0)
    if http_port:
        start_http_server(http_port)

    # مقدار my_steam_id هر چه باشد (عدد، آدرس پروفایل یا یوزرنیم) به SteamID64 تبدیل و ذخیره می‌شود
    session = make_session(cfg)
    my_id = resolve_steam_id(session, cfg["steam_api_key"], cfg["my_steam_id"])
    if not my_id:
        print("-" * 62)
        print(FIELD_GUIDES["my_steam_id"])
        print("-" * 62)
        sys.exit(1)
    if my_id != str(cfg["my_steam_id"]).strip():
        log(f"استیم‌آی‌دی تو شناسایی شد: {my_id} (در config.json ذخیره شد)")
        cfg["my_steam_id"] = my_id
        save_config(cfg)

    state = load_state()
    first_run = not state.get("friends")
    interval = get_interval(cfg)

    log(f"شروع شد؛ وضعیت دوستان هر {interval} ثانیه چک می‌شود.")
    if not cfg.get("chat_id"):
        log("برای فعال شدن اعلان‌ها، در تلگرام به ربات پیام /start بده.")

    if not args.once:
        start_update_listener(cfg, state)

    # سقف زمان اجرا در حالت دائم (مثل GitHub Actions با رصد پیوسته هر ۱۰ ثانیه)
    deadline = None
    if args.max_minutes > 0:
        deadline = time.monotonic() + args.max_minutes * 60
        log(f"حالت رصد پیوسته: هر {interval} ثانیه یک چک، به مدت ~{args.max_minutes:.0f} دقیقه.")

    consecutive_failed = 0
    while True:
        try:
            failed = one_round(session, cfg, state, first_run)
        except Exception as e:
            failed = 0
            log(f"خطای غیرمنتظره در دور بررسی: {e}")
        if first_run:
            first_run = False
            if cfg.get("chat_id"):
                send_message(session, cfg,
                             welcome_text(cfg, len(state.get("friends", {}))))
        if args.once:
            drain_updates(session, cfg, state)
            if failed:
                log("=" * 62)
                log(f"توجه: {failed} اعلان به تلگرام نرسید!")
                log("دور با کد خطا تمام می‌شود تا مشکل در تب Actions دیده شود.")
                log("شایع‌ترین علت‌ها:")
                log("  ۱) Secret تلگرام TELEGRAM_BOT_TOKEN در مخزن اشتباه/منقضی است.")
                log("  ۲) Secret تلگرام CHAT_ID اشتباه است یا به این ربات /start نداده‌ای.")
                log("برای تست سریع، در تب Actions روی Run workflow بزن و گزینه test_telegram را فعال کن.")
                log("=" * 62)
                sys.exit(1)
            break
        if failed:
            consecutive_failed += 1
            log(f"{failed} اعلان نرسید؛ دور بعد دوباره تلاش می‌شود.")
            # در حالت سقف‌دار: اگر مسیر تلگرام مدت طولانی خراب باشد، اجرا قرمز شود
            if deadline and consecutive_failed >= 20:
                log("=" * 62)
                log("توجه: تلگرام در ~۲۰ دور پیاپی جواب نداد؛ احتمالا Secret تلگرام خراب است.")
                log("اجرا با کد خطا تمام می‌شود تا در تب Actions دیده شود.")
                log("=" * 62)
                sys.exit(1)
        else:
            consecutive_failed = 0
        if deadline is not None:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                log("زمان این اجرا تمام شد؛ خروج تمیز.")
                break
            time.sleep(min(interval, remaining))
        else:
            time.sleep(interval)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        log("خارج شد.")
