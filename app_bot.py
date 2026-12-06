import os
import re
import io
import hmac
import base64
import hashlib
import time
import html
import asyncio
import threading
import uuid
import json
from urllib.parse import parse_qs
import certifi
import pymongo
import dns.resolver
import requests
from datetime import datetime, timezone, timedelta
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup, WebAppInfo
from telegram.ext import (
    ApplicationBuilder, CommandHandler, CallbackQueryHandler, MessageHandler, ContextTypes, filters
)

# ----------------- SERVER KEEP-ALIVE -----------------
BOT_APP = None
BOT_LOOP = None

class SimpleHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"Bot is active and running!")

    def do_POST(self):
        if self.path.split("?", 1)[0] != "/webhook/upi":
            self.send_response(404)
            self.end_headers()
            return
        if BOT_APP is None or BOT_LOOP is None or not BOT_LOOP.is_running():
            self.send_response(503)
            self.end_headers()
            self.wfile.write(b"Bot is not ready")
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0 or length > 1024 * 1024:
                self.send_response(413)
                self.end_headers()
                return
            raw_body = self.rfile.read(length)
            timestamp = self.headers.get("X-Timestamp") or self.headers.get("X-Webhook-Timestamp")
            signature = self.headers.get("X-Signature") or self.headers.get("X-Webhook-Signature")
            future = asyncio.run_coroutine_threadsafe(
                handle_verified_webhook_event(BOT_APP, raw_body, timestamp, signature),
                BOT_LOOP
            )
            ok, reason = future.result(timeout=10)
            self.send_response(200 if ok else 401)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(b"OK" if ok else str(reason).encode("utf-8")[:300])
        except Exception as exc:
            self.send_response(400)
            self.end_headers()
            self.wfile.write(str(exc).encode("utf-8")[:300])

    def log_message(self, format, *args):
        return

def run_web_server():
    port = int(os.environ.get("PORT", 10000))
    server = ThreadingHTTPServer(("0.0.0.0", port), SimpleHandler)
    server.serve_forever()

threading.Thread(target=run_web_server, daemon=True).start()

# DNS Fix
try:
    dns.resolver.default_resolver = dns.resolver.Resolver(configure=False)
    dns.resolver.default_resolver.nameservers = ['8.8.8.8', '8.8.4.4']
except Exception:
    pass

# ----------------- CONFIGURATION -----------------
TOKEN = (os.environ.get("BOT_TOKEN") or "8737537284:AAGtP8lwqR3LRwAy4ZWg5iyQG8SdNcFW6fg").strip()
MINI_APP_URL = os.environ.get("MINI_APP_URL", "https://webcrypto29-debug.github.io/My-file-bot/")
BOT_USERNAME = os.environ.get("BOT_USERNAME", "MyFile727_bot")

MONGO_URI = (os.environ.get("MONGO_URI") or "mongodb+srv://n2665099_db_user:sagar_sagr@cluster0.2h1q2w8.mongodb.net/?appName=Cluster0&tlsAllowInvalidCertificates=true").strip()
ADMIN_ID = int(os.environ.get("ADMIN_ID") or "5911965767")
ENV_PAY_API_KEY = (os.environ.get("PAY_API_KEY") or "fam_033b59e4dd2939d03fda4cc662bde81606568e79").strip()

# Optional fallback values (panel values always win)
FALLBACK_UPI_CONFIG = {
    "gateway_url": os.environ.get("UPI_GATEWAY_URL", "https://sukiuspanelshop.vipsite.in/v1").strip(),
    "api_key": ENV_PAY_API_KEY,
    "webhook_secret": os.environ.get("UPI_WEBHOOK_SECRET", "").strip(),
    "expiry_minutes": 5,
    "min_amount": 1.0,
    "max_amount": 50000.0,
    "default_price": None,
    "enabled": True,
}

DEFAULT_UPI_TEXTS = {
    "payment_text": (
        "Pay within {expiry_minutes} minutes. Open any UPI app, scan the QR, and send the exact amount."
    ),
    "success_text": (
        "Payment verified. Your file(s) are being delivered automatically."
    ),
    "expired_text": (
        "Time is up. This payment order has expired."
    ),
}

IST = timezone(timedelta(hours=5, minutes=30))

EXAMPLE_UTRS = {"412345678901", "609876543210"}

WARNING_TEXT = (
    "⚠️ <b>WARNING</b> ⚠️\n\n"
    "Before downloading the movie/file(s), please forward them to "
    "<b>Saved Messages</b> or another chat. Here they will be auto-deleted in "
    "<b>24 hours</b> to avoid copyright issues."
)
DELETE_TIME_SECONDS = 86400        # 24 Hours auto-delete for delivered files
CLEANUP_AGE_SECONDS = 3 * 86400    # 3 Days cleanup for old logs/history/pending orders

# ----------------- DATABASE SETUP -----------------
mongo_client = pymongo.MongoClient(
    MONGO_URI,
    tls=True,
    tlsCAFile=certifi.where(),
    tlsAllowInvalidCertificates=True,
    serverSelectionTimeoutMS=5000
)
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
admin_audit_logs_col = db["admin_audit_logs"]

def ensure_indexes_and_migration():
    try:
        upi_orders_col.create_index("gateway_order_id", unique=True, sparse=True)
        upi_orders_col.create_index([("user_id", 1), ("status", 1)])
        upi_orders_col.create_index([("created_at", -1)])
        doc = upi_settings_col.find_one({"_id": "config"})
        if not doc:
            upi_settings_col.insert_one({
                "_id": "config",
                "panel": {},
                "texts": dict(DEFAULT_UPI_TEXTS),
                "alert_cooldowns": {},
                "updated_at": time.time()
            })
    except Exception as e:
        print(f"DB Init Warning: {e}")

ensure_indexes_and_migration()

broadcast_control = {"is_running": False}
admin_states = {}
user_txn_states = {}
batch_sessions = {}

def is_admin(user_id: int) -> bool:
    return int(user_id) == int(ADMIN_ID)

def is_upi_id_visible_now(now_ist: datetime | None = None) -> bool:
    dt = now_ist or datetime.now(IST)
    # 00:00 (12:00 AM) से 13:59 (दोपहर 2:00 PM से पहले) तक UPI ID नहीं दिखेगी
    # 14:00 (2:00 PM) से 23:59 (रात 12:00 AM) तक UPI ID दिखेगी
    return dt.hour >= 14

def _build_upi_and_utr_notice(upi_allowed_now: bool, upi_id_str: str, exp_mins_display: int) -> tuple[str, str]:
    if upi_allowed_now and upi_id_str:
        upi_line = f"\n<b>UPI ID:</b> <code>{html.escape(upi_id_str)}</code>"
        notice_block = (
            f"\n\n📌 <b>महत्वपूर्ण नोट (Hindi):</b>"
            f"\n• {exp_mins_display} मिनट के अंदर ठीक राशि (पैसे सहित) पे करें।"
            f"\n• यदि आप <b>UPI ID</b> से पेमेंट करते हैं, तो पेमेंट के बाद <b>12-अंकों का UTR / Transaction ID</b> या स्क्रीनशॉट ज़रूर भेजें। बिना UTR/TXN ID के मैन्युअल वेरिफिकेशन नहीं हो पाएगा।"
            f"\n• तेज़ और <b>ऑटो-वेरिफाइड</b> पेमेंट के लिए <b>QR स्कैनर</b> का उपयोग करें।"
            f"\n• ध्यान दें: <b>रात 12:00 AM से दोपहर 2:00 PM (IST)</b> के बीच UPI ID बंद रहती है, उस समय केवल QR स्कैन करें।"
            f"\n\n📌 <b>Important Note (English):</b>"
            f"\n• Pay the exact amount (including paise) within {exp_mins_display} minutes."
            f"\n• If you pay via <b>UPI ID</b>, you must send the <b>12-digit UTR / Transaction ID</b> or screenshot after paying. Without UTR/TXN ID, payment cannot be verified."
            f"\n• For <b>auto-verified</b> instant checkout, scan the <b>QR code</b>."
            f"\n• Note: UPI ID stays closed between <b>12:00 AM – 2:00 PM IST</b>; use QR during that window."
        )
        return upi_line, notice_block

    upi_line = ""
    notice_block = (
        f"\n\n📌 <b>महत्वपूर्ण नोट (Hindi — 12:00 AM से 2:00 PM IST):</b>"
        f"\n• इस समय (<b>12:00 AM – 2:00 PM IST</b>) <b>UPI ID बंद है</b>, इसलिए UPI ID से पेमेंट न करें।"
        f"\n• कृपया <b>QR स्कैनर</b> से ठीक राशि ({exp_mins_display} मिनट के अंदर) पे करें—पेमेंट अपने आप वेरीफाई हो जाएगी।"
        f"\n• (यदि कभी 2:00 PM के बाद UPI ID से पेमेंट करें, तो पेमेंट के बाद <b>12-अंकों का UTR / Transaction ID</b> ज़रूर भेजें।)"
        f"\n\n📌 <b>Important Note (English — 12:00 AM – 2:00 PM IST):</b>"
        f"\n• UPI ID is <b>closed between 12:00 AM – 2:00 PM IST</b>; please do not pay via UPI ID during this time."
        f"\n• Scan the <b>QR code</b> and pay the exact amount within {exp_mins_display} minutes for <b>automatic verification</b>."
        f"\n• (Whenever paying via UPI ID after 2:00 PM IST, always send the <b>12-digit UTR / Transaction ID</b> afterward.)"
    )
    return upi_line, notice_block

def hr_line(length: int = 22) -> str:
    return "━" * length

def fmt_ist(ts: float | None = None) -> str:
    dt = datetime.fromtimestamp(ts or time.time(), tz=IST)
    return dt.strftime("%d %b %Y, %I:%M %p IST")

def fmt_money(val) -> str:
    try:
        return f"₹{float(val):.2f}"
    except Exception:
        return "₹0.00"

def mask_secret_10_4(val: str) -> str:
    if not val:
        return "Not set"
    s = str(val).strip()
    if len(s) <= 14:
        return "*" * len(s)
    return f"{s[:10]}...{s[-4:]}"

def log_admin_change(admin_uid: int, action: str, detail: str = ""):
    try:
        admin_audit_logs_col.insert_one({
            "admin_id": int(admin_uid),
            "action": action,
            "detail": detail,
            "created_at": time.time()
        })
    except Exception as e:
        print(f"Audit log error: {e}")

def get_upi_config_doc() -> dict:
    try:
        doc = upi_settings_col.find_one({"_id": "config"})
        if doc:
            return doc
    except Exception:
        pass
    return {"_id": "config", "panel": {}, "texts": dict(DEFAULT_UPI_TEXTS), "alert_cooldowns": {}}

def get_effective_upi_setting(key: str):
    doc = get_upi_config_doc()
    panel = doc.get("panel") or {}
    if key in panel and panel[key] is not None and str(panel[key]).strip() != "":
        return panel[key], "panel"
    return FALLBACK_UPI_CONFIG.get(key), "file"

def get_upi_texts() -> dict:
    doc = get_upi_config_doc()
    texts = dict(DEFAULT_UPI_TEXTS)
    saved = doc.get("texts") or {}
    for k in DEFAULT_UPI_TEXTS:
        if saved.get(k):
            texts[k] = saved[k]
    return texts

async def send_admin_alert_throttled(context: ContextTypes.DEFAULT_TYPE, alert_key: str, reason: str):
    now = time.time()
    doc = await asyncio.to_thread(get_upi_config_doc)
    cooldowns = doc.get("alert_cooldowns") or {}
    last_sent = float(cooldowns.get(alert_key, 0))
    if now - last_sent < 1800:
        return
    await asyncio.to_thread(
        lambda: upi_settings_col.update_one(
            {"_id": "config"},
            {"$set": {f"alert_cooldowns.{alert_key}": now}},
            upsert=True
        )
    )
    txt = (
        f"⚠️ <b>Instant UPI Alert</b>\n"
        f"{hr_line()}\n"
        f"<blockquote>"
        f"<b>Issue:</b> {html.escape(alert_key)}\n"
        f"<b>Details:</b> {html.escape(reason)}\n"
        f"<b>Time:</b> {html.escape(fmt_ist(now))}"
        f"</blockquote>\n"
        f"<i>Check Settings &gt; Instant UPI to fix configuration.</i>"
    )
    try:
        await context.bot.send_message(chat_id=ADMIN_ID, text=txt, parse_mode="HTML")
    except Exception as e:
        print(f"Failed to send admin alert: {e}")

async def notify_admin_item_delivered(
    context: ContextTypes.DEFAULT_TYPE,
    user_tag: str,
    user_id: int,
    item_id: str,
    item_type: str,
    item_title: str,
    amount_paid,
    utr: str = "",
    delivered_ok: bool = True,
    err_detail: str = "",
):
    utr_line = f"\n<b>UTR:</b> <code>{html.escape(str(utr))}</code>" if utr else ""
    status_line = (
        "<i>Delivered automatically after payment confirmation.</i>"
        if delivered_ok
        else f"<b>⚠️ Delivery Failed:</b> <code>{html.escape(err_detail or 'Unknown error')}</code>"
    )
    txt = (
        f"{'📩' if delivered_ok else '⚠️'} <b>File Delivery {'Success' if delivered_ok else 'Failed'}</b>\n"
        f"{hr_line()}\n"
        f"<blockquote>"
        f"<b>File / Batch:</b> {html.escape(item_title)}\n"
        f"<b>Item ID:</b> <code>{html.escape(item_id)}</code> ({html.escape(item_type)})\n"
        f"<b>User:</b> {html.escape(user_tag)} (<code>{user_id}</code>)\n"
        f"<b>Amount:</b> <code>{fmt_money(amount_paid)}</code>{utr_line}\n"
        f"<b>Time:</b> {html.escape(fmt_ist())}"
        f"</blockquote>\n"
        f"{status_line}"
    )
    try:
        await context.bot.send_message(chat_id=ADMIN_ID, text=txt, parse_mode="HTML")
    except Exception as e:
        print(f"Failed to notify admin of delivery: {e}")

# ----------------- GATEWAY HTTP HELPERS -----------------
def _api_headers(api_key: str) -> dict:
    return {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "Accept": "application/json",
    }

def _http_gateway_request(method: str, path: str, json_payload: dict | None = None, params: dict | None = None):
    base_url, _ = get_effective_upi_setting("gateway_url")
    api_key, _ = get_effective_upi_setting("api_key")
    base_clean = (base_url or "https://sukiuspanelshop.vipsite.in/v1").rstrip("/")
    if not api_key:
        return None, {"code": "invalid_api_key", "message": "API key is not configured."}
    url = f"{base_clean}{path}"
    try:
        resp = requests.request(
            method=method.upper(),
            url=url,
            headers=_api_headers(api_key),
            json=json_payload,
            params=params,
            timeout=(3, 5)
        )
        data = resp.json() if resp.content else {}
        if not isinstance(data, dict):
            return None, {"code": "invalid_response", "message": "Gateway returned a non-object response."}

        if isinstance(data.get("data"), dict):
            outer = dict(data)
            nested = dict(data["data"])
            nested.setdefault("api_status", outer.get("status"))
            for key, value in outer.items():
                if key not in ("data", "status") and key not in nested:
                    nested[key] = value
            data = nested

        if resp.status_code >= 400 or data.get("error"):
            err_obj = data.get("error")
            if isinstance(err_obj, dict):
                code = err_obj.get("code") or f"http_{resp.status_code}"
                msg = err_obj.get("message") or resp.text[:200] or "Gateway request failed"
            else:
                code = f"http_{resp.status_code}"
                msg = str(err_obj or resp.text[:200] or "Gateway request failed")
            return None, {"code": code, "message": msg}
        return data, None
    except Exception as e:
        return None, {"code": "network_error", "message": str(e)}

def _gateway_payment_status(payload: dict) -> str:
    if not isinstance(payload, dict):
        return ""
    candidates = [
        payload.get("payment_status"),
        payload.get("order_status"),
        payload.get("status"),
    ]
    for parent_key in ("payment", "order", "transaction"):
        parent = payload.get(parent_key)
        if isinstance(parent, dict):
            candidates.extend([parent.get("payment_status"), parent.get("status")])
    for value in candidates:
        if value is not None and str(value).strip():
            return str(value).strip().lower()
    return ""

def _gateway_amount_matches(payload: dict, expected: float) -> bool:
    if not isinstance(payload, dict):
        return True
    raw = payload.get("amount")
    if raw is None:
        raw = payload.get("final_amount")
    if raw is None and isinstance(payload.get("payment"), dict):
        raw = payload["payment"].get("amount")
    if raw is None:
        return True
    try:
        return abs(float(raw) - float(expected)) <= 0.01
    except (TypeError, ValueError):
        return False

async def gw_create_order(amount: float, order_id: str, expires_in: int, user_id: int, item_id: str):
    payload = {
        "amount": amount,
        "order_id": order_id,
        "expires_in": expires_in,
        "metadata": {"user_id": int(user_id), "item_id": item_id},
    }
    return await asyncio.to_thread(_http_gateway_request, "POST", "/orders", payload, None)

async def gw_get_order(order_ref: str):
    return await asyncio.to_thread(_http_gateway_request, "GET", f"/orders/{order_ref}", None, None)

async def gw_cancel_order(order_ref: str):
    return await asyncio.to_thread(_http_gateway_request, "POST", f"/orders/{order_ref}/cancel", None, None)

async def gw_get_account():
    return await asyncio.to_thread(_http_gateway_request, "GET", "/account", None, None)

def verify_fam_webhook_signature(raw_body: bytes, timestamp_header: str | None, signature_header: str | None) -> tuple[bool, str]:
    secret, _ = get_effective_upi_setting("webhook_secret")
    if not secret:
        return False, "Webhook secret not configured"
    if not timestamp_header or not signature_header:
        return False, "Missing signature headers"
    try:
        ts_num = float(timestamp_header.strip())
    except ValueError:
        return False, "Invalid timestamp"
    if abs(time.time() - ts_num) > 300:
        return False, "Timestamp too old"
    signed_payload = f"{timestamp_header.strip()}.".encode("utf-8") + raw_body
    expected_hex = hmac.new(secret.encode("utf-8"), signed_payload, hashlib.sha256).hexdigest()
    provided_hex = signature_header.strip().lower().removeprefix("sha256=")
    if not hmac.compare_digest(expected_hex, provided_hex):
        return False, "Invalid signature"
    return True, "OK"

# ----------------- EXISTING HELPERS -----------------
def clean_label(raw_text: str, fallback: str, max_len: int = 35) -> str:
    txt = (raw_text or "").replace("\n", " ").replace("**", "").replace("`", "").strip()
    if not txt or txt.startswith("http://") or txt.startswith("https://") or txt.startswith("t.me/"):
        txt = fallback
    return txt[:max_len]

def format_user_tag(user) -> str:
    if not user:
        return "Unknown User"
    name = (user.full_name or "").strip()
    if user.username and name:
        return f"{name} (@{user.username})"
    if user.username:
        return f"@{user.username}"
    return name if name else f"User {user.id}"

def item_exists(item_id: str):
    fdoc = files_col.find_one({"_id": item_id})
    if fdoc:
        return "single", fdoc
    bdoc = batch_col.find_one({"_id": item_id})
    if bdoc:
        return "batch", bdoc
    return None, None

def validate_utr_text(raw_text: str) -> tuple[bool, str]:
    cleaned = (raw_text or "").strip()

    if not re.fullmatch(r"\d{12}", cleaned):
        return (
            False,
            "❌ <b>गलत इनपुट! / Invalid Input!</b>\n\n"
            "कृपया <b>मूवी या फ़ाइल का नाम</b> या कोई अन्य शब्द न भेजें।\n"
            "पेमेंट के बाद केवल <b>12 अंकों का UTR / UPI Ref No.</b> भेजें (जैसे: <code>412345678901</code> — उदाहरण कॉपी न करें)।\n\n"
            "Please do not send movie/file names or text.\n"
            "Send <b>only a 12-digit UTR number</b> (do not copy-paste example numbers)."
        )

    if cleaned in EXAMPLE_UTRS:
        return (
            False,
            "❌ <b>यह उदाहरण (Example) UTR नंबर है!</b>\n\n"
            "मैसेज में दिया गया उदाहरण नंबर मान्य नहीं है। कृपया अपने <b>असली पेमेंट</b> का 12 अंकों का UTR नंबर भेजें।\n\n"
            "This is an <b>example UTR</b> and cannot be used. Please send the <b>12-digit UTR from your actual payment</b>."
        )

    existing = pending_payments_col.find_one({
        "txn_id": cleaned,
        "status": {"$in": ["txn_submitted", "paid"]}
    })
    if not existing:
        existing = upi_orders_col.find_one({
            "utr": cleaned,
            "status": {"$in": ["pending", "paid"]}
        })
    if existing:
        return (
            False,
            "⚠️ <b>यह UTR पहले ही इस्तेमाल हो चुका है! / Duplicate UTR!</b>\n\n"
            "एक UTR नंबर सिर्फ़ एक बार मान्य है। कृपया नया और सही 12 अंकों का UTR भेजें।\n\n"
            "This UTR has already been used. Please send a fresh, valid 12-digit UTR."
        )

    return True, cleaned

def get_ad_status():
    try:
        st = settings_col.find_one({"_id": "ad_status"})
        if st:
            return bool(st.get("status", False))
    except Exception as e:
        print(f"DB Error (get_ad_status): {e}")
    return False

def get_pay_enabled():
    try:
        st = settings_col.find_one({"_id": "pay_enabled"})
        if st:
            return bool(st.get("status", True))
    except Exception:
        pass
    return True

def get_earn_enabled():
    try:
        st = settings_col.find_one({"_id": "earn_enabled"})
        if st:
            return bool(st.get("status", False))
    except Exception:
        pass
    return False

def get_pay_mode():
    try:
        st = settings_col.find_one({"_id": "pay_mode"})
        if st and st.get("mode") in ["manual", "gateway"]:
            return st.get("mode")
    except Exception:
        pass
    api_key, _ = get_effective_upi_setting("api_key")
    return "gateway" if api_key else "manual"

def get_upi_id():
    try:
        st = settings_col.find_one({"_id": "upi_id"})
        if st and st.get("upi"):
            return st.get("upi")
    except Exception:
        pass
    return "yourupi@okaxis"

def get_qr_photo_id():
    try:
        st = settings_col.find_one({"_id": "qr_photo"})
        if st and st.get("file_id"):
            return st.get("file_id")
    except Exception:
        pass
    return None

def get_current_earn_link():
    try:
        st = settings_col.find_one({"_id": "earn_link"})
        if st and st.get("link"):
            return st.get("link")
    except Exception:
        pass
    return "https://t.me/MailTaskProBot?start=5911965767"

def get_item_access_mode(item_id: str, item_type: str) -> str:
    col = files_col if item_type == "single" else batch_col
    doc = col.find_one({"_id": item_id})
    if doc:
        m = (doc.get("access_mode") or "").lower().strip()
        if m in ["ads", "paid"]:
            return m
    return "default"

def get_item_title_and_price(item_id: str, item_type: str):
    title = item_id
    price = None
    if item_type == "single":
        doc = files_col.find_one({"_id": item_id})
        if doc:
            title = clean_label(doc.get("title") or doc.get("caption") or doc.get("text") or "", f"File ({item_id})", 45)
            price = doc.get("price")
    elif item_type == "batch":
        bdoc = batch_col.find_one({"_id": item_id})
        if bdoc:
            title = clean_label(bdoc.get("title") or "", f"Batch ({item_id})", 45)
            price = bdoc.get("price")
    if price is None or price == "":
        def_p, _ = get_effective_upi_setting("default_price")
        if def_p is not None and def_p != "":
            try:
                price = float(def_p)
            except Exception:
                price = None
    else:
        try:
            price = float(price)
        except Exception:
            price = None
    return title, price

def has_paid_access(user_id: int, item_id: str) -> bool:
    doc = paid_access_col.find_one({"user_id": int(user_id), "item_id": str(item_id)})
    return bool(doc and doc.get("granted") is not False)

def grant_paid_access(user_id: int, item_id: str, item_type: str, mode: str = "manual"):
    paid_access_col.update_one(
        {"user_id": int(user_id), "item_id": str(item_id)},
        {
            "$set": {
                "user_id": int(user_id),
                "item_id": str(item_id),
                "item_type": item_type,
                "paid_at": time.time(),
                "mode": mode,
                "granted": True,
            }
        },
        upsert=True
    )

async def approve_order_and_deliver(context: ContextTypes.DEFAULT_TYPE, order: dict, mode: str = "manual"):
    order_id = order["_id"]
    target_uid = int(order["user_id"])
    item_id = order["item_id"]
    item_type = order["item_type"]

    claimed = await asyncio.to_thread(
        pending_payments_col.find_one_and_update,
        {"_id": order_id, "status": {"$in": ["pending", "txn_submitted"]}},
        {"$set": {"status": "paid", "approved_at": time.time(), "approval_mode": mode}},
        return_document=pymongo.ReturnDocument.AFTER
    )
    if not claimed:
        return
    await asyncio.to_thread(grant_paid_access, target_uid, item_id, item_type, mode)

    try:
        await context.bot.send_message(
            chat_id=target_uid,
            text="✅ <b>Payment Approved!</b> आपकी file भेजी जा रही है। अगली बार /myfiles या link से बिना payment के दोबारा मँगवा सकते हैं।",
            parse_mode="HTML"
        )
    except Exception as e:
        print(f"Notify user approval error: {e}")

    ok, err_reason = await send_requested_item_direct(context, target_uid, {"id": item_id, "type": item_type})
    title, price = await asyncio.to_thread(get_item_title_and_price, item_id, item_type)
    await notify_admin_item_delivered(
        context,
        order.get("user_tag") or f"User {target_uid}",
        target_uid,
        item_id,
        item_type,
        title,
        order.get("amount") if order.get("amount") is not None else (price or 0),
        order.get("txn_id") or mode,
        delivered_ok=ok,
        err_detail=err_reason,
    )

# ----------------- DIRECT ITEM INSTANT UPI ORDER ENGINE -----------------
def _mark_upi_order_paid_once_sync(order_doc_id: str, gateway_order_id: str, utr: str = ""):
    updated = upi_orders_col.find_one_and_update(
        {"_id": order_doc_id, "status": {"$ne": "paid"}},
        {
            "$set": {
                "status": "paid",
                "gateway_order_id": gateway_order_id,
                "utr": utr,
                "paid_at": time.time(),
            }
        },
        return_document=pymongo.ReturnDocument.AFTER
    )
    return updated is not None

def _extract_upi_id_from_gw(gw_data: dict) -> str:
    if not is_upi_id_visible_now():
        return ""
    if not isinstance(gw_data, dict):
        return ""
    for key in ("upi_id", "vpa", "upi", "upi_vpa", "payee_vpa", "merchant_upi", "upi_address", "vpa_id"):
        val = str(gw_data.get(key) or "").strip()
        if "@" in val:
            return val

    intent_str = str(
        gw_data.get("upi_intent")
        or gw_data.get("upi_uri")
        or gw_data.get("intent_url")
        or gw_data.get("upi_link")
        or gw_data.get("payment_url")
        or ""
    ).strip()
    if "pa=" in intent_str:
        try:
            q_part = intent_str.split("?", 1)[1] if "?" in intent_str else intent_str
            pa_val = (parse_qs(q_part).get("pa") or [""])[0].strip()
            if "@" in pa_val:
                return pa_val
        except Exception:
            pass
    return ""

def _extract_qr_photo_from_gw(gw_data: dict):
    if not isinstance(gw_data, dict):
        return None

    for key in ("qr_png_url", "qr_url", "qr_image_url", "image_url"):
        qr_url = (gw_data.get(key) or "").strip()
        if qr_url.startswith("http://") or qr_url.startswith("https://"):
            try:
                r = requests.get(qr_url, timeout=(3, 5))
                if r.status_code == 200 and r.content:
                    buf = io.BytesIO(r.content)
                    buf.name = "upi_qr.png"
                    buf.seek(0)
                    return buf
            except Exception:
                pass

    for key in ("qr_base64", "qr_image", "qr_code"):
        raw_val = (gw_data.get(key) or "").strip()
        if not raw_val:
            continue
        b64 = raw_val.split("base64,", 1)[1].strip() if "base64," in raw_val else raw_val
        try:
            raw_bytes = base64.b64decode(b64, validate=False)
            if len(raw_bytes) > 100:
                buf = io.BytesIO(raw_bytes)
                buf.name = "upi_qr.png"
                buf.seek(0)
                return buf
        except Exception:
            pass

    upi_uri = (
        gw_data.get("upi_intent")
        or gw_data.get("upi_uri")
        or gw_data.get("intent_url")
        or gw_data.get("upi_link")
        or ""
    ).strip()
    if upi_uri:
        try:
            import qrcode
            img = qrcode.make(upi_uri)
            buf = io.BytesIO()
            img.save(buf, format="PNG")
            buf.name = "upi_qr.png"
            buf.seek(0)
            return buf
        except Exception:
            pass

    return None

async def start_direct_item_upi_payment(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    user,
    item_id: str,
    item_type: str,
    title: str,
    price_val: float,
    send_response_fn,
):
    uid = user.id
    enabled, _ = await asyncio.to_thread(get_effective_upi_setting, "enabled")
    if not enabled:
        await send_response_fn("⏸ Payments are paused")
        return

    (min_amt, _), (max_amt, _), (exp_min, _) = await asyncio.gather(
        asyncio.to_thread(get_effective_upi_setting, "min_amount"),
        asyncio.to_thread(get_effective_upi_setting, "max_amount"),
        asyncio.to_thread(get_effective_upi_setting, "expiry_minutes")
    )
    min_f = float(min_amt or 1)
    max_f = float(max_amt or 50000)
    exp_sec = max(120, min(3600, int(exp_min or 5) * 60))

    if float(price_val) < min_f or float(price_val) > max_f:
        await send_response_fn(
            f"⚠️ Item price <code>{fmt_money(price_val)}</code> is outside allowed limits (<code>{fmt_money(min_f)}</code> – <code>{fmt_money(max_f)}</code>)."
        )
        return

    now = time.time()
    open_orders = await asyncio.to_thread(
        lambda: list(upi_orders_col.find({"user_id": uid, "status": "pending"}))
    )
    if len(open_orders) >= 3:
        await send_response_fn(
            "⚠️ You already have <b>3 open payment orders</b>. Please complete or cancel one first."
        )
        return

    recent_cnt = await asyncio.to_thread(
        lambda: upi_orders_col.count_documents({"user_id": uid, "created_at": {"$gte": now - 60}})
    )
    if recent_cnt >= 6:
        await send_response_fn("⏳ Too many requests. Please wait a minute and try again.")
        return

    local_order_id = f"FILE-{item_id}-{uid}-{uuid.uuid4().hex[:6].upper()}"[:64]
    gw_data, err = await gw_create_order(float(price_val), local_order_id, exp_sec, uid, item_id)
    if err:
        code = err.get("code", "error")
        msg = err.get("message", "Gateway error")
        if code in ("invalid_api_key", "gmail_not_connected", "account_suspended"):
            await send_admin_alert_throttled(context, code, msg)
        await send_response_fn(
            f"❌ Could not generate payment QR right now (<code>{html.escape(str(code))}</code>): {html.escape(str(msg))}"
        )
        return

    gw_id = str(gw_data.get("id") or gw_data.get("order_id") or local_order_id)
    exact_amt = float(gw_data.get("amount") or gw_data.get("final_amount") or price_val)
    asked_amt = float(gw_data.get("base_amount") or price_val)
    expires_at_str = gw_data.get("expires_at") or fmt_ist(now + exp_sec)
    upi_allowed_now = is_upi_id_visible_now()
    upi_id_str = _extract_upi_id_from_gw(gw_data) if upi_allowed_now else ""
    pay_url_str = (gw_data.get("payment_url") or gw_data.get("pay_url") or gw_data.get("upi_intent") or "").strip()

    order_doc = {
        "_id": local_order_id,
        "local_order_id": local_order_id,
        "gateway_order_id": gw_id,
        "user_id": uid,
        "user_tag": format_user_tag(user),
        "item_id": item_id,
        "item_type": item_type,
        "item_title": title,
        "amount_asked": asked_amt,
        "exact_amount": exact_amt,
        "status": "pending",
        "utr": "",
        "qr_msg_id": None,
        "expires_at": str(expires_at_str),
        "created_at": now,
        "paid_at": None,
    }
    await asyncio.to_thread(upi_orders_col.insert_one, order_doc)

    texts = await asyncio.to_thread(get_upi_texts)
    exp_mins_display = max(2, min(60, exp_sec // 60))
    hint_txt = texts["payment_text"].replace("{expiry_minutes}", str(exp_mins_display))

    upi_line, notice_block = _build_upi_and_utr_notice(upi_allowed_now, upi_id_str, exp_mins_display)
    link_line = f"\n<b>Pay Link:</b> <code>{html.escape(pay_url_str)}</code>" if pay_url_str.startswith("http") else ""

    caption = (
        f"💳 <b>Instant UPI Payment</b>\n"
        f"{hr_line()}\n"
        f"<blockquote>"
        f"<b>File / Batch:</b> {html.escape(title)}\n"
        f"<b>Exact Amount:</b> <code>{fmt_money(exact_amt)}</code>\n"
        f"<b>Expires:</b> {html.escape(str(expires_at_str))}"
        f"{upi_line}{link_line}"
        f"</blockquote>"
        f"{notice_block}\n\n"
        f"<i>{html.escape(hint_txt)}</i>"
    )
    kb_rows = [
        [
            InlineKeyboardButton("🔄 Check Status", callback_data=f"upi_chk:{local_order_id}"),
            InlineKeyboardButton("❌ Cancel", callback_data=f"upi_can:{local_order_id}"),
        ]
    ]
    if pay_url_str.startswith("http://") or pay_url_str.startswith("https://"):
        kb_rows.insert(0, [InlineKeyboardButton("💳 Open Payment Page", url=pay_url_str)])
    kb = InlineKeyboardMarkup(kb_rows)

    qr_photo = await asyncio.to_thread(_extract_qr_photo_from_gw, gw_data)
    sent_msg = None
    if qr_photo:
        try:
            sent_msg = await context.bot.send_photo(
                chat_id=uid,
                photo=qr_photo,
                caption=caption,
                reply_markup=kb,
                parse_mode="HTML"
            )
        except Exception as e:
            print(f"Send QR photo error: {e}")

    if not sent_msg:
        sent_msg = await context.bot.send_message(
            chat_id=uid,
            text=caption,
            reply_markup=kb,
            parse_mode="HTML"
        )

    if sent_msg:
        await asyncio.to_thread(
            lambda: upi_orders_col.update_one({"_id": local_order_id}, {"$set": {"qr_msg_id": sent_msg.message_id}})
        )

async def finalize_upi_order_paid(context: ContextTypes.DEFAULT_TYPE, order: dict, gw_payload: dict | None = None):
    local_id = order["_id"]
    gw_id = (gw_payload or {}).get("id") or order.get("gateway_order_id") or local_id
    uid = int(order["user_id"])
    item_id = order["item_id"]
    item_type = order["item_type"]
    item_title = order.get("item_title") or item_id
    paid_amt = float(
        (gw_payload or {}).get("amount")
        or (gw_payload or {}).get("final_amount")
        or order.get("exact_amount")
        or order.get("amount_asked")
        or 0.0
    )
    utr = (
        (gw_payload or {}).get("utr")
        or (gw_payload or {}).get("txn_id")
        or (gw_payload or {}).get("upi_txn_id")
        or order.get("utr")
        or "Auto-UPI"
    )

    first_time = await asyncio.to_thread(
        _mark_upi_order_paid_once_sync, local_id, gw_id, str(utr)
    )
    if not first_time:
        return

    await asyncio.to_thread(grant_paid_access, uid, item_id, item_type, "instant_upi")

    qr_msg_id = order.get("qr_msg_id")
    if qr_msg_id:
        try:
            await context.bot.delete_message(chat_id=uid, message_id=int(qr_msg_id))
        except Exception:
            pass

    texts = await asyncio.to_thread(get_upi_texts)
    success_msg = (
        f"✅ <b>Payment Verified</b>\n"
        f"{hr_line()}\n"
        f"<blockquote>"
        f"<b>File / Batch:</b> {html.escape(item_title)}\n"
        f"<b>Amount Paid:</b> <code>{fmt_money(paid_amt)}</code>\n"
        f"<b>UTR:</b> <code>{html.escape(str(utr))}</code>\n"
        f"<b>Time:</b> {html.escape(fmt_ist())}"
        f"</blockquote>\n"
        f"<i>{html.escape(texts['success_text'])}</i>"
    )
    try:
        await context.bot.send_message(chat_id=uid, text=success_msg, parse_mode="HTML")
    except Exception as e:
        print(f"Send success msg error: {e}")

    ok, err_reason = await send_requested_item_direct(context, uid, {"id": item_id, "type": item_type})
    await notify_admin_item_delivered(
        context,
        order.get("user_tag") or f"User {uid}",
        uid,
        item_id,
        item_type,
        item_title,
        paid_amt,
        str(utr),
        delivered_ok=ok,
        err_detail=err_reason,
    )

async def finalize_upi_order_expired(context: ContextTypes.DEFAULT_TYPE, order: dict):
    local_id = order["_id"]
    uid = int(order["user_id"])
    item_id = order.get("item_id", "")
    await asyncio.to_thread(
        lambda: upi_orders_col.update_one({"_id": local_id, "status": "pending"}, {"$set": {"status": "expired"}})
    )
    texts = await asyncio.to_thread(get_upi_texts)
    exp_text = (
        f"⌛ <b>Time is up</b>\n"
        f"{hr_line()}\n"
        f"<blockquote>"
        f"<b>File / Batch:</b> {html.escape(order.get('item_title') or item_id)}\n"
        f"<b>Amount:</b> <code>{fmt_money(order.get('exact_amount') or order.get('amount_asked'))}</code>"
        f"</blockquote>\n"
        f"<i>{html.escape(texts['expired_text'])}</i>"
    )
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("➕ Create new payment", callback_data=f"upi_new_pay:{item_id}")]
    ])
    qr_msg_id = order.get("qr_msg_id")
    if qr_msg_id:
        try:
            await context.bot.edit_message_caption(
                chat_id=uid,
                message_id=int(qr_msg_id),
                caption=exp_text,
                reply_markup=kb,
                parse_mode="HTML"
            )
            return
        except Exception:
            pass
    try:
        await context.bot.send_message(chat_id=uid, text=exp_text, reply_markup=kb, parse_mode="HTML")
    except Exception:
        pass

async def poll_open_upi_orders(context: ContextTypes.DEFAULT_TYPE):
    open_orders = await asyncio.to_thread(
        lambda: list(upi_orders_col.find({"status": "pending"}).sort("created_at", 1).limit(15))
    )
    semaphore = asyncio.Semaphore(4)

    async def check_one(order):
        async with semaphore:
            ref_id = order.get("gateway_order_id") or order["_id"]
            data, err = await gw_get_order(ref_id)
            if err:
                code = err.get("code", "")
                if code in ("invalid_api_key", "gmail_not_connected", "account_suspended"):
                    await send_admin_alert_throttled(context, code, err.get("message", code))
                return
            st = _gateway_payment_status(data)
            if st in ("paid", "completed", "success", "verified", "captured"):
                expected = float(order.get("exact_amount") or order.get("amount_asked") or 0)
                if not _gateway_amount_matches(data, expected):
                    await send_admin_alert_throttled(
                        context,
                        "payment_amount_mismatch",
                        f"Order {order.get('_id')} returned an amount different from expected {expected}."
                    )
                    return
                await finalize_upi_order_paid(context, order, data)
            elif st in ("expired", "timeout"):
                await finalize_upi_order_expired(context, order)
            elif st in ("cancelled", "canceled", "failed"):
                await asyncio.to_thread(
                    lambda: upi_orders_col.update_one(
                        {"_id": order["_id"], "status": "pending"},
                        {"$set": {"status": "cancelled"}}
                    )
                )

    if open_orders:
        results = await asyncio.gather(*(check_one(order) for order in open_orders), return_exceptions=True)
        for result in results:
            if isinstance(result, Exception):
                print(f"UPI order polling error: {result}")

async def handle_verified_webhook_event(context: ContextTypes.DEFAULT_TYPE, raw_body: bytes, timestamp_hdr: str | None, sig_hdr: str | None):
    ok, reason = verify_fam_webhook_signature(raw_body, timestamp_hdr, sig_hdr)
    if not ok:
        return False, reason
    payload = json.loads(raw_body.decode("utf-8"))
    event = (payload.get("event") or "").strip()
    order_ref = payload.get("order_id") or payload.get("id")
    if event == "payment.verified" and order_ref:
        order = await asyncio.to_thread(
            lambda: upi_orders_col.find_one({"$or": [{"_id": order_ref}, {"gateway_order_id": payload.get("id") or order_ref}]})
        )
        if order:
            await finalize_upi_order_paid(context, order, payload)
    elif event == "order.expired" and order_ref:
        order = await asyncio.to_thread(
            lambda: upi_orders_col.find_one({"$or": [{"_id": order_ref}, {"gateway_order_id": payload.get("id") or order_ref}]})
        )
        if order and order.get("status") == "pending":
            await finalize_upi_order_expired(context, order)
    return True, "OK"

# ----------------- ADMIN INSTANT UPI PANEL -----------------
def _build_instant_upi_menu_text() -> str:
    gw_url, gw_src = get_effective_upi_setting("gateway_url")
    api_key, key_src = get_effective_upi_setting("api_key")
    wh_sec, wh_src = get_effective_upi_setting("webhook_secret")
    exp_min, exp_src = get_effective_upi_setting("expiry_minutes")
    min_a, min_src = get_effective_upi_setting("min_amount")
    max_a, max_src = get_effective_upi_setting("max_amount")
    def_p, def_src = get_effective_upi_setting("default_price")
    en_val, en_src = get_effective_upi_setting("enabled")
    texts = get_upi_texts()
    def_str = fmt_money(def_p) if def_p not in (None, "") else "Per-item only"
    upi_vis_str = "Visible (2PM–12AM)" if is_upi_id_visible_now() else "Hidden (12AM–2PM)"

    return (
        f"⚙️ <b>Settings &gt; Instant UPI</b>\n"
        f"{hr_line()}\n"
        f"<blockquote>"
        f"<b>Status:</b> {'ON' if en_val else 'OFF'} ({en_src})\n"
        f"<b>UPI ID Window:</b> {upi_vis_str}\n"
        f"<b>Gateway URL:</b> <code>{html.escape(str(gw_url))}</code> ({gw_src})\n"
        f"<b>API Key:</b> <code>{html.escape(mask_secret_10_4(api_key))}</code> ({key_src})\n"
        f"<b>Webhook Secret:</b> <code>{html.escape(mask_secret_10_4(wh_sec))}</code> ({wh_src})\n"
        f"<b>Expiry:</b> <code>{exp_min}</code> min ({exp_src})\n"
        f"<b>Min / Max:</b> <code>{fmt_money(min_a)}</code> / <code>{fmt_money(max_a)}</code> ({min_src}/{max_src})\n"
        f"<b>Default Price:</b> <code>{def_str}</code> ({def_src})\n"
        f"<b>Pay Text:</b> <i>{html.escape(texts['payment_text'][:45])}</i>\n"
        f"<b>Success Text:</b> <i>{html.escape(texts['success_text'][:45])}</i>\n"
        f"<b>Expired Text:</b> <i>{html.escape(texts['expired_text'][:45])}</i>"
        f"</blockquote>\n"
        f"<i>Direct file/batch pay (no Add Money wallet step).</i>"
    )

def _build_instant_upi_menu_kb() -> InlineKeyboardMarkup:
    en_val, _ = get_effective_upi_setting("enabled")
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("🌐 Gateway URL", callback_data="upi_cfg:gw_url"),
            InlineKeyboardButton("🔑 API Key", callback_data="upi_cfg:api_key"),
        ],
        [
            InlineKeyboardButton("🛡 Webhook Secret", callback_data="upi_cfg:wh_secret"),
            InlineKeyboardButton("⏱ Expiry", callback_data="upi_cfg:expiry"),
        ],
        [
            InlineKeyboardButton("💰 Min / Max", callback_data="upi_cfg:minmax"),
            InlineKeyboardButton(f"Payments: {'ON' if en_val else 'OFF'}", callback_data="upi_cfg:toggle"),
        ],
        [
            InlineKeyboardButton("🔌 Test Connection", callback_data="upi_cfg:test_conn"),
            InlineKeyboardButton("✏️ Edit Texts", callback_data="upi_cfg:texts_menu"),
        ],
        [
            InlineKeyboardButton("🧾 Payment Log", callback_data="upi_cfg:log:0"),
            InlineKeyboardButton("♻️ Reset Settings", callback_data="upi_cfg:reset_file"),
        ],
        [InlineKeyboardButton("↩️ Back", callback_data="upi_cfg:close")],
    ])

async def open_instant_upi_panel(update: Update, context: ContextTypes.DEFAULT_TYPE, edit_msg=None):
    uid = update.effective_user.id
    if not is_admin(uid):
        return
    txt, kb = await asyncio.to_thread(
        lambda: (_build_instant_upi_menu_text(), _build_instant_upi_menu_kb())
    )
    if edit_msg:
        try:
            await edit_msg.edit_text(text=txt, reply_markup=kb, parse_mode="HTML")
            return
        except Exception:
            pass
    await context.bot.send_message(chat_id=uid, text=txt, reply_markup=kb, parse_mode="HTML")

async def _render_payment_log_page(context: ContextTypes.DEFAULT_TYPE, uid: int, page: int, edit_msg=None):
    page = max(0, int(page))
    per_page = 5
    orders = await asyncio.to_thread(
        lambda: list(upi_orders_col.find().sort("created_at", -1).limit(20))
    )
    total_pages = max(1, (len(orders) + per_page - 1) // per_page)
    page = min(page, total_pages - 1)
    chunk = orders[page * per_page : (page + 1) * per_page]

    if not chunk:
        body = "No UPI orders yet."
    else:
        lines = []
        for o in chunk:
            st = o.get("status", "pending")
            amt = fmt_money(o.get("exact_amount") or o.get("amount_asked"))
            tm = fmt_ist(o.get("created_at"))
            lines.append(f"<code>{o['user_id']}</code> | <code>{amt}</code> | <b>{st}</b> | {tm}")
        body = "\n".join(lines)

    txt = (
        f"🧾 <b>Instant UPI Payment Log</b>\n"
        f"{hr_line()}\n"
        f"<blockquote>{body}</blockquote>\n"
        f"<i>Page {page + 1}/{total_pages} (Last 20 orders)</i>"
    )
    nav_row = []
    if page > 0:
        nav_row.append(InlineKeyboardButton("⬅️ Prev", callback_data=f"upi_cfg:log:{page - 1}"))
    if page + 1 < total_pages:
        nav_row.append(InlineKeyboardButton("Next ➡️", callback_data=f"upi_cfg:log:{page + 1}"))

    rows = [
        [InlineKeyboardButton("🔄 Re-check Open Orders", callback_data=f"upi_cfg:recheck:{page}")],
    ]
    if nav_row:
        rows.append(nav_row)
    rows.append([InlineKeyboardButton("Back", callback_data="upi_cfg:home")])
    kb = InlineKeyboardMarkup(rows)

    if edit_msg:
        try:
            await edit_msg.edit_text(text=txt, reply_markup=kb, parse_mode="HTML")
            return
        except Exception:
            pass
    await context.bot.send_message(chat_id=uid, text=txt, reply_markup=kb, parse_mode="HTML")

# ----------------- UTILITIES & CLEANUP -----------------
async def delete_message_after_delay(context: ContextTypes.DEFAULT_TYPE, chat_id: int, message_id: int, delay: int):
    await asyncio.sleep(delay)
    try:
        await context.bot.delete_message(chat_id=chat_id, message_id=message_id)
    except Exception as e:
        print(f"❌ Failed to auto-delete message: {e}")

async def cleanup_old_records(context: ContextTypes.DEFAULT_TYPE):
    cutoff = time.time() - CLEANUP_AGE_SECONDS
    try:
        for h in list(broadcast_history_col.find()):
            try:
                doc_ts = float(h.get("_id", 0))
            except Exception:
                doc_ts = 0
            if doc_ts and doc_ts < cutoff:
                broadcast_history_col.delete_one({"_id": h["_id"]})

        pending_payments_col.delete_many({"created_at": {"$lt": cutoff}})
    except Exception as e:
        print(f"Cleanup Error: {e}")

async def check_force_sub(bot, user_id):
    try:
        channels = await asyncio.to_thread(lambda: list(channels_col.find()))
    except Exception:
        return []
    if not channels:
        return []

    unjoined = []
    for ch in channels:
        ch_id = ch["_id"]
        try:
            member = await asyncio.wait_for(bot.get_chat_member(chat_id=ch_id, user_id=user_id), timeout=2.5)
            if member.status not in ["member", "administrator", "creator"]:
                unjoined.append(ch)
        except Exception:
            continue
    return unjoined

# ----------------- CORE START & PAYMENT FLOW -----------------
async def send_item_preview(context: ContextTypes.DEFAULT_TYPE, user_id: int, item_doc: dict):
    preview_id = item_doc.get("poster_file_id")
    preview_type = item_doc.get("poster_type", "photo")
    if not preview_id:
        return
    try:
        caption = "✨ <b>Preview</b> — देखिए आपको क्या मिलने वाला है।"
        if preview_type == "video":
            await context.bot.send_video(chat_id=user_id, video=preview_id, caption=caption, parse_mode="HTML")
        else:
            await context.bot.send_photo(chat_id=user_id, photo=preview_id, caption=caption, parse_mode="HTML")
    except Exception as exc:
        print(f"Preview send error: {exc}")

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if not user:
        return
    user_id = user.id

    try:
        user_record = {
            "_id": user_id,
            "username": (user.username or "").lower(),
            "full_name": user.full_name or ""
        }
        await asyncio.to_thread(users_col.update_one, {"_id": user_id}, {"$set": user_record}, upsert=True)
    except Exception as e:
        print(f"User DB Error: {e}")

    is_callback = update.callback_query is not None

    async def send_response(text, reply_markup=None, parse_mode="HTML"):
        try:
            if is_callback and update.callback_query and update.callback_query.message:
                if update.callback_query.message.photo:
                    await update.callback_query.message.edit_caption(caption=text, reply_markup=reply_markup, parse_mode=parse_mode)
                else:
                    await update.callback_query.message.edit_text(text=text, reply_markup=reply_markup, parse_mode=parse_mode)
            else:
                await context.bot.send_message(chat_id=user_id, text=text, reply_markup=reply_markup, parse_mode=parse_mode)
        except Exception:
            try:
                await context.bot.send_message(chat_id=user_id, text=text, reply_markup=reply_markup, parse_mode=parse_mode)
            except Exception:
                pass

    args = context.args if hasattr(context, "args") and context.args else []

    unjoined = await check_force_sub(context.bot, user_id)
    if unjoined:
        keyboard = []
        for ch in unjoined:
            link = ch.get("link", f"https://t.me/{str(ch['_id']).replace('@', '')}")
            keyboard.append([InlineKeyboardButton(f"Join {ch.get('title', 'Channel')} 📢", url=link)])

        param_val = args[0] if (args and len(args) > 0) else "NO_PARAM"
        keyboard.append([InlineKeyboardButton("Joined! Check Now 🔄", callback_data=f"check_fsub_{param_val}")])

        await send_response("⚠️ <b>Must Join Channels!</b>\n\nPlease join our required channels first:", reply_markup=InlineKeyboardMarkup(keyboard))
        return

    if args and len(args) > 0 and args[0] == "VERIFY_AD":
        user_session = await asyncio.to_thread(sessions_col.find_one, {"_id": user_id})
        if not user_session:
            await send_response("⚠️ Session expired. Please open your file link again.")
            return
        if user_session.get("verified", False):
            await send_response("⚠️ This session is already used. Please open your link again.")
            return

        await asyncio.to_thread(sessions_col.update_one, {"_id": user_id}, {"$set": {"verified": True}})
        await send_response("🎉 <b>Ad Completed Successfully!</b>\n\n📥 Delivering your file now...")
        await send_requested_item_direct(context, user_id, user_session)
        return

    if args and len(args) > 0 and args[0] not in ["NO_PARAM", "None", "VERIFY_AD"]:
        raw_param = args[0]
        base_id = raw_param.split("_")[0]
        item_type, _ = await asyncio.to_thread(item_exists, base_id)

        if item_type:
            unique_token = uuid.uuid4().hex[:8]
            session_info = {
                "_id": user_id,
                "type": item_type,
                "id": base_id,
                "token": unique_token,
                "verified": False,
                "click_time": time.time()
            }
            await asyncio.to_thread(sessions_col.update_one, {"_id": user_id}, {"$set": session_info}, True)

            item_mode = await asyncio.to_thread(get_item_access_mode, base_id, item_type)
            title, price = await asyncio.to_thread(get_item_title_and_price, base_id, item_type)
            item_collection = files_col if item_type == "single" else batch_col
            item_doc = await asyncio.to_thread(item_collection.find_one, {"_id": base_id})
            if item_doc:
                await send_item_preview(context, user_id, item_doc)

            if item_mode == "paid":
                use_paid, use_ads = True, False
            elif item_mode == "ads":
                use_paid, use_ads = False, True
            else:
                use_paid = bool(await asyncio.to_thread(get_pay_enabled)) and (price is not None and float(price) > 0)
                use_ads = bool(await asyncio.to_thread(get_ad_status)) and not use_paid

            if use_paid:
                already_paid = await asyncio.to_thread(has_paid_access, user_id, base_id)
                if already_paid:
                    await send_response("✅ <b>Access Verified!</b> आपने इस item के लिए पहले से payment कर दिया है, file भेजी जा रही है...")
                    await send_requested_item_direct(context, user_id, session_info)
                    return

                if price is None or float(price) <= 0:
                    await send_response("⚠️ <b>Price Not Set Yet!</b> Admin ने अभी इस item का price set नहीं किया है।")
                    return

                mode = await asyncio.to_thread(get_pay_mode)
                if mode == "gateway":
                    await start_direct_item_upi_payment(
                        update, context, user, base_id, item_type, title, float(price), send_response
                    )
                    return

                order_id = f"ORD_{uuid.uuid4().hex[:10].upper()}"
                safe_title = html.escape(title)
                safe_order = html.escape(order_id)

                await asyncio.to_thread(
                    pending_payments_col.insert_one,
                    {
                        "_id": order_id,
                        "user_id": user_id,
                        "user_tag": format_user_tag(user),
                        "username": (user.username or "").lower(),
                        "item_id": base_id,
                        "item_type": item_type,
                        "amount": price,
                        "mode": mode,
                        "status": "pending",
                        "created_at": time.time()
                    }
                )

                user_txn_states[user_id] = order_id
                qr_photo_id = await asyncio.to_thread(get_qr_photo_id)
                upi_visible = is_upi_id_visible_now()
                raw_upi = await asyncio.to_thread(get_upi_id)
                if upi_visible and raw_upi and raw_upi != "yourupi@okaxis":
                    upi_block_hi = f"📲 <b>UPI ID:</b> <code>{html.escape(raw_upi)}</code>\n"
                    upi_block_en = f"📲 <b>UPI ID:</b> <code>{html.escape(raw_upi)}</code>\n"
                else:
                    upi_block_hi = "📲 <b>UPI ID:</b> <i>12:00 AM – 2:00 PM (IST) के बीच UPI ID बंद रहती है। कृपया QR कोड से पे करें।</i>\n"
                    upi_block_en = "📲 <b>UPI ID:</b> <i>Hidden between 12:00 AM – 2:00 PM IST. Please pay via QR.</i>\n"

                pay_text = (
                    f"💳 <b>UPI Payment Details</b>\n"
                    f"━━━━━━━━━━━━━━━━━━\n"
                    f"🎬 <b>Item:</b> {safe_title}\n"
                    f"💰 <b>Price:</b> ₹{price}\n"
                    f"{upi_block_hi}"
                    f"🆔 <b>Order ID:</b> <code>{safe_order}</code>\n"
                    f"━━━━━━━━━━━━━━━━━━\n\n"
                    f"1️⃣ QR कोड पर ठीक <b>₹{price}</b> payment करें।\n"
                    f"2️⃣ Payment के बाद केवल <b>12 अंकों का UTR / TXN ID</b> भेजें या <b>Payment Screenshot</b> भेजें।\n"
                    f"3️⃣ <b>मूवी या फ़ाइल का नाम न लिखें</b> — केवल 12 अंकों का नंबर ही स्वीकार होगा।\n"
                    f"   <i>(उदाहरण के लिए: <code>412345678901</code> या <code>609876543210</code> — यह सिर्फ़ उदाहरण है, कॉपी-पेस्ट न करें।)</i>\n"
                    f"4️⃣ एक बार approve होने पर इस item के लिए दोबारा payment नहीं करना होगा।\n\n"
                    f"────────────────────\n\n"
                    f"{upi_block_en}"
                    f"1. Pay exact <b>₹{price}</b> via the QR above.\n"
                    f"2. After payment, send <b>only the 12-digit UTR / TXN ID</b> or a <b>Payment Screenshot</b>.\n"
                    f"3. <b>Do not type movie or file names</b> — digits only for text UTR.\n"
                    f"4. Once approved, you won't need to pay again for this item."
                )
                if qr_photo_id:
                    await context.bot.send_photo(
                        chat_id=user_id,
                        photo=qr_photo_id,
                        caption=pay_text,
                        parse_mode="HTML"
                    )
                else:
                    await send_response(pay_text)
                return

            if use_ads:
                keyboard = [[InlineKeyboardButton("🎬 Watch Ad Now to Unlock", web_app=WebAppInfo(url=MINI_APP_URL))]]
                await send_response(
                    "🔒 <b>File Locked!</b>\n\n"
                    "👉 <b>Click below</b> to watch a quick ad and unlock your file instantly:",
                    reply_markup=InlineKeyboardMarkup(keyboard)
                )
                return

            await send_requested_item_direct(context, user_id, session_info)
            return

    await send_response(
        "✨ <b>Welcome to Premium File Store</b> ✨\n\n"
        "🎬 Curated digital content • 🔒 Secure checkout • ⚡ Instant delivery\n"
        "🔗 अपना purchase link खोलें या पहले खरीदी गई files के लिए /myfiles भेजें।"
    )

async def _send_single_file_doc(context, user_id: int, doc: dict) -> tuple[bool, str]:
    itype = (doc.get("item_type") or "").lower()
    orig_cap = doc.get("caption") or None
    file_id = doc.get("file_id")

    if itype == "text":
        txt_val = doc.get("text") or ""
        if not txt_val:
            return False, "Empty text item"
        sent_msg = await context.bot.send_message(chat_id=user_id, text=txt_val)
    elif itype == "photo":
        if not file_id:
            return False, "Missing photo file_id"
        sent_msg = await context.bot.send_photo(chat_id=user_id, photo=file_id, caption=orig_cap)
    elif itype == "video":
        if not file_id:
            return False, "Missing video file_id"
        sent_msg = await context.bot.send_video(chat_id=user_id, video=file_id, caption=orig_cap)
    else:
        if not file_id:
            return False, "Missing document file_id"
        sent_msg = await context.bot.send_document(chat_id=user_id, document=file_id, caption=orig_cap)

    if sent_msg:
        asyncio.create_task(delete_message_after_delay(context, user_id, sent_msg.message_id, DELETE_TIME_SECONDS))
    return True, ""

async def send_requested_item_direct(context, user_id, session) -> tuple[bool, str]:
    item_id = session["id"]
    item_type = session["type"]

    exists_type, _ = await asyncio.to_thread(item_exists, item_id)
    if not exists_type:
        try:
            await context.bot.send_message(
                chat_id=user_id,
                text="⚠️ यह file या batch अब उपलब्ध नहीं है।"
            )
        except Exception:
            pass
        return False, "Item not found in DB"

    try:
        warn_msg = await context.bot.send_message(
            chat_id=user_id,
            text=WARNING_TEXT,
            parse_mode="HTML"
        )
        if warn_msg:
            asyncio.create_task(delete_message_after_delay(context, user_id, warn_msg.message_id, DELETE_TIME_SECONDS))

        delivered_count = 0
        last_err = ""

        if item_type == "single":
            doc = await asyncio.to_thread(files_col.find_one, {"_id": item_id})
            if doc:
                ok, err_r = await _send_single_file_doc(context, user_id, doc)
                if ok:
                    delivered_count += 1
                else:
                    last_err = err_r

        elif item_type == "batch":
            batch_doc = await asyncio.to_thread(batch_col.find_one, {"_id": item_id})
            if batch_doc:
                file_ids = batch_doc.get("files", [])
                docs = await asyncio.to_thread(
                    lambda: list(files_col.find({"_id": {"$in": file_ids}}))
                )
                docs_by_id = {doc["_id"]: doc for doc in docs}
                for f_id in file_ids:
                    doc = docs_by_id.get(f_id)
                    if not doc:
                        continue
                    ok, err_r = await _send_single_file_doc(context, user_id, doc)
                    if ok:
                        delivered_count += 1
                    else:
                        last_err = err_r
                    await asyncio.sleep(0.08)

        if delivered_count == 0:
            err_msg = last_err or "No deliverable media found"
            print(f"Delivery failed for user={user_id} item={item_id}: {err_msg}")
            try:
                await context.bot.send_message(
                    chat_id=user_id,
                    text=f"⚠️ फ़ाइल भेजने में समस्या आई ({html.escape(err_msg)})। कृपया एडमिन से संपर्क करें।",
                    parse_mode="HTML"
                )
            except Exception:
                pass
            return False, err_msg

        if await asyncio.to_thread(get_earn_enabled):
            current_earn_link = await asyncio.to_thread(get_current_earn_link)
            earn_keyboard = [[InlineKeyboardButton("🔥 Earn Extra Money / Passive Income", url=current_earn_link)]]
            try:
                await context.bot.send_message(
                    chat_id=user_id,
                    text="💰 <b>Want to earn passive income online?</b>\n\nClick the button below to join tasks and start earning:",
                    reply_markup=InlineKeyboardMarkup(earn_keyboard),
                    parse_mode="HTML"
                )
            except Exception:
                pass

        return True, ""

    except Exception as e:
        err_str = f"{type(e).__name__}: {e}"
        print(f"Delivery Error: {err_str}")
        try:
            await context.bot.send_message(
                chat_id=user_id,
                text="⚠️ फ़ाइल डिलीवर करते समय त्रुटि आई। कृपया एडमिन को सूचित करें।"
            )
        except Exception:
            pass
        return False, err_str

# ----------------- /myfiles (USER PURCHASED FILES) -----------------
async def my_files_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id

    purchases = await asyncio.to_thread(lambda: list(paid_access_col.find({"user_id": uid, "granted": {"$ne": False}})))
    valid_items = []
    for p in purchases:
        iid = p.get("item_id")
        itype, _ = await asyncio.to_thread(item_exists, iid)
        if itype:
            title, _ = await asyncio.to_thread(get_item_title_and_price, iid, itype)
            valid_items.append((iid, itype, title))

    if not valid_items:
        await update.message.reply_text("📂 आपने अभी तक किसी paid file/item के लिए access नहीं लिया है।")
        return

    lines = ["🎬 <b>Your Purchased Files</b>\nनीचे दिए गए buttons पर क्लिक करके कभी भी अपनी file दोबारा मँगवाएँ:"]
    kb = []
    for idx, (iid, itype, title) in enumerate(valid_items, 1):
        lines.append(f"{idx}. <b>{html.escape(title)}</b>")
        kb.append([InlineKeyboardButton(f"📥 Get: {title[:26]}", callback_data=f"reget_paid:{itype}:{iid}")])

    await update.message.reply_text("\n".join(lines), reply_markup=InlineKeyboardMarkup(kb), parse_mode="HTML")

# ----------------- CALLBACK HANDLER -----------------
async def _callback_handler_impl(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if not query or not query.data:
        return

    data = query.data
    uid = query.from_user.id

    async def safe_update_query_msg(text_str, kb=None):
        if query.message:
            try:
                if query.message.photo:
                    await query.message.edit_caption(caption=text_str, reply_markup=kb, parse_mode="HTML")
                else:
                    await query.message.edit_text(text=text_str, reply_markup=kb, parse_mode="HTML")
                return
            except Exception as edit_exc:
                if "message is not modified" in str(edit_exc).lower():
                    return
        await context.bot.send_message(chat_id=uid, text=text_str, reply_markup=kb, parse_mode="HTML")

    if data.startswith("check_fsub_"):
        param = data.replace("check_fsub_", "", 1)
        unjoined = await check_force_sub(context.bot, uid)
        if unjoined:
            await context.bot.send_message(chat_id=uid, text="❌ Please join all required channels first!")
        else:
            context.args = [param] if param not in ["NO_PARAM", "None"] else []
            await start(update, context)
        return

    if data.startswith("reget_paid:"):
        parts = data.split(":", 2)
        if len(parts) == 3:
            _, itype, iid = parts
            already_paid = await asyncio.to_thread(has_paid_access, uid, iid)
            if already_paid:
                await send_requested_item_direct(context, uid, {"id": iid, "type": itype})
            else:
                await context.bot.send_message(chat_id=uid, text="⚠️ Access not found.")
        return

    if data.startswith("upi_new_pay:"):
        item_id = data.split(":", 1)[1].strip()
        itype, _ = await asyncio.to_thread(item_exists, item_id)
        if not itype:
            await context.bot.send_message(chat_id=uid, text="⚠️ File or batch not found.")
            return
        title, price = await asyncio.to_thread(get_item_title_and_price, item_id, itype)
        if price is None or float(price) <= 0:
            await context.bot.send_message(chat_id=uid, text="⚠️ Price not set.")
            return
        async def _send_fn(t, rm=None):
            await context.bot.send_message(chat_id=uid, text=t, reply_markup=rm, parse_mode="HTML")
        await start_direct_item_upi_payment(update, context, query.from_user, item_id, itype, title, float(price), _send_fn)
        return

    if data.startswith("upi_chk:"):
        local_id = data.split(":", 1)[1].strip()
        order = await asyncio.to_thread(lambda: upi_orders_col.find_one({"_id": local_id}))
        if not order or int(order.get("user_id", 0)) != int(uid):
            await context.bot.send_message(chat_id=uid, text="❌ Order not found.")
            return
        if order.get("status") == "paid":
            await context.bot.send_message(chat_id=uid, text="✅ This payment is already verified and your file(s) were delivered.")
            return
        if order.get("status") == "expired":
            await finalize_upi_order_expired(context, order)
            return

        ref_id = order.get("gateway_order_id") or local_id
        gw_data, err = await gw_get_order(ref_id)
        if err:
            await context.bot.send_message(chat_id=uid, text="⏳ Still pending. Please try again in a few seconds.")
            return
        st = _gateway_payment_status(gw_data)
        if st in ("paid", "completed", "success", "verified", "captured"):
            expected = float(order.get("exact_amount") or order.get("amount_asked") or 0)
            if not _gateway_amount_matches(gw_data, expected):
                await context.bot.send_message(
                    chat_id=uid,
                    text="⚠️ Gateway amount does not match this order. Admin has been alerted; delivery is paused."
                )
                await send_admin_alert_throttled(context, "payment_amount_mismatch", f"Order {local_id} amount mismatch.")
                return
            await finalize_upi_order_paid(context, order, gw_data)
        elif st in ("expired", "timeout"):
            await finalize_upi_order_expired(context, order)
        else:
            await context.bot.send_message(chat_id=uid, text="⏳ Payment not received yet. Pay the exact amount including paise.")
        return

    if data.startswith("upi_can:"):
        local_id = data.split(":", 1)[1].strip()
        order = await asyncio.to_thread(lambda: upi_orders_col.find_one({"_id": local_id}))
        if not order or int(order.get("user_id", 0)) != int(uid):
            return
        if order.get("status") == "pending":
            ref_id = order.get("gateway_order_id") or local_id
            await gw_cancel_order(ref_id)
            await asyncio.to_thread(
                lambda: upi_orders_col.update_one({"_id": local_id}, {"$set": {"status": "cancelled"}})
            )
            await safe_update_query_msg(
                f"❌ <b>Order Cancelled</b>\n{hr_line()}\n<blockquote><b>Order ID:</b> <code>{html.escape(local_id)}</code></blockquote>\n<i>You can open the file link again anytime.</i>"
            )
        return

    if data.startswith("pay_gw_check:"):
        order_id = data.split(":", 1)[1].strip()
        order = await asyncio.to_thread(pending_payments_col.find_one, {"_id": order_id})
        if not order or int(order.get("user_id", 0)) != int(uid):
            await context.bot.send_message(chat_id=uid, text="❌ Order not found.")
            return
        if order.get("status") == "paid":
            await asyncio.to_thread(grant_paid_access, uid, order["item_id"], order["item_type"], "gateway")
            await safe_update_query_msg("✅ <b>Payment Confirmed!</b> File भेजी जा रही है...")
            await send_requested_item_direct(context, uid, {"id": order["item_id"], "type": order["item_type"]})
        else:
            await context.bot.send_message(chat_id=uid, text="⏳ Payment अभी pending या unverified है।")
        return

    # Strictly admin-only callbacks below
    if not is_admin(uid):
        return

    if data.startswith("adm_upi_ok:"):
        local_id = data.split(":", 1)[1].strip()
        order = await asyncio.to_thread(lambda: upi_orders_col.find_one({"_id": local_id}))
        if not order:
            await context.bot.send_message(chat_id=ADMIN_ID, text="⚠️ Instant UPI order not found.")
            return
        await finalize_upi_order_paid(context, order, {"utr": order.get("utr") or "Admin-Approved"})
        await safe_update_query_msg(f"✅ Approved & processed Instant UPI order <code>{html.escape(local_id)}</code>.")
        return

    if data.startswith("adm_upi_no:"):
        local_id = data.split(":", 1)[1].strip()
        order = await asyncio.to_thread(lambda: upi_orders_col.find_one({"_id": local_id}))
        if order:
            await asyncio.to_thread(
                lambda: upi_orders_col.update_one({"_id": local_id}, {"$set": {"status": "rejected"}})
            )
            try:
                await context.bot.send_message(
                    chat_id=int(order["user_id"]),
                    text=f"❌ Instant UPI payment details (<code>{html.escape(local_id)}</code>) approve नहीं हो सकीं। कृपया सही 12-अंकों का UTR / पेमेंट विवरण भेजें।",
                    parse_mode="HTML"
                )
            except Exception:
                pass
        await safe_update_query_msg(f"❌ Rejected Instant UPI order <code>{html.escape(local_id)}</code>.")
        return

    if data == "upi_cfg:home":
        admin_states.pop(uid, None)
        await open_instant_upi_panel(update, context, edit_msg=query.message)
        return

    if data == "upi_cfg:close":
        admin_states.pop(uid, None)
        await safe_update_query_msg("Closed Instant UPI settings.")
        return

    if data == "upi_cfg:toggle":
        cur, _ = await asyncio.to_thread(get_effective_upi_setting, "enabled")
        new_val = not bool(cur)
        await asyncio.to_thread(
            lambda: upi_settings_col.update_one({"_id": "config"}, {"$set": {"panel.enabled": new_val}}, upsert=True)
        )
        await asyncio.to_thread(log_admin_change, uid, "toggle_payments", f"enabled={new_val}")
        await open_instant_upi_panel(update, context, edit_msg=query.message)
        return

    if data == "upi_cfg:reset_file":
        await asyncio.to_thread(
            lambda: upi_settings_col.update_one({"_id": "config"}, {"$set": {"panel": {}}}, upsert=True)
        )
        await asyncio.to_thread(log_admin_change, uid, "reset_to_file_values", "cleared panel overrides")
        await open_instant_upi_panel(update, context, edit_msg=query.message)
        return

    if data == "upi_cfg:test_conn":
        acct, err = await gw_get_account()
        if err:
            code = err.get("code", "error")
            msg = err.get("message", "Connection failed")
            if code in ("invalid_api_key", "gmail_not_connected", "account_suspended"):
                await send_admin_alert_throttled(context, code, msg)
            status_word = {
                "invalid_api_key": "wrong key",
                "gmail_not_connected": "Gmail not connected",
                "account_suspended": "account suspended",
            }.get(code, msg)
            res_txt = (
                f"🔌 <b>Connection Test</b>\n{hr_line()}\n"
                f"<blockquote><b>Result:</b> {html.escape(status_word)}\n<b>Detail:</b> {html.escape(str(msg))}</blockquote>"
            )
        else:
            gmail_ok = bool((acct or {}).get("gmail_connected", True))
            acct_st = (acct or {}).get("status", "active")
            word = "connected" if gmail_ok else "Gmail not connected"
            res_txt = (
                f"🔌 <b>Connection Test</b>\n{hr_line()}\n"
                f"<blockquote><b>Result:</b> {html.escape(word)}\n<b>Account:</b> {html.escape(str(acct_st))}</blockquote>"
            )
        await safe_update_query_msg(
            res_txt,
            InlineKeyboardMarkup([[InlineKeyboardButton("Back", callback_data="upi_cfg:home")]])
        )
        return

    if data == "upi_cfg:texts_menu":
        texts = await asyncio.to_thread(get_upi_texts)
        txt = (
            f"✏️ <b>Edit Instant UPI Texts</b>\n{hr_line()}\n"
            f"<blockquote>"
            f"<b>Payment:</b> <i>{html.escape(texts['payment_text'])}</i>\n"
            f"<b>Success:</b> <i>{html.escape(texts['success_text'])}</i>\n"
            f"<b>Expired:</b> <i>{html.escape(texts['expired_text'])}</i>"
            f"</blockquote>"
        )
        kb = InlineKeyboardMarkup([
            [
                InlineKeyboardButton("Edit Pay Text", callback_data="upi_txt:set:payment_text"),
                InlineKeyboardButton("Reset Pay", callback_data="upi_txt:rst:payment_text"),
            ],
            [
                InlineKeyboardButton("Edit Success Text", callback_data="upi_txt:set:success_text"),
                InlineKeyboardButton("Reset Success", callback_data="upi_txt:rst:success_text"),
            ],
            [
                InlineKeyboardButton("Edit Expired Text", callback_data="upi_txt:set:expired_text"),
                InlineKeyboardButton("Reset Expired", callback_data="upi_txt:rst:expired_text"),
            ],
            [InlineKeyboardButton("Back", callback_data="upi_cfg:home")],
        ])
        await safe_update_query_msg(txt, kb)
        return

    if data.startswith("upi_txt:rst:"):
        t_key = data.split(":", 2)[2].strip()
        if t_key in DEFAULT_UPI_TEXTS:
            await asyncio.to_thread(
                lambda: upi_settings_col.update_one({"_id": "config"}, {"$set": {f"texts.{t_key}": DEFAULT_UPI_TEXTS[t_key]}}, upsert=True)
            )
            await asyncio.to_thread(log_admin_change, uid, "reset_upi_text", t_key)
        texts = await asyncio.to_thread(get_upi_texts)
        txt = (
            f"✏️ <b>Edit Instant UPI Texts</b>\n{hr_line()}\n"
            f"<blockquote><b>Payment:</b> <i>{html.escape(texts['payment_text'])}</i>\n"
            f"<b>Success:</b> <i>{html.escape(texts['success_text'])}</i>\n"
            f"<b>Expired:</b> <i>{html.escape(texts['expired_text'])}</i></blockquote>"
        )
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton("Edit Pay Text", callback_data="upi_txt:set:payment_text"), InlineKeyboardButton("Reset Pay", callback_data="upi_txt:rst:payment_text")],
            [InlineKeyboardButton("Edit Success Text", callback_data="upi_txt:set:success_text"), InlineKeyboardButton("Reset Success", callback_data="upi_txt:rst:success_text")],
            [InlineKeyboardButton("Edit Expired Text", callback_data="upi_txt:set:expired_text"), InlineKeyboardButton("Reset Expired", callback_data="upi_txt:rst:expired_text")],
            [InlineKeyboardButton("Back", callback_data="upi_cfg:home")]
        ])
        await safe_update_query_msg(txt, kb)
        return

    if data.startswith("upi_txt:set:"):
        t_key = data.split(":", 2)[2].strip()
        if t_key in DEFAULT_UPI_TEXTS:
            admin_states[uid] = f"UPI_SET_TEXT:{t_key}"
            await safe_update_query_msg(
                f"✏️ Send the new text for <b>{html.escape(t_key)}</b>:",
                InlineKeyboardMarkup([[InlineKeyboardButton("Back", callback_data="upi_cfg:texts_menu")]])
            )
        return

    if data.startswith("upi_cfg:log:"):
        pg = int(data.split(":", 2)[2].strip() or "0")
        await _render_payment_log_page(context, uid, pg, edit_msg=query.message)
        return

    if data.startswith("upi_cfg:recheck:"):
        pg = int(data.split(":", 2)[2].strip() or "0")
        await poll_open_upi_orders(context)
        await _render_payment_log_page(context, uid, pg, edit_msg=query.message)
        return

    if data.startswith("upi_cfg:"):
        field = data.split(":", 1)[1].strip()
        prompts = {
            "gw_url": ("UPI_SET:gw_url", "Send Gateway URL (e.g. <code>https://sukiuspanelshop.vipsite.in/v1</code>):"),
            "api_key": ("UPI_SET:api_key", "Send API Key (message will be deleted immediately):"),
            "wh_secret": ("UPI_SET:wh_secret", "Send Webhook Secret (message will be deleted immediately):"),
            "expiry": ("UPI_SET:expiry", "Send Expiry in minutes (2 to 60, default 5):"),
            "minmax": ("UPI_SET:minmax", "Send Min and Max amount separated by space (e.g. <code>1 50000</code>):"),
        }
        if field in prompts:
            st_code, prompt_txt = prompts[field]
            admin_states[uid] = st_code
            await safe_update_query_msg(
                f"⚙️ {prompt_txt}",
                InlineKeyboardMarkup([[InlineKeyboardButton("Back", callback_data="upi_cfg:home")]])
            )
        return

    if data.startswith("adm_pay_ok:"):
        order_id = data.split(":", 1)[1].strip()
        order = await asyncio.to_thread(pending_payments_col.find_one, {"_id": order_id})
        if not order:
            await context.bot.send_message(chat_id=ADMIN_ID, text="⚠️ Order not found.")
            return

        await approve_order_and_deliver(context, order, mode="manual")
        latest = await asyncio.to_thread(pending_payments_col.find_one, {"_id": order_id})
        if latest and latest.get("status") == "paid":
            done_text = f"✅ Order <code>{html.escape(order_id)}</code> is approved/processed."
        else:
            done_text = f"⚠️ Order <code>{html.escape(order_id)}</code> could not be approved."
        await safe_update_query_msg(done_text)
        return

    if data.startswith("adm_pay_no:"):
        order_id = data.split(":", 1)[1].strip()
        order = await asyncio.to_thread(pending_payments_col.find_one, {"_id": order_id})
        if order:
            await asyncio.to_thread(pending_payments_col.update_one, {"_id": order_id}, {"$set": {"status": "rejected"}})
            try:
                await context.bot.send_message(
                    chat_id=order["user_id"],
                    text=f"❌ Payment (<code>{html.escape(order_id)}</code>) approve नहीं हो सका। सही payment और 12-अंकों का UTR / Screenshot के साथ दोबारा try करें।",
                    parse_mode="HTML"
                )
            except Exception:
                pass
        rej_text = f"❌ Rejected Order <code>{html.escape(order_id)}</code>."
        await safe_update_query_msg(rej_text)
        return

async def callback_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if query is None:
        return

    try:
        await asyncio.wait_for(query.answer(cache_time=0), timeout=3.0)
    except Exception as exc:
        print(f"Callback acknowledgement warning: {type(exc).__name__}: {exc}")

    try:
        await _callback_handler_impl(update, context)
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        print(f"Callback handler error [{getattr(query, 'data', '')}]: {type(exc).__name__}: {exc}")
        try:
            if query.message:
                await query.message.reply_text(
                    "⚠️ इस बटन को प्रोसेस करते समय समस्या आई। कृपया दोबारा कोशिश करें।"
                )
            else:
                await context.bot.send_message(
                    chat_id=query.from_user.id,
                    text="⚠️ इस बटन को प्रोसेस करते समय समस्या आई। कृपया दोबारा कोशिश करें।"
                )
        except Exception as notify_exc:
            print(f"Callback error notification failed: {notify_exc}")

# ----------------- MESSAGE HANDLER -----------------
async def handle_messages(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    if not msg or not msg.from_user:
        return
    user = msg.from_user
    uid = user.id

    await asyncio.to_thread(
        users_col.update_one,
        {"_id": uid},
        {"$set": {"username": (user.username or "").lower(), "full_name": user.full_name or ""}},
        upsert=True
    )

    raw_text = (msg.text or "").strip()
    has_photo = bool(msg.photo)

    # 0. Admin Instant UPI panel input flow
    if is_admin(uid) and uid in admin_states and raw_text:
        st = admin_states[uid]
        if st.startswith("UPI_SET:"):
            field = st.split(":", 1)[1]
            if field in ("api_key", "wh_secret"):
                try:
                    await msg.delete()
                except Exception:
                    pass
                if not raw_text:
                    admin_states.pop(uid, None)
                    await open_instant_upi_panel(update, context)
                    return
                db_key = "panel.api_key" if field == "api_key" else "panel.webhook_secret"
                await asyncio.to_thread(
                    lambda: upi_settings_col.update_one({"_id": "config"}, {"$set": {db_key: raw_text}}, upsert=True)
                )
                log_admin_change(uid, f"set_{field}", f"masked={mask_secret_10_4(raw_text)}")
                admin_states.pop(uid, None)
                await open_instant_upi_panel(update, context)
                return

            if field == "gw_url":
                if not (raw_text.startswith("https://") or raw_text.startswith("http://")):
                    await msg.reply_text("⚠️ Enter a valid http(s) URL.")
                    return
                await asyncio.to_thread(
                    lambda: upi_settings_col.update_one({"_id": "config"}, {"$set": {"panel.gateway_url": raw_text.rstrip("/")}}, upsert=True)
                )
                log_admin_change(uid, "set_gateway_url", raw_text.rstrip("/"))
                admin_states.pop(uid, None)
                await open_instant_upi_panel(update, context)
                return

            if field == "expiry":
                try:
                    mins = int(raw_text)
                    if mins < 2 or mins > 60:
                        raise ValueError()
                except ValueError:
                    await msg.reply_text("⚠️ Expiry must be an integer between 2 and 60 minutes.")
                    return
                await asyncio.to_thread(
                    lambda: upi_settings_col.update_one({"_id": "config"}, {"$set": {"panel.expiry_minutes": mins}}, upsert=True)
                )
                log_admin_change(uid, "set_expiry_minutes", f"{mins}m")
                admin_states.pop(uid, None)
                await open_instant_upi_panel(update, context)
                return

            if field == "minmax":
                parts = raw_text.split()
                if len(parts) != 2:
                    await msg.reply_text("⚠️ Send two numbers: e.g. <code>1 50000</code>", parse_mode="HTML")
                    return
                try:
                    mn, mx = float(parts[0]), float(parts[1])
                    if mn <= 0 or mx < mn:
                        raise ValueError()
                except ValueError:
                    await msg.reply_text("⚠️ Invalid min/max amounts.")
                    return
                await asyncio.to_thread(
                    lambda: upi_settings_col.update_one({"_id": "config"}, {"$set": {"panel.min_amount": mn, "panel.max_amount": mx}}, upsert=True)
                )
                log_admin_change(uid, "set_minmax", f"{mn}..{mx}")
                admin_states.pop(uid, None)
                await open_instant_upi_panel(update, context)
                return

        if st.startswith("UPI_SET_TEXT:"):
            t_key = st.split(":", 1)[1]
            await asyncio.to_thread(
                lambda: upi_settings_col.update_one({"_id": "config"}, {"$set": {f"texts.{t_key}": raw_text}}, upsert=True)
            )
            log_admin_change(uid, "set_upi_text", t_key)
            admin_states.pop(uid, None)
            await open_instant_upi_panel(update, context)
            return

    # 1. Admin single-file or batch creation takes priority
    if is_admin(uid):
        if admin_states.get(uid) == "WAITING_FOR_SINGLE_FILE":
            unique_id = str(uuid.uuid4())[:8]
            item_type, file_id = "text", None
            if msg.document: item_type, file_id = "document", msg.document.file_id
            elif msg.video: item_type, file_id = "video", msg.video.file_id
            elif msg.photo: item_type, file_id = "photo", msg.photo[-1].file_id
            elif msg.text: item_type = "text"

            title = clean_label(msg.caption or msg.text or (msg.document.file_name if msg.document else "") or "", unique_id, 50)
            await asyncio.to_thread(
                files_col.insert_one,
                {
                    "_id": unique_id,
                    "title": title,
                    "price": None,
                    "access_mode": "default",
                    "item_type": item_type,
                    "file_id": file_id,
                    "caption": msg.caption or "",
                    "text": msg.text or ""
                }
            )
            del admin_states[uid]
            await msg.reply_text(
                f"✅ <b>Single Link Created:</b> {html.escape(title)}\n\n<code>https://t.me/{BOT_USERNAME}?start={unique_id}</code>\n"
                f"💡 Price: <code>/setprice {unique_id} 15</code> | Mode: <code>/setmode {unique_id} paid</code> या <code>ads</code>",
                parse_mode="HTML"
            )
            return

        if uid in batch_sessions:
            unique_id = str(uuid.uuid4())[:8]
            item_type, file_id = "text", None
            if msg.document: item_type, file_id = "document", msg.document.file_id
            elif msg.video: item_type, file_id = "video", msg.video.file_id
            elif msg.photo: item_type, file_id = "photo", msg.photo[-1].file_id
            elif msg.text: item_type = "text"

            title = clean_label(msg.caption or msg.text or (msg.document.file_name if msg.document else "") or "", unique_id, 50)
            await asyncio.to_thread(
                files_col.insert_one,
                {
                    "_id": unique_id,
                    "title": title,
                    "price": None,
                    "access_mode": "default",
                    "item_type": item_type,
                    "file_id": file_id,
                    "caption": msg.caption or "",
                    "text": msg.text or ""
                }
            )
            batch_sessions[uid].append(unique_id)
            await msg.reply_text(f"➕ Item #{len(batch_sessions[uid])} ({html.escape(title)}) added to Batch.", parse_mode="HTML")
            return

    # 2. User TXN ID / Screenshot payment proof flow (manual mode)
    order_id = user_txn_states.get(uid)
    order = None
    if order_id:
        order = await asyncio.to_thread(pending_payments_col.find_one, {"_id": order_id})

    if not order and (raw_text or has_photo):
        latest_orders = await asyncio.to_thread(
            lambda: list(
                pending_payments_col.find(
                    {"user_id": uid, "status": {"$in": ["pending", "txn_submitted"]}}
                ).sort("created_at", -1).limit(1)
            )
        )
        if latest_orders:
            order = latest_orders[0]
            order_id = order["_id"]

    if order and (raw_text or has_photo):
        if has_photo:
            txn_display = (msg.caption or "").strip() or "Payment Screenshot"
        else:
            is_valid, err_or_utr = await asyncio.to_thread(validate_utr_text, raw_text)
            if not is_valid:
                await msg.reply_text(err_or_utr, parse_mode="HTML")
                return
            txn_display = err_or_utr

        user_txn_states.pop(uid, None)
        user_tag = format_user_tag(user)
        uname_clean = (user.username or "").strip()
        username_line = f"@{html.escape(uname_clean)}" if uname_clean else "Not set"

        await asyncio.to_thread(
            pending_payments_col.update_one,
            {"_id": order_id},
            {
                "$set": {
                    "txn_id": txn_display,
                    "user_tag": user_tag,
                    "username": uname_clean.lower(),
                    "status": "txn_submitted",
                    "submitted_at": time.time()
                }
            }
        )

        title, _ = await asyncio.to_thread(get_item_title_and_price, order["item_id"], order["item_type"])
        admin_kb = InlineKeyboardMarkup([
            [
                InlineKeyboardButton("✅ Approve", callback_data=f"adm_pay_ok:{order_id}"),
                InlineKeyboardButton("❌ Reject", callback_data=f"adm_pay_no:{order_id}")
            ]
        ])

        admin_text = (
            f"🧾 <b>New Payment Verification Request</b>\n"
            f"━━━━━━━━━━━━━━━━━━\n"
            f"👤 <b>Name:</b> {html.escape(user.full_name or 'Unknown')}\n"
            f"🔗 <b>Username:</b> {username_line}\n"
            f"🆔 <b>User ID:</b> <code>{uid}</code>\n"
            f"🎬 <b>Item:</b> {html.escape(title)}\n"
            f"💰 <b>Amount:</b> ₹{order['amount']}\n"
            f"📦 <b>Order ID:</b> <code>{html.escape(order_id)}</code>\n"
            f"🔢 <b>TXN ID / Proof:</b> <code>{html.escape(txn_display)}</code>\n"
            f"⚡ <b>Quick Allow:</b> <code>/allow {txn_display}</code>"
        )

        try:
            if has_photo:
                await context.bot.send_photo(
                    chat_id=ADMIN_ID,
                    photo=msg.photo[-1].file_id,
                    caption=admin_text,
                    reply_markup=admin_kb,
                    parse_mode="HTML"
                )
            else:
                await context.bot.send_message(
                    chat_id=ADMIN_ID,
                    text=admin_text,
                    reply_markup=admin_kb,
                    parse_mode="HTML"
                )
        except Exception as e:
            print(f"Failed to send payment request to admin: {e}")

        await msg.reply_text(
            f"⏳ <b>Payment Proof Submitted!</b>\n\n"
            f"Details: <code>{html.escape(txn_display)}</code>\n"
            f"आपकी payment details admin को भेज दी गई हैं। Approve होते ही file मिल जाएगी।",
            parse_mode="HTML"
        )
        return

    # 3. User UTR / Screenshot submitted for an open Instant UPI order
    if raw_text or has_photo:
        latest_upi_orders = await asyncio.to_thread(
            lambda: list(
                upi_orders_col.find({"user_id": uid, "status": "pending"})
                .sort("created_at", -1)
                .limit(1)
            )
        )
        if latest_upi_orders:
            upi_ord = latest_upi_orders[0]
            local_id = upi_ord["_id"]

            if has_photo:
                utr_display = (msg.caption or "").strip() or "Payment Screenshot"
            else:
                is_valid, err_or_utr = await asyncio.to_thread(validate_utr_text, raw_text)
                if not is_valid:
                    await msg.reply_text(err_or_utr, parse_mode="HTML")
                    return
                utr_display = err_or_utr

            user_tag = format_user_tag(user)
            uname_clean = (user.username or "").strip()
            username_line = f"@{html.escape(uname_clean)}" if uname_clean else "Not set"
            amt_val = upi_ord.get("exact_amount") or upi_ord.get("amount_asked") or 0
            item_title = upi_ord.get("item_title") or upi_ord.get("item_id") or "Item"

            await asyncio.to_thread(
                lambda: upi_orders_col.update_one(
                    {"_id": local_id},
                    {
                        "$set": {
                            "utr": utr_display,
                            "user_tag": user_tag,
                            "utr_submitted_at": time.time(),
                        }
                    }
                )
            )

            admin_upi_kb = InlineKeyboardMarkup([
                [
                    InlineKeyboardButton("✅ Approve & Send", callback_data=f"adm_upi_ok:{local_id}"),
                    InlineKeyboardButton("❌ Reject", callback_data=f"adm_upi_no:{local_id}"),
                ]
            ])
            admin_upi_text = (
                f"🧾 <b>Instant UPI UTR / Proof Submitted</b>\n"
                f"{hr_line()}\n"
                f"👤 <b>Name:</b> {html.escape(user.full_name or 'Unknown')}\n"
                f"🔗 <b>Username:</b> {username_line}\n"
                f"🆔 <b>User ID:</b> <code>{uid}</code>\n"
                f"🎬 <b>Item:</b> {html.escape(item_title)}\n"
                f"💰 <b>Amount:</b> <code>{fmt_money(amt_val)}</code>\n"
                f"📦 <b>Order ID:</b> <code>{html.escape(local_id)}</code>\n"
                f"🔢 <b>UTR / Proof:</b> <code>{html.escape(utr_display)}</code>\n"
                f"⚡ <b>Quick Allow:</b> <code>/allow {html.escape(utr_display)}</code>"
            )

            try:
                if has_photo:
                    await context.bot.send_photo(
                        chat_id=ADMIN_ID,
                        photo=msg.photo[-1].file_id,
                        caption=admin_upi_text,
                        reply_markup=admin_upi_kb,
                        parse_mode="HTML"
                    )
                else:
                    await context.bot.send_message(
                        chat_id=ADMIN_ID,
                        text=admin_upi_text,
                        reply_markup=admin_upi_kb,
                        parse_mode="HTML"
                    )
            except Exception as e:
                print(f"Failed to send Instant UPI UTR to admin: {e}")

            await msg.reply_text(
                f"⏳ <b>Payment Details Sent to Admin!</b>\n\n"
                f"UTR / Details: <code>{html.escape(utr_display)}</code>\n"
                f"आपकी डिटेल्स एडमिन को भेज दी गई हैं। वेरिफाई/अप्रूव होते ही फ़ाइल मिल जाएगी।",
                parse_mode="HTML"
            )
            return

# ----------------- ADMIN COMMANDS (STRICTLY ADMIN_ID ONLY) -----------------
async def reset_access_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return
    if len(context.args) < 2:
        await update.message.reply_text(
            "⚠️ Use: <code>/resetaccess &lt;user_id&gt; &lt;item_id|all&gt;</code>",
            parse_mode="HTML"
        )
        return
    try:
        target_uid = int(context.args[0].strip())
    except ValueError:
        await update.message.reply_text("⚠️ Invalid user_id.")
        return
    target_item = context.args[1].strip()
    if target_item.lower() == "all":
        res = await asyncio.to_thread(paid_access_col.delete_many, {"user_id": target_uid})
        await asyncio.to_thread(upi_orders_col.delete_many, {"user_id": target_uid})
        await update.message.reply_text(
            f"✅ Cleared <b>{res.deleted_count}</b> paid access record(s) for user <code>{target_uid}</code>.",
            parse_mode="HTML"
        )
    else:
        res = await asyncio.to_thread(paid_access_col.delete_many, {"user_id": target_uid, "item_id": target_item})
        await asyncio.to_thread(upi_orders_col.delete_many, {"user_id": target_uid, "item_id": target_item})
        await update.message.reply_text(
            f"✅ Cleared <b>{res.deleted_count}</b> paid access record(s) for user <code>{target_uid}</code> on item <code>{html.escape(target_item)}</code>.",
            parse_mode="HTML"
        )

async def instant_upi_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return
    await open_instant_upi_panel(update, context)

async def set_default_price_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return
    if not context.args:
        await update.message.reply_text(
            "⚠️ Use: <code>/setdefaultprice &lt;rupees&gt;</code> या <code>/setdefaultprice off</code>",
            parse_mode="HTML"
        )
        return
    raw = context.args[0].strip().lower()
    if raw in ("off", "none", "0"):
        await asyncio.to_thread(
            lambda: upi_settings_col.update_one({"_id": "config"}, {"$set": {"panel.default_price": None}}, upsert=True)
        )
        log_admin_change(update.effective_user.id, "set_default_price", "off")
        await update.message.reply_text("✅ Default price cleared (only per-item <code>/setprice</code> applies).", parse_mode="HTML")
        return
    try:
        val = float(raw)
        if val <= 0:
            raise ValueError()
    except ValueError:
        await update.message.reply_text("⚠️ Enter a valid positive price or <code>off</code>.", parse_mode="HTML")
        return
    await asyncio.to_thread(
        lambda: upi_settings_col.update_one({"_id": "config"}, {"$set": {"panel.default_price": val}}, upsert=True)
    )
    log_admin_change(update.effective_user.id, "set_default_price", str(val))
    await update.message.reply_text(f"✅ Default fallback price set to <code>{fmt_money(val)}</code>.", parse_mode="HTML")

async def set_mode_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return
    if len(context.args) < 2 or context.args[1].lower() not in ["ads", "paid", "default"]:
        await update.message.reply_text(
            "⚠️ Use: <code>/setmode &lt;file_or_batch_id&gt; ads|paid|default</code>",
            parse_mode="HTML"
        )
        return
    item_id = context.args[0].strip()
    mode_val = context.args[1].lower()
    r1 = await asyncio.to_thread(files_col.update_one, {"_id": item_id}, {"$set": {"access_mode": mode_val}})
    r2 = await asyncio.to_thread(batch_col.update_one, {"_id": item_id}, {"$set": {"access_mode": mode_val}})
    if r1.matched_count or r2.matched_count:
        await update.message.reply_text(
            f"✅ <code>{html.escape(item_id)}</code> का mode <b>{mode_val.upper()}</b> set कर दिया गया है।",
            parse_mode="HTML"
        )
    else:
        await update.message.reply_text(f"⚠️ ID <code>{html.escape(item_id)}</code> नहीं मिली।", parse_mode="HTML")

async def allow_user_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return
    if not context.args:
        await update.message.reply_text(
            "⚠️ Use: <code>/allow @username</code> या <code>/allow &lt;txn_id&gt;</code> या <code>/allow &lt;user_id&gt;</code>",
            parse_mode="HTML"
        )
        return

    raw_key = " ".join(context.args).strip()
    target_order = None
    is_instant_upi_order = False

    if raw_key.startswith("@"):
        uname = raw_key[1:].strip().lower()
        found = await asyncio.to_thread(
            lambda: list(
                pending_payments_col.find(
                    {"username": uname, "status": {"$in": ["pending", "txn_submitted"]}}
                ).sort("created_at", -1).limit(1)
            )
        )
        if found:
            target_order = found[0]
        else:
            udoc = await asyncio.to_thread(users_col.find_one, {"username": uname})
            if udoc:
                found_u = await asyncio.to_thread(
                    lambda: list(
                        pending_payments_col.find({"user_id": int(udoc["_id"])}).sort("created_at", -1).limit(1)
                    )
                )
                if found_u:
                    target_order = found_u[0]
    elif raw_key.isdigit():
        target_uid = int(raw_key)
        found = await asyncio.to_thread(
            lambda: list(
                pending_payments_col.find(
                    {"user_id": target_uid, "status": {"$in": ["pending", "txn_submitted"]}}
                ).sort("created_at", -1).limit(1)
            )
        )
        if not found:
            found = await asyncio.to_thread(
                lambda: list(pending_payments_col.find({"user_id": target_uid}).sort("created_at", -1).limit(1))
            )
        if found:
            target_order = found[0]
        else:
            upi_found = await asyncio.to_thread(
                lambda: list(
                    upi_orders_col.find({"$or": [{"user_id": target_uid}, {"utr": raw_key}]})
                    .sort("created_at", -1).limit(1)
                )
            )
            if upi_found:
                target_order = upi_found[0]
                is_instant_upi_order = True
    else:
        target_order = await asyncio.to_thread(
            pending_payments_col.find_one,
            {"txn_id": {"$regex": f"^{re.escape(raw_key)}$", "$options": "i"}}
        )
        if not target_order:
            target_order = await asyncio.to_thread(
                upi_orders_col.find_one,
                {"utr": {"$regex": f"^{re.escape(raw_key)}$", "$options": "i"}}
            )
            if target_order:
                is_instant_upi_order = True

    if not target_order:
        await update.message.reply_text(
            f"⚠️ <code>{html.escape(raw_key)}</code> के लिए कोई order/user नहीं मिला।",
            parse_mode="HTML"
        )
        return

    if is_instant_upi_order:
        await finalize_upi_order_paid(context, target_order, {"utr": target_order.get("utr") or raw_key})
        await update.message.reply_text(
            f"✅ Instant UPI Order <code>{html.escape(target_order['_id'])}</code> (User <code>{target_order['user_id']}</code>) approve &amp; process कर दिया गया है।",
            parse_mode="HTML"
        )
        return

    await approve_order_and_deliver(context, target_order, mode="manual_allow")
    await update.message.reply_text(
        f"✅ User <code>{target_order['user_id']}</code> को Order <code>{html.escape(target_order['_id'])}</code> के लिए allow/process कर दिया गया है।",
        parse_mode="HTML"
    )

async def toggle_earn_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return
    new_val = not get_earn_enabled()
    await asyncio.to_thread(
        lambda: settings_col.update_one({"_id": "earn_enabled"}, {"$set": {"status": new_val}}, upsert=True)
    )
    await update.message.reply_text(
        f"💰 Passive Income / Earn Box is now <b>{'ENABLED 🟢' if new_val else 'DISABLED 🔴'}</b>",
        parse_mode="HTML"
    )

async def admin_panel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return
    text = (
        f"🛠 <b>Admin Commands Guide:</b>\n\n"
        f"/instantupi - Open Settings &gt; Instant UPI panel\n"
        f"/allow &lt;@username | txn_id | user_id&gt; - Allow user &amp; send file\n"
        f"/resetaccess &lt;user_id&gt; &lt;item_id|all&gt; - Reset paid test access\n"
        f"/stats - Total users, files &amp; batches\n"
        f"/genlink - Reply to file/message to get single link\n"
        f"/batch - Start/finish multi-file batch link\n"
        f"/setprice &lt;id&gt; &lt;rupees&gt; - Set price per item\n"
        f"/setposter &lt;id&gt; - Reply to photo/video to set purchase preview\n"
        f"/setdefaultprice &lt;rupees|off&gt; - Optional fallback price\n"
        f"/setmode &lt;id&gt; ads|paid|default - Per-link mode\n"
        f"/togglepay - ON/OFF Paid mode (<code>{get_pay_enabled()}</code>)\n"
        f"/setpaymode manual|gateway - Switch mode (<code>{html.escape(get_pay_mode())}</code>)\n"
        f"/setupi &lt;upi_id&gt; - Set UPI ID (<code>{html.escape(get_upi_id())}</code>)\n"
        f"/setqr - Reply to QR photo to save QR\n"
        f"/togglead - ON/OFF Ad mode (<code>{get_ad_status()}</code>)\n"
        f"/toggleearn - ON/OFF Earn box (<code>{get_earn_enabled()}</code>)\n"
        f"/setearnlink &lt;url&gt; - Set earning link\n"
        f"/sendad, /stopbroadcast, /deletebroadcast\n"
        f"/addchannel, /delchannel, /channels"
    )
    await update.message.reply_text(text, parse_mode="HTML")

async def set_qr_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return
    reply = update.message.reply_to_message
    if not reply or not reply.photo:
        await update.message.reply_text("⚠️ किसी QR कोड की photo पर reply करके /setqr लिखें।")
        return
    qr_file_id = reply.photo[-1].file_id
    await asyncio.to_thread(
        lambda: settings_col.update_one({"_id": "qr_photo"}, {"$set": {"file_id": qr_file_id}}, upsert=True)
    )
    await update.message.reply_text("✅ <b>QR Code Image Saved!</b> अब manual payment में यह bot के अंदर ही दिखेगी।", parse_mode="HTML")

async def set_poster_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return
    reply = update.message.reply_to_message
    if not reply or not (reply.photo or reply.video):
        await update.message.reply_text(
            "⚠️ किसी photo/video पर reply करके /setposter <item_id> लिखें।",
            parse_mode="HTML"
        )
        return
    if not context.args:
        await update.message.reply_text("Use: /setposter <item_id>")
        return
    item_id = context.args[0].strip()
    if reply.video:
        poster_id, poster_type = reply.video.file_id, "video"
    else:
        poster_id, poster_type = reply.photo[-1].file_id, "photo"
    r1 = await asyncio.to_thread(
        files_col.update_one,
        {"_id": item_id},
        {"$set": {"poster_file_id": poster_id, "poster_type": poster_type}}
    )
    r2 = await asyncio.to_thread(
        batch_col.update_one,
        {"_id": item_id},
        {"$set": {"poster_file_id": poster_id, "poster_type": poster_type}}
    )
    if r1.matched_count or r2.matched_count:
        await update.message.reply_text("✅ Preview poster/video saved. It will show before the purchase prompt.")
    else:
        await update.message.reply_text("❌ File/batch ID not found.")

async def set_price_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return
    if len(context.args) < 2:
        await update.message.reply_text("⚠️ Use: /setprice &lt;file_or_batch_id&gt; &lt;amount&gt;", parse_mode="HTML")
        return
    item_id = context.args[0].strip()
    try:
        amount = float(context.args[1].strip())
        if amount <= 0:
            raise ValueError()
        if amount.is_integer():
            amount = int(amount)
    except ValueError:
        await update.message.reply_text("⚠️ कृपया सही positive number में price डालें।")
        return

    r1 = await asyncio.to_thread(files_col.update_one, {"_id": item_id}, {"$set": {"price": amount}})
    r2 = await asyncio.to_thread(batch_col.update_one, {"_id": item_id}, {"$set": {"price": amount}})
    if r1.matched_count or r2.matched_count:
        await update.message.reply_text(f"✅ <code>{html.escape(item_id)}</code> का price <b>₹{amount}</b> set कर दिया गया है।", parse_mode="HTML")
    else:
        await update.message.reply_text(f"⚠️ ID <code>{html.escape(item_id)}</code> नहीं मिली।", parse_mode="HTML")

async def toggle_pay_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return
    new_val = not get_pay_enabled()
    await asyncio.to_thread(
        lambda: settings_col.update_one({"_id": "pay_enabled"}, {"$set": {"status": new_val}}, upsert=True)
    )
    await update.message.reply_text(f"💳 Payment Mode is now <b>{'ENABLED 🟢' if new_val else 'DISABLED 🔴'}</b>", parse_mode="HTML")

async def set_pay_mode_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return
    if not context.args or context.args[0].lower() not in ["manual", "gateway"]:
        await update.message.reply_text("⚠️ Use: /setpaymode manual या /setpaymode gateway")
        return
    mode = context.args[0].lower()
    await asyncio.to_thread(
        lambda: settings_col.update_one({"_id": "pay_mode"}, {"$set": {"mode": mode}}, upsert=True)
    )
    await update.message.reply_text(f"⚙️ Payment verification mode set to <code>{html.escape(mode)}</code>.", parse_mode="HTML")

async def set_upi_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return
    if not context.args:
        await update.message.reply_text(f"⚠️ Use: /setupi &lt;your_upi_id&gt;\nCurrent: <code>{html.escape(get_upi_id())}</code>", parse_mode="HTML")
        return
    upi = context.args[0].strip()
    await asyncio.to_thread(
        lambda: settings_col.update_one({"_id": "upi_id"}, {"$set": {"upi": upi}}, upsert=True)
    )
    await update.message.reply_text(f"✅ Personal UPI ID updated to <code>{html.escape(upi)}</code>.", parse_mode="HTML")

async def set_earn_link(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return
    if not context.args:
        await update.message.reply_text(f"⚠️ Use: /setearnlink &lt;URL&gt;\nCurrent: <code>{html.escape(get_current_earn_link())}</code>", parse_mode="HTML")
        return
    new_link = context.args[0].strip()
    await asyncio.to_thread(
        lambda: settings_col.update_one({"_id": "earn_link"}, {"$set": {"link": new_link}}, upsert=True)
    )
    await update.message.reply_text(f"✅ Earning Link Updated: <code>{html.escape(new_link)}</code>", parse_mode="HTML")

async def toggle_ad(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return
    new_status = not get_ad_status()
    await asyncio.to_thread(
        lambda: settings_col.update_one({"_id": "ad_status"}, {"$set": {"status": new_status}}, upsert=True)
    )
    await update.message.reply_text(f"⚙️ Ads Mode is now <b>{'ENABLED 🟢' if new_status else 'DISABLED 🔴'}</b>", parse_mode="HTML")

async def genlink(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return
    msg = update.message.reply_to_message
    if msg:
        unique_id = str(uuid.uuid4())[:8]
        item_type, file_id = "text", None
        if msg.document: item_type, file_id = "document", msg.document.file_id
        elif msg.video: item_type, file_id = "video", msg.video.file_id
        elif msg.photo: item_type, file_id = "photo", msg.photo[-1].file_id
        elif msg.text: item_type = "text"

        title = clean_label(msg.caption or msg.text or (msg.document.file_name if msg.document else "") or "", unique_id, 50)
        await asyncio.to_thread(
            files_col.insert_one,
            {
                "_id": unique_id,
                "title": title,
                "price": None,
                "access_mode": "default",
                "item_type": item_type,
                "file_id": file_id,
                "caption": msg.caption or "",
                "text": msg.text or ""
            }
        )
        await update.message.reply_text(
            f"✅ <b>Single Link Created:</b> {html.escape(title)}\n\n<code>https://t.me/{BOT_USERNAME}?start={unique_id}</code>\n"
            f"💡 Price: <code>/setprice {unique_id} 15</code> | Mode: <code>/setmode {unique_id} paid</code> या <code>ads</code>",
            parse_mode="HTML"
        )
        return
    batch_sessions.pop(update.effective_user.id, None)
    admin_states[update.effective_user.id] = "WAITING_FOR_SINGLE_FILE"
    await update.message.reply_text("📥 <b>Send or forward the media/text now...</b>", parse_mode="HTML")

async def batch_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return
    admin_id = update.effective_user.id
    if admin_id in batch_sessions:
        files = batch_sessions[admin_id]
        if not files:
            del batch_sessions[admin_id]
            await update.message.reply_text("❌ Batch cancelled.")
            return
        batch_id = str(uuid.uuid4())[:8]
        await asyncio.to_thread(
            batch_col.insert_one,
            {"_id": batch_id, "title": f"Batch ({len(files)} items)", "price": None, "access_mode": "default", "files": files}
        )
        del batch_sessions[admin_id]
        await update.message.reply_text(
            f"🎉 <b>Batch Created ({len(files)} items)!</b>\n\n<code>https://t.me/{BOT_USERNAME}?start={batch_id}</code>\n"
            f"💡 Price: <code>/setprice {batch_id} 20</code> | Mode: <code>/setmode {batch_id} paid</code> या <code>ads</code>",
            parse_mode="HTML"
        )
    else:
        if admin_states.get(admin_id) == "WAITING_FOR_SINGLE_FILE":
            admin_states.pop(admin_id, None)
        batch_sessions[admin_id] = []
        await update.message.reply_text("📦 <b>Batch Mode Started!</b> Send files, then type /batch again to finish.", parse_mode="HTML")

async def send_ad(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return
    msg = update.message.reply_to_message
    if not msg:
        await update.message.reply_text("⚠️ Reply to a message to broadcast!")
        return

    broadcast_control["is_running"] = True
    users = await asyncio.to_thread(lambda: list(users_col.find()))
    total = len(users)
    success, failed = 0, 0
    broadcast_id = str(int(time.time()))
    sent_details = []

    status_msg = await update.message.reply_text(f"🚀 Broadcast started to {total} users...")

    for u in users:
        if not broadcast_control["is_running"]:
            await update.message.reply_text("🛑 Broadcast stopped manually.")
            break
        u_id = u["_id"]
        try:
            sent = await msg.copy(chat_id=u_id)
            sent_details.append({"user_id": u_id, "message_id": sent.message_id})
            success += 1
        except Exception:
            failed += 1
        await asyncio.sleep(0.05)

    if sent_details:
        await asyncio.to_thread(
            broadcast_history_col.insert_one,
            {"_id": broadcast_id, "sent_details": sent_details}
        )

    broadcast_control["is_running"] = False
    await status_msg.edit_text(f"✅ <b>Broadcast Completed!</b>\n🎯 Success: {success}\n❌ Failed: {failed}", parse_mode="HTML")

async def stop_broadcast(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return
    if broadcast_control["is_running"]:
        broadcast_control["is_running"] = False
        await update.message.reply_text("🛑 Broadcast stop signal sent.")
    else:
        await update.message.reply_text("⚠️ No broadcast is currently running.")

async def delete_broadcast(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return
    histories = await asyncio.to_thread(lambda: list(broadcast_history_col.find()))
    if not histories:
        await update.message.reply_text("📭 No broadcast history found.")
        return

    status_msg = await update.message.reply_text("🗑️ Deleting broadcasted messages...")
    deleted_total = 0

    for h in histories:
        for item in h.get("sent_details", []):
            try:
                await context.bot.delete_message(chat_id=item["user_id"], message_id=item["message_id"])
                deleted_total += 1
            except Exception:
                pass
        await asyncio.to_thread(broadcast_history_col.delete_one, {"_id": h["_id"]})

    await status_msg.edit_text(f"✅ <b>Broadcast Deletion Completed!</b>\nDeleted {deleted_total} messages.", parse_mode="HTML")

async def stats_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return
    u_cnt, f_cnt, b_cnt, p_cnt, upi_cnt = await asyncio.gather(
        asyncio.to_thread(users_col.count_documents, {}),
        asyncio.to_thread(files_col.count_documents, {}),
        asyncio.to_thread(batch_col.count_documents, {}),
        asyncio.to_thread(paid_access_col.count_documents, {}),
        asyncio.to_thread(upi_orders_col.count_documents, {"status": "paid"})
    )
    await update.message.reply_text(
        f"📊 <b>Stats:</b>\n👥 Users: {u_cnt}\n📁 Files: {f_cnt}\n📦 Batches: {b_cnt}\n💳 Paid Accesses: {p_cnt}\n⚡ Instant UPI Paid: {upi_cnt}",
        parse_mode="HTML"
    )

async def add_channel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return
    if not context.args:
        await update.message.reply_text("⚠️ Use: /addchannel @channel")
        return
    raw = context.args[0].strip()
    target = "@" + raw.split("t.me/")[-1].replace("+", "").replace("/", "") if "t.me/" in raw else (int(raw) if raw.replace("-", "").isdigit() else raw)
    try:
        chat = await context.bot.get_chat(target)
        await asyncio.to_thread(
            lambda: channels_col.update_one(
                {"_id": chat.id},
                {"$set": {"link": chat.invite_link or f"https://t.me/{chat.username}", "title": chat.title}},
                upsert=True
            )
        )
        await update.message.reply_text(f"✅ Channel <b>{html.escape(chat.title)}</b> added successfully!", parse_mode="HTML")
    except Exception as e:
        await update.message.reply_text(f"❌ Error: {html.escape(str(e))}", parse_mode="HTML")

async def del_channel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return
    if not context.args:
        await update.message.reply_text("⚠️ Use: /delchannel @channel or Channel ID")
        return
    raw_input = context.args[0].strip()
    if raw_input.replace("-", "").isdigit():
        res = await asyncio.to_thread(channels_col.delete_one, {"_id": int(raw_input)})
    else:
        target = "@" + raw_input.split("t.me/")[-1].replace("+", "").replace("/", "").replace("@", "")
        try:
            chat = await context.bot.get_chat(target)
            res = await asyncio.to_thread(channels_col.delete_one, {"_id": chat.id})
        except Exception:
            res = await asyncio.to_thread(channels_col.delete_one, {"_id": target})

    if res.deleted_count > 0:
        await update.message.reply_text(f"✅ Channel <code>{html.escape(raw_input)}</code> removed!", parse_mode="HTML")
    else:
        await update.message.reply_text(f"⚠️ Channel <code>{html.escape(raw_input)}</code> not found.", parse_mode="HTML")

async def list_channels(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return
    chs = await asyncio.to_thread(lambda: list(channels_col.find()))
    if not chs:
        await update.message.reply_text("📑 No force-sub channels found.")
        return
    text = "📢 <b>Active Force-Sub Channels:</b>\n" + "\n".join([f"• {html.escape(str(c.get('title')))} (<code>{c['_id']}</code>)" for c in chs])
    await update.message.reply_text(text, parse_mode="HTML")

async def error_handler(update: object, context: ContextTypes.DEFAULT_TYPE):
    print(f"Bot Exception: {context.error}")

# ----------------- MAIN -----------------
def main():
    async def maintenance_loop(application):
        last_cleanup = 0.0
        while True:
            try:
                await poll_open_upi_orders(application)
                if time.time() - last_cleanup >= 43200:
                    await cleanup_old_records(application)
                    last_cleanup = time.time()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                print(f"Maintenance loop error: {exc}")
            await asyncio.sleep(8)

    async def post_init(application):
        global BOT_APP, BOT_LOOP
        BOT_APP = application
        BOT_LOOP = asyncio.get_running_loop()
        application.bot_data["maintenance_task"] = application.create_task(
            maintenance_loop(application), name="payment-poll-and-cleanup"
        )

    async def post_shutdown(application):
        global BOT_APP, BOT_LOOP
        BOT_APP = None
        BOT_LOOP = None
        task = application.bot_data.get("maintenance_task")
        if task:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    app = (
        ApplicationBuilder()
        .token(TOKEN)
        .concurrent_updates(8)
        .connection_pool_size(32)
        .pool_timeout(10)
        .post_init(post_init)
        .post_shutdown(post_shutdown)
        .build()
    )

    # User commands
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("myfiles", my_files_command))

    # Admin-only commands
    app.add_handler(CommandHandler("admin", admin_panel))
    app.add_handler(CommandHandler("instantupi", instant_upi_cmd))
    app.add_handler(CommandHandler("resetaccess", reset_access_cmd))
    app.add_handler(CommandHandler("setdefaultprice", set_default_price_cmd))
    app.add_handler(CommandHandler("allow", allow_user_cmd))
    app.add_handler(CommandHandler("toggleearn", toggle_earn_cmd))
    app.add_handler(CommandHandler("togglead", toggle_ad))
    app.add_handler(CommandHandler("togglepay", toggle_pay_cmd))
    app.add_handler(CommandHandler("setpaymode", set_pay_mode_cmd))
    app.add_handler(CommandHandler("setmode", set_mode_cmd))
    app.add_handler(CommandHandler("setupi", set_upi_cmd))
    app.add_handler(CommandHandler("setqr", set_qr_cmd))
    app.add_handler(CommandHandler("setprice", set_price_cmd))
    app.add_handler(CommandHandler("setposter", set_poster_cmd))
    app.add_handler(CommandHandler("genlink", genlink))
    app.add_handler(CommandHandler("batch", batch_command))
    app.add_handler(CommandHandler("sendad", send_ad))
    app.add_handler(CommandHandler("stopbroadcast", stop_broadcast))
    app.add_handler(CommandHandler("deletebroadcast", delete_broadcast))
    app.add_handler(CommandHandler("addchannel", add_channel))
    app.add_handler(CommandHandler("delchannel", del_channel))
    app.add_handler(CommandHandler("channels", list_channels))
    app.add_handler(CommandHandler("stats", stats_command))
    app.add_handler(CommandHandler("setearnlink", set_earn_link))

    app.add_handler(CallbackQueryHandler(callback_handler))
    app.add_handler(MessageHandler(filters.ALL & (~filters.COMMAND), handle_messages))
    app.add_error_handler(error_handler)

    print("Bot started successfully. Health endpoint is active on PORT.")
    app.run_polling(drop_pending_updates=True)

if __name__ == "__main__":
    main()
