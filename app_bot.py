import os
import re
import io
import hmac
import json
import base64
import hashlib
import time
import html
import asyncio
import threading
import uuid
import logging
from urllib.parse import parse_qs
from datetime import datetime, timezone, timedelta
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler

import certifi
import pymongo
import requests

try:
    import dns.resolver
    dns.resolver.default_resolver = dns.resolver.Resolver(configure=False)
    dns.resolver.default_resolver.nameservers = ["8.8.8.8", "8.8.4.4"]
except Exception:
    pass

from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup, WebAppInfo, BotCommand
from telegram.ext import (
    ApplicationBuilder, CommandHandler, CallbackQueryHandler, MessageHandler, ContextTypes, filters
)

logging.basicConfig(level=logging.WARNING, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("filebot")
tt = asyncio.to_thread

# ================= CONFIG (secrets ONLY from environment variables) =================
def need(name: str) -> str:
    v = os.environ.get(name, "").strip()
    if not v:
        raise SystemExit(f"Missing environment variable: {name}")
    return v

TOKEN = need("BOT_TOKEN")
MONGO_URI = need("MONGO_URI")
ADMIN_ID = int(need("ADMIN_ID"))
BOT_USERNAME = os.environ.get("BOT_USERNAME", "MyFile727_bot")
MINI_APP_URL = os.environ.get("MINI_APP_URL", "")
ADS_PING_URL = os.environ.get("ADS_PING_URL", "").strip()  # optional (Ads Galaxy ping)

FALLBACK_UPI = {
    "gateway_url": os.environ.get("UPI_GATEWAY_URL", "https://sukiuspanelshop.vipsite.in/v1").strip(),
    "api_key": os.environ.get("PAY_API_KEY", "").strip(),
    "webhook_secret": os.environ.get("UPI_WEBHOOK_SECRET", "").strip(),
    "expiry_minutes": 5,
    "min_amount": 1.0,
    "max_amount": 50000.0,
    "default_price": None,
    "enabled": True,
}

PAY_TEXT = "Pay within {m} minutes. Open any UPI app, scan the QR or pay to the UPI ID, and send the exact amount (with paise)."
SUCCESS_TEXT = "Payment verified. Your file(s) are being delivered automatically."
EXPIRED_TEXT = "Time is up. This payment order has expired."

IST = timezone(timedelta(hours=5, minutes=30))
EXAMPLE_UTRS = {"412345678901", "609876543210"}
WARNING_TEXT = (
    "⚠️ <b>WARNING</b> ⚠️\n\n"
    "Before downloading the movie/file(s), please forward them to <b>Saved Messages</b> "
    "or another chat. Here they will be auto-deleted in <b>24 hours</b> to avoid copyright issues."
)
DELETE_TIME_SECONDS = 86400
CLEANUP_AGE_SECONDS = 3 * 86400
ALERT_CODES = ("invalid_api_key", "gmail_not_connected", "account_suspended")
PAID_STATUSES = ("paid", "completed", "success", "verified", "payment_verified")

APP = None
LOOP = None

# ================= DATABASE =================
mongo_client = pymongo.MongoClient(MONGO_URI, tlsCAFile=certifi.where(), serverSelectionTimeoutMS=8000, maxPoolSize=50)
db = mongo_client["FileBotDB"]
files_col = db["files"]
batch_col = db["batches"]
users_col = db["users"]
channels_col = db["fsub_channels"]
settings_col = db["settings"]
broadcast_history_col = db["broadcast_history"]
sessions_col = db["sessions"]
paid_access_col = db["paid_access"]
pending_payments_col = db["pending_payments"]
upi_settings_col = db["upi_gateway_settings"]
upi_orders_col = db["upi_gateway_orders"]
delete_queue_col = db["delete_queue"]


def ensure_indexes():
    specs = [
        (upi_orders_col, [("status", 1)], {}),
        (upi_orders_col, [("user_id", 1), ("status", 1)], {}),
        (upi_orders_col, [("created_at", -1)], {}),
        (pending_payments_col, [("user_id", 1), ("status", 1)], {}),
        (paid_access_col, [("user_id", 1), ("item_id", 1)], {}),
        (delete_queue_col, [("at", 1)], {}),
    ]
    for col, keys, kw in specs:
        try:
            col.create_index(keys, **kw)
        except Exception as e:
            print(f"Index warning: {e}")
    try:
        if not upi_settings_col.find_one({"_id": "config"}):
            upi_settings_col.insert_one({"_id": "config", "panel": {}})
    except Exception as e:
        print(f"DB init warning: {e}")


ensure_indexes()

# ================= SMALL CACHE (keeps bot fast) =================
_cache = {}


def cached(key, loader, ttl=20):
    ent = _cache.get(key)
    if ent and time.time() - ent[0] < ttl:
        return ent[1]
    try:
        val = loader()
    except Exception:
        return ent[1] if ent else None
    _cache[key] = (time.time(), val)
    return val


def get_setting_doc(sid: str) -> dict:
    return cached("s:" + sid, lambda: settings_col.find_one({"_id": sid}) or {}) or {}


def set_setting(sid: str, **fields):
    settings_col.update_one({"_id": sid}, {"$set": fields}, upsert=True)
    _cache.pop("s:" + sid, None)


def upi_cfg_doc() -> dict:
    return cached("upi_cfg", lambda: upi_settings_col.find_one({"_id": "config"}) or {}, ttl=10) or {}


def set_upi_panel(**kv):
    upi_settings_col.update_one({"_id": "config"}, {"$set": {f"panel.{k}": v for k, v in kv.items()}}, upsert=True)
    _cache.pop("upi_cfg", None)


def eff(key: str):
    panel = upi_cfg_doc().get("panel") or {}
    if key in panel and panel[key] is not None and str(panel[key]).strip() != "":
        return panel[key], "panel"
    return FALLBACK_UPI.get(key), "env"


# background task holder
_bg = set()


def spawn(coro):
    t = asyncio.create_task(coro)
    _bg.add(t)
    t.add_done_callback(_bg.discard)
    return t


# ================= HELPERS =================
def is_admin(uid) -> bool:
    return int(uid) == ADMIN_ID


def hr() -> str:
    return "━" * 22


def fmt_ist(ts=None) -> str:
    return datetime.fromtimestamp(ts or time.time(), tz=IST).strftime("%d %b %Y, %I:%M %p IST")


def fmt_money(v) -> str:
    try:
        return f"₹{float(v):.2f}"
    except Exception:
        return "₹0.00"


def fmt_price(v) -> str:
    try:
        return f"₹{float(v):g}"
    except Exception:
        return "₹0"


def mask(val) -> str:
    s = str(val or "").strip()
    if not s:
        return "Not set"
    return "*" * len(s) if len(s) <= 14 else f"{s[:6]}...{s[-4:]}"


def clean_label(raw, fallback, max_len=35) -> str:
    t = (raw or "").replace("\n", " ").replace("**", "").replace("`", "").strip()
    if not t or t.startswith(("http://", "https://", "t.me/")):
        t = fallback
    return t[:max_len]


def format_user_tag(user) -> str:
    if not user:
        return "Unknown User"
    name = (user.full_name or "").strip()
    if user.username and name:
        return f"{name} (@{user.username})"
    if user.username:
        return f"@{user.username}"
    return name or f"User {user.id}"


def btn(text, data=None, url=None, web_app=None, style=None):
    """Inline button. style = primary (blue) / success (green) / danger (red).
    Telegram clients that don't support colors simply show a normal button."""
    kw = {"api_kwargs": {"style": style}} if style else {}
    if url:
        return InlineKeyboardButton(text, url=url, **kw)
    if web_app:
        return InlineKeyboardButton(text, web_app=WebAppInfo(url=web_app), **kw)
    return InlineKeyboardButton(text, callback_data=data, **kw)


def kb(rows):
    return InlineKeyboardMarkup(rows)


def unwrap(d):
    """Gateway sometimes returns {status:'success', data:{...real order...}}.
    Always read the INNER object so 'success' of the API call is never mistaken for 'paid'."""
    if isinstance(d, dict) and isinstance(d.get("data"), dict):
        outer = {k: v for k, v in d.items() if k not in ("data", "status", "success", "ok")}
        return {**outer, **d["data"]}
    return d if isinstance(d, dict) else {}


def item_exists(item_id: str):
    f = files_col.find_one({"_id": item_id})
    if f:
        return "single", f
    b = batch_col.find_one({"_id": item_id})
    if b:
        return "batch", b
    return None, None


def resolve_item_sync(item_id: str):
    itype, doc = item_exists(item_id)
    if not itype:
        return None
    if itype == "single":
        title = clean_label(doc.get("title") or doc.get("caption") or doc.get("text") or "", f"File ({item_id})", 45)
    else:
        title = clean_label(doc.get("title") or "", f"Batch ({item_id})", 45)
    price = doc.get("price")
    try:
        price = float(price) if price not in (None, "") else None
    except Exception:
        price = None
    if price is None:
        dp, _ = eff("default_price")
        try:
            price = float(dp) if dp not in (None, "") else None
        except Exception:
            price = None
    m = (doc.get("access_mode") or "").lower().strip()
    return {"type": itype, "id": item_id, "title": title, "price": price,
            "mode": m if m in ("ads", "paid") else "default", "doc": doc}


def has_paid_access(uid: int, item_id: str) -> bool:
    d = paid_access_col.find_one({"user_id": int(uid), "item_id": str(item_id)})
    return bool(d and d.get("granted") is not False)


def grant_paid_access(uid: int, item_id: str, item_type: str, mode: str):
    paid_access_col.update_one(
        {"user_id": int(uid), "item_id": str(item_id)},
        {"$set": {"user_id": int(uid), "item_id": str(item_id), "item_type": item_type,
                  "paid_at": time.time(), "mode": mode, "granted": True}},
        upsert=True,
    )


def get_pay_enabled():
    return bool(get_setting_doc("pay_enabled").get("status", True))


def get_ad_status():
    return bool(get_setting_doc("ad_status").get("status", False))


def get_pay_mode():
    m = get_setting_doc("pay_mode").get("mode")
    if m in ("manual", "gateway"):
        return m
    return "gateway" if eff("api_key")[0] else "manual"


def get_upi_id():
    return get_setting_doc("upi_id").get("upi") or "yourupi@okaxis"


def get_qr_photo_id():
    return get_setting_doc("qr_photo").get("file_id")


# ================= DELIVERY (with restart-safe auto delete) =================
async def schedule_delete(chat_id: int, message_id: int, delay: int = DELETE_TIME_SECONDS):
    try:
        await tt(delete_queue_col.insert_one, {"chat_id": chat_id, "message_id": message_id, "at": time.time() + delay})
    except Exception as e:
        print(f"schedule_delete error: {e}")


async def delete_sweeper(app):
    while True:
        try:
            due = await tt(lambda: list(delete_queue_col.find({"at": {"$lte": time.time()}}).limit(200)))
            for d in due:
                try:
                    await app.bot.delete_message(chat_id=d["chat_id"], message_id=d["message_id"])
                except Exception:
                    pass
                await tt(delete_queue_col.delete_one, {"_id": d["_id"]})
        except Exception as e:
            print(f"sweeper error: {e}")
        await asyncio.sleep(60)


async def cleanup_loop():
    while True:
        await asyncio.sleep(43200)
        cutoff = time.time() - CLEANUP_AGE_SECONDS
        try:
            await tt(pending_payments_col.delete_many, {"created_at": {"$lt": cutoff}})
            await tt(broadcast_history_col.delete_many, {"created_at": {"$lt": cutoff}})
        except Exception as e:
            print(f"cleanup error: {e}")


async def _send_doc(bot, uid, doc):
    t = doc.get("item_type")
    cap = doc.get("caption") or None
    if t == "text":
        return await bot.send_message(chat_id=uid, text=doc.get("text", ""))
    if t == "photo":
        return await bot.send_photo(chat_id=uid, photo=doc["file_id"], caption=cap)
    if t == "video":
        return await bot.send_video(chat_id=uid, video=doc["file_id"], caption=cap)
    return await bot.send_document(chat_id=uid, document=doc["file_id"], caption=cap)


async def send_item(bot, uid: int, item_id: str, item_type: str):
    itype, doc = await tt(item_exists, item_id)
    if not itype:
        await bot.send_message(chat_id=uid, text="⚠️ यह file या batch अब उपलब्ध नहीं है।")
        return
    try:
        warn = await bot.send_message(chat_id=uid, text=WARNING_TEXT, parse_mode="HTML")
        await schedule_delete(uid, warn.message_id)
        if itype == "single":
            docs = [doc]
        else:
            ids = doc.get("files", [])
            fetched = await tt(lambda: {d["_id"]: d for d in files_col.find({"_id": {"$in": ids}})})
            docs = [fetched[i] for i in ids if i in fetched]
        for d in docs:
            sent = await _send_doc(bot, uid, d)
            if sent:
                await schedule_delete(uid, sent.message_id)
            if len(docs) > 1:
                await asyncio.sleep(0.3)
        await bot.send_message(
            chat_id=uid, text="🙏 धन्यवाद! अपनी files कभी भी /myfiles से दोबारा पा सकते हैं।", parse_mode="HTML"
        )
    except Exception as e:
        print(f"Delivery error: {e}")
        try:
            await bot.send_message(chat_id=uid, text="⚠️ Delivery में दिक्कत आई। /myfiles से दोबारा try करें या admin से संपर्क करें।")
        except Exception:
            pass


# ================= ADMIN ALERTS =================
_alert_last = {}


async def admin_alert(bot, key: str, reason: str):
    now = time.time()
    if now - _alert_last.get(key, 0) < 1800:
        return
    _alert_last[key] = now
    try:
        await bot.send_message(
            chat_id=ADMIN_ID, parse_mode="HTML",
            text=(f"⚠️ <b>Instant UPI Alert</b>\n{hr()}\n<blockquote><b>Issue:</b> {html.escape(key)}\n"
                  f"<b>Details:</b> {html.escape(reason)}\n<b>Time:</b> {html.escape(fmt_ist(now))}</blockquote>\n"
                  f"<i>/instantupi में settings चेक करें।</i>"),
        )
    except Exception as e:
        print(f"alert error: {e}")


async def notify_admin_delivered(bot, user_tag, uid, item_id, item_type, title, amount, utr=""):
    utr_line = f"\n<b>UTR:</b> <code>{html.escape(str(utr))}</code>" if utr else ""
    try:
        await bot.send_message(
            chat_id=ADMIN_ID, parse_mode="HTML",
            text=(f"📩 <b>File Delivered</b>\n{hr()}\n<blockquote><b>Item:</b> {html.escape(title)}\n"
                  f"<b>ID:</b> <code>{html.escape(item_id)}</code> ({html.escape(item_type)})\n"
                  f"<b>User:</b> {html.escape(user_tag)} (<code>{uid}</code>)\n"
                  f"<b>Amount:</b> <code>{fmt_money(amount)}</code>{utr_line}\n"
                  f"<b>Time:</b> {html.escape(fmt_ist())}</blockquote>"),
        )
    except Exception as e:
        print(f"notify error: {e}")


# ================= GATEWAY HTTP =================
def _gw_request(method, path, payload=None):
    base, _ = eff("gateway_url")
    key, _ = eff("api_key")
    if not key:
        return None, {"code": "invalid_api_key", "message": "API key is not configured."}
    url = f"{(base or '').rstrip('/')}{path}"
    try:
        r = requests.request(
            method, url, json=payload, timeout=10,
            headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json", "Accept": "application/json"},
        )
        try:
            data = r.json() if r.content else {}
        except Exception:
            data = {}
        err_obj = data.get("error") if isinstance(data, dict) else None
        if r.status_code >= 400 or err_obj or (isinstance(data, dict) and data.get("success") is False):
            if not isinstance(err_obj, dict):
                err_obj = {"message": str(err_obj)} if err_obj else {}
            return None, {"code": err_obj.get("code") or f"http_{r.status_code}",
                          "message": err_obj.get("message") or r.text[:200] or "Gateway request failed"}
        return unwrap(data), None
    except Exception as e:
        return None, {"code": "network_error", "message": str(e)}


async def gw_create_order(amount, order_id, expires_in, uid, item_id):
    return await tt(_gw_request, "POST", "/orders",
                    {"amount": amount, "order_id": order_id, "expires_in": expires_in,
                     "metadata": {"user_id": int(uid), "item_id": item_id}})


async def gw_get_order(ref):
    return await tt(_gw_request, "GET", f"/orders/{ref}")


async def gw_cancel_order(ref):
    return await tt(_gw_request, "POST", f"/orders/{ref}/cancel")


async def gw_get_account():
    return await tt(_gw_request, "GET", "/account")


def verify_webhook(raw: bytes, ts_hdr, sig_hdr):
    secret, _ = eff("webhook_secret")
    if not secret:
        return False, "Webhook secret not configured"
    if not ts_hdr or not sig_hdr:
        return False, "Missing signature headers"
    try:
        ts = float(ts_hdr.strip())
    except ValueError:
        return False, "Invalid timestamp"
    if abs(time.time() - ts) > 300:
        return False, "Timestamp too old"
    expected = hmac.new(secret.encode(), f"{ts_hdr.strip()}.".encode() + raw, hashlib.sha256).hexdigest()
    given = sig_hdr.strip().lower().removeprefix("sha256=")
    if not hmac.compare_digest(expected, given):
        return False, "Invalid signature"
    return True, "OK"


# ================= INSTANT UPI ENGINE =================
def _mark_paid_once(local_id, gw_id, utr):
    return upi_orders_col.find_one_and_update(
        {"_id": local_id, "status": {"$ne": "paid"}},
        {"$set": {"status": "paid", "gateway_order_id": gw_id, "utr": utr, "paid_at": time.time()}},
        return_document=pymongo.ReturnDocument.AFTER,
    ) is not None


def _gw_upi_id(d: dict) -> str:
    for k in ("upi_id", "vpa", "upi", "upi_vpa", "payee_vpa", "merchant_upi", "upi_address", "vpa_id"):
        v = str(d.get(k) or "").strip()
        if "@" in v:
            return v
    intent = str(d.get("upi_intent") or d.get("upi_uri") or d.get("intent_url") or d.get("upi_link") or d.get("payment_url") or "")
    if "pa=" in intent:
        try:
            q = intent.split("?", 1)[1] if "?" in intent else intent
            pa = (parse_qs(q).get("pa") or [""])[0].strip()
            if "@" in pa:
                return pa
        except Exception:
            pass
    return ""


def _gw_qr_photo(d: dict):
    for k in ("qr_png_url", "qr_url", "qr_image_url", "image_url"):
        u = str(d.get(k) or "").strip()
        if u.startswith(("http://", "https://")):
            try:
                r = requests.get(u, timeout=6)
                if r.status_code == 200 and r.content:
                    b = io.BytesIO(r.content)
                    b.name = "upi_qr.png"
                    return b
            except Exception:
                pass
    for k in ("qr_base64", "qr_image", "qr_code"):
        raw = str(d.get(k) or "").strip()
        if not raw:
            continue
        b64 = raw.split("base64,", 1)[1] if "base64," in raw else raw
        try:
            data = base64.b64decode(b64.strip())
            if len(data) > 100:
                b = io.BytesIO(data)
                b.name = "upi_qr.png"
                return b
        except Exception:
            pass
    uri = str(d.get("upi_intent") or d.get("upi_uri") or d.get("intent_url") or d.get("upi_link") or "").strip()
    if uri:
        try:
            import qrcode
            buf = io.BytesIO()
            qrcode.make(uri).save(buf, format="PNG")
            buf.name = "upi_qr.png"
            buf.seek(0)
            return buf
        except Exception:
            pass
    return None


async def start_gateway_payment(bot, user, item: dict):
    """Creates order + sends QR. Returns an error text (str) or None."""
    uid = user.id
    if not eff("enabled")[0]:
        return "⏸ Payments अभी paused हैं।"
    price = float(item["price"])
    min_f = float(eff("min_amount")[0] or 1)
    max_f = float(eff("max_amount")[0] or 50000)
    exp_sec = max(120, min(3600, int(eff("expiry_minutes")[0] or 5) * 60))
    if price < min_f or price > max_f:
        return f"⚠️ Item price <code>{fmt_money(price)}</code> allowed limit ({fmt_money(min_f)} – {fmt_money(max_f)}) से बाहर है।"

    now = time.time()
    open_orders = await tt(lambda: list(upi_orders_col.find({"user_id": uid, "status": "pending", "expires_ts": {"$gt": now}})))
    same = [o for o in open_orders if o.get("item_id") == item["id"]]
    if same:
        lid = same[0]["_id"]
        await bot.send_message(
            chat_id=uid, parse_mode="HTML",
            text="⏳ इस item का payment order पहले से open है। Payment हो गया हो तो <b>Check Status</b> दबाएँ, वरना Cancel करके नया बनाएँ।",
            reply_markup=kb([[btn("🔄 Check Status", f"upi_chk:{lid}", style="success"), btn("❌ Cancel", f"upi_can:{lid}", style="danger")]]),
        )
        return None
    if len(open_orders) >= 3:
        return "⚠️ आपके <b>3 open orders</b> हैं। पहले किसी को complete या cancel करें।"
    if await tt(lambda: upi_orders_col.count_documents({"user_id": uid, "created_at": {"$gte": now - 60}})) >= 6:
        return "⏳ बहुत ज़्यादा requests। एक मिनट बाद try करें।"

    local_id = f"FILE-{item['id']}-{uid}-{uuid.uuid4().hex[:6].upper()}"[:64]
    gw, err = await gw_create_order(price, local_id, exp_sec, uid, item["id"])
    if err:
        code, msg = err.get("code", "error"), err.get("message", "Gateway error")
        if code in ALERT_CODES:
            await admin_alert(bot, code, msg)
        return f"❌ अभी QR नहीं बन पाया (<code>{html.escape(str(code))}</code>). थोड़ी देर बाद फिर try करें।"

    gw_id = str(gw.get("id") or gw.get("order_id") or local_id)
    exact = float(gw.get("amount") or gw.get("final_amount") or price)
    asked = float(gw.get("base_amount") or price)
    expires_txt = str(gw.get("expires_at") or fmt_ist(now + exp_sec))
    upi_id = _gw_upi_id(gw)
    if not upi_id:
        fb = (get_upi_id() or "").strip()
        if fb and fb != "yourupi@okaxis":
            upi_id = fb
    pay_url = str(gw.get("payment_url") or gw.get("pay_url") or gw.get("upi_intent") or "").strip()

    await tt(upi_orders_col.insert_one, {
        "_id": local_id, "gateway_order_id": gw_id, "user_id": uid, "user_tag": format_user_tag(user),
        "item_id": item["id"], "item_type": item["type"], "item_title": item["title"],
        "amount_asked": asked, "exact_amount": exact, "status": "pending", "utr": "", "qr_msg_id": None,
        "expires_at": expires_txt, "expires_ts": now + exp_sec, "created_at": now, "paid_at": None,
    })

    mins = max(2, min(60, exp_sec // 60))
    upi_line = f"\n<b>UPI ID:</b> <code>{html.escape(upi_id)}</code>" if upi_id else ""
    caption = (
        f"💳 <b>Instant UPI Payment</b>\n{hr()}\n<blockquote>"
        f"<b>Item:</b> {html.escape(item['title'])}\n"
        f"<b>Exact Amount:</b> <code>{fmt_money(exact)}</code>\n"
        f"<b>Rule:</b> {mins} मिनट में <b>ठीक यही amount (paise सहित)</b> pay करें{upi_line}\n"
        f"<b>Expires:</b> {html.escape(expires_txt)}</blockquote>\n"
        f"<i>{html.escape(PAY_TEXT.format(m=mins))}</i>\n\n"
        f"✅ Payment होते ही file अपने-आप आ जाएगी।"
    )
    rows = [[btn("🔄 Check Status", f"upi_chk:{local_id}", style="success"), btn("❌ Cancel", f"upi_can:{local_id}", style="danger")]]
    if pay_url.startswith(("http://", "https://")):
        rows.insert(0, [btn("💳 Open Payment Page", url=pay_url, style="primary")])

    sent = None
    photo = await tt(_gw_qr_photo, gw)
    if photo:
        try:
            sent = await bot.send_photo(chat_id=uid, photo=photo, caption=caption, reply_markup=kb(rows), parse_mode="HTML")
        except Exception as e:
            print(f"QR photo error: {e}")
    if not sent:
        sent = await bot.send_message(chat_id=uid, text=caption, reply_markup=kb(rows), parse_mode="HTML")
    if sent:
        await tt(lambda: upi_orders_col.update_one({"_id": local_id}, {"$set": {"qr_msg_id": sent.message_id}}))
    return None


async def finalize_paid(bot, order: dict, gw: dict | None = None):
    gw = gw or {}
    local_id = order["_id"]
    gw_id = gw.get("id") or order.get("gateway_order_id") or local_id
    uid = int(order["user_id"])
    item_id, item_type = order["item_id"], order["item_type"]
    title = order.get("item_title") or item_id
    amt = float(gw.get("amount") or gw.get("final_amount") or order.get("exact_amount") or order.get("amount_asked") or 0)
    utr = gw.get("utr") or gw.get("txn_id") or gw.get("upi_txn_id") or order.get("utr") or "Auto-UPI"

    if not await tt(_mark_paid_once, local_id, gw_id, str(utr)):
        return
    await tt(grant_paid_access, uid, item_id, item_type, "instant_upi")

    if order.get("qr_msg_id"):
        try:
            await bot.delete_message(chat_id=uid, message_id=int(order["qr_msg_id"]))
        except Exception:
            pass
    try:
        await bot.send_message(
            chat_id=uid, parse_mode="HTML",
            text=(f"✅ <b>Payment Verified</b>\n{hr()}\n<blockquote><b>Item:</b> {html.escape(title)}\n"
                  f"<b>Amount Paid:</b> <code>{fmt_money(amt)}</code>\n<b>UTR:</b> <code>{html.escape(str(utr))}</code>\n"
                  f"<b>Time:</b> {html.escape(fmt_ist())}</blockquote>\n<i>{html.escape(SUCCESS_TEXT)}</i>"),
        )
    except Exception as e:
        print(f"success msg error: {e}")
    await send_item(bot, uid, item_id, item_type)
    await notify_admin_delivered(bot, order.get("user_tag") or f"User {uid}", uid, item_id, item_type, title, amt, str(utr))


async def finalize_expired(bot, order: dict):
    local_id, uid = order["_id"], int(order["user_id"])
    item_id = order.get("item_id", "")
    res = await tt(lambda: upi_orders_col.update_one({"_id": local_id, "status": "pending"}, {"$set": {"status": "expired"}}))
    if not res.modified_count:
        return
    text = (f"⌛ <b>Time is up</b>\n{hr()}\n<blockquote><b>Item:</b> {html.escape(order.get('item_title') or item_id)}\n"
            f"<b>Amount:</b> <code>{fmt_money(order.get('exact_amount') or order.get('amount_asked'))}</code></blockquote>\n"
            f"<i>{html.escape(EXPIRED_TEXT)}</i>")
    markup = kb([[btn("➕ नया Payment बनाएँ", f"buy:{item_id}", style="primary")]])
    if order.get("qr_msg_id"):
        try:
            await bot.edit_message_caption(chat_id=uid, message_id=int(order["qr_msg_id"]), caption=text, reply_markup=markup, parse_mode="HTML")
            return
        except Exception:
            try:
                await bot.edit_message_text(chat_id=uid, message_id=int(order["qr_msg_id"]), text=text, reply_markup=markup, parse_mode="HTML")
                return
            except Exception:
                pass
    try:
        await bot.send_message(chat_id=uid, text=text, reply_markup=markup, parse_mode="HTML")
    except Exception:
        pass


async def check_one_order(bot, order: dict):
    ref = order.get("gateway_order_id") or order["_id"]
    data, err = await gw_get_order(ref)
    if err:
        if err.get("code") in ALERT_CODES:
            await admin_alert(bot, err["code"], err.get("message", ""))
    else:
        st = str(data.get("status") or data.get("payment_status") or "").lower().strip()
        if st in PAID_STATUSES:
            await finalize_paid(bot, order, data)
            return "paid"
        if st in ("cancelled", "canceled", "failed"):
            await tt(lambda: upi_orders_col.update_one({"_id": order["_id"], "status": "pending"}, {"$set": {"status": "cancelled"}}))
            return "cancelled"
        if st in ("expired", "timeout"):
            await finalize_expired(bot, order)
            return "expired"
    if time.time() > float(order.get("expires_ts") or 0) + 90 and order.get("expires_ts"):
        await finalize_expired(bot, order)
        return "expired"
    return "pending"


async def upi_poller(app):
    """Own background loop (does NOT need python-telegram-bot[job-queue])."""
    await asyncio.sleep(3)
    sem = asyncio.Semaphore(6)

    async def one(o):
        async with sem:
            try:
                await check_one_order(app.bot, o)
            except Exception as e:
                print(f"poll order error: {e}")

    while True:
        try:
            orders = await tt(lambda: list(upi_orders_col.find({"status": "pending"}).limit(60)))
            if orders:
                await asyncio.gather(*(one(o) for o in orders))
        except Exception as e:
            print(f"poller error: {e}")
        await asyncio.sleep(3)


async def process_webhook_payload(bot, raw: bytes):
    try:
        payload = unwrap(json.loads(raw.decode("utf-8")))
        event = str(payload.get("event") or "").strip()
        ref = payload.get("order_id") or payload.get("id")
        if not ref:
            return
        order = await tt(lambda: upi_orders_col.find_one({"$or": [{"_id": ref}, {"gateway_order_id": payload.get("id") or ref}]}))
        if not order:
            return
        st = str(payload.get("status") or "").lower()
        if event == "payment.verified" or st in PAID_STATUSES:
            await finalize_paid(bot, order, payload)
        elif event == "order.expired" and order.get("status") == "pending":
            await finalize_expired(bot, order)
    except Exception as e:
        print(f"webhook error: {e}")


# ================= WEB SERVER (health + /webhook) =================
class Handler(BaseHTTPRequestHandler):
    def _reply(self, code=200, body=b"ok"):
        self.send_response(code)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self._reply(200, b"Bot is active and running!")

    def do_HEAD(self):
        self.send_response(200)
        self.end_headers()

    def do_POST(self):
        if not self.path.startswith("/webhook"):
            return self._reply(404, b"not found")
        try:
            n = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(min(n, 1_000_000))
            ts = sig = None
            for k, v in self.headers.items():
                kl = k.lower()
                if "timestamp" in kl and not ts:
                    ts = v
                elif "signature" in kl and not sig:
                    sig = v
            ok, reason = verify_webhook(raw, ts, sig)
            if not ok:
                print(f"Webhook rejected: {reason}")
                return self._reply(401, reason.encode())
            if LOOP is None or APP is None:
                return self._reply(503, b"starting")
            asyncio.run_coroutine_threadsafe(process_webhook_payload(APP.bot, raw), LOOP)
            self._reply(200, b"ok")
        except Exception as e:
            print(f"webhook http error: {e}")
            self._reply(500, b"error")

    def log_message(self, *a):
        return


def run_web_server():
    ThreadingHTTPServer(("0.0.0.0", int(os.environ.get("PORT", 10000))), Handler).serve_forever()


threading.Thread(target=run_web_server, daemon=True).start()


# ================= MANUAL PAYMENT (light fallback) =================
user_txn_states = {}


def validate_utr(raw: str):
    c = (raw or "").strip()
    if not re.fullmatch(r"\d{12}", c):
        return False, ("❌ <b>गलत इनपुट!</b>\nकेवल <b>12 अंकों का UTR</b> भेजें (movie/file का नाम नहीं), या Payment Screenshot भेजें।\n"
                       "Send only a 12-digit UTR or a screenshot.")
    if c in EXAMPLE_UTRS:
        return False, "❌ यह example UTR है। अपने असली payment का UTR भेजें।"
    if pending_payments_col.find_one({"txn_id": c, "status": {"$in": ["txn_submitted", "paid"]}}):
        return False, "⚠️ यह UTR पहले ही इस्तेमाल हो चुका है। सही और नया UTR भेजें।"
    return True, c


async def start_manual_payment(bot, user, item: dict):
    uid = user.id
    order_id = f"ORD_{uuid.uuid4().hex[:10].upper()}"
    price = item["price"]
    await tt(pending_payments_col.insert_one, {
        "_id": order_id, "user_id": uid, "user_tag": format_user_tag(user), "username": (user.username or "").lower(),
        "item_id": item["id"], "item_type": item["type"], "amount": price, "mode": "manual",
        "status": "pending", "created_at": time.time(),
    })
    user_txn_states[uid] = order_id
    text = (f"💳 <b>UPI Payment</b>\n{hr()}\n🎬 <b>Item:</b> {html.escape(item['title'])}\n💰 <b>Price:</b> {fmt_price(price)}\n"
            f"📲 <b>UPI ID:</b> <code>{html.escape(get_upi_id())}</code>\n🆔 <b>Order:</b> <code>{order_id}</code>\n{hr()}\n\n"
            f"1️⃣ ठीक <b>{fmt_price(price)}</b> pay करें\n2️⃣ फिर <b>12 अंकों का UTR</b> या <b>Screenshot</b> भेजें\n"
            f"3️⃣ Approve होते ही file मिल जाएगी।")
    qr = get_qr_photo_id()
    if qr:
        await bot.send_photo(chat_id=uid, photo=qr, caption=text, parse_mode="HTML")
    else:
        await bot.send_message(chat_id=uid, text=text, parse_mode="HTML")


async def approve_manual_order(bot, order: dict, mode="manual"):
    uid = int(order["user_id"])
    await tt(pending_payments_col.update_one, {"_id": order["_id"]}, {"$set": {"status": "paid"}})
    await tt(grant_paid_access, uid, order["item_id"], order["item_type"], mode)
    await bot.send_message(chat_id=uid, text="✅ <b>Payment Approved!</b> आपकी file भेजी जा रही है…", parse_mode="HTML")
    await send_item(bot, uid, order["item_id"], order["item_type"])
    item = await tt(resolve_item_sync, order["item_id"])
    await notify_admin_delivered(bot, order.get("user_tag") or f"User {uid}", uid, order["item_id"], order["item_type"],
                                 item["title"] if item else order["item_id"], order.get("amount") or 0, order.get("txn_id") or mode)


# ================= OFFER / BUY FLOW =================
async def present_offer(bot, user, item: dict):
    uid = user.id
    doc = item["doc"]
    pv = doc.get("preview") or {}
    desc = (doc.get("desc") or "").strip()
    desc_line = f"\n📝 {html.escape(desc[:300])}\n" if desc else "\n"
    text = (f"🎬 <b>{html.escape(item['title'])}</b>\n{hr()}{desc_line}"
            f"💰 <b>Price:</b> {fmt_price(item['price'])}\n"
            f"⚡ Payment के तुरंत बाद <b>auto-delivery</b>\n"
            f"🔒 Secure UPI • एक बार खरीदें, <b>/myfiles</b> से दोबारा पाएँ\n\n"
            f"👇 Preview देखें और Unlock करें")
    markup = kb([
        [btn(f"🔓 Unlock Now • {fmt_price(item['price'])}", f"buy:{item['id']}", style="success")],
        [btn("📂 My Files", "myfiles", style="primary")],
    ])
    try:
        if pv.get("type") == "video":
            await bot.send_video(chat_id=uid, video=pv["file_id"], caption=text[:1024], reply_markup=markup, parse_mode="HTML", supports_streaming=True)
            return
        if pv.get("type") == "photo":
            await bot.send_photo(chat_id=uid, photo=pv["file_id"], caption=text[:1024], reply_markup=markup, parse_mode="HTML")
            return
    except Exception as e:
        print(f"preview send error: {e}")
    await bot.send_message(chat_id=uid, text=text, reply_markup=markup, parse_mode="HTML")


async def begin_payment(bot, user, item_id: str):
    uid = user.id
    item = await tt(resolve_item_sync, item_id)
    if not item:
        await bot.send_message(chat_id=uid, text="⚠️ यह file या batch नहीं मिला।")
        return
    if await tt(has_paid_access, uid, item_id):
        await bot.send_message(chat_id=uid, text="✅ आपके पास पहले से access है, file भेजी जा रही है…")
        await send_item(bot, uid, item_id, item["type"])
        return
    if item["price"] is None or item["price"] <= 0:
        await bot.send_message(chat_id=uid, text="⚠️ Admin ने अभी इस item का price set नहीं किया है।")
        return
    if get_pay_mode() == "gateway":
        err = await start_gateway_payment(bot, user, item)
        if err:
            await bot.send_message(chat_id=uid, text=err, parse_mode="HTML")
    else:
        await start_manual_payment(bot, user, item)


async def send_my_files(bot, uid: int):
    purchases = await tt(lambda: list(paid_access_col.find({"user_id": uid, "granted": {"$ne": False}})))
    items = []
    for p in purchases:
        it = await tt(resolve_item_sync, p.get("item_id"))
        if it:
            items.append(it)
    if not items:
        await bot.send_message(chat_id=uid, text="📂 आपने अभी तक कोई file नहीं खरीदी है।")
        return
    lines = ["🎬 <b>Your Purchased Files</b>\nबटन दबाकर कभी भी दोबारा मँगवाएँ:"]
    rows = []
    for i, it in enumerate(items[:40], 1):
        lines.append(f"{i}. <b>{html.escape(it['title'])}</b>")
        rows.append([btn(f"📥 {it['title'][:28]}", f"reget:{it['type']}:{it['id']}", style="success")])
    await bot.send_message(chat_id=uid, text="\n".join(lines), reply_markup=kb(rows), parse_mode="HTML")


# ================= FORCE SUB =================
_joined_cache = {}


async def check_force_sub(bot, uid):
    if _joined_cache.get(uid, 0) > time.time():
        return []
    try:
        channels = await tt(lambda: list(channels_col.find()))
    except Exception:
        return []
    if not channels:
        return []

    async def chk(ch):
        try:
            m = await asyncio.wait_for(bot.get_chat_member(chat_id=ch["_id"], user_id=uid), timeout=3)
            return None if m.status in ("member", "administrator", "creator") else ch
        except Exception:
            return None

    res = await asyncio.gather(*(chk(c) for c in channels))
    unjoined = [c for c in res if c]
    if not unjoined:
        _joined_cache[uid] = time.time() + 120
    return unjoined


# ================= /start =================
async def save_user(user):
    try:
        await tt(users_col.update_one, {"_id": user.id},
                 {"$set": {"username": (user.username or "").lower(), "full_name": user.full_name or ""}}, True)
    except Exception as e:
        print(f"user save error: {e}")


async def ping_ads(uid):
    if not ADS_PING_URL:
        return
    try:
        await tt(requests.get, ADS_PING_URL, params={"user_id": uid}, timeout=3)
    except Exception:
        pass


async def start_flow(bot, update: Update, user, args: list):
    uid = user.id
    cb = update.callback_query

    async def reply(text, markup=None):
        try:
            if cb and cb.message:
                if cb.message.photo or cb.message.video:
                    await cb.message.edit_caption(caption=text, reply_markup=markup, parse_mode="HTML")
                else:
                    await cb.message.edit_text(text=text, reply_markup=markup, parse_mode="HTML")
                return
        except Exception:
            pass
        try:
            await bot.send_message(chat_id=uid, text=text, reply_markup=markup, parse_mode="HTML")
        except Exception:
            pass

    unjoined = await check_force_sub(bot, uid)
    if unjoined:
        rows = []
        for ch in unjoined:
            link = ch.get("link") or f"https://t.me/{str(ch['_id']).replace('@', '')}"
            rows.append([btn(f"📢 Join {ch.get('title', 'Channel')}", url=link, style="primary")])
        rows.append([btn("✅ Joined! Check Now", f"check_fsub_{args[0] if args else 'NO_PARAM'}", style="success")])
        await reply("⚠️ <b>पहले ये channels join करें</b>\n\nJoin करने के बाद नीचे <b>Check Now</b> दबाएँ:", kb(rows))
        return

    param = args[0] if args else None

    if param == "VERIFY_AD":
        sess = await tt(sessions_col.find_one, {"_id": uid})
        if not sess:
            await reply("⚠️ Session expired. कृपया अपना file link दोबारा खोलें।")
            return
        if sess.get("verified"):
            await reply("⚠️ यह session पहले इस्तेमाल हो चुका है। Link दोबारा खोलें।")
            return
        await tt(sessions_col.update_one, {"_id": uid}, {"$set": {"verified": True}})
        await reply("🎉 <b>Ad Completed!</b>\n📥 आपकी file भेजी जा रही है…")
        await send_item(bot, uid, sess["id"], sess["type"])
        return

    if param and param not in ("NO_PARAM", "None"):
        base_id = param.split("_")[0]
        item = await tt(resolve_item_sync, base_id)
        if item:
            use_paid = item["mode"] == "paid" or (item["mode"] == "default" and get_pay_enabled() and (item["price"] or 0) > 0)
            use_ads = item["mode"] == "ads" or (item["mode"] == "default" and get_ad_status() and not use_paid)
            if item["mode"] == "ads":
                use_paid = False
            session = {"_id": uid, "type": item["type"], "id": base_id, "token": uuid.uuid4().hex[:8],
                       "verified": False, "click_time": time.time()}

            if use_paid:
                if await tt(has_paid_access, uid, base_id):
                    await reply("✅ <b>Access Verified!</b> File भेजी जा रही है…")
                    await send_item(bot, uid, base_id, item["type"])
                    return
                if not item["price"] or item["price"] <= 0:
                    await reply("⚠️ <b>Price Not Set!</b> Admin ने अभी इस item का price set नहीं किया है।")
                    return
                await present_offer(bot, user, item)
                return

            await tt(sessions_col.update_one, {"_id": uid}, {"$set": session}, True)
            if use_ads and MINI_APP_URL:
                await reply("🔒 <b>File Locked!</b>\n\n👉 नीचे दबाकर छोटा सा ad देखें और file unlock करें:",
                            kb([[btn("🎬 Watch Ad to Unlock", web_app=MINI_APP_URL, style="success")]]))
                return
            await send_item(bot, uid, base_id, item["type"])
            return

    await reply(
        "👋 <b>Welcome!</b>\n\n✨ अपनी पसंदीदा file का link खोलें — Preview देखें, UPI से pay करें और file तुरंत पाएँ।\n"
        "📂 पुरानी खरीदी हुई files के लिए नीचे दबाएँ।",
        kb([[btn("📂 My Files", "myfiles", style="primary")]]),
    )


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if not user:
        return
    spawn(save_user(user))
    spawn(ping_ads(user.id))
    await start_flow(context.bot, update, user, list(context.args or []))


async def my_files_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await send_my_files(context.bot, update.effective_user.id)


# ================= ADMIN PANEL: INSTANT UPI =================
def upi_menu_text() -> str:
    gw, s1 = eff("gateway_url")
    key, s2 = eff("api_key")
    wh, s3 = eff("webhook_secret")
    ex, _ = eff("expiry_minutes")
    mn, _ = eff("min_amount")
    mx, _ = eff("max_amount")
    en, _ = eff("enabled")
    return (f"⚙️ <b>Instant UPI Settings</b>\n{hr()}\n<blockquote>"
            f"<b>Status:</b> {'🟢 ON' if en else '🔴 OFF'}\n<b>Gateway:</b> <code>{html.escape(str(gw))}</code> ({s1})\n"
            f"<b>API Key:</b> <code>{html.escape(mask(key))}</code> ({s2})\n"
            f"<b>Webhook Secret:</b> <code>{html.escape(mask(wh))}</code> ({s3})\n"
            f"<b>Expiry:</b> <code>{ex}</code> min\n<b>Min / Max:</b> <code>{fmt_money(mn)}</code> / <code>{fmt_money(mx)}</code>\n"
            f"<b>Mode:</b> <code>{get_pay_mode()}</code></blockquote>\n"
            f"<i>Webhook URL (optional): https://&lt;your-domain&gt;/webhook — polling हर 3 sec चलती रहती है।</i>")


def upi_menu_kb():
    en, _ = eff("enabled")
    return kb([
        [btn("🌐 Gateway URL", "upi_cfg:gw_url", style="primary"), btn("🔑 API Key", "upi_cfg:api_key", style="primary")],
        [btn("🔐 Webhook Secret", "upi_cfg:wh_secret", style="primary"), btn("⏱ Expiry", "upi_cfg:expiry", style="primary")],
        [btn("↕️ Min / Max", "upi_cfg:minmax", style="primary"),
         btn(f"Payments: {'ON' if en else 'OFF'}", "upi_cfg:toggle", style="success" if en else "danger")],
        [btn("🔌 Test Connection", "upi_cfg:test_conn", style="success"), btn("🧾 Payment Log", "upi_cfg:log:0", style="primary")],
        [btn("✖️ Close", "upi_cfg:close", style="danger")],
    ])


async def open_upi_panel(bot, edit_msg=None):
    txt, markup = await tt(upi_menu_text), await tt(upi_menu_kb)
    if edit_msg:
        try:
            await edit_msg.edit_text(text=txt, reply_markup=markup, parse_mode="HTML")
            return
        except Exception:
            pass
    await bot.send_message(chat_id=ADMIN_ID, text=txt, reply_markup=markup, parse_mode="HTML")


async def render_log_page(bot, page: int, edit_msg=None):
    per = 5
    orders = await tt(lambda: list(upi_orders_col.find().sort("created_at", -1).limit(20)))
    pages = max(1, (len(orders) + per - 1) // per)
    page = max(0, min(page, pages - 1))
    chunk = orders[page * per:(page + 1) * per]
    body = "\n".join(
        f"<code>{o['user_id']}</code> | <code>{fmt_money(o.get('exact_amount') or o.get('amount_asked'))}</code> | <b>{o.get('status')}</b> | {fmt_ist(o.get('created_at'))}"
        for o in chunk) or "No UPI orders yet."
    nav = []
    if page > 0:
        nav.append(btn("⬅️ Prev", f"upi_cfg:log:{page - 1}", style="primary"))
    if page + 1 < pages:
        nav.append(btn("Next ➡️", f"upi_cfg:log:{page + 1}", style="primary"))
    rows = [[btn("🔄 Re-check Open Orders", f"upi_cfg:recheck:{page}", style="success")]]
    if nav:
        rows.append(nav)
    rows.append([btn("⬅️ Back", "upi_cfg:home", style="danger")])
    txt = f"🧾 <b>Instant UPI Payment Log</b>\n{hr()}\n<blockquote>{body}</blockquote>\n<i>Page {page + 1}/{pages}</i>"
    if edit_msg:
        try:
            await edit_msg.edit_text(text=txt, reply_markup=kb(rows), parse_mode="HTML")
            return
        except Exception:
            pass
    await bot.send_message(chat_id=ADMIN_ID, text=txt, reply_markup=kb(rows), parse_mode="HTML")


# ================= CALLBACKS =================
admin_states = {}
batch_sessions = {}


def link_card(item_id: str, title: str, kind: str):
    text = (f"✅ <b>{kind} Created:</b> {html.escape(title)}\n\n<code>https://t.me/{BOT_USERNAME}?start={item_id}</code>\n\n"
            f"👇 नीचे से price चुनें और चाहें तो Preview (video/photo) जोड़ें:")
    rows = [
        [btn("₹10", f"qp:{item_id}:10", style="primary"), btn("₹20", f"qp:{item_id}:20", style="primary"),
         btn("₹30", f"qp:{item_id}:30", style="primary"), btn("₹50", f"qp:{item_id}:50", style="primary")],
        [btn("₹99", f"qp:{item_id}:99", style="primary"), btn("✏️ Custom Price", f"cp:{item_id}", style="success")],
        [btn("🎞 Add Preview / Poster", f"pv:{item_id}", style="success")],
    ]
    return text, kb(rows)


async def callback_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    if not q or not q.data:
        return
    bot = context.bot
    data = q.data
    user = q.from_user
    uid = user.id
    try:
        await q.answer(cache_time=0)
    except Exception:
        pass

    async def edit(text, markup=None):
        try:
            if q.message and (q.message.photo or q.message.video):
                await q.message.edit_caption(caption=text, reply_markup=markup, parse_mode="HTML")
            else:
                await q.message.edit_text(text=text, reply_markup=markup, parse_mode="HTML")
        except Exception:
            await bot.send_message(chat_id=uid, text=text, reply_markup=markup, parse_mode="HTML")

    # ---------- user callbacks ----------
    if data.startswith("check_fsub_"):
        param = data.replace("check_fsub_", "", 1)
        if await check_force_sub(bot, uid):
            await bot.send_message(chat_id=uid, text="❌ पहले सभी channels join करें!")
        else:
            await start_flow(bot, update, user, [] if param in ("NO_PARAM", "None") else [param])
        return

    if data == "myfiles":
        await send_my_files(bot, uid)
        return

    if data.startswith("reget:"):
        _, itype, iid = data.split(":", 2)
        if await tt(has_paid_access, uid, iid):
            await send_item(bot, uid, iid, itype)
        else:
            await bot.send_message(chat_id=uid, text="⚠️ Access नहीं मिला।")
        return

    if data.startswith("buy:"):
        await begin_payment(bot, user, data.split(":", 1)[1])
        return

    if data.startswith("upi_chk:"):
        lid = data.split(":", 1)[1]
        order = await tt(upi_orders_col.find_one, {"_id": lid})
        if not order or int(order.get("user_id", 0)) != uid:
            await bot.send_message(chat_id=uid, text="❌ Order नहीं मिला।")
            return
        if order.get("status") == "paid":
            await bot.send_message(chat_id=uid, text="✅ यह payment verify हो चुका है और file भेजी जा चुकी है। /myfiles देखें।")
            return
        if order.get("status") == "expired":
            await bot.send_message(
                chat_id=uid, text="⌛ यह order expire हो चुका है।",
                reply_markup=kb([[btn("➕ नया Payment", f"buy:{order['item_id']}", style="primary")]]))
            return
        res = await check_one_order(bot, order)
        if res == "pending":
            await bot.send_message(chat_id=uid, text="⏳ Payment अभी नहीं मिला। ठीक वही amount (paise सहित) pay करें — मिलते ही file अपने-आप आ जाएगी।")
        return

    if data.startswith("upi_can:"):
        lid = data.split(":", 1)[1]
        order = await tt(upi_orders_col.find_one, {"_id": lid})
        if not order or int(order.get("user_id", 0)) != uid:
            return
        if order.get("status") == "pending":
            await gw_cancel_order(order.get("gateway_order_id") or lid)
            await tt(lambda: upi_orders_col.update_one({"_id": lid, "status": "pending"}, {"$set": {"status": "cancelled"}}))
            await edit(f"❌ <b>Order Cancelled</b>\n{hr()}\nआप link दोबारा खोलकर नया order बना सकते हैं।")
        return

    # ---------- admin-only callbacks ----------
    if not is_admin(uid):
        return

    if data == "upi_cfg:home":
        admin_states.pop(uid, None)
        await open_upi_panel(bot, q.message)
        return
    if data == "upi_cfg:close":
        admin_states.pop(uid, None)
        await edit("Closed.")
        return
    if data == "upi_cfg:toggle":
        cur, _ = eff("enabled")
        await tt(lambda: set_upi_panel(enabled=not bool(cur)))
        await open_upi_panel(bot, q.message)
        return
    if data == "upi_cfg:test_conn":
        acct, err = await gw_get_account()
        if err:
            if err.get("code") in ALERT_CODES:
                await admin_alert(bot, err["code"], err.get("message", ""))
            body = f"<b>Result:</b> ❌ {html.escape(str(err.get('code')))}\n<b>Detail:</b> {html.escape(str(err.get('message')))}"
        else:
            body = (f"<b>Result:</b> ✅ connected\n<b>Account:</b> {html.escape(str((acct or {}).get('status', 'active')))}\n"
                    f"<b>Gmail:</b> {'connected' if (acct or {}).get('gmail_connected', True) else 'NOT connected'}")
        await edit(f"🔌 <b>Connection Test</b>\n{hr()}\n<blockquote>{body}</blockquote>", kb([[btn("⬅️ Back", "upi_cfg:home", style="danger")]]))
        return
    if data.startswith("upi_cfg:log:"):
        await render_log_page(bot, int(data.split(":", 2)[2] or 0), q.message)
        return
    if data.startswith("upi_cfg:recheck:"):
        orders = await tt(lambda: list(upi_orders_col.find({"status": "pending"}).limit(50)))
        await asyncio.gather(*(check_one_order(bot, o) for o in orders), return_exceptions=True)
        await render_log_page(bot, int(data.split(":", 2)[2] or 0), q.message)
        return
    if data.startswith("upi_cfg:"):
        prompts = {
            "gw_url": ("UPI_SET:gw_url", "Gateway URL भेजें (e.g. <code>https://sukiuspanelshop.vipsite.in/v1</code>):"),
            "api_key": ("UPI_SET:api_key", "API Key भेजें (message तुरंत delete हो जाएगा):"),
            "wh_secret": ("UPI_SET:wh_secret", "Webhook Secret भेजें (message तुरंत delete हो जाएगा):"),
            "expiry": ("UPI_SET:expiry", "Expiry (minutes) भेजें, 2 से 60:"),
            "minmax": ("UPI_SET:minmax", "Min और Max amount space से अलग करके भेजें (e.g. <code>1 50000</code>):"),
        }
        field = data.split(":", 1)[1]
        if field in prompts:
            admin_states[uid] = prompts[field][0]
            await edit(f"⚙️ {prompts[field][1]}", kb([[btn("⬅️ Back", "upi_cfg:home", style="danger")]]))
        return

    if data.startswith("qp:"):
        _, iid, amt = data.split(":", 2)
        amount = int(amt)
        r1 = await tt(files_col.update_one, {"_id": iid}, {"$set": {"price": amount}})
        r2 = await tt(batch_col.update_one, {"_id": iid}, {"$set": {"price": amount}})
        await bot.send_message(chat_id=uid, text=f"✅ Price set: ₹{amount}" if (r1.matched_count or r2.matched_count) else "⚠️ ID नहीं मिली।")
        return
    if data.startswith("cp:"):
        admin_states[uid] = f"WAIT_PRICE:{data.split(':', 1)[1]}"
        await bot.send_message(chat_id=uid, text="✏️ अब price (₹) भेजें, जैसे <code>25</code>", parse_mode="HTML")
        return
    if data.startswith("pv:"):
        admin_states[uid] = f"WAIT_PREVIEW:{data.split(':', 1)[1]}"
        await bot.send_message(
            chat_id=uid, parse_mode="HTML",
            text="🎞 अब <b>Preview video या photo</b> भेजें।\n💡 उसके <b>caption</b> में item का छोटा description लिख दें, वही users को दिखेगा।")
        return

    if data.startswith("adm_pay_ok:"):
        order = await tt(pending_payments_col.find_one, {"_id": data.split(":", 1)[1]})
        if not order:
            await bot.send_message(chat_id=ADMIN_ID, text="⚠️ Order नहीं मिला।")
            return
        await approve_manual_order(bot, order)
        await edit(f"✅ Approved <code>{html.escape(order['_id'])}</code> for <code>{order['user_id']}</code>.")
        return
    if data.startswith("adm_pay_no:"):
        oid = data.split(":", 1)[1]
        order = await tt(pending_payments_col.find_one, {"_id": oid})
        if order:
            await tt(pending_payments_col.update_one, {"_id": oid}, {"$set": {"status": "rejected"}})
            await bot.send_message(chat_id=order["user_id"], parse_mode="HTML",
                                   text=f"❌ Payment (<code>{html.escape(oid)}</code>) approve नहीं हुआ। सही UTR / Screenshot के साथ दोबारा try करें।")
        await edit(f"❌ Rejected <code>{html.escape(oid)}</code>.")
        return


# ================= MESSAGE HANDLER =================
def media_info(msg):
    if msg.document:
        return "document", msg.document.file_id
    if msg.video:
        return "video", msg.video.file_id
    if msg.photo:
        return "photo", msg.photo[-1].file_id
    return "text", None


async def create_file_doc(msg) -> tuple:
    uid_ = str(uuid.uuid4())[:8]
    itype, fid = media_info(msg)
    title = clean_label(msg.caption or msg.text or (msg.document.file_name if msg.document else "") or "", uid_, 50)
    await tt(files_col.insert_one, {
        "_id": uid_, "title": title, "price": None, "access_mode": "default", "item_type": itype,
        "file_id": fid, "caption": msg.caption or "", "text": msg.text or "", "created_at": time.time(),
    })
    return uid_, title


async def admin_input(update: Update, context, st: str) -> bool:
    msg = update.message
    uid = msg.from_user.id
    raw = (msg.text or "").strip()
    bot = context.bot

    if st.startswith("UPI_SET:") and raw:
        field = st.split(":", 1)[1]
        if field in ("api_key", "wh_secret"):
            try:
                await msg.delete()
            except Exception:
                pass
            await tt(lambda: set_upi_panel(**{"api_key" if field == "api_key" else "webhook_secret": raw}))
        elif field == "gw_url":
            if not raw.startswith(("http://", "https://")):
                await msg.reply_text("⚠️ सही http(s) URL भेजें।")
                return True
            await tt(lambda: set_upi_panel(gateway_url=raw.rstrip("/")))
        elif field == "expiry":
            try:
                mins = int(raw)
                assert 2 <= mins <= 60
            except Exception:
                await msg.reply_text("⚠️ 2 से 60 के बीच number भेजें।")
                return True
            await tt(lambda: set_upi_panel(expiry_minutes=mins))
        elif field == "minmax":
            try:
                a, b = raw.split()
                mn, mx = float(a), float(b)
                assert mn > 0 and mx >= mn
            except Exception:
                await msg.reply_text("⚠️ ऐसे भेजें: <code>1 50000</code>", parse_mode="HTML")
                return True
            await tt(lambda: set_upi_panel(min_amount=mn, max_amount=mx))
        admin_states.pop(uid, None)
        await open_upi_panel(bot)
        return True

    if st.startswith("WAIT_PRICE:") and raw:
        iid = st.split(":", 1)[1]
        try:
            amount = float(raw)
            assert amount > 0
            amount = int(amount) if amount.is_integer() else amount
        except Exception:
            await msg.reply_text("⚠️ सही positive number भेजें।")
            return True
        r1 = await tt(files_col.update_one, {"_id": iid}, {"$set": {"price": amount}})
        r2 = await tt(batch_col.update_one, {"_id": iid}, {"$set": {"price": amount}})
        admin_states.pop(uid, None)
        await msg.reply_text(f"✅ Price set: ₹{amount}" if (r1.matched_count or r2.matched_count) else "⚠️ ID नहीं मिली।")
        return True

    if st.startswith("WAIT_PREVIEW:"):
        iid = st.split(":", 1)[1]
        if not (msg.video or msg.photo):
            await msg.reply_text("⚠️ कृपया video या photo भेजें।")
            return True
        ptype, fid = media_info(msg)
        patch = {"preview": {"type": ptype, "file_id": fid}}
        if msg.caption:
            patch["desc"] = msg.caption[:300]
        r1 = await tt(files_col.update_one, {"_id": iid}, {"$set": patch})
        r2 = await tt(batch_col.update_one, {"_id": iid}, {"$set": patch})
        admin_states.pop(uid, None)
        await msg.reply_text("✅ Preview save हो गया! अब users को payment से पहले यही दिखेगा।" if (r1.matched_count or r2.matched_count) else "⚠️ ID नहीं मिली।")
        return True

    if st == "WAITING_FOR_SINGLE_FILE":
        iid, title = await create_file_doc(msg)
        admin_states.pop(uid, None)
        text, markup = link_card(iid, title, "Single Link")
        await msg.reply_text(text, reply_markup=markup, parse_mode="HTML")
        return True
    return False


async def handle_messages(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    if not msg or not msg.from_user:
        return
    user = msg.from_user
    uid = user.id
    raw = (msg.text or "").strip()
    has_photo = bool(msg.photo)
    spawn(save_user(user))

    if is_admin(uid):
        st = admin_states.get(uid)
        if st and await admin_input(update, context, st):
            return
        if uid in batch_sessions:
            iid, title = await create_file_doc(msg)
            batch_sessions[uid].append((msg.message_id, iid))
            await msg.reply_text(f"➕ Item #{len(batch_sessions[uid])} ({html.escape(title)}) batch में add हुआ।", parse_mode="HTML")
            return

    # manual payment proof (fallback mode)
    order_id = user_txn_states.get(uid)
    order = await tt(pending_payments_col.find_one, {"_id": order_id}) if order_id else None
    if not order and (raw or has_photo):
        latest = await tt(lambda: list(pending_payments_col.find(
            {"user_id": uid, "status": {"$in": ["pending", "txn_submitted"]}}).sort("created_at", -1).limit(1)))
        if latest:
            order = latest[0]
            order_id = order["_id"]
    if not (order and (raw or has_photo)):
        return

    if has_photo:
        txn = (msg.caption or "").strip() or "Payment Screenshot"
    else:
        ok, res = await tt(validate_utr, raw)
        if not ok:
            await msg.reply_text(res, parse_mode="HTML")
            return
        txn = res
    user_txn_states.pop(uid, None)
    tag = format_user_tag(user)
    await tt(pending_payments_col.update_one, {"_id": order_id},
             {"$set": {"txn_id": txn, "user_tag": tag, "username": (user.username or "").lower(),
                       "status": "txn_submitted", "submitted_at": time.time()}})
    item = await tt(resolve_item_sync, order["item_id"])
    title = item["title"] if item else order["item_id"]
    admin_text = (f"🧾 <b>New Payment Request</b>\n{hr()}\n👤 {html.escape(user.full_name or 'Unknown')} "
                  f"({'@' + html.escape(user.username) if user.username else 'no username'})\n🆔 <code>{uid}</code>\n"
                  f"🎬 {html.escape(title)}\n💰 ₹{order['amount']}\n📦 <code>{html.escape(order_id)}</code>\n"
                  f"🔢 <code>{html.escape(txn)}</code>")
    markup = kb([[btn("✅ Approve", f"adm_pay_ok:{order_id}", style="success"), btn("❌ Reject", f"adm_pay_no:{order_id}", style="danger")]])
    try:
        if has_photo:
            await context.bot.send_photo(chat_id=ADMIN_ID, photo=msg.photo[-1].file_id, caption=admin_text, reply_markup=markup, parse_mode="HTML")
        else:
            await context.bot.send_message(chat_id=ADMIN_ID, text=admin_text, reply_markup=markup, parse_mode="HTML")
    except Exception as e:
        print(f"admin notify error: {e}")
    await msg.reply_text(f"⏳ <b>Payment Proof Submitted!</b>\n<code>{html.escape(txn)}</code>\nAdmin approve करते ही file मिल जाएगी।", parse_mode="HTML")


# ================= ADMIN COMMANDS =================
def admin_only(fn):
    async def wrapper(update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not update.effective_user or not is_admin(update.effective_user.id):
            return
        return await fn(update, context)
    return wrapper


@admin_only
async def admin_panel(update, context):
    await update.message.reply_text(
        "🛠 <b>Admin Commands</b>\n\n"
        "/genlink - link बनाएँ (file पर reply करें या फिर file भेजें)\n"
        "/batch - multi-file batch शुरू/खत्म\n"
        "/setprice &lt;id&gt; &lt;₹&gt; - price\n"
        "/setpreview &lt;id&gt; - video/photo पर reply करके preview लगाएँ\n"
        "/delpreview &lt;id&gt; - preview हटाएँ\n"
        "/setmode &lt;id&gt; ads|paid|default\n"
        "/list - latest 15 items\n"
        "/instantupi - gateway settings panel\n"
        f"/setpaymode gateway|manual (<code>{get_pay_mode()}</code>)\n"
        f"/togglepay (<code>{get_pay_enabled()}</code>) • /togglead (<code>{get_ad_status()}</code>)\n"
        "/allow &lt;user_id|@user|utr&gt; - manual allow\n"
        "/resetaccess &lt;user_id&gt; &lt;item_id|all&gt;\n"
        "/setupi, /setqr - manual mode के लिए\n"
        "/sendad, /stopbroadcast, /deletebroadcast\n"
        "/addchannel, /delchannel, /channels, /stats",
        parse_mode="HTML",
    )


@admin_only
async def instant_upi_cmd(update, context):
    await open_upi_panel(context.bot)


@admin_only
async def genlink(update, context):
    r = update.message.reply_to_message
    if r:
        iid, title = await create_file_doc(r)
        text, markup = link_card(iid, title, "Single Link")
        await update.message.reply_text(text, reply_markup=markup, parse_mode="HTML")
        return
    admin_states[update.effective_user.id] = "WAITING_FOR_SINGLE_FILE"
    await update.message.reply_text("📥 <b>अब file / media / text भेजें या forward करें…</b>", parse_mode="HTML")


@admin_only
async def batch_command(update, context):
    aid = update.effective_user.id
    if aid in batch_sessions:
        items = sorted(batch_sessions.pop(aid))
        ids = [i for _, i in items]
        if not ids:
            await update.message.reply_text("❌ Batch cancelled (कोई file नहीं थी)।")
            return
        bid = str(uuid.uuid4())[:8]
        title = f"Batch ({len(ids)} items)"
        await tt(batch_col.insert_one, {"_id": bid, "title": title, "price": None, "access_mode": "default", "files": ids, "created_at": time.time()})
        text, markup = link_card(bid, title, "Batch")
        await update.message.reply_text(text, reply_markup=markup, parse_mode="HTML")
    else:
        batch_sessions[aid] = []
        await update.message.reply_text("📦 <b>Batch Mode ON!</b> अब files भेजें, पूरा होने पर फिर /batch लिखें।", parse_mode="HTML")


@admin_only
async def set_price_cmd(update, context):
    if len(context.args) < 2:
        await update.message.reply_text("⚠️ Use: /setprice &lt;id&gt; &lt;amount&gt;", parse_mode="HTML")
        return
    iid = context.args[0].strip()
    try:
        amount = float(context.args[1])
        assert amount > 0
        amount = int(amount) if amount.is_integer() else amount
    except Exception:
        await update.message.reply_text("⚠️ सही positive price डालें।")
        return
    r1 = await tt(files_col.update_one, {"_id": iid}, {"$set": {"price": amount}})
    r2 = await tt(batch_col.update_one, {"_id": iid}, {"$set": {"price": amount}})
    await update.message.reply_text(f"✅ <code>{html.escape(iid)}</code> → <b>₹{amount}</b>" if (r1.matched_count or r2.matched_count)
                                    else "⚠️ ID नहीं मिली।", parse_mode="HTML")


@admin_only
async def set_preview_cmd(update, context):
    if not context.args:
        await update.message.reply_text("⚠️ Use: video/photo पर reply करके <code>/setpreview &lt;id&gt;</code>", parse_mode="HTML")
        return
    iid = context.args[0].strip()
    r = update.message.reply_to_message
    if not r or not (r.video or r.photo):
        admin_states[update.effective_user.id] = f"WAIT_PREVIEW:{iid}"
        await update.message.reply_text("🎞 अब preview video/photo भेजें (caption में description लिख सकते हैं)।")
        return
    ptype, fid = media_info(r)
    patch = {"preview": {"type": ptype, "file_id": fid}}
    if r.caption:
        patch["desc"] = r.caption[:300]
    r1 = await tt(files_col.update_one, {"_id": iid}, {"$set": patch})
    r2 = await tt(batch_col.update_one, {"_id": iid}, {"$set": patch})
    await update.message.reply_text("✅ Preview save हो गया!" if (r1.matched_count or r2.matched_count) else "⚠️ ID नहीं मिली।")


@admin_only
async def del_preview_cmd(update, context):
    if not context.args:
        return
    iid = context.args[0].strip()
    await tt(files_col.update_one, {"_id": iid}, {"$unset": {"preview": "", "desc": ""}})
    await tt(batch_col.update_one, {"_id": iid}, {"$unset": {"preview": "", "desc": ""}})
    await update.message.reply_text("✅ Preview हटा दिया।")


@admin_only
async def set_mode_cmd(update, context):
    if len(context.args) < 2 or context.args[1].lower() not in ("ads", "paid", "default"):
        await update.message.reply_text("⚠️ Use: /setmode &lt;id&gt; ads|paid|default", parse_mode="HTML")
        return
    iid, m = context.args[0].strip(), context.args[1].lower()
    r1 = await tt(files_col.update_one, {"_id": iid}, {"$set": {"access_mode": m}})
    r2 = await tt(batch_col.update_one, {"_id": iid}, {"$set": {"access_mode": m}})
    await update.message.reply_text(f"✅ <code>{html.escape(iid)}</code> mode → <b>{m.upper()}</b>" if (r1.matched_count or r2.matched_count)
                                    else "⚠️ ID नहीं मिली।", parse_mode="HTML")


@admin_only
async def list_cmd(update, context):
    fs = await tt(lambda: list(files_col.find().sort("created_at", -1).limit(8)))
    bs = await tt(lambda: list(batch_col.find().sort("created_at", -1).limit(7)))
    lines = []
    for d, k in [(x, "📄") for x in fs] + [(x, "📦") for x in bs]:
        p = d.get("price")
        pv = "🎞" if d.get("preview") else "—"
        lines.append(f"{k} <code>{d['_id']}</code> | {html.escape(clean_label(d.get('title'), d['_id'], 25))} | {('₹' + str(p)) if p else 'no price'} | {pv}")
    await update.message.reply_text("\n".join(lines) or "Empty.", parse_mode="HTML")


@admin_only
async def toggle_pay_cmd(update, context):
    v = not get_pay_enabled()
    await tt(set_setting, "pay_enabled", status=v)
    await update.message.reply_text(f"💳 Payment Mode: <b>{'ON 🟢' if v else 'OFF 🔴'}</b>", parse_mode="HTML")


@admin_only
async def toggle_ad(update, context):
    v = not get_ad_status()
    await tt(set_setting, "ad_status", status=v)
    await update.message.reply_text(f"⚙️ Ads Mode: <b>{'ON 🟢' if v else 'OFF 🔴'}</b>", parse_mode="HTML")


@admin_only
async def set_pay_mode_cmd(update, context):
    if not context.args or context.args[0].lower() not in ("manual", "gateway"):
        await update.message.reply_text("⚠️ Use: /setpaymode manual | gateway")
        return
    await tt(set_setting, "pay_mode", mode=context.args[0].lower())
    await update.message.reply_text(f"⚙️ Payment mode → <code>{context.args[0].lower()}</code>", parse_mode="HTML")


@admin_only
async def set_upi_cmd(update, context):
    if not context.args:
        await update.message.reply_text(f"Use: /setupi &lt;upi_id&gt;\nCurrent: <code>{html.escape(get_upi_id())}</code>", parse_mode="HTML")
        return
    await tt(set_setting, "upi_id", upi=context.args[0].strip())
    await update.message.reply_text("✅ UPI ID updated.")


@admin_only
async def set_qr_cmd(update, context):
    r = update.message.reply_to_message
    if not r or not r.photo:
        await update.message.reply_text("⚠️ QR photo पर reply करके /setqr लिखें।")
        return
    await tt(set_setting, "qr_photo", file_id=r.photo[-1].file_id)
    await update.message.reply_text("✅ QR saved.")


@admin_only
async def allow_user_cmd(update, context):
    if not context.args:
        await update.message.reply_text("⚠️ Use: /allow @username | user_id | utr")
        return
    key = " ".join(context.args).strip()
    q_open = {"status": {"$in": ["pending", "txn_submitted"]}}
    order = None
    if key.startswith("@"):
        found = await tt(lambda: list(pending_payments_col.find({"username": key[1:].lower(), **q_open}).sort("created_at", -1).limit(1)))
        order = found[0] if found else None
    elif key.isdigit():
        found = await tt(lambda: list(pending_payments_col.find({"user_id": int(key), **q_open}).sort("created_at", -1).limit(1)))
        order = found[0] if found else None
    else:
        order = await tt(pending_payments_col.find_one, {"txn_id": key})
    if not order:
        await update.message.reply_text("⚠️ कोई order नहीं मिला।")
        return
    await approve_manual_order(context.bot, order, mode="manual_allow")
    await update.message.reply_text(f"✅ User <code>{order['user_id']}</code> को allow कर दिया, file भेज दी।", parse_mode="HTML")


@admin_only
async def reset_access_cmd(update, context):
    if len(context.args) < 2:
        await update.message.reply_text("⚠️ Use: /resetaccess &lt;user_id&gt; &lt;item_id|all&gt;", parse_mode="HTML")
        return
    try:
        tuid = int(context.args[0])
    except ValueError:
        await update.message.reply_text("⚠️ Invalid user_id.")
        return
    f = {"user_id": tuid} if context.args[1].lower() == "all" else {"user_id": tuid, "item_id": context.args[1]}
    res = await tt(paid_access_col.delete_many, f)
    await tt(upi_orders_col.delete_many, f)
    await update.message.reply_text(f"✅ {res.deleted_count} access record(s) cleared.")


@admin_only
async def send_ad(update, context):
    msg = update.message.reply_to_message
    if not msg:
        await update.message.reply_text("⚠️ Broadcast के लिए किसी message पर reply करें!")
        return
    broadcast_control["run"] = True
    users = await tt(lambda: list(users_col.find()))
    ok = bad = 0
    sent_details = []
    status = await update.message.reply_text(f"🚀 Broadcast to {len(users)} users…")
    for u in users:
        if not broadcast_control["run"]:
            break
        try:
            s = await msg.copy(chat_id=u["_id"])
            sent_details.append({"user_id": u["_id"], "message_id": s.message_id})
            ok += 1
        except Exception:
            bad += 1
        await asyncio.sleep(0.05)
    if sent_details:
        await tt(broadcast_history_col.insert_one, {"_id": str(int(time.time())), "created_at": time.time(), "sent_details": sent_details})
    broadcast_control["run"] = False
    await status.edit_text(f"✅ <b>Broadcast Done</b>\n🎯 {ok} • ❌ {bad}", parse_mode="HTML")


broadcast_control = {"run": False}


@admin_only
async def stop_broadcast(update, context):
    broadcast_control["run"] = False
    await update.message.reply_text("🛑 Stop signal sent.")


@admin_only
async def delete_broadcast(update, context):
    hs = await tt(lambda: list(broadcast_history_col.find()))
    if not hs:
        await update.message.reply_text("📭 कोई broadcast history नहीं।")
        return
    status = await update.message.reply_text("🗑️ Deleting…")
    n = 0
    for h in hs:
        for it in h.get("sent_details", []):
            try:
                await context.bot.delete_message(chat_id=it["user_id"], message_id=it["message_id"])
                n += 1
            except Exception:
                pass
        await tt(broadcast_history_col.delete_one, {"_id": h["_id"]})
    await status.edit_text(f"✅ {n} messages deleted.")


@admin_only
async def stats_command(update, context):
    u, f, b, p, upi = await asyncio.gather(
        tt(users_col.count_documents, {}), tt(files_col.count_documents, {}), tt(batch_col.count_documents, {}),
        tt(paid_access_col.count_documents, {}), tt(upi_orders_col.count_documents, {"status": "paid"}))
    await update.message.reply_text(
        f"📊 <b>Stats</b>\n👥 Users: {u}\n📁 Files: {f}\n📦 Batches: {b}\n💳 Paid Accesses: {p}\n⚡ Instant UPI Paid: {upi}", parse_mode="HTML")


@admin_only
async def add_channel(update, context):
    if not context.args:
        await update.message.reply_text("⚠️ Use: /addchannel @channel")
        return
    raw = context.args[0].strip()
    target = ("@" + raw.split("t.me/")[-1].replace("+", "").replace("/", "")) if "t.me/" in raw else (int(raw) if raw.lstrip("-").isdigit() else raw)
    try:
        chat = await context.bot.get_chat(target)
        await tt(lambda: channels_col.update_one(
            {"_id": chat.id}, {"$set": {"link": chat.invite_link or f"https://t.me/{chat.username}", "title": chat.title}}, upsert=True))
        await update.message.reply_text(f"✅ Channel <b>{html.escape(chat.title)}</b> added!", parse_mode="HTML")
    except Exception as e:
        await update.message.reply_text(f"❌ Error: {html.escape(str(e))}", parse_mode="HTML")


@admin_only
async def del_channel(update, context):
    if not context.args:
        await update.message.reply_text("⚠️ Use: /delchannel @channel या ID")
        return
    raw = context.args[0].strip()
    if raw.lstrip("-").isdigit():
        res = await tt(channels_col.delete_one, {"_id": int(raw)})
    else:
        try:
            chat = await context.bot.get_chat("@" + raw.split("t.me/")[-1].replace("@", "").replace("/", ""))
            res = await tt(channels_col.delete_one, {"_id": chat.id})
        except Exception:
            res = await tt(channels_col.delete_one, {"_id": raw})
    _joined_cache.clear()
    await update.message.reply_text("✅ Removed!" if res.deleted_count else "⚠️ Channel नहीं मिला।")


@admin_only
async def list_channels(update, context):
    chs = await tt(lambda: list(channels_col.find()))
    await update.message.reply_text(
        "📢 <b>Force-Sub Channels:</b>\n" + "\n".join(f"• {html.escape(str(c.get('title')))} (<code>{c['_id']}</code>)" for c in chs)
        if chs else "📑 कोई channel नहीं।", parse_mode="HTML")


async def error_handler(update, context):
    print(f"Bot Exception: {context.error}")


# ================= MAIN =================
async def post_init(app):
    global APP, LOOP
    APP = app
    LOOP = asyncio.get_running_loop()
    spawn(upi_poller(app))
    spawn(delete_sweeper(app))
    spawn(cleanup_loop())
    try:
        await app.bot.set_my_commands([BotCommand("start", "Start"), BotCommand("myfiles", "My purchased files")])
    except Exception:
        pass
    print("Background workers started: UPI poller, delete sweeper, cleanup.")


def main():
    app = (ApplicationBuilder().token(TOKEN)
           .concurrent_updates(True)          # one slow user no longer blocks everyone
           .connection_pool_size(64).pool_timeout(10)
           .post_init(post_init).build())

    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("myfiles", my_files_command))

    for name, fn in [
        ("admin", admin_panel), ("instantupi", instant_upi_cmd), ("genlink", genlink), ("batch", batch_command),
        ("setprice", set_price_cmd), ("setpreview", set_preview_cmd), ("delpreview", del_preview_cmd),
        ("setmode", set_mode_cmd), ("list", list_cmd), ("togglepay", toggle_pay_cmd), ("togglead", toggle_ad),
        ("setpaymode", set_pay_mode_cmd), ("setupi", set_upi_cmd), ("setqr", set_qr_cmd), ("allow", allow_user_cmd),
        ("resetaccess", reset_access_cmd), ("sendad", send_ad), ("stopbroadcast", stop_broadcast),
        ("deletebroadcast", delete_broadcast), ("addchannel", add_channel), ("delchannel", del_channel),
        ("channels", list_channels), ("stats", stats_command),
    ]:
        app.add_handler(CommandHandler(name, fn))

    app.add_handler(CallbackQueryHandler(callback_handler))
    app.add_handler(MessageHandler(filters.ALL & (~filters.COMMAND), handle_messages))
    app.add_error_handler(error_handler)

    print("Bot started.")
    app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()
