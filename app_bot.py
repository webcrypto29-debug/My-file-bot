import os
import re
import io
import time
import html
import asyncio
import threading
import uuid
import certifi
import pymongo
import dns.resolver
import requests
from http.server import HTTPServer, BaseHTTPRequestHandler
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup, WebAppInfo
from telegram.ext import (
    ApplicationBuilder, CommandHandler, CallbackQueryHandler, MessageHandler, ContextTypes, filters
)

# ----------------- SERVER KEEP-ALIVE -----------------
class SimpleHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"Bot is active and running!")

    def log_message(self, format, *args):
        return

def run_web_server():
    port = int(os.environ.get("PORT", 10000))
    server = HTTPServer(("0.0.0.0", port), SimpleHandler)
    server.serve_forever()

threading.Thread(target=run_web_server, daemon=True).start()

# DNS Fix
try:
    dns.resolver.default_resolver = dns.resolver.Resolver(configure=False)
    dns.resolver.default_resolver.nameservers = ['8.8.8.8', '8.8.4.4']
except Exception:
    pass

# ----------------- CONFIGURATION -----------------
TOKEN = os.environ.get("BOT_TOKEN", "8737537284:AAGtP8lwqR3LRwAy4ZWg5iyQG8SdNcFW6fg")
MINI_APP_URL = os.environ.get("MINI_APP_URL", "https://webcrypto29-debug.github.io/My-file-bot/")
BOT_USERNAME = os.environ.get("BOT_USERNAME", "MyFile727_bot")

MONGO_URI = os.environ.get("MONGO_URI", "mongodb+srv://n2665099_db_user:sagar_sagr@cluster0.2h1q2w8.mongodb.net/?appName=Cluster0&tlsAllowInvalidCertificates=true")
ADMIN_ID = int(os.environ.get("ADMIN_ID", "5911965767"))
ENV_PAY_API_KEY = os.environ.get("PAY_API_KEY", "fam_033b59e4dd2939d03fda4cc662bde81606568e79").strip()

# इंस्ट्रक्शन में दिखाए जाने वाले उदाहरण UTR (इन्हें यूज़र भेजेगा तो बॉट रिजेक्ट करेगा)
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

broadcast_control = {"is_running": False}
admin_states = {}
user_txn_states = {}
batch_sessions = {}

def is_admin(user_id: int) -> bool:
    return int(user_id) == int(ADMIN_ID)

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
    if existing:
        return (
            False,
            "⚠️ <b>यह UTR पहले ही इस्तेमाल हो चुका है! / Duplicate UTR!</b>\n\n"
            "एक UTR नंबर सिर्फ़ एक बार मान्य है। कृपया नया और सही 12 अंकों का UTR भेजें।\n\n"
            "This UTR has already been used. Please send a fresh, valid 12-digit UTR."
        )

    return True, cleaned

# ----------------- SETTINGS & GATEWAY HELPERS -----------------
def get_ad_status():
    try:
        st = settings_col.find_one({"_id": "ad_status"})
        if st:
            return st.get("status", True)
    except Exception as e:
        print(f"DB Error (get_ad_status): {e}")
    return True

def get_pay_enabled():
    try:
        st = settings_col.find_one({"_id": "pay_enabled"})
        if st:
            return st.get("status", True)
    except Exception:
        pass
    return True

def get_earn_enabled():
    try:
        st = settings_col.find_one({"_id": "earn_enabled"})
        if st:
            return st.get("status", True)
    except Exception:
        pass
    return True

def get_pay_mode():
    try:
        st = settings_col.find_one({"_id": "pay_mode"})
        if st and st.get("mode") in ["manual", "gateway"]:
            return st.get("mode")
    except Exception:
        pass
    return "manual"

def get_pay_api_key() -> str:
    try:
        st = settings_col.find_one({"_id": "pay_api_key"})
        if st and st.get("api_key"):
            return str(st["api_key"]).strip()
    except Exception:
        pass
    return ENV_PAY_API_KEY

def mask_api_key(key: str) -> str:
    if not key:
        return "Not Set"
    if len(key) <= 6:
        return "*" * len(key)
    return f"{key[:4]}...{key[-4:]}"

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
    """
    Returns 'ads', 'paid', or 'default' (follows global settings).
    """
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
    return title, price

def has_paid_access(user_id: int, item_id: str) -> bool:
    return paid_access_col.find_one({"user_id": user_id, "item_id": item_id}) is not None

def grant_paid_access(user_id: int, item_id: str, item_type: str, mode: str = "manual"):
    paid_access_col.update_one(
        {"user_id": user_id, "item_id": item_id},
        {"$set": {"user_id": user_id, "item_id": item_id, "item_type": item_type, "paid_at": time.time(), "mode": mode}},
        upsert=True
    )

def build_auto_qr_bytes(upi_payload: str) -> io.BytesIO | None:
    """
    Generates a QR code PNG in-memory if `qrcode` + `Pillow` are installed; returns None otherwise.
    """
    try:
        import qrcode
        qr = qrcode.QRCode(version=1, box_size=8, border=3)
        qr.add_data(upi_payload)
        qr.make(fit=True)
        img = qr.make_image(fill_color="black", back_color="white")
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        buf.seek(0)
        buf.name = "payment_qr.png"
        return buf
    except Exception:
        return None

async def create_gateway_payment(order_id: str, amount: int, title: str) -> dict:
    """
    Prepares automatic gateway payment info using configured API key.
    """
    api_key = get_pay_api_key()
    upi_id = get_upi_id()
    upi_uri = f"upi://pay?pa={upi_id}&pn={requests.utils.quote(title[:40])}&am={amount}&cu=INR&tn={order_id}"
    qr_buf = await asyncio.to_thread(build_auto_qr_bytes, upi_uri)
    return {
        "has_api_key": bool(api_key),
        "upi_uri": upi_uri,
        "qr_buf": qr_buf,
        "gateway_ref": f"GW_{order_id}"
    }

async def verify_gateway_payment(order_id: str) -> bool:
    """
    Checks gateway order status. Returns True if marked paid in DB (e.g., via webhook/API/test).
    """
    doc = await asyncio.to_thread(pending_payments_col.find_one, {"_id": order_id})
    return bool(doc and doc.get("status") == "paid")

async def approve_order_and_deliver(context: ContextTypes.DEFAULT_TYPE, order: dict, mode: str = "manual"):
    order_id = order["_id"]
    target_uid = int(order["user_id"])
    item_id = order["item_id"]
    item_type = order["item_type"]

    await asyncio.to_thread(pending_payments_col.update_one, {"_id": order_id}, {"$set": {"status": "paid"}})
    await asyncio.to_thread(grant_paid_access, target_uid, item_id, item_type, mode)

    await context.bot.send_message(
        chat_id=target_uid,
        text="✅ <b>Payment Approved!</b> आपकी file भेजी जा रही है। अगली बार /myfiles या link से बिना payment के दोबारा मँगवा सकते हैं।",
        parse_mode="HTML"
    )
    await send_requested_item_direct(context, target_uid, {"id": item_id, "type": item_type})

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
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if not user:
        return
    user_id = user.id

    try:
        await asyncio.to_thread(
            requests.get,
            "https://app.adsgalaxy.online/api/bot/integration/235/sysbraLOEEQ6ocZK8-yIK9YtHvcJRsLL366eNluVp-Y",
            params={"user_id": user_id},
            timeout=3
        )
    except Exception as e:
        print(f"Ads Galaxy Ping Error: {e}")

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
    if is_callback:
        try:
            await update.callback_query.answer()
        except Exception:
            pass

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
            if item_mode == "paid":
                use_paid, use_ads = True, False
            elif item_mode == "ads":
                use_paid, use_ads = False, True
            else:
                use_paid, use_ads = get_pay_enabled(), get_ad_status()

            if use_paid:
                already_paid = await asyncio.to_thread(has_paid_access, user_id, base_id)
                if already_paid:
                    await send_response("✅ <b>Access Verified!</b> आपने इस item के लिए पहले से payment कर दिया है, file भेजी जा रही है...")
                    await send_requested_item_direct(context, user_id, session_info)
                    return

                title, price = await asyncio.to_thread(get_item_title_and_price, base_id, item_type)
                if price is None:
                    await send_response("⚠️ <b>Price Not Set Yet!</b> Admin ने अभी इस item का price set नहीं किया है।")
                    return

                mode = get_pay_mode()
                order_id = f"ORD_{uuid.uuid4().hex[:10].upper()}"
                safe_title = html.escape(title)
                safe_upi = html.escape(get_upi_id())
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

                if mode == "manual":
                    user_txn_states[user_id] = order_id
                    qr_photo_id = get_qr_photo_id()
                    pay_text = (
                        f"💳 <b>UPI Payment Details</b>\n"
                        f"━━━━━━━━━━━━━━━━━━\n"
                        f"🎬 <b>Item:</b> {safe_title}\n"
                        f"💰 <b>Price:</b> ₹{price}\n"
                        f"📲 <b>UPI ID:</b> <code>{safe_upi}</code>\n"
                        f"🆔 <b>Order ID:</b> <code>{safe_order}</code>\n"
                        f"━━━━━━━━━━━━━━━━━━\n\n"
                        f"1️⃣ ऊपर दिए गए QR या UPI ID पर ठीक <b>₹{price}</b> payment करें।\n"
                        f"2️⃣ Payment के बाद केवल <b>12 अंकों का UTR / TXN ID</b> भेजें या <b>Payment Screenshot</b> भेजें।\n"
                        f"3️⃣ <b>मूवी या फ़ाइल का नाम न लिखें</b> — केवल 12 अंकों का नंबर ही स्वीकार होगा।\n"
                        f"   <i>(उदाहरण के लिए: <code>412345678901</code> या <code>609876543210</code> — यह सिर्फ़ उदाहरण है, कॉपी-पेस्ट न करें।)</i>\n"
                        f"4️⃣ एक बार approve होने पर इस item के लिए दोबारा payment नहीं करना होगा।\n\n"
                        f"────────────────────\n\n"
                        f"1. Pay exact <b>₹{price}</b> via the QR or UPI ID above.\n"
                        f"2. After payment, send <b>only the 12-digit UTR / TXN ID</b> or a <b>Payment Screenshot</b>.\n"
                        f"3. <b>Do not type movie or file names</b> — digits only for text UTR.\n"
                        f"   <i>(Example only: <code>412345678901</code> or <code>609876543210</code> — do not copy-paste examples.)</i>\n"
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
                else:
                    gw_info = await create_gateway_payment(order_id, int(price), title)
                    if not gw_info["has_api_key"]:
                        await send_response(
                            "⚠️ <b>Automatic Gateway API Key Not Set!</b> Admin को <code>/setapikey</code> से API key सेट करनी होगी।"
                        )
                        return

                    kb = InlineKeyboardMarkup([
                        [InlineKeyboardButton("🔄 Check Auto Payment Status", callback_data=f"pay_gw_check:{order_id}")]
                    ])
                    gw_text = (
                        f"⚡ <b>Automatic Gateway Payment</b>\n"
                        f"━━━━━━━━━━━━━━━━━━\n"
                        f"🎬 <b>Item:</b> {safe_title}\n"
                        f"💰 <b>Price:</b> ₹{price}\n"
                        f"📲 <b>UPI ID:</b> <code>{safe_upi}</code>\n"
                        f"🆔 <b>Order ID:</b> <code>{safe_order}</code>\n"
                        f"━━━━━━━━━━━━━━━━━━\n\n"
                        f"QR या UPI से <b>₹{price}</b> payment करें और फिर नीचे <b>Check Auto Payment Status</b> दबाएँ।"
                    )
                    if gw_info["qr_buf"]:
                        await context.bot.send_photo(
                            chat_id=user_id,
                            photo=gw_info["qr_buf"],
                            caption=gw_text,
                            reply_markup=kb,
                            parse_mode="HTML"
                        )
                    else:
                        await send_response(gw_text, reply_markup=kb)
                    return

            if not use_ads:
                await send_requested_item_direct(context, user_id, session_info)
                return

            keyboard = [[InlineKeyboardButton("🎬 Watch Ad Now to Unlock", web_app=WebAppInfo(url=MINI_APP_URL))]]
            await send_response(
                "🔒 <b>File Locked!</b>\n\n"
                "👉 <b>Click below</b> to watch a quick ad and unlock your file instantly:",
                reply_markup=InlineKeyboardMarkup(keyboard)
            )
            return

    await send_response(
        "👋 <b>Welcome to Veronica Bot!</b>\n\n"
        "✨ Open a valid file link to get your content safely, या अपनी purchased files देखने के लिए /myfiles भेजें।"
    )

async def send_requested_item_direct(context, user_id, session):
    item_id = session["id"]
    item_type = session["type"]

    exists_type, _ = await asyncio.to_thread(item_exists, item_id)
    if not exists_type:
        await context.bot.send_message(
            chat_id=user_id,
            text="⚠️ यह file या batch अब उपलब्ध नहीं है।"
        )
        return

    try:
        warn_msg = await context.bot.send_message(
            chat_id=user_id,
            text=WARNING_TEXT,
            parse_mode="HTML"
        )
        if warn_msg:
            asyncio.create_task(delete_message_after_delay(context, user_id, warn_msg.message_id, DELETE_TIME_SECONDS))

        if item_type == "single":
            doc = await asyncio.to_thread(files_col.find_one, {"_id": item_id})
            if doc:
                itype = doc.get("item_type")
                orig_cap = doc.get("caption") or None

                sent_msg = None
                if itype == "text":
                    sent_msg = await context.bot.send_message(chat_id=user_id, text=doc.get("text", ""))
                elif itype == "photo":
                    sent_msg = await context.bot.send_photo(chat_id=user_id, photo=doc["file_id"], caption=orig_cap)
                elif itype == "video":
                    sent_msg = await context.bot.send_video(chat_id=user_id, video=doc["file_id"], caption=orig_cap)
                else:
                    sent_msg = await context.bot.send_document(chat_id=user_id, document=doc["file_id"], caption=orig_cap)

                if sent_msg:
                    asyncio.create_task(delete_message_after_delay(context, user_id, sent_msg.message_id, DELETE_TIME_SECONDS))

        elif item_type == "batch":
            batch_doc = await asyncio.to_thread(batch_col.find_one, {"_id": item_id})
            if batch_doc:
                for f_id in batch_doc.get("files", []):
                    doc = await asyncio.to_thread(files_col.find_one, {"_id": f_id})
                    if doc:
                        itype = doc.get("item_type")
                        orig_cap = doc.get("caption") or None

                        sent_msg = None
                        if itype == "text":
                            sent_msg = await context.bot.send_message(chat_id=user_id, text=doc.get("text", ""))
                        elif itype == "photo":
                            sent_msg = await context.bot.send_photo(chat_id=user_id, photo=doc["file_id"], caption=orig_cap)
                        elif itype == "video":
                            sent_msg = await context.bot.send_video(chat_id=user_id, video=doc["file_id"], caption=orig_cap)
                        else:
                            sent_msg = await context.bot.send_document(chat_id=user_id, document=doc["file_id"], caption=orig_cap)

                        if sent_msg:
                            asyncio.create_task(delete_message_after_delay(context, user_id, sent_msg.message_id, DELETE_TIME_SECONDS))
                        await asyncio.sleep(0.5)

        if get_earn_enabled():
            current_earn_link = get_current_earn_link()
            earn_keyboard = [[InlineKeyboardButton("🔥 Earn Extra Money / Passive Income", url=current_earn_link)]]
            await context.bot.send_message(
                chat_id=user_id,
                text="💰 <b>Want to earn passive income online?</b>\n\nClick the button below to join tasks and start earning:",
                reply_markup=InlineKeyboardMarkup(earn_keyboard),
                parse_mode="HTML"
            )

    except Exception as e:
        print(f"Delivery Error: {e}")

# ----------------- /myfiles (USER PURCHASED FILES) -----------------
async def my_files_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id

    purchases = await asyncio.to_thread(lambda: list(paid_access_col.find({"user_id": uid})))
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

    async def safe_update_query_msg(text_str, kb=None):
        if query.message:
            try:
                if query.message.photo:
                    await query.message.edit_caption(caption=text_str, reply_markup=kb, parse_mode="HTML")
                else:
                    await query.message.edit_text(text=text_str, reply_markup=kb, parse_mode="HTML")
                return
            except Exception:
                pass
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

    if data.startswith("pay_gw_check:"):
        order_id = data.split(":", 1)[1].strip()
        order = await asyncio.to_thread(pending_payments_col.find_one, {"_id": order_id})
        if not order or int(order.get("user_id", 0)) != int(uid):
            await context.bot.send_message(chat_id=uid, text="❌ Order not found.")
            return

        is_paid = await verify_gateway_payment(order_id)
        if is_paid:
            await asyncio.to_thread(grant_paid_access, uid, order["item_id"], order["item_type"], "gateway")
            await asyncio.to_thread(pending_payments_col.update_one, {"_id": order_id}, {"$set": {"status": "paid"}})
            await safe_update_query_msg("✅ <b>Payment Confirmed!</b> File भेजी जा रही है...")
            await send_requested_item_direct(context, uid, {"id": order["item_id"], "type": order["item_type"]})
        else:
            await context.bot.send_message(chat_id=uid, text="⏳ Payment अभी pending या unverified है।")
        return

    # Strictly admin-only callbacks below
    if not is_admin(uid):
        return

    if data.startswith("test_gw_pay:"):
        test_order_id = data.split(":", 1)[1].strip()
        await asyncio.to_thread(pending_payments_col.update_one, {"_id": test_order_id}, {"$set": {"status": "paid"}})
        await safe_update_query_msg(
            f"🧪 <b>Test Gateway Paid Simulated!</b>\nOrder: <code>{html.escape(test_order_id)}</code>\nअब आप 'Check Test Status' दबाकर verification flow देख सकते हैं (बिना कोई file भेजे)।",
            InlineKeyboardMarkup([
                [InlineKeyboardButton("🔄 Check Test Status", callback_data=f"test_gw_chk:{test_order_id}")],
                [InlineKeyboardButton("🔁 New Test QR", callback_data="test_gw_new")]
            ])
        )
        return

    if data.startswith("test_gw_chk:"):
        test_order_id = data.split(":", 1)[1].strip()
        is_paid = await verify_gateway_payment(test_order_id)
        status_str = "PAID ✅" if is_paid else "PENDING ⏳"
        await safe_update_query_msg(
            f"🧪 <b>Test Status Result</b>\nOrder: <code>{html.escape(test_order_id)}</code>\nStatus: <b>{status_str}</b>",
            InlineKeyboardMarkup([
                [InlineKeyboardButton("✅ Simulate Paid", callback_data=f"test_gw_pay:{test_order_id}")],
                [InlineKeyboardButton("🔁 New Test QR", callback_data="test_gw_new")]
            ])
        )
        return

    if data == "test_gw_new":
        await run_admin_gateway_test(uid, context, amount=10, edit_msg=query.message)
        return

    if data.startswith("adm_pay_ok:"):
        order_id = data.split(":", 1)[1].strip()
        order = await asyncio.to_thread(pending_payments_col.find_one, {"_id": order_id})
        if not order:
            await context.bot.send_message(chat_id=ADMIN_ID, text="⚠️ Order not found.")
            return

        await approve_order_and_deliver(context, order, mode="manual")
        done_text = f"✅ Approved Order <code>{html.escape(order_id)}</code> for user <code>{order['user_id']}</code>."
        await safe_update_query_msg(done_text)
        return

    if data.startswith("adm_pay_no:"):
        order_id = data.split(":", 1)[1].strip()
        order = await asyncio.to_thread(pending_payments_col.find_one, {"_id": order_id})
        if order:
            await asyncio.to_thread(pending_payments_col.update_one, {"_id": order_id}, {"$set": {"status": "rejected"}})
            await context.bot.send_message(
                chat_id=order["user_id"],
                text=f"❌ Payment (<code>{html.escape(order_id)}</code>) approve नहीं हो सका। सही payment और 12-अंकों का UTR / Screenshot के साथ दोबारा try करें।",
                parse_mode="HTML"
            )
        rej_text = f"❌ Rejected Order <code>{html.escape(order_id)}</code>."
        await safe_update_query_msg(rej_text)
        return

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
        {"$set": {"_id": uid, "username": (user.username or "").lower(), "full_name": user.full_name or ""}},
        upsert=True
    )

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

    # 2. User TXN ID / Screenshot payment proof flow
    raw_text = (msg.text or "").strip()
    has_photo = bool(msg.photo)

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
            f"⚡ <b>Quick Allow:</b> <code>/allow {uid}</code>"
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

# ----------------- ADMIN COMMANDS (STRICTLY ADMIN_ID ONLY) -----------------
async def run_admin_gateway_test(admin_uid: int, context: ContextTypes.DEFAULT_TYPE, amount: int = 10, edit_msg=None):
    test_order_id = f"TEST_{uuid.uuid4().hex[:8].upper()}"
    await asyncio.to_thread(
        pending_payments_col.insert_one,
        {
            "_id": test_order_id,
            "user_id": admin_uid,
            "user_tag": "Admin Test",
            "username": "",
            "item_id": "TEST_ITEM",
            "item_type": "test",
            "amount": amount,
            "mode": "gateway",
            "status": "pending",
            "created_at": time.time()
        }
    )
    gw_info = await create_gateway_payment(test_order_id, amount, "Admin Gateway Test")
    kb = InlineKeyboardMarkup([
        [
            InlineKeyboardButton("✅ Simulate Paid", callback_data=f"test_gw_pay:{test_order_id}"),
            InlineKeyboardButton("🔄 Check Test Status", callback_data=f"test_gw_chk:{test_order_id}")
        ],
        [InlineKeyboardButton("🔁 New Test QR", callback_data="test_gw_new")]
    ])
    text = (
        f"🧪 <b>Admin Automatic Gateway Test</b>\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"🔑 <b>API Key:</b> <code>{html.escape(mask_api_key(get_pay_api_key()))}</code>\n"
        f"📲 <b>UPI ID:</b> <code>{html.escape(get_upi_id())}</code>\n"
        f"💰 <b>Test Amount:</b> ₹{amount}\n"
        f"🆔 <b>Test Order:</b> <code>{html.escape(test_order_id)}</code>\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"यहाँ से आप QR और status check flow टेस्ट कर सकते हैं।"
    )
    if edit_msg:
        try:
            if edit_msg.photo:
                await edit_msg.edit_caption(caption=text, reply_markup=kb, parse_mode="HTML")
            else:
                await edit_msg.edit_text(text=text, reply_markup=kb, parse_mode="HTML")
            return
        except Exception:
            pass

    if gw_info["qr_buf"]:
        await context.bot.send_photo(chat_id=admin_uid, photo=gw_info["qr_buf"], caption=text, reply_markup=kb, parse_mode="HTML")
    else:
        await context.bot.send_message(chat_id=admin_uid, text=text, reply_markup=kb, parse_mode="HTML")

async def test_pay_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return
    amt = 10
    if context.args:
        try:
            parsed = int(float(context.args[0].strip()))
            if parsed > 0:
                amt = parsed
        except ValueError:
            pass
    await run_admin_gateway_test(update.effective_user.id, context, amount=amt)

async def set_api_key_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return
    if not context.args:
        await update.message.reply_text(
            f"⚠️ Use: <code>/setapikey &lt;your_api_key&gt;</code>\nCurrent: <code>{html.escape(mask_api_key(get_pay_api_key()))}</code>",
            parse_mode="HTML"
        )
        return
    key_val = " ".join(context.args).strip()
    await asyncio.to_thread(
        lambda: settings_col.update_one({"_id": "pay_api_key"}, {"$set": {"api_key": key_val}}, upsert=True)
    )
    await update.message.reply_text(
        f"✅ <b>Gateway API Key Saved!</b> (<code>{html.escape(mask_api_key(key_val))}</code>)",
        parse_mode="HTML"
    )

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
        target_order = await asyncio.to_thread(
            pending_payments_col.find_one,
            {"txn_id": {"$regex": f"^{re.escape(raw_key)}$", "$options": "i"}}
        )

    if not target_order:
        await update.message.reply_text(
            f"⚠️ <code>{html.escape(raw_key)}</code> के लिए कोई order/user नहीं मिला।",
            parse_mode="HTML"
        )
        return

    await approve_order_and_deliver(context, target_order, mode="manual_allow")
    await update.message.reply_text(
        f"✅ User <code>{target_order['user_id']}</code> को Order <code>{html.escape(target_order['_id'])}</code> के लिए allow कर दिया गया है और file भेज दी गई है।",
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
        f"/allow &lt;@username | txn_id | user_id&gt; - Allow user &amp; send file\n"
        f"/stats - Total users, files &amp; batches\n"
        f"/genlink - Reply to file/message to get single link\n"
        f"/batch - Start/finish multi-file batch link\n"
        f"/setprice &lt;id&gt; &lt;rupees&gt; - Set price manually\n"
        f"/setmode &lt;id&gt; ads|paid|default - Per-link mode\n"
        f"/togglepay - ON/OFF Paid mode (<code>{get_pay_enabled()}</code>)\n"
        f"/setpaymode manual|gateway - Switch mode (<code>{html.escape(get_pay_mode())}</code>)\n"
        f"/setapikey &lt;key&gt; - Set gateway API key (<code>{html.escape(mask_api_key(get_pay_api_key()))}</code>)\n"
        f"/testpay [amount] - Admin-only automatic gateway test\n"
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

async def set_price_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return
    if len(context.args) < 2:
        await update.message.reply_text("⚠️ Use: /setprice &lt;file_or_batch_id&gt; &lt;amount&gt;", parse_mode="HTML")
        return
    item_id = context.args[0].strip()
    try:
        amount = int(float(context.args[1].strip()))
        if amount <= 0:
            raise ValueError()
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
    u_cnt, f_cnt, b_cnt, p_cnt = await asyncio.gather(
        asyncio.to_thread(users_col.count_documents, {}),
        asyncio.to_thread(files_col.count_documents, {}),
        asyncio.to_thread(batch_col.count_documents, {}),
        asyncio.to_thread(paid_access_col.count_documents, {})
    )
    await update.message.reply_text(
        f"📊 <b>Stats:</b>\n👥 Users: {u_cnt}\n📁 Files: {f_cnt}\n📦 Batches: {b_cnt}\n💳 Paid Accesses: {p_cnt}",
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
    app = ApplicationBuilder().token(TOKEN).build()

    if app.job_queue:
        app.job_queue.run_repeating(cleanup_old_records, interval=43200, first=15)

    # User commands
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("myfiles", my_files_command))

    # Admin-only commands
    app.add_handler(CommandHandler("admin", admin_panel))
    app.add_handler(CommandHandler("allow", allow_user_cmd))
    app.add_handler(CommandHandler("toggleearn", toggle_earn_cmd))
    app.add_handler(CommandHandler("togglead", toggle_ad))
    app.add_handler(CommandHandler("togglepay", toggle_pay_cmd))
    app.add_handler(CommandHandler("setpaymode", set_pay_mode_cmd))
    app.add_handler(CommandHandler("setapikey", set_api_key_cmd))
    app.add_handler(CommandHandler("testpay", test_pay_cmd))
    app.add_handler(CommandHandler("setmode", set_mode_cmd))
    app.add_handler(CommandHandler("setupi", set_upi_cmd))
    app.add_handler(CommandHandler("setqr", set_qr_cmd))
    app.add_handler(CommandHandler("setprice", set_price_cmd))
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

    print("Bot started successfully with complete code.")
    app.run_polling(drop_pending_updates=True)

if __name__ == "__main__":
    main()
