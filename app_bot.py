import os
import io
import hmac
import hashlib
import base64
import time
import html
import asyncio
import threading
import uuid
import json
import certifi
import pymongo
import dns.resolver
import qrcode
import requests
from datetime import timezone, timedelta
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup, BotCommand
from telegram.ext import (
    ApplicationBuilder, CommandHandler, CallbackQueryHandler, MessageHandler, ContextTypes, filters
)

# ----------------- SERVER KEEP-ALIVE & WEBHOOK -----------------
BOT_APP = None
BOT_LOOP = None
SERVER_STARTED_AT = time.time()


class SimpleHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path in ("/", "/health"):
            ready = BOT_APP is not None and BOT_LOOP is not None and BOT_LOOP.is_running()
            body = json.dumps({
                "status": "ok",
                "bot_ready": ready,
                "uptime_sec": int(time.time() - SERVER_STARTED_AT),
            }).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_response(404)
        self.end_headers()

    def do_POST(self):
        if self.path.split("?", 1)[0] != "/webhook/upi":
            self.send_response(404)
            self.end_headers()
            return
        if BOT_APP is None or BOT_LOOP is None or not BOT_LOOP.is_running():
            self.send_response(503)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(b"Bot is starting up, please retry")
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
                BOT_LOOP,
            )
            ok, reason = future.result(timeout=10)
            self.send_response(200 if ok else 401)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(b"OK" if ok else str(reason).encode("utf-8")[:300])
        except Exception as exc:
            self.send_response(400)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(str(exc).encode("utf-8")[:300])

    def log_message(self, format, *args):
        return


def run_web_server():
    port = int(os.environ.get("PORT", 10000))
    while True:
        try:
            server = ThreadingHTTPServer(("0.0.0.0", port), SimpleHandler)
            server.serve_forever()
        except Exception as exc:
            print(f"HTTP server error, restarting socket: {exc}")
            time.sleep(2)


def _get_self_ping_url() -> str:
    url = (os.environ.get("SELF_PING_URL") or os.environ.get("RENDER_EXTERNAL_URL") or "").strip()
    if url:
        return url.rstrip("/") + "/health"
    port = int(os.environ.get("PORT", 10000))
    return f"http://127.0.0.1:{port}/health"


def run_keepalive_pinger():
    interval = int(os.environ.get("PING_INTERVAL_SEC", "240"))
    interval = max(60, min(interval, 600))
    time.sleep(10)
    while True:
        try:
            ping_url = _get_self_ping_url()
            requests.get(ping_url, timeout=8)
        except Exception:
            pass
        time.sleep(interval)


threading.Thread(target=run_web_server, daemon=True, name="web-server-thread").start()
threading.Thread(target=run_keepalive_pinger, daemon=True, name="keepalive-pinger-thread").start()

# DNS Fix
try:
    dns.resolver.default_resolver = dns.resolver.Resolver(configure=False)
    dns.resolver.default_resolver.nameservers = ["8.8.8.8", "8.8.4.4"]
except Exception:
    pass

# ----------------- CONFIGURATION -----------------
TOKEN = (os.environ.get("BOT_TOKEN") or "8734853850:AAGW8qtViLNlrWFsGvCzNfjaRPXa2Byo2R4").strip()
BOT_USERNAME = (os.environ.get("BOT_USERNAME") or "").strip().lstrip("@")
MONGO_URI = (
    os.environ.get("MONGO_URI")
    or "mongodb+srv://vinitshyoran87_db_user:1IfddacbYbcEUPee@cluster0.nu5n6fl.mongodb.net/?retryWrites=true&w=majority&appName=Cluster0"
).strip()
ADMIN_ID = int(os.environ.get("ADMIN_ID") or "5911965767")

UPI_ID = (os.environ.get("UPI_ID") or "8810588464@fam").strip()
PAYEE_NAME = (os.environ.get("PAYEE_NAME") or "Elvica Store").strip()

UPI_GATEWAY_URL = (os.environ.get("UPI_GATEWAY_URL") or "https://gateway.anujbots.in").strip().rstrip("/")
PAY_API_KEY = (os.environ.get("PAY_API_KEY") or "PAY_2c1437012fef176a73ba4d334c8560bd0d44311b5db8967c").strip()
UPI_WEBHOOK_SECRET = (os.environ.get("UPI_WEBHOOK_SECRET") or "").strip()

IST = timezone(timedelta(hours=5, minutes=30))

COMMANDS_HELP_TEXT = (
    "📌 <b>All Bot Commands:</b>\n"
    "• /start — Start bot ya file/batch/pre-plan link open karein\n"
    "• /help — Saari commands ki list dekhein\n"
    "• /genlink — Single file, photo, video ya text ka link banayein\n"
    "• /batch — Multiple files ka batch link banayein (start/finish ke liye /batch)\n"
    "• /setprice &lt;id&gt; &lt;amount&gt; — File/batch ka price set karein (0 = free)\n"
    "• /unlock &lt;user_id&gt; &lt;id&gt; — Kisi user ko item ya pre-plan ka access manually dein\n"
    "• /newpreplan &lt;amount&gt; [title] — Naya Pre-Plan link banayein\n"
    "• /prelist — Pre-plans aur paid buyers ki list dekhein\n"
    "• /deliverpre &lt;pre_id&gt; — Files collect karke paid buyers ko bhejein (/donepre se send)\n"
    "• /donepre — Pre-plan delivery finish karke sab paid users ko files bhejein"
)

# ----------------- DATABASE SETUP -----------------
mongo_client = pymongo.MongoClient(
    MONGO_URI,
    tls=True,
    tlsCAFile=certifi.where(),
    serverSelectionTimeoutMS=5000,
)
db = mongo_client["FileBotDB"]
files_col = db["files"]
batch_col = db["batches"]
users_col = db["users"]
paid_access_col = db["paid_access"]
payment_requests_col = db["payment_requests"]
preplans_col = db["preplans"]
preplan_buyers_col = db["preplan_buyers"]

admin_states = {}
batch_sessions = {}
pre_delivery_sessions = {}


def is_admin(user_id: int) -> bool:
    return ADMIN_ID != 0 and int(user_id) == int(ADMIN_ID)


async def get_bot_username(context: ContextTypes.DEFAULT_TYPE) -> str:
    if BOT_USERNAME:
        return BOT_USERNAME
    cached = context.application.bot_data.get("bot_username")
    if cached:
        return cached
    me = await context.bot.get_me()
    uname = (me.username or "").lstrip("@")
    if uname:
        context.application.bot_data["bot_username"] = uname
    return uname


def fmt_money(val) -> str:
    try:
        num = float(val)
        if num.is_integer():
            return f"₹{int(num)}"
        return f"₹{num:.2f}"
    except Exception:
        return "₹0"


def clean_label(raw_text: str, fallback: str, max_len: int = 45) -> str:
    txt = (raw_text or "").replace("\n", " ").replace("**", "").replace("`", "").strip()
    if not txt or txt.startswith(("http://", "https://", "t.me/")):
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
    pdoc = preplans_col.find_one({"_id": item_id})
    if pdoc:
        return "preplan", pdoc
    return None, None


def get_item_title_and_price(item_id: str, item_type: str):
    title = item_id
    price = None
    if item_type == "single":
        doc = files_col.find_one({"_id": item_id})
        if doc:
            title = clean_label(
                doc.get("title") or doc.get("caption") or doc.get("text") or "",
                f"File ({item_id})",
                45,
            )
            price = doc.get("price")
    elif item_type == "batch":
        bdoc = batch_col.find_one({"_id": item_id})
        if bdoc:
            title = clean_label(bdoc.get("title") or "", f"Batch ({item_id})", 45)
            price = bdoc.get("price")
    elif item_type == "preplan":
        pdoc = preplans_col.find_one({"_id": item_id})
        if pdoc:
            title = clean_label(pdoc.get("title") or "", f"Pre-Plan ({item_id})", 45)
            price = pdoc.get("price")

    if price is None or price == "":
        price = None
    else:
        try:
            price = float(price)
        except Exception:
            price = None
    return title, price


def set_item_price_sync(item_id: str, price_val: float | None):
    if files_col.find_one({"_id": item_id}):
        files_col.update_one({"_id": item_id}, {"$set": {"price": price_val}})
        return "single"
    if batch_col.find_one({"_id": item_id}):
        batch_col.update_one({"_id": item_id}, {"$set": {"price": price_val}})
        return "batch"
    if preplans_col.find_one({"_id": item_id}):
        preplans_col.update_one({"_id": item_id}, {"$set": {"price": 0.0 if price_val is None else price_val}})
        return "preplan"
    return None


def has_paid_access(user_id: int, item_id: str) -> bool:
    doc = paid_access_col.find_one({"user_id": int(user_id), "item_id": str(item_id)})
    return bool(doc and doc.get("granted") is not False)


def grant_paid_access(user_id: int, item_id: str, item_type: str, user_tag: str = "", amount: float = 0.0):
    paid_access_col.update_one(
        {"user_id": int(user_id), "item_id": str(item_id)},
        {
            "$set": {
                "user_id": int(user_id),
                "item_id": str(item_id),
                "item_type": item_type,
                "paid_at": time.time(),
                "granted": True,
            }
        },
        upsert=True,
    )
    if item_type == "preplan":
        preplan_buyers_col.update_one(
            {"pre_id": str(item_id), "user_id": int(user_id)},
            {
                "$set": {
                    "pre_id": str(item_id),
                    "user_id": int(user_id),
                    "user_tag": user_tag or f"User {user_id}",
                    "amount": float(amount or 0.0),
                    "status": "paid",
                    "paid_at": time.time(),
                },
                "$setOnInsert": {"delivered": False},
            },
            upsert=True,
        )


def _qr_png_from_text(payload_str: str) -> io.BytesIO:
    qr = qrcode.QRCode(version=1, box_size=8, border=3)
    qr.add_data(payload_str)
    qr.make(fit=True)
    img = qr.make_image(fill_color="black", back_color="white")
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    buf.name = "upi_qr.png"
    buf.seek(0)
    return buf


def build_upi_qr_image(amount: float, note: str, order_ref: str = "", upi_intent: str = "") -> io.BytesIO:
    if upi_intent and upi_intent.strip().lower().startswith("upi://"):
        return _qr_png_from_text(upi_intent.strip())
    amt_str = f"{float(amount):.2f}"
    safe_payee = PAYEE_NAME.replace("&", " ")
    safe_note = clean_label(f"{note} {order_ref}".strip(), "File Payment", 35).replace("&", " ")
    upi_link = f"upi://pay?pa={UPI_ID}&pn={safe_payee}&am={amt_str}&cu=INR&tn={safe_note}"
    return _qr_png_from_text(upi_link)


def _extract_qr_or_intent_from_gateway(gw_data: dict | None) -> tuple[io.BytesIO | str | None, str]:
    if not isinstance(gw_data, dict):
        return None, ""
    intent = ""
    for key in ("upi_intent", "upi_link", "intent", "upi_uri", "upi_string", "qr_string"):
        val = gw_data.get(key)
        if isinstance(val, str) and val.strip():
            intent = val.strip()
            break

    for b64_key in ("qr_base64", "qr_image_base64", "base64_qr", "qr"):
        val = gw_data.get(b64_key)
        if isinstance(val, str) and len(val.strip()) > 60:
            raw_b64 = val.split(",", 1)[1] if "," in val and val.strip().startswith("data:") else val.strip()
            try:
                img_bytes = base64.b64decode(raw_b64, validate=False)
                if len(img_bytes) > 100:
                    buf = io.BytesIO(img_bytes)
                    buf.name = "upi_qr.png"
                    buf.seek(0)
                    return buf, intent
            except Exception:
                pass

    for url_key in ("qr_url", "qr_image", "qr_image_url", "payment_url", "checkout_url", "pay_url"):
        val = gw_data.get(url_key)
        if isinstance(val, str) and val.strip().startswith(("http://", "https://")):
            return val.strip(), intent

    return None, intent


# ----------------- AUTO-VERIFY GATEWAY & WEBHOOK -----------------
def _api_headers() -> dict:
    return {
        "Authorization": f"Bearer {PAY_API_KEY}",
        "X-API-Key": PAY_API_KEY,
        "Content-Type": "application/json",
        "Accept": "application/json",
    }


def _http_gateway_request(method: str, path: str, json_payload: dict | None = None):
    base_clean = UPI_GATEWAY_URL.rstrip("/")
    if not base_clean or not PAY_API_KEY:
        return None, {"code": "not_configured", "message": "Gateway not configured"}
    url = f"{base_clean}{path}"
    try:
        resp = requests.request(
            method=method.upper(),
            url=url,
            headers=_api_headers(),
            json=json_payload,
            timeout=(3, 6),
        )
        data = resp.json() if resp.content else {}
        if not isinstance(data, dict):
            return None, {"code": "invalid_response", "message": "Invalid response"}
        if isinstance(data.get("data"), dict):
            outer = dict(data)
            nested = dict(data["data"])
            for k, v in outer.items():
                if k not in ("data", "status") and k not in nested:
                    nested[k] = v
            data = nested
        if resp.status_code >= 400 or data.get("error"):
            return None, {"code": f"http_{resp.status_code}", "message": "Gateway error"}
        return data, None
    except Exception as e:
        return None, {"code": "network_error", "message": str(e)}


def _gateway_payment_status(payload: dict) -> str:
    if not isinstance(payload, dict):
        return ""
    for bool_key in ("is_paid", "paid"):
        if payload.get(bool_key) is True:
            return "paid"
    candidates = [payload.get("payment_status"), payload.get("order_status"), payload.get("status")]
    for parent_key in ("payment", "order", "transaction"):
        parent = payload.get(parent_key)
        if isinstance(parent, dict):
            if parent.get("is_paid") is True or parent.get("paid") is True:
                return "paid"
            candidates.extend([parent.get("payment_status"), parent.get("order_status"), parent.get("status")])
    for val in candidates:
        if val is not None and str(val).strip():
            return str(val).strip().lower()
    return ""


async def gw_create_order(amount: float, req_id: str, user_id: int, item_id: str):
    payload = {
        "amount": amount,
        "order_id": req_id,
        "metadata": {"user_id": int(user_id), "item_id": item_id},
    }
    return await asyncio.to_thread(_http_gateway_request, "POST", "/orders", payload)


async def gw_get_order(order_ref: str):
    return await asyncio.to_thread(_http_gateway_request, "GET", f"/orders/{order_ref}", None)


def verify_webhook_signature(raw_body: bytes, timestamp_header: str | None, signature_header: str | None) -> tuple[bool, str]:
    if not UPI_WEBHOOK_SECRET:
        return False, "Webhook secret not set"
    if not timestamp_header or not signature_header:
        return False, "Missing signature headers"
    try:
        ts_num = float(timestamp_header.strip())
    except ValueError:
        return False, "Invalid timestamp"
    if ts_num > 1e12:
        ts_num /= 1000.0
    if abs(time.time() - ts_num) > 300:
        return False, "Timestamp expired"
    signed_payload = f"{timestamp_header.strip()}.".encode("utf-8") + raw_body
    expected_hex = hmac.new(UPI_WEBHOOK_SECRET.encode("utf-8"), signed_payload, hashlib.sha256).hexdigest()
    provided_hex = signature_header.strip().lower().removeprefix("sha256=")
    if not hmac.compare_digest(expected_hex, provided_hex):
        return False, "Invalid signature"
    return True, "OK"


def _mark_request_paid_once_sync(req_id: str, gw_id: str = ""):
    updated = payment_requests_col.find_one_and_update(
        {"_id": req_id, "status": {"$ne": "paid"}},
        {
            "$set": {
                "status": "paid",
                "gateway_order_id": gw_id or req_id,
                "paid_at": time.time(),
            }
        },
        return_document=pymongo.ReturnDocument.AFTER,
    )
    return updated is not None


async def auto_fulfill_payment_request(context: ContextTypes.DEFAULT_TYPE, req_doc: dict, gw_id: str = ""):
    req_id = req_doc["_id"]
    uid = int(req_doc["user_id"])
    user_tag = req_doc.get("user_tag") or f"User {uid}"
    amount = float(req_doc.get("amount") or 0.0)
    item_id = req_doc["item_id"]
    item_type = req_doc["item_type"]

    first_time = await asyncio.to_thread(_mark_request_paid_once_sync, req_id, gw_id)
    if not first_time:
        return False

    await asyncio.to_thread(grant_paid_access, uid, item_id, item_type, user_tag, amount)
    if item_type == "preplan":
        pdoc = await asyncio.to_thread(preplans_col.find_one, {"_id": item_id})
        ptitle = html.escape((pdoc or {}).get("title") or item_id)
        try:
            await context.bot.send_message(
                chat_id=uid,
                text=(
                    f"✅ <b>Pre-Plan Payment Saved!</b>\n"
                    f"Pre-Plan: <b>{ptitle}</b>\n"
                    f"Aapka naam aur payment database mein save ho gaya hai. Jaise hi files aayengi, aapko automatically mil jayengi!"
                ),
                parse_mode="HTML",
            )
        except Exception:
            pass
        return True

    try:
        await context.bot.send_message(
            chat_id=uid,
            text="✅ Payment verified! Aapki file bheji ja rahi hai...",
        )
    except Exception:
        pass
    await send_requested_item_direct(context, uid, item_id, item_type)
    return True


async def poll_pending_auto_payments(context: ContextTypes.DEFAULT_TYPE):
    if not UPI_GATEWAY_URL or not PAY_API_KEY:
        return
    pending_docs = await asyncio.to_thread(
        lambda: list(
            payment_requests_col.find({"status": {"$in": ["awaiting_user_payment", "pending_auto", "manual_requested"]}})
            .sort("created_at", 1)
            .limit(15)
        )
    )
    for doc in pending_docs:
        ref_id = doc.get("gateway_order_id") or doc["_id"]
        data, err = await gw_get_order(ref_id)
        if err:
            continue
        st = _gateway_payment_status(data)
        if st in ("paid", "completed", "success", "verified", "captured"):
            gw_id = str((data or {}).get("id") or (data or {}).get("order_id") or ref_id)
            await auto_fulfill_payment_request(context, doc, gw_id)


async def handle_verified_webhook_event(context: ContextTypes.DEFAULT_TYPE, raw_body: bytes, timestamp_hdr: str | None, sig_hdr: str | None):
    ok, reason = verify_webhook_signature(raw_body, timestamp_hdr, sig_hdr)
    if not ok:
        return False, reason
    payload = json.loads(raw_body.decode("utf-8"))
    event = (payload.get("event") or "").strip().lower()
    order_ref = payload.get("order_id") or payload.get("id")
    if event in ("payment.verified", "payment.success", "order.paid") and order_ref:
        doc = await asyncio.to_thread(
            lambda: payment_requests_col.find_one(
                {"$or": [{"_id": order_ref}, {"gateway_order_id": payload.get("id") or order_ref}]}
            )
        )
        if doc:
            await auto_fulfill_payment_request(context, doc, str(payload.get("id") or order_ref))
    return True, "OK"


async def send_upi_payment_box(
    context: ContextTypes.DEFAULT_TYPE,
    user,
    item_id: str,
    item_type: str,
    title: str,
    price_val: float,
):
    uid = user.id
    req_id = f"REQ-{uuid.uuid4().hex[:8].upper()}"
    gw_id = req_id
    gw_data = None

    if UPI_GATEWAY_URL and PAY_API_KEY:
        gw_data, _ = await gw_create_order(float(price_val), req_id, uid, item_id)
        if isinstance(gw_data, dict):
            gw_id = str(gw_data.get("id") or gw_data.get("order_id") or req_id)

    doc = {
        "_id": req_id,
        "gateway_order_id": gw_id,
        "user_id": uid,
        "user_tag": format_user_tag(user),
        "item_id": item_id,
        "item_type": item_type,
        "item_title": title,
        "amount": float(price_val),
        "upi_id": UPI_ID,
        "status": "awaiting_user_payment",
        "created_at": time.time(),
    }
    await asyncio.to_thread(payment_requests_col.insert_one, doc)

    qr_source, upi_intent = _extract_qr_or_intent_from_gateway(gw_data)
    pay_link = ""
    if isinstance(gw_data, dict):
        for ukey in ("payment_url", "checkout_url", "pay_url", "url"):
            if isinstance(gw_data.get(ukey), str) and gw_data[ukey].startswith(("http://", "https://")):
                pay_link = gw_data[ukey]
                break

    if item_type == "preplan":
        caption = (
            f"🎟️ <b>Pre-Plan Booking</b>\n"
            f"📌 Ye ek <b>Pre-Plan</b> hai — abhi files/movies ready nahi hain. Jaise hi aayengi, aapko automatically bhej di jayengi.\n\n"
            f"Plan: <b>{html.escape(title)}</b>\n"
            f"Amount: <code>{fmt_money(price_val)}</code>\n"
            f"UPI ID: <code>{html.escape(UPI_ID)}</code>"
        )
    else:
        caption = (
            f"💳 <b>UPI Payment</b>\n"
            f"Item: <b>{html.escape(title)}</b>\n"
            f"Amount: <code>{fmt_money(price_val)}</code>\n"
            f"UPI ID: <code>{html.escape(UPI_ID)}</code>"
        )
    if pay_link:
        caption += f"\nPay Link: {html.escape(pay_link)}"

    kb = InlineKeyboardMarkup([
        [
            InlineKeyboardButton("🔄 Check Status", callback_data=f"chk_st:{req_id}"),
            InlineKeyboardButton("📝 Manual Request", callback_data=f"man_req:{req_id}"),
        ]
    ])

    photo_to_send = qr_source
    if not isinstance(photo_to_send, (io.BytesIO, str)):
        photo_to_send = await asyncio.to_thread(
            build_upi_qr_image, float(price_val), title, req_id, upi_intent
        )

    try:
        await context.bot.send_photo(
            chat_id=uid,
            photo=photo_to_send,
            caption=caption,
            reply_markup=kb,
            parse_mode="HTML",
        )
    except Exception:
        fallback_buf = await asyncio.to_thread(
            build_upi_qr_image, float(price_val), title, req_id, upi_intent
        )
        try:
            await context.bot.send_photo(
                chat_id=uid,
                photo=fallback_buf,
                caption=caption,
                reply_markup=kb,
                parse_mode="HTML",
            )
        except Exception:
            await context.bot.send_message(
                chat_id=uid,
                text=caption,
                reply_markup=kb,
                parse_mode="HTML",
            )


# ----------------- FILE DELIVERY -----------------
async def _send_single_file_doc(context, user_id: int, doc: dict) -> bool:
    itype = (doc.get("item_type") or "").lower()
    orig_cap = doc.get("caption") or None
    file_id = doc.get("file_id")

    if itype == "text":
        txt_val = doc.get("text") or ""
        if not txt_val.strip():
            return False
        await context.bot.send_message(chat_id=user_id, text=txt_val)
    elif itype == "photo":
        if not file_id:
            return False
        await context.bot.send_photo(chat_id=user_id, photo=file_id, caption=orig_cap)
    elif itype == "video":
        if not file_id:
            return False
        await context.bot.send_video(chat_id=user_id, video=file_id, caption=orig_cap)
    else:
        if not file_id:
            return False
        await context.bot.send_document(chat_id=user_id, document=file_id, caption=orig_cap)
    return True


async def send_requested_item_direct(context, user_id: int, item_id: str, item_type: str):
    exists_type, _ = await asyncio.to_thread(item_exists, item_id)
    if not exists_type:
        try:
            await context.bot.send_message(chat_id=user_id, text="⚠️ Yeh file ya batch ab available nahi hai.")
        except Exception:
            pass
        return

    if item_type == "single":
        doc = await asyncio.to_thread(files_col.find_one, {"_id": item_id})
        if doc:
            await _send_single_file_doc(context, user_id, doc)
    elif item_type == "batch":
        batch_doc = await asyncio.to_thread(batch_col.find_one, {"_id": item_id})
        if batch_doc:
            file_ids = batch_doc.get("files", [])
            docs = await asyncio.to_thread(lambda: list(files_col.find({"_id": {"$in": file_ids}})))
            docs_by_id = {doc["_id"]: doc for doc in docs}
            for f_id in file_ids:
                doc = docs_by_id.get(f_id)
                if doc:
                    await _send_single_file_doc(context, user_id, doc)
                    await asyncio.sleep(0.08)
    elif item_type == "preplan":
        pdoc = await asyncio.to_thread(preplans_col.find_one, {"_id": item_id}) or {}
        delivery_files = pdoc.get("delivery_files", [])
        if not delivery_files:
            try:
                await context.bot.send_message(
                    chat_id=user_id,
                    text=(
                        f"🎟️ Aapka Pre-Plan (<b>{html.escape(pdoc.get('title') or item_id)}</b>) active hai!\n"
                        f"Jaise hi files upload hongi, aapko automatically bhej di jayengi."
                    ),
                    parse_mode="HTML",
                )
            except Exception:
                pass
            return
        docs = await asyncio.to_thread(lambda: list(files_col.find({"_id": {"$in": delivery_files}})))
        docs_by_id = {doc["_id"]: doc for doc in docs}
        for f_id in delivery_files:
            doc = docs_by_id.get(f_id)
            if doc:
                await _send_single_file_doc(context, user_id, doc)
                await asyncio.sleep(0.08)


# ----------------- COMMANDS -----------------
async def start_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if not user:
        return
    uid = user.id

    try:
        await asyncio.to_thread(
            users_col.update_one,
            {"_id": uid},
            {"$set": {"username": (user.username or "").lower(), "full_name": user.full_name or ""}},
            upsert=True,
        )
    except Exception:
        pass

    args = context.args if context.args else []
    if args and args[0] not in ("NO_PARAM", "None"):
        raw_param = args[0]
        base_id = raw_param.split("_", 1)[1] if raw_param.startswith("pre_") else raw_param.split("_")[0]
        item_type, _ = await asyncio.to_thread(item_exists, base_id)
        if item_type:
            title, price = await asyncio.to_thread(get_item_title_and_price, base_id, item_type)
            already_paid = await asyncio.to_thread(has_paid_access, uid, base_id)

            if item_type == "preplan":
                if already_paid:
                    await send_requested_item_direct(context, uid, base_id, item_type)
                    return
                if price is None or float(price) <= 0:
                    await asyncio.to_thread(grant_paid_access, uid, base_id, item_type, format_user_tag(user), 0.0)
                    await send_requested_item_direct(context, uid, base_id, item_type)
                    return
                await send_upi_payment_box(context, user, base_id, item_type, title, float(price))
                return

            if already_paid or price is None or float(price) <= 0:
                await send_requested_item_direct(context, uid, base_id, item_type)
                return

            await send_upi_payment_box(context, user, base_id, item_type, title, float(price))
            return

    await context.bot.send_message(
        chat_id=uid,
        text=f"👋 <b>Welcome!</b> Apni file, batch ya pre-plan link open karein.\n\n{COMMANDS_HELP_TEXT}",
        parse_mode="HTML",
    )


async def help_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message:
        return
    await update.message.reply_text(COMMANDS_HELP_TEXT, parse_mode="HTML")


async def genlink_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message or not is_admin(update.effective_user.id):
        return
    msg = update.message.reply_to_message
    bot_user = await get_bot_username(context)

    if msg:
        unique_id = str(uuid.uuid4())[:8]
        item_type, file_id = "text", None
        if msg.document:
            item_type, file_id = "document", msg.document.file_id
        elif msg.video:
            item_type, file_id = "video", msg.video.file_id
        elif msg.photo:
            item_type, file_id = "photo", msg.photo[-1].file_id
        elif msg.text:
            item_type = "text"

        title = clean_label(
            msg.caption or msg.text or (msg.document.file_name if msg.document else "") or "",
            unique_id,
            50,
        )
        await asyncio.to_thread(
            files_col.insert_one,
            {
                "_id": unique_id,
                "title": title,
                "price": None,
                "item_type": item_type,
                "file_id": file_id,
                "caption": msg.caption or "",
                "text": msg.text or "",
            },
        )
        await update.message.reply_text(
            f"✅ <b>Link Created:</b> {html.escape(title)}\n"
            f"<b>ID:</b> <code>{unique_id}</code>\n"
            f"<code>https://t.me/{bot_user}?start={unique_id}</code>",
            parse_mode="HTML",
        )
        return

    batch_sessions.pop(update.effective_user.id, None)
    pre_delivery_sessions.pop(update.effective_user.id, None)
    admin_states[update.effective_user.id] = "WAITING_FOR_SINGLE_FILE"
    await update.message.reply_text("📥 File, photo, video ya text bhejein...")


async def batch_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message or not is_admin(update.effective_user.id):
        return
    uid = update.effective_user.id
    bot_user = await get_bot_username(context)

    if uid in batch_sessions:
        items = batch_sessions.pop(uid)
        if not items:
            await update.message.reply_text("❌ Batch cancelled.")
            return
        batch_id = str(uuid.uuid4())[:8]
        await asyncio.to_thread(
            batch_col.insert_one,
            {"_id": batch_id, "title": f"Batch ({len(items)} items)", "price": None, "files": items},
        )
        await update.message.reply_text(
            f"🎉 <b>Batch Created ({len(items)} items):</b>\n"
            f"<b>ID:</b> <code>{batch_id}</code>\n"
            f"<code>https://t.me/{bot_user}?start={batch_id}</code>",
            parse_mode="HTML",
        )
    else:
        admin_states.pop(uid, None)
        pre_delivery_sessions.pop(uid, None)
        batch_sessions[uid] = []
        await update.message.reply_text(
            "📦 <b>Batch Started!</b> Files bhejein aur finish karne ke liye dobara /batch likhein.",
            parse_mode="HTML",
        )


async def setprice_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message or not is_admin(update.effective_user.id):
        return
    args = context.args or []
    if len(args) < 2:
        await update.message.reply_text(
            "Usage: <code>/setprice &lt;item_id&gt; &lt;amount&gt;</code>\n"
            "Free karne ke liye: <code>/setprice &lt;item_id&gt; 0</code>",
            parse_mode="HTML",
        )
        return

    item_id = args[0].strip()
    raw_amt = args[1].strip()
    try:
        amt = float(raw_amt)
        if amt < 0:
            raise ValueError()
    except ValueError:
        await update.message.reply_text("⚠️ Sahi amount daalein (jaise `29` ya `0`).")
        return

    price_to_save = None if amt <= 0 else amt
    kind = await asyncio.to_thread(set_item_price_sync, item_id, price_to_save)
    if not kind:
        await update.message.reply_text("❌ Yeh ID kisi file, batch ya pre-plan mein nahi mili.")
        return

    if price_to_save is None:
        await update.message.reply_text(f"✅ <code>{html.escape(item_id)}</code> ab FREE kar diya gaya hai.", parse_mode="HTML")
    else:
        await update.message.reply_text(
            f"✅ <code>{html.escape(item_id)}</code> ka price <b>{fmt_money(price_to_save)}</b> set ho gaya hai.",
            parse_mode="HTML",
        )


async def unlock_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message or not is_admin(update.effective_user.id):
        return
    args = context.args or []
    if len(args) < 2:
        await update.message.reply_text("Usage: <code>/unlock &lt;user_id&gt; &lt;item_id&gt;</code>", parse_mode="HTML")
        return
    try:
        target_uid = int(args[0].strip())
    except ValueError:
        await update.message.reply_text("⚠️ Valid User ID daalein.")
        return

    item_id = args[1].strip()
    itype, _ = await asyncio.to_thread(item_exists, item_id)
    if not itype:
        await update.message.reply_text("❌ Item ID nahi mili.")
        return

    target_user_doc = await asyncio.to_thread(users_col.find_one, {"_id": target_uid}) or {}
    tag = (
        f"{target_user_doc.get('full_name')} (@{target_user_doc.get('username')})"
        if target_user_doc.get("username") and target_user_doc.get("full_name")
        else (f"@{target_user_doc.get('username')}" if target_user_doc.get("username") else f"User {target_uid}")
    )
    _, price_val = await asyncio.to_thread(get_item_title_and_price, item_id, itype)
    await asyncio.to_thread(grant_paid_access, target_uid, item_id, itype, tag, float(price_val or 0.0))

    if itype == "preplan":
        pdoc = await asyncio.to_thread(preplans_col.find_one, {"_id": item_id}) or {}
        if not pdoc.get("delivery_files"):
            await context.bot.send_message(
                chat_id=target_uid,
                text=(
                    f"✅ Aapka Pre-Plan (<code>{html.escape(item_id)}</code>) unlock/save ho gaya hai! "
                    f"Jaise hi files aayengi, aapko automatically mil jayengi."
                ),
                parse_mode="HTML",
            )
        else:
            await send_requested_item_direct(context, target_uid, item_id, itype)
    else:
        await send_requested_item_direct(context, target_uid, item_id, itype)

    await update.message.reply_text(
        f"✅ User <code>{target_uid}</code> ko <code>{html.escape(item_id)}</code> ka access de diya gaya hai.",
        parse_mode="HTML",
    )


async def newpreplan_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message or not is_admin(update.effective_user.id):
        return
    args = context.args or []
    if not args:
        await update.message.reply_text(
            "Usage: <code>/newpreplan &lt;amount&gt; [title]</code>\n"
            "Example: <code>/newpreplan 49 Upcoming Movie Pack</code>",
            parse_mode="HTML",
        )
        return
    try:
        amt = float(args[0].strip())
        if amt < 0:
            raise ValueError()
    except ValueError:
        await update.message.reply_text("⚠️ Sahi amount daalein (jaise `49`).")
        return

    pre_id = f"PRE-{uuid.uuid4().hex[:6].upper()}"
    raw_title = " ".join(args[1:]).strip() if len(args) > 1 else f"Pre-Plan {pre_id}"
    title = clean_label(raw_title, f"Pre-Plan {pre_id}", 50)
    bot_user = await get_bot_username(context)

    await asyncio.to_thread(
        preplans_col.insert_one,
        {
            "_id": pre_id,
            "title": title,
            "price": float(amt),
            "created_at": time.time(),
            "delivery_files": [],
        },
    )
    link = f"https://t.me/{bot_user}?start=pre_{pre_id}"
    await update.message.reply_text(
        f"🎟️ <b>Pre-Plan Link Created!</b>\n"
        f"Plan: <b>{html.escape(title)}</b>\n"
        f"Amount: <code>{fmt_money(amt)}</code>\n"
        f"Pre-Plan ID: <code>{pre_id}</code>\n"
        f"Link: <code>{link}</code>\n\n"
        f"Jab files aa jayein to likhein: <code>/deliverpre {pre_id}</code>",
        parse_mode="HTML",
    )


async def prelist_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message or not is_admin(update.effective_user.id):
        return
    plans = await asyncio.to_thread(lambda: list(preplans_col.find({}).sort("created_at", -1).limit(15)))
    if not plans:
        await update.message.reply_text("📭 Abhi koi Pre-Plan nahi bana hai.")
        return

    lines = ["📋 <b>Pre-Plans &amp; Paid Buyers:</b>\n"]
    for p in plans:
        pid = p["_id"]
        ptitle = html.escape(p.get("title") or pid)
        pprice = fmt_money(p.get("price", 0))
        buyers = await asyncio.to_thread(
            lambda: list(preplan_buyers_col.find({"pre_id": pid, "status": "paid"}))
        )
        buyer_names = ", ".join(html.escape(b.get("user_tag") or str(b.get("user_id"))) for b in buyers[:6])
        if len(buyers) > 6:
            buyer_names += f" +{len(buyers) - 6} more"
        lines.append(
            f"• <code>{pid}</code> — <b>{ptitle}</b> ({pprice})\n"
            f"  Paid Users: <b>{len(buyers)}</b>"
            + (f" ({buyer_names})" if buyer_names else "")
        )
    await update.message.reply_text("\n".join(lines), parse_mode="HTML")


async def deliverpre_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message or not is_admin(update.effective_user.id):
        return
    uid = update.effective_user.id
    args = context.args or []
    if not args:
        await update.message.reply_text("Usage: <code>/deliverpre &lt;pre_id&gt;</code>", parse_mode="HTML")
        return

    pre_id = args[0].strip()
    pdoc = await asyncio.to_thread(preplans_col.find_one, {"_id": pre_id})
    if not pdoc:
        await update.message.reply_text("❌ Yeh Pre-Plan ID nahi mili.")
        return

    buyers = await asyncio.to_thread(
        lambda: list(preplan_buyers_col.find({"pre_id": pre_id, "status": "paid"}))
    )
    admin_states.pop(uid, None)
    batch_sessions.pop(uid, None)
    pre_delivery_sessions[uid] = {"pre_id": pre_id, "file_ids": []}
    await update.message.reply_text(
        f"📤 <b>Pre-Plan Delivery Mode Started:</b> <code>{html.escape(pre_id)}</code>\n"
        f"Paid Users Saved: <b>{len(buyers)}</b>\n\n"
        f"Ab movies/files/photos/videos/text bhejein, aur sab paid users ko bhejne ke liye <code>/donepre</code> likhein.",
        parse_mode="HTML",
    )


async def donepre_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message or not is_admin(update.effective_user.id):
        return
    uid = update.effective_user.id
    sess = pre_delivery_sessions.pop(uid, None)
    if not sess:
        await update.message.reply_text("⚠️ Koi active `/deliverpre` session nahi hai.")
        return

    pre_id = sess["pre_id"]
    new_file_ids = sess["file_ids"]
    if not new_file_ids:
        await update.message.reply_text("❌ Koi file add nahi hui thi. Delivery cancel kar di gayi.")
        return

    pdoc = await asyncio.to_thread(preplans_col.find_one, {"_id": pre_id}) or {}
    existing_files = list(pdoc.get("delivery_files") or [])
    merged_files = existing_files + [fid for fid in new_file_ids if fid not in existing_files]
    await asyncio.to_thread(
        lambda: preplans_col.update_one({"_id": pre_id}, {"$set": {"delivery_files": merged_files}})
    )

    buyers = await asyncio.to_thread(
        lambda: list(preplan_buyers_col.find({"pre_id": pre_id, "status": "paid"}))
    )
    if not buyers:
        await update.message.reply_text(
            f"✅ Files <code>{html.escape(pre_id)}</code> mein save ho gayi hain, lekin abhi koi paid user nahi mila.",
            parse_mode="HTML",
        )
        return

    status_msg = await update.message.reply_text(
        f"⏳ <b>{len(buyers)}</b> paid users ko files bheji ja rahi hain...",
        parse_mode="HTML",
    )

    docs = await asyncio.to_thread(lambda: list(files_col.find({"_id": {"$in": new_file_ids}})))
    docs_by_id = {d["_id"]: d for d in docs}
    sent_count = 0
    failed_count = 0

    for b in buyers:
        b_uid = int(b["user_id"])
        try:
            await context.bot.send_message(
                chat_id=b_uid,
                text=(
                    f"🎬 <b>Aapke Pre-Plan ({html.escape(pdoc.get('title') or pre_id)}) ki files aa gayi hain!</b>"
                ),
                parse_mode="HTML",
            )
            for fid in new_file_ids:
                fdoc = docs_by_id.get(fid)
                if fdoc:
                    await _send_single_file_doc(context, b_uid, fdoc)
                    await asyncio.sleep(0.08)
            await asyncio.to_thread(
                lambda u=b_uid: preplan_buyers_col.update_one(
                    {"pre_id": pre_id, "user_id": u},
                    {"$set": {"delivered": True, "delivered_at": time.time()}},
                )
            )
            sent_count += 1
        except Exception:
            failed_count += 1
        await asyncio.sleep(0.1)

    await status_msg.edit_text(
        f"🎉 <b>Pre-Plan Delivery Complete!</b>\n"
        f"Plan ID: <code>{html.escape(pre_id)}</code>\n"
        f"Delivered To: <b>{sent_count}</b> users\n"
        f"Failed: <b>{failed_count}</b>",
        parse_mode="HTML",
    )


# ----------------- CALLBACKS & FILE COLLECTOR -----------------
async def callback_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if not query or not query.data:
        return
    try:
        await query.answer(cache_time=0)
    except Exception:
        pass

    data = query.data
    uid = query.from_user.id

    if data.startswith("chk_st:"):
        req_id = data.split(":", 1)[1].strip()
        req_doc = await asyncio.to_thread(lambda: payment_requests_col.find_one({"_id": req_id}))
        if not req_doc or int(req_doc.get("user_id", 0)) != int(uid):
            return

        if await asyncio.to_thread(has_paid_access, uid, req_doc["item_id"]):
            await send_requested_item_direct(context, uid, req_doc["item_id"], req_doc["item_type"])
            return

        ref_id = req_doc.get("gateway_order_id") or req_id
        gw_data, err = await gw_get_order(ref_id)
        if not err and _gateway_payment_status(gw_data) in ("paid", "completed", "success", "verified", "captured"):
            gw_id = str((gw_data or {}).get("id") or (gw_data or {}).get("order_id") or ref_id)
            await auto_fulfill_payment_request(context, req_doc, gw_id)
            return

        await context.bot.send_message(
            chat_id=uid,
            text="⏳ Payment abhi pending hai. Auto-verify hote hi aapka access save ho jayega ya Manual Request use karein.",
        )
        return

    if data.startswith("man_req:"):
        req_id = data.split(":", 1)[1].strip()
        req_doc = await asyncio.to_thread(lambda: payment_requests_col.find_one({"_id": req_id}))
        if not req_doc or int(req_doc.get("user_id", 0)) != int(uid):
            return

        if await asyncio.to_thread(has_paid_access, uid, req_doc["item_id"]):
            await send_requested_item_direct(context, uid, req_doc["item_id"], req_doc["item_type"])
            return

        await asyncio.to_thread(
            lambda: payment_requests_col.update_one({"_id": req_id}, {"$set": {"status": "manual_requested"}})
        )
        await context.bot.send_message(
            chat_id=uid,
            text="📝 Manual request bhej di gayi hai. Confirm hote hi aapka access save ho jayega.",
        )

        if ADMIN_ID:
            admin_text = (
                f"📝 <b>Manual Request</b>\n"
                f"User: {html.escape(req_doc.get('user_tag') or str(uid))} (<code>{uid}</code>)\n"
                f"Item: <b>{html.escape(req_doc.get('item_title') or req_doc['item_id'])}</b> (<code>{html.escape(req_doc['item_id'])}</code>)\n"
                f"Amount: <code>{fmt_money(req_doc.get('amount', 0))}</code>\n"
                f"UPI ID: <code>{html.escape(req_doc.get('upi_id') or UPI_ID)}</code>\n"
                f"Unlock: <code>/unlock {uid} {html.escape(req_doc['item_id'])}</code>"
            )
            try:
                await context.bot.send_message(
                    chat_id=ADMIN_ID,
                    text=admin_text,
                    parse_mode="HTML",
                )
            except Exception:
                pass


async def handle_messages(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    if not msg or not msg.from_user:
        return
    uid = msg.from_user.id
    if not is_admin(uid):
        return

    item_type, file_id = "text", None
    if msg.document:
        item_type, file_id = "document", msg.document.file_id
    elif msg.video:
        item_type, file_id = "video", msg.video.file_id
    elif msg.photo:
        item_type, file_id = "photo", msg.photo[-1].file_id
    elif msg.text:
        item_type = "text"

    if admin_states.get(uid) == "WAITING_FOR_SINGLE_FILE":
        unique_id = str(uuid.uuid4())[:8]
        title = clean_label(
            msg.caption or msg.text or (msg.document.file_name if msg.document else "") or "",
            unique_id,
            50,
        )
        await asyncio.to_thread(
            files_col.insert_one,
            {
                "_id": unique_id,
                "title": title,
                "price": None,
                "item_type": item_type,
                "file_id": file_id,
                "caption": msg.caption or "",
                "text": msg.text or "",
            },
        )
        admin_states.pop(uid, None)
        bot_user = await get_bot_username(context)
        await msg.reply_text(
            f"✅ <b>Link Created:</b> {html.escape(title)}\n"
            f"<b>ID:</b> <code>{unique_id}</code>\n"
            f"<code>https://t.me/{bot_user}?start={unique_id}</code>",
            parse_mode="HTML",
        )
        return

    if uid in batch_sessions:
        unique_id = str(uuid.uuid4())[:8]
        title = clean_label(
            msg.caption or msg.text or (msg.document.file_name if msg.document else "") or "",
            unique_id,
            50,
        )
        await asyncio.to_thread(
            files_col.insert_one,
            {
                "_id": unique_id,
                "title": title,
                "price": None,
                "item_type": item_type,
                "file_id": file_id,
                "caption": msg.caption or "",
                "text": msg.text or "",
            },
        )
        batch_sessions[uid].append(unique_id)
        await msg.reply_text(f"➕ Item #{len(batch_sessions[uid])} added to batch.")
        return

    if uid in pre_delivery_sessions:
        unique_id = str(uuid.uuid4())[:8]
        title = clean_label(
            msg.caption or msg.text or (msg.document.file_name if msg.document else "") or "",
            unique_id,
            50,
        )
        await asyncio.to_thread(
            files_col.insert_one,
            {
                "_id": unique_id,
                "title": title,
                "price": None,
                "item_type": item_type,
                "file_id": file_id,
                "caption": msg.caption or "",
                "text": msg.text or "",
            },
        )
        pre_delivery_sessions[uid]["file_ids"].append(unique_id)
        await msg.reply_text(
            f"➕ Delivery file #{len(pre_delivery_sessions[uid]['file_ids'])} queued. Sab bhejne ke baad `/donepre` likhein."
        )


# ----------------- MAIN -----------------
async def maintenance_loop(application):
    while True:
        try:
            await poll_pending_auto_payments(application)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            print(f"Auto-verify poll error: {exc}")
        await asyncio.sleep(8)


async def post_init(application):
    global BOT_APP, BOT_LOOP
    BOT_APP = application
    BOT_LOOP = asyncio.get_running_loop()
    try:
        await application.bot.delete_webhook(drop_pending_updates=False)
    except Exception:
        pass
    try:
        me = await application.bot.get_me()
        if me.username:
            application.bot_data["bot_username"] = me.username.lstrip("@")
    except Exception:
        pass
    try:
        await application.bot.set_my_commands([
            BotCommand("start", "Start bot or open link"),
            BotCommand("help", "Show all commands"),
            BotCommand("genlink", "Create link for single item"),
            BotCommand("batch", "Create batch link for multiple files"),
            BotCommand("setprice", "Set price for a file or batch"),
            BotCommand("unlock", "Manually grant access to a user"),
            BotCommand("newpreplan", "Create a pre-plan payment link"),
            BotCommand("prelist", "List pre-plans and paid buyers"),
            BotCommand("deliverpre", "Start sending files for a pre-plan"),
            BotCommand("donepre", "Deliver queued pre-plan files to paid users"),
        ])
    except Exception as exc:
        print(f"set_my_commands warning: {exc}")

    application.bot_data["maintenance_task"] = asyncio.create_task(
        maintenance_loop(application), name="auto-verify-poll-loop"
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


def build_application():
    return (
        ApplicationBuilder()
        .token(TOKEN)
        .concurrent_updates(8)
        .read_timeout(15)
        .write_timeout(15)
        .connect_timeout(10)
        .pool_timeout(10)
        .post_init(post_init)
        .post_shutdown(post_shutdown)
        .build()
    )


def register_handlers(app):
    app.add_handler(CommandHandler("start", start_cmd))
    app.add_handler(CommandHandler("help", help_cmd))
    app.add_handler(CommandHandler("genlink", genlink_cmd))
    app.add_handler(CommandHandler("batch", batch_cmd))
    app.add_handler(CommandHandler("setprice", setprice_cmd))
    app.add_handler(CommandHandler("unlock", unlock_cmd))
    app.add_handler(CommandHandler("newpreplan", newpreplan_cmd))
    app.add_handler(CommandHandler("prelist", prelist_cmd))
    app.add_handler(CommandHandler("deliverpre", deliverpre_cmd))
    app.add_handler(CommandHandler("donepre", donepre_cmd))
    app.add_handler(CallbackQueryHandler(callback_handler))
    app.add_handler(MessageHandler(filters.ALL & (~filters.COMMAND), handle_messages))


def main():
    while True:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            app = build_application()
            register_handlers(app)
            print("Bot started.")
            app.run_polling(drop_pending_updates=True)
        except Exception as exc:
            print(f"Bot polling stopped unexpectedly: {exc}. Restarting in 3s...")
            time.sleep(3)
        finally:
            try:
                if not loop.is_closed():
                    loop.close()
            except Exception:
                pass


if __name__ == "__main__":
    main()
