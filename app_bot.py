import os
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

WARNING_TEXT = (
    "⚠️ 𝗪𝗔𝗥𝗡𝗜𝗡𝗚 ⚠️\n\n"
    "𝗕𝗲𝗳𝗼𝗿𝗲 𝗗𝗼𝘄𝗻𝗹𝗼𝗮𝗱𝗶𝗻𝗴 𝘁𝗵𝗲 𝗠𝗼𝘃𝗶𝗲/𝗙𝗶𝗹𝗲(𝘀) 𝗣𝗹𝗲𝗮𝘀𝗲 𝗙𝗼𝗿𝘄𝗮𝗿𝗱 𝗧𝗵𝗲𝗺 𝘁𝗼 "
    "𝗦𝗮𝘃𝗲𝗱 𝗠𝗲𝘀𝘀𝗮𝗴𝗲𝘀 𝗼𝗿 𝗔𝗻𝗼𝘁𝗵𝗲𝗿 𝗖𝗵𝗮𝘁, 𝗛𝗲𝗿𝗲 𝗧𝗵𝗲𝘆 𝗪𝗶𝗹𝗹 𝗕𝗲 𝗗𝗲𝗹𝗲𝘁𝗲𝗱 𝗜𝗻 𝟮𝟰 𝗛𝗼𝘂𝗿𝘀 "
    "𝗧𝗼 𝗔𝘃𝗼𝗶𝗱 𝗖𝗼𝗽𝘆𝗿𝗶𝗴𝗵𝘁 𝗶𝘀𝘀𝘂𝗲𝘀"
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

def clean_label(raw_text: str, fallback: str, max_len: int = 35) -> str:
    txt = (raw_text or "").replace("\n", " ").replace("**", "").replace("`", "").strip()
    if not txt or txt.startswith("http://") or txt.startswith("https://") or txt.startswith("t.me/"):
        txt = fallback
    return txt[:max_len]

def item_exists(item_id: str):
    fdoc = files_col.find_one({"_id": item_id})
    if fdoc:
        return "single", fdoc
    bdoc = batch_col.find_one({"_id": item_id})
    if bdoc:
        return "batch", bdoc
    return None, None

# ----------------- SETTINGS HELPERS -----------------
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

def get_pay_mode():
    try:
        st = settings_col.find_one({"_id": "pay_mode"})
        if st and st.get("mode") in ["manual", "gateway"]:
            return st.get("mode")
    except Exception:
        pass
    return "manual"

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

async def verify_gateway_payment(order_id: str) -> bool:
    """
    यहाँ अपना Payment Gateway (Razorpay / Cashfree / आदि) का ऑटो-वेरिफिकेशन API कॉल जोड़ें।
    सफल पेमेंट होने पर True रिटर्न करें।
    """
    doc = pending_payments_col.find_one({"_id": order_id})
    return bool(doc and doc.get("status") == "paid")

# ----------------- UTILITIES & CLEANUP -----------------
async def delete_message_after_delay(context: ContextTypes.DEFAULT_TYPE, chat_id: int, message_id: int, delay: int):
    await asyncio.sleep(delay)
    try:
        await context.bot.delete_message(chat_id=chat_id, message_id=message_id)
    except Exception as e:
        print(f"❌ Failed to auto-delete message: {e}")

async def cleanup_old_records(context: ContextTypes.DEFAULT_TYPE):
    """हर 3 दिन पुराने broadcast_history और pending_payments रिकॉर्ड्स साफ करता है ताकि MongoDB हल्का रहे।"""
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
        if not await asyncio.to_thread(users_col.find_one, {"_id": user_id}):
            await asyncio.to_thread(users_col.insert_one, {"_id": user_id})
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

            if get_pay_enabled():
                already_paid = await asyncio.to_thread(has_paid_access, user_id, base_id)
                if already_paid:
                    await send_response("✅ <b>Access Verified!</b> आपने इस item के लिए पहले से payment कर दिया है, file भेजी जा रही है...")
                    await send_requested_item_direct(context, user_id, session_info)
                    return

                title, price = get_item_title_and_price(base_id, item_type)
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
                        "item_id": base_id,
                        "item_type": item_type,
                        "amount": price,
                        "mode": mode,
                        "status": "pending",
                        "created_at": time.time()
                    }
                )

                if mode == "manual":
                    qr_photo_id = get_qr_photo_id()
                    pay_text = (
                        f"💳 <b>UPI Payment Details</b>\n"
                        f"━━━━━━━━━━━━━━━━━━\n"
                        f"🎬 <b>Item:</b> {safe_title}\n"
                        f"💰 <b>Price:</b> ₹{price}\n"
                        f"📲 <b>UPI ID:</b> <code>{safe_upi}</code>\n"
                        f"🆔 <b>Order ID:</b> <code>{safe_order}</code>\n"
                        f"━━━━━━━━━━━━━━━━━━\n\n"
                        f"1️⃣ ऊपर दिए गए QR या UPI ID पर <b>₹{price}</b> payment करें।\n"
                        f"2️⃣ Payment के बाद नीचे <b>Confirm This Payment</b> दबाएँ और अपनी <b>TXN ID</b> भेजें।\n"
                        f"3️⃣ एक बार confirm होने पर इस item के लिए दोबारा payment नहीं करना होगा।"
                    )
                    kb = InlineKeyboardMarkup([
                        [InlineKeyboardButton("✅ Confirm This Payment", callback_data=f"pay_manual_req:{order_id}")]
                    ])
                    if qr_photo_id:
                        await context.bot.send_photo(
                            chat_id=user_id,
                            photo=qr_photo_id,
                            caption=pay_text,
                            reply_markup=kb,
                            parse_mode="HTML"
                        )
                    else:
                        await send_response(pay_text, reply_markup=kb)
                    return
                else:
                    kb = InlineKeyboardMarkup([
                        [InlineKeyboardButton("🔄 Check Auto Payment Status", callback_data=f"pay_gw_check:{order_id}")]
                    ])
                    await send_response(
                        f"⚡ <b>Instant Gateway Payment</b>\n"
                        f"━━━━━━━━━━━━━━━━━━\n"
                        f"🎬 <b>Item:</b> {safe_title}\n"
                        f"💰 <b>Price:</b> ₹{price}\n"
                        f"🆔 <b>Order ID:</b> <code>{safe_order}</code>\n"
                        f"━━━━━━━━━━━━━━━━━━\n\n"
                        f"Payment complete होने के बाद नीचे <b>Check Auto Payment Status</b> दबाएँ। Automatic verification होते ही file मिल जाएगी।",
                        reply_markup=kb
                    )
                    return

            if not get_ad_status():
                await send_requested_item_direct(context, user_id, session_info)
                return

            keyboard = [[InlineKeyboardButton("🎬 Watch Ad Now to Unlock", web_app=WebAppInfo(url=MINI_APP_URL))]]
            await send_response(
                "🔒 <b>File Locked!</b>\n\n"
                "👉 <b>Click below</b> to watch a quick ad and unlock your file instantly:",
                reply_markup=InlineKeyboardMarkup(keyboard)
            )
            return

    recent_batches = list(batch_col.find().limit(6))
    recent_files = list(files_col.find().limit(8))
    list_lines = []
    buttons = []

    for b in recent_batches:
        bid = b["_id"]
        btitle = clean_label(b.get("title") or "", f"Batch ({bid})", 30)
        bprice = b.get("price")
        price_str = f"₹{bprice}" if bprice is not None else "Price Not Set"
        list_lines.append(f"📦 {html.escape(btitle)} — <b>{html.escape(price_str)}</b>")
        btn_price = f"₹{bprice}" if bprice is not None else "Set Price"
        buttons.append([InlineKeyboardButton(f"📦 {btitle[:22]} ({btn_price})", url=f"https://t.me/{BOT_USERNAME}?start={bid}")])

    for f in recent_files:
        fid = f["_id"]
        ftitle = clean_label(f.get("title") or f.get("caption") or f.get("text") or "", f"File ({fid})", 30)
        fprice = f.get("price")
        price_str = f"₹{fprice}" if fprice is not None else "Price Not Set"
        list_lines.append(f"🎬 {html.escape(ftitle)} — <b>{html.escape(price_str)}</b>")
        btn_price = f"₹{fprice}" if fprice is not None else "Set Price"
        buttons.append([InlineKeyboardButton(f"🎬 {ftitle[:22]} ({btn_price})", url=f"https://t.me/{BOT_USERNAME}?start={fid}")])

    catalog_text = "\n".join(list_lines) if list_lines else "No items available right now."
    await send_response(
        f"👋 <b>Welcome to Veronica Bot!</b>\n\n"
        f"📋 <b>Available Items:</b>\n{catalog_text}\n\n"
        f"✨ Tap any item below या direct link open करें। /myfiles से अपनी purchased files देखें।",
        reply_markup=InlineKeyboardMarkup(buttons[:10]) if buttons else None
    )

async def send_requested_item_direct(context, user_id, session):
    item_id = session["id"]
    item_type = session["type"]

    exists_type, _ = await asyncio.to_thread(item_exists, item_id)
    if not exists_type:
        await context.bot.send_message(
            chat_id=user_id,
            text="⚠️ यह file या batch अब उपलब्ध नहीं है (deleted)।"
        )
        return

    try:
        if item_type == "single":
            doc = await asyncio.to_thread(files_col.find_one, {"_id": item_id})
            if doc:
                itype = doc.get("item_type")
                orig_cap = doc.get("caption", "")
                full_caption = f"{orig_cap}\n\n{WARNING_TEXT}".strip() if orig_cap else WARNING_TEXT

                sent_msg = None
                if itype == "text":
                    sent_msg = await context.bot.send_message(chat_id=user_id, text=f"{doc['text']}\n\n{WARNING_TEXT}")
                elif itype == "photo":
                    sent_msg = await context.bot.send_photo(chat_id=user_id, photo=doc["file_id"], caption=full_caption)
                elif itype == "video":
                    sent_msg = await context.bot.send_video(chat_id=user_id, video=doc["file_id"], caption=full_caption)
                else:
                    sent_msg = await context.bot.send_document(chat_id=user_id, document=doc["file_id"], caption=full_caption)

                if sent_msg:
                    asyncio.create_task(delete_message_after_delay(context, user_id, sent_msg.message_id, DELETE_TIME_SECONDS))

        elif item_type == "batch":
            batch_doc = await asyncio.to_thread(batch_col.find_one, {"_id": item_id})
            if batch_doc:
                for f_id in batch_doc.get("files", []):
                    doc = await asyncio.to_thread(files_col.find_one, {"_id": f_id})
                    if doc:
                        itype = doc.get("item_type")
                        orig_cap = doc.get("caption", "")
                        full_caption = f"{orig_cap}\n\n{WARNING_TEXT}".strip() if orig_cap else WARNING_TEXT

                        sent_msg = None
                        if itype == "text":
                            sent_msg = await context.bot.send_message(chat_id=user_id, text=f"{doc['text']}\n\n{WARNING_TEXT}")
                        elif itype == "photo":
                            sent_msg = await context.bot.send_photo(chat_id=user_id, photo=doc["file_id"], caption=full_caption)
                        elif itype == "video":
                            sent_msg = await context.bot.send_video(chat_id=user_id, video=doc["file_id"], caption=full_caption)
                        else:
                            sent_msg = await context.bot.send_document(chat_id=user_id, document=doc["file_id"], caption=full_caption)

                        if sent_msg:
                            asyncio.create_task(delete_message_after_delay(context, user_id, sent_msg.message_id, DELETE_TIME_SECONDS))
                        await asyncio.sleep(0.5)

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

# ----------------- /myfiles (USER PURCHASED FILES + ADMIN FILE MANAGER) -----------------
async def my_files_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id

    if uid == ADMIN_ID:
        files = list(files_col.find().limit(15))
        total_files = files_col.count_documents({})
        total_batches = batch_col.count_documents({})

        if not files:
            await update.message.reply_text("📂 Database में कोई file नहीं है।")
            return

        lines = [f"🗂 <b>Admin File Manager</b>", f"📊 Total Files: <code>{total_files}</code> | Batches: <code>{total_batches}</code>\n"]
        keyboard = []
        for idx, f in enumerate(files, 1):
            f_id = f["_id"]
            f_type = f.get("item_type", "file")
            name = clean_label(f.get("title") or f.get("caption") or f.get("text") or "", f_id, 35)
            price = f.get("price")
            p_txt = f"₹{price}" if price is not None else "Not Set"
            lines.append(f"{idx}. <b>{html.escape(name)}</b> (<code>{html.escape(f_id)}</code>) — {html.escape(f_type)} | {html.escape(p_txt)}")
            keyboard.append([InlineKeyboardButton(f"🗑️ Delete: {name[:20]} ({f_id})", callback_data=f"del_file_{f_id}")])

        keyboard.append([InlineKeyboardButton("⚠️ Clear ALL Files from DB", callback_data="del_all_files")])
        await update.message.reply_text("\n".join(lines), reply_markup=InlineKeyboardMarkup(keyboard), parse_mode="HTML")
        return

    purchases = list(paid_access_col.find({"user_id": uid}))
    valid_items = []
    for p in purchases:
        iid = p.get("item_id")
        itype, _ = item_exists(iid)
        if itype:
            title, _ = get_item_title_and_price(iid, itype)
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
    data = query.data
    uid = query.from_user.id

    if data.startswith("check_fsub_"):
        param = data.replace("check_fsub_", "", 1)
        unjoined = await check_force_sub(context.bot, uid)
        if unjoined:
            await query.answer("❌ Please join all required channels first!", show_alert=True)
        else:
            await query.answer("✅ Verified!")
            context.args = [param] if param not in ["NO_PARAM", "None"] else []
            await start(update, context)
        return

    if data.startswith("reget_paid:"):
        parts = data.split(":", 2)
        if len(parts) == 3:
            _, itype, iid = parts
            if has_paid_access(uid, iid):
                await query.answer("📥 Delivering your file...", show_alert=False)
                await send_requested_item_direct(context, uid, {"id": iid, "type": itype})
            else:
                await query.answer("⚠️ Access not found.", show_alert=True)
        return

    if data.startswith("pay_manual_req:"):
        order_id = data.split(":", 1)[1]
        order = pending_payments_col.find_one({"_id": order_id})
        if not order or order["user_id"] != uid:
            await query.answer("❌ Order not found.", show_alert=True)
            return

        user_txn_states[uid] = order_id
        await query.answer("✍️ Please send your TXN ID now!", show_alert=True)
        safe_order = html.escape(order_id)
        msg_txt = (
            f"✍️ <b>Enter Your TXN ID</b>\n\n"
            f"Order ID: <code>{safe_order}</code>\n"
            f"कृपया अपनी payment की <b>TXN ID (Transaction ID / UTR)</b> type करके send करें।"
        )
        try:
            await query.edit_message_caption(caption=msg_txt, parse_mode="HTML")
        except Exception:
            try:
                await query.edit_message_text(text=msg_txt, parse_mode="HTML")
            except Exception:
                pass
        return

    if data.startswith("pay_gw_check:"):
        order_id = data.split(":", 1)[1]
        order = pending_payments_col.find_one({"_id": order_id})
        if not order or order["user_id"] != uid:
            await query.answer("❌ Order not found.", show_alert=True)
            return

        is_paid = await verify_gateway_payment(order_id)
        if is_paid:
            grant_paid_access(uid, order["item_id"], order["item_type"], mode="gateway")
            pending_payments_col.update_one({"_id": order_id}, {"$set": {"status": "paid"}})
            await query.answer("✅ Payment Confirmed!", show_alert=True)
            await query.edit_message_text("✅ <b>Payment Confirmed!</b> File भेजी जा रही है...", parse_mode="HTML")
            await send_requested_item_direct(context, uid, {"id": order["item_id"], "type": order["item_type"]})
        else:
            await query.answer("⏳ Payment अभी pending या unverified है।", show_alert=True)
        return

    if uid != ADMIN_ID:
        await query.answer("⛔ Admin only.", show_alert=True)
        return

    if data.startswith("adm_pay_ok:"):
        order_id = data.split(":", 1)[1]
        order = pending_payments_col.find_one({"_id": order_id})
        if not order:
            await query.answer("Order not found.", show_alert=True)
            return

        pending_payments_col.update_one({"_id": order_id}, {"$set": {"status": "paid"}})
        grant_paid_access(order["user_id"], order["item_id"], order["item_type"], mode="manual")
        await query.answer("✅ Approved!", show_alert=True)
        await query.edit_message_text(f"✅ Approved Order <code>{html.escape(order_id)}</code> for user <code>{order['user_id']}</code>.", parse_mode="HTML")

        await context.bot.send_message(
            chat_id=order["user_id"],
            text="✅ <b>Payment Approved!</b> आपकी file भेजी जा रही है। अगली बार /myfiles या link से बिना payment के दोबारा मँगवा सकते हैं।",
            parse_mode="HTML"
        )
        await send_requested_item_direct(context, order["user_id"], {"id": order["item_id"], "type": order["item_type"]})
        return

    if data.startswith("adm_pay_no:"):
        order_id = data.split(":", 1)[1]
        order = pending_payments_col.find_one({"_id": order_id})
        if order:
            pending_payments_col.update_one({"_id": order_id}, {"$set": {"status": "rejected"}})
            await context.bot.send_message(
                chat_id=order["user_id"],
                text=f"❌ Payment (<code>{html.escape(order_id)}</code>) approve नहीं हो सका। सही payment और TXN ID के साथ दोबारा try करें।",
                parse_mode="HTML"
            )
        await query.answer("❌ Rejected.", show_alert=True)
        await query.edit_message_text(f"❌ Rejected Order <code>{html.escape(order_id)}</code>.", parse_mode="HTML")
        return

    if data.startswith("del_file_"):
        f_id = data.replace("del_file_", "", 1)
        res1 = files_col.delete_one({"_id": f_id})
        res2 = batch_col.delete_one({"_id": f_id})

        if res1.deleted_count > 0 or res2.deleted_count > 0:
            await query.answer(f"✅ {f_id} deleted!", show_alert=True)
        else:
            await query.answer("⚠️ Already deleted.", show_alert=True)

        files = list(files_col.find().limit(15))
        if not files:
            await query.message.edit_text("📂 Database अब पूरी तरह खाली है।")
            return

        lines = [f"🗂 <b>Admin File Manager</b> (Remaining: <code>{files_col.count_documents({})}</code>)\n"]
        keyboard = []
        for idx, f in enumerate(files, 1):
            fid = f["_id"]
            ftype = f.get("item_type", "file")
            name = clean_label(f.get("title") or f.get("caption") or f.get("text") or "", fid, 35)
            lines.append(f"{idx}. <b>{html.escape(name)}</b> (<code>{html.escape(fid)}</code>) — {html.escape(ftype)}")
            keyboard.append([InlineKeyboardButton(f"🗑️ Delete: {name[:20]} ({fid})", callback_data=f"del_file_{fid}")])

        keyboard.append([InlineKeyboardButton("⚠️ Clear ALL Files from DB", callback_data="del_all_files")])
        await query.message.edit_text("\n".join(lines), reply_markup=InlineKeyboardMarkup(keyboard), parse_mode="HTML")

    elif data == "del_all_files":
        files_col.delete_many({})
        batch_col.delete_many({})
        await query.answer("🗑️ All files cleared!", show_alert=True)
        await query.message.edit_text("🗑️ Database की सभी files और batches साफ़ कर दिए गए हैं!")

# ----------------- MESSAGE HANDLER (TXN ID & ADMIN) -----------------
async def handle_messages(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    if not msg or not msg.from_user:
        return
    uid = msg.from_user.id

    if uid in user_txn_states and msg.text:
        txn_id = msg.text.strip()
        order_id = user_txn_states.pop(uid)
        order = pending_payments_col.find_one({"_id": order_id})

        if not order:
            await msg.reply_text("⚠️ Order expired या नहीं मिला।")
            return

        pending_payments_col.update_one(
            {"_id": order_id},
            {"$set": {"txn_id": txn_id, "status": "txn_submitted", "submitted_at": time.time()}}
        )

        title, _ = get_item_title_and_price(order["item_id"], order["item_type"])
        admin_kb = InlineKeyboardMarkup([
            [
                InlineKeyboardButton("✅ Approve", callback_data=f"adm_pay_ok:{order_id}"),
                InlineKeyboardButton("❌ Reject", callback_data=f"adm_pay_no:{order_id}")
            ]
        ])

        await context.bot.send_message(
            chat_id=ADMIN_ID,
            text=(
                f"🧾 <b>Manual Payment TXN Submitted</b>\n"
                f"━━━━━━━━━━━━━━━━━━\n"
                f"👤 <b>User ID:</b> <code>{uid}</code>\n"
                f"🎬 <b>Item:</b> {html.escape(title)} (<code>{html.escape(order['item_id'])}</code>)\n"
                f"💰 <b>Amount:</b> ₹{order['amount']}\n"
                f"🆔 <b>Order ID:</b> <code>{html.escape(order_id)}</code>\n"
                f"🔢 <b>TXN ID:</b> <code>{html.escape(txn_id)}</code>"
            ),
            reply_markup=admin_kb,
            parse_mode="HTML"
        )

        await msg.reply_text(
            f"⏳ <b>TXN ID Received!</b>\n\n"
            f"TXN ID: <code>{html.escape(txn_id)}</code>\n"
            f"आपका payment verification के लिए भेज दिया गया है। Approve होते ही file मिल जाएगी।",
            parse_mode="HTML"
        )
        return

    if uid != ADMIN_ID:
        return

    if admin_states.get(uid) == "WAITING_FOR_SINGLE_FILE":
        unique_id = str(uuid.uuid4())[:8]
        item_type, file_id = "text", None
        if msg.document: item_type, file_id = "document", msg.document.file_id
        elif msg.video: item_type, file_id = "video", msg.video.file_id
        elif msg.photo: item_type, file_id = "photo", msg.photo[-1].file_id
        elif msg.text: item_type = "text"

        title = clean_label(msg.caption or msg.text or (msg.document.file_name if msg.document else "") or "", unique_id, 50)
        files_col.insert_one({
            "_id": unique_id,
            "title": title,
            "price": None,
            "item_type": item_type,
            "file_id": file_id,
            "caption": msg.caption or "",
            "text": msg.text or ""
        })
        del admin_states[uid]
        await msg.reply_text(
            f"✅ <b>Single Link Created:</b> {html.escape(title)}\n\n<code>https://t.me/{BOT_USERNAME}?start={unique_id}</code>\n💡 Price set करें: /setprice {unique_id} 15",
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
        files_col.insert_one({
            "_id": unique_id,
            "title": title,
            "price": None,
            "item_type": item_type,
            "file_id": file_id,
            "caption": msg.caption or "",
            "text": msg.text or ""
        })
        batch_sessions[uid].append(unique_id)
        await msg.reply_text(f"➕ Item #{len(batch_sessions[uid])} ({html.escape(title)}) added to Batch.", parse_mode="HTML")

# ----------------- ADMIN COMMANDS -----------------
async def admin_panel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return
    text = (
        f"🛠 <b>Admin Commands Guide:</b>\n\n"
        f"/stats - Total users, files &amp; batches\n"
        f"/genlink - Reply to file/message to get single link\n"
        f"/batch - Start/finish multi-file batch link\n"
        f"/myfiles - View files with name &amp; delete them\n"
        f"/setprice &lt;id&gt; &lt;rupees&gt; - Set price manually\n"
        f"/togglepay - ON/OFF Paid mode (<code>{get_pay_enabled()}</code>)\n"
        f"/setpaymode manual|gateway - Switch mode (<code>{html.escape(get_pay_mode())}</code>)\n"
        f"/setupi &lt;upi_id&gt; - Set UPI ID (<code>{html.escape(get_upi_id())}</code>)\n"
        f"/setqr - Reply to QR photo to save QR\n"
        f"/togglead - ON/OFF Ad mode (<code>{get_ad_status()}</code>)\n"
        f"/setearnlink &lt;url&gt; - Set earning link\n"
        f"/sendad, /stopbroadcast, /deletebroadcast\n"
        f"/addchannel, /delchannel, /channels"
    )
    await update.message.reply_text(text, parse_mode="HTML")

async def set_qr_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return
    reply = update.message.reply_to_message
    if not reply or not reply.photo:
        await update.message.reply_text("⚠️ किसी QR कोड की photo पर reply करके /setqr लिखें।")
        return
    qr_file_id = reply.photo[-1].file_id
    settings_col.update_one({"_id": "qr_photo"}, {"$set": {"file_id": qr_file_id}}, upsert=True)
    await update.message.reply_text("✅ <b>QR Code Image Saved!</b> अब manual payment में यह bot के अंदर ही दिखेगी।", parse_mode="HTML")

async def set_price_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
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

    r1 = files_col.update_one({"_id": item_id}, {"$set": {"price": amount}})
    r2 = batch_col.update_one({"_id": item_id}, {"$set": {"price": amount}})
    if r1.matched_count or r2.matched_count:
        await update.message.reply_text(f"✅ <code>{html.escape(item_id)}</code> का price <b>₹{amount}</b> set कर दिया गया है।", parse_mode="HTML")
    else:
        await update.message.reply_text(f"⚠️ ID <code>{html.escape(item_id)}</code> नहीं मिली।", parse_mode="HTML")

async def toggle_pay_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return
    new_val = not get_pay_enabled()
    settings_col.update_one({"_id": "pay_enabled"}, {"$set": {"status": new_val}}, upsert=True)
    await update.message.reply_text(f"💳 Payment Mode is now <b>{'ENABLED 🟢' if new_val else 'DISABLED 🔴'}</b>", parse_mode="HTML")

async def set_pay_mode_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return
    if not context.args or context.args[0].lower() not in ["manual", "gateway"]:
        await update.message.reply_text("⚠️ Use: /setpaymode manual या /setpaymode gateway")
        return
    mode = context.args[0].lower()
    settings_col.update_one({"_id": "pay_mode"}, {"$set": {"mode": mode}}, upsert=True)
    await update.message.reply_text(f"⚙️ Payment verification mode set to <code>{html.escape(mode)}</code>.", parse_mode="HTML")

async def set_upi_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return
    if not context.args:
        await update.message.reply_text(f"⚠️ Use: /setupi &lt;your_upi_id&gt;\nCurrent: <code>{html.escape(get_upi_id())}</code>", parse_mode="HTML")
        return
    upi = context.args[0].strip()
    settings_col.update_one({"_id": "upi_id"}, {"$set": {"upi": upi}}, upsert=True)
    await update.message.reply_text(f"✅ Personal UPI ID updated to <code>{html.escape(upi)}</code>.", parse_mode="HTML")

async def set_earn_link(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return
    if not context.args:
        await update.message.reply_text(f"⚠️ Use: /setearnlink &lt;URL&gt;\nCurrent: <code>{html.escape(get_current_earn_link())}</code>", parse_mode="HTML")
        return
    new_link = context.args[0].strip()
    settings_col.update_one({"_id": "earn_link"}, {"$set": {"link": new_link}}, upsert=True)
    await update.message.reply_text(f"✅ Earning Link Updated: <code>{html.escape(new_link)}</code>", parse_mode="HTML")

async def toggle_ad(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return
    new_status = not get_ad_status()
    settings_col.update_one({"_id": "ad_status"}, {"$set": {"status": new_status}}, upsert=True)
    await update.message.reply_text(f"⚙️ Ads Mode is now <b>{'ENABLED 🟢' if new_status else 'DISABLED 🔴'}</b>", parse_mode="HTML")

async def genlink(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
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
        files_col.insert_one({
            "_id": unique_id,
            "title": title,
            "price": None,
            "item_type": item_type,
            "file_id": file_id,
            "caption": msg.caption or "",
            "text": msg.text or ""
        })
        await update.message.reply_text(
            f"✅ <b>Single Link Created:</b> {html.escape(title)}\n\n<code>https://t.me/{BOT_USERNAME}?start={unique_id}</code>\n💡 Price set करें: /setprice {unique_id} 15",
            parse_mode="HTML"
        )
        return
    admin_states[update.effective_user.id] = "WAITING_FOR_SINGLE_FILE"
    await update.message.reply_text("📥 <b>Send or forward the media/text now...</b>", parse_mode="HTML")

async def batch_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return
    admin_id = update.effective_user.id
    if admin_id in batch_sessions:
        files = batch_sessions[admin_id]
        if not files:
            del batch_sessions[admin_id]
            await update.message.reply_text("❌ Batch cancelled.")
            return
        batch_id = str(uuid.uuid4())[:8]
        batch_col.insert_one({"_id": batch_id, "title": f"Batch ({len(files)} items)", "price": None, "files": files})
        del batch_sessions[admin_id]
        await update.message.reply_text(
            f"🎉 <b>Batch Created ({len(files)} items)!</b>\n\n<code>https://t.me/{BOT_USERNAME}?start={batch_id}</code>\n💡 Price set करें: /setprice {batch_id} 20",
            parse_mode="HTML"
        )
    else:
        batch_sessions[admin_id] = []
        await update.message.reply_text("📦 <b>Batch Mode Started!</b> Send files, then type /batch again to finish.", parse_mode="HTML")

async def send_ad(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return
    msg = update.message.reply_to_message
    if not msg:
        await update.message.reply_text("⚠️ Reply to a message to broadcast!")
        return

    broadcast_control["is_running"] = True
    users = list(users_col.find())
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
        broadcast_history_col.insert_one({"_id": broadcast_id, "sent_details": sent_details})

    broadcast_control["is_running"] = False
    await status_msg.edit_text(f"✅ <b>Broadcast Completed!</b>\n🎯 Success: {success}\n❌ Failed: {failed}", parse_mode="HTML")

async def stop_broadcast(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return
    if broadcast_control["is_running"]:
        broadcast_control["is_running"] = False
        await update.message.reply_text("🛑 Broadcast stop signal sent.")
    else:
        await update.message.reply_text("⚠️ No broadcast is currently running.")

async def delete_broadcast(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return
    histories = list(broadcast_history_col.find())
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
        broadcast_history_col.delete_one({"_id": h["_id"]})

    await status_msg.edit_text(f"✅ <b>Broadcast Deletion Completed!</b>\nDeleted {deleted_total} messages.", parse_mode="HTML")

async def stats_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return
    await update.message.reply_text(
        f"📊 <b>Stats:</b>\n👥 Users: {users_col.count_documents({})}\n📁 Files: {files_col.count_documents({})}\n📦 Batches: {batch_col.count_documents({})}\n💳 Paid Accesses: {paid_access_col.count_documents({})}",
        parse_mode="HTML"
    )

async def add_channel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return
    if not context.args:
        await update.message.reply_text("⚠️ Use: /addchannel @channel")
        return
    raw = context.args[0].strip()
    target = "@" + raw.split("t.me/")[-1].replace("+", "").replace("/", "") if "t.me/" in raw else (int(raw) if raw.replace("-", "").isdigit() else raw)
    try:
        chat = await context.bot.get_chat(target)
        channels_col.update_one({"_id": chat.id}, {"$set": {"link": chat.invite_link or f"https://t.me/{chat.username}", "title": chat.title}}, upsert=True)
        await update.message.reply_text(f"✅ Channel <b>{html.escape(chat.title)}</b> added successfully!", parse_mode="HTML")
    except Exception as e:
        await update.message.reply_text(f"❌ Error: {html.escape(str(e))}", parse_mode="HTML")

async def del_channel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return
    if not context.args:
        await update.message.reply_text("⚠️ Use: /delchannel @channel or Channel ID")
        return
    raw_input = context.args[0].strip()
    if raw_input.replace("-", "").isdigit():
        res = channels_col.delete_one({"_id": int(raw_input)})
    else:
        target = "@" + raw_input.split("t.me/")[-1].replace("+", "").replace("/", "").replace("@", "")
        try:
            chat = await context.bot.get_chat(target)
            res = channels_col.delete_one({"_id": chat.id})
        except Exception:
            res = channels_col.delete_one({"_id": target})

    if res.deleted_count > 0:
        await update.message.reply_text(f"✅ Channel <code>{html.escape(raw_input)}</code> removed!", parse_mode="HTML")
    else:
        await update.message.reply_text(f"⚠️ Channel <code>{html.escape(raw_input)}</code> not found.", parse_mode="HTML")

async def list_channels(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return
    chs = list(channels_col.find())
    if not chs:
        await update.message.reply_text("📑 No force-sub channels found.")
        return
    text = "📢 <b>Active Force-Sub Channels:</b>\n" + "\n".join([f"• {html.escape(str(c.get('title')))} (<code>{c['_id']}</code>)" for c in chs])
    await update.message.reply_text(text, parse_mode="HTML")

# ----------------- MAIN -----------------
def main():
    app = ApplicationBuilder().token(TOKEN).build()

    if app.job_queue:
        app.job_queue.run_repeating(cleanup_old_records, interval=43200, first=15)

    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("admin", admin_panel))
    app.add_handler(CommandHandler("togglead", toggle_ad))
    app.add_handler(CommandHandler("togglepay", toggle_pay_cmd))
    app.add_handler(CommandHandler("setpaymode", set_pay_mode_cmd))
    app.add_handler(CommandHandler("setupi", set_upi_cmd))
    app.add_handler(CommandHandler("setqr", set_qr_cmd))
    app.add_handler(CommandHandler("setprice", set_price_cmd))
    app.add_handler(CommandHandler("genlink", genlink))
    app.add_handler(CommandHandler("batch", batch_command))
    app.add_handler(CommandHandler("myfiles", my_files_command))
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

    print("Bot started successfully with complete code.")
    app.run_polling(drop_pending_updates=True)

if __name__ == "__main__":
    main()
