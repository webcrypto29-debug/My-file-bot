import os
import time
import asyncio
import threading
import uuid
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
DELETE_TIME_SECONDS = 86400  # 24 Hours

# ----------------- DATABASE SETUP -----------------
mongo_client = pymongo.MongoClient(MONGO_URI, serverSelectionTimeoutMS=5000)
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
batch_sessions = {}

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
    price = 10
    if item_type == "single":
        doc = files_col.find_one({"_id": item_id})
        if doc:
            title = doc.get("title") or doc.get("caption") or f"File ({item_id})"
            price = doc.get("price", 10)
    elif item_type == "batch":
        bdoc = batch_col.find_one({"_id": item_id})
        if bdoc:
            title = bdoc.get("title") or f"Batch ({item_id})"
            price = bdoc.get("price", 10)
    return title, price

def has_paid_access(user_id: int, item_id: str) -> bool:
    return paid_access_col.find_one({"user_id": user_id, "item_id": item_id}) is not None

def grant_paid_access(user_id: int, item_id: str, mode: str = "manual"):
    paid_access_col.update_one(
        {"user_id": user_id, "item_id": item_id},
        {"$set": {"user_id": user_id, "item_id": item_id, "paid_at": time.time(), "mode": mode}},
        upsert=True
    )

async def verify_gateway_payment(order_id: str) -> bool:
    doc = pending_payments_col.find_one({"_id": order_id})
    return bool(doc and doc.get("status") == "paid")

# ----------------- UTILITIES -----------------
async def delete_message_after_delay(context: ContextTypes.DEFAULT_TYPE, chat_id: int, message_id: int, delay: int):
    await asyncio.sleep(delay)
    try:
        await context.bot.delete_message(chat_id=chat_id, message_id=message_id)
    except Exception as e:
        print(f"❌ Failed to auto-delete message: {e}")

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

    async def send_response(text, reply_markup=None, parse_mode="Markdown"):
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

        await send_response("⚠️ **Must Join Channels!**\n\nPlease join our required channels first:", reply_markup=InlineKeyboardMarkup(keyboard))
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
        await send_response("🎉 **Ad Completed Successfully!**\n\n📥 Delivering your file now...")
        await send_requested_item_direct(context, user_id, user_session)
        return

    if args and len(args) > 0 and args[0] not in ["NO_PARAM", "None", "VERIFY_AD"]:
        raw_param = args[0]
        base_id = raw_param.split("_")[0]
        file_doc = await asyncio.to_thread(files_col.find_one, {"_id": base_id})
        batch_doc = await asyncio.to_thread(batch_col.find_one, {"_id": base_id})

        if file_doc or batch_doc:
            item_type = "batch" if batch_doc else "single"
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
                    await send_response("✅ **Already Paid!** आपका पेमेंट इस आइटम के लिए पहले से दर्ज है। फ़ाइल भेजी जा रही है...")
                    await send_requested_item_direct(context, user_id, session_info)
                    return

                title, price = get_item_title_and_price(base_id, item_type)
                mode = get_pay_mode()
                order_id = f"ORD_{uuid.uuid4().hex[:10].upper()}"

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
                    upi_id = get_upi_id()
                    kb = InlineKeyboardMarkup([
                        [InlineKeyboardButton("✅ I Have Paid (Request Approval)", callback_data=f"pay_manual_req:{order_id}")]
                    ])
                    await send_response(
                        f"🎬 **Item:** {title}\n"
                        f"💰 **Price:** ₹{price}\n"
                        f"📲 **UPI ID:** `{upi_id}`\n"
                        f"🆔 **Order ID:** `{order_id}`\n\n"
                        f"पेमेंट करने के बाद नीचे **I Have Paid** दबाएँ। एक बार अप्रूव होने के बाद इस आइटम के लिए दोबारा पेमेंट नहीं करना होगा।",
                        reply_markup=kb
                    )
                    return
                else:
                    kb = InlineKeyboardMarkup([
                        [InlineKeyboardButton("🔄 Check Auto Payment Status", callback_data=f"pay_gw_check:{order_id}")]
                    ])
                    await send_response(
                        f"🎬 **Item:** {title}\n"
                        f"💰 **Price:** ₹{price}\n"
                        f"🆔 **Order ID:** `{order_id}`\n\n"
                        f"ऑटोमैटिक गेटवे मोड सक्रिय है। पेमेंट पूरा होने के बाद नीचे **Check Auto Payment Status** दबाएँ।",
                        reply_markup=kb
                    )
                    return

            if not get_ad_status():
                await send_requested_item_direct(context, user_id, session_info)
                return

            keyboard = [[InlineKeyboardButton("🎬 Watch Ad Now to Unlock", web_app=WebAppInfo(url=MINI_APP_URL))]]
            await send_response(
                "🔒 **File Locked!**\n\n"
                "👉 **Click below** to watch a quick ad and unlock your file instantly:",
                reply_markup=InlineKeyboardMarkup(keyboard)
            )
            return

    # बिना किसी स्पेसिफिक लिंक के आने पर उपलब्ध आइटम्स की लिस्ट दिखाएँ
    recent_files = list(files_col.find().limit(10))
    recent_batches = list(batch_col.find().limit(10))
    list_lines = []
    buttons = []

    for b in recent_batches:
        bid = b["_id"]
        btitle = (b.get("title") or f"Batch ({bid})")[:35]
        bprice = b.get("price", 10)
        list_lines.append(f"• 📦 **{btitle}** — ₹{bprice}")
        buttons.append([InlineKeyboardButton(f"📦 {btitle[:22]} (₹{bprice})", url=f"https://t.me/{BOT_USERNAME}?start={bid}")])

    for f in recent_files:
        fid = f["_id"]
        ftitle = (f.get("title") or f.get("caption") or f.get("text") or fid).strip().replace("\n", " ")[:35]
        fprice = f.get("price", 10)
        list_lines.append(f"• 🎬 **{ftitle}** — ₹{fprice}")
        buttons.append([InlineKeyboardButton(f"🎬 {ftitle[:22]} (₹{fprice})", url=f"https://t.me/{BOT_USERNAME}?start={fid}")])

    catalog_text = "\n".join(list_lines) if list_lines else "अभी कोई आइटम लिस्ट में नहीं है।"
    await send_response(
        f"👋 **Welcome to Veronica Bot!**\n\n"
        f"📋 **Available Items:**\n{catalog_text}\n\n"
        f"✨ किसी भी आइटम पर क्लिक करें या सीधे लिंक ओपन करें।",
        reply_markup=InlineKeyboardMarkup(buttons[:12]) if buttons else None,
        parse_mode="Markdown"
    )

async def send_requested_item_direct(context, user_id, session):
    item_id = session["id"]
    item_type = session["type"]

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
            text="💰 **Want to earn passive income online?**\n\nClick the button below to join tasks and start earning:",
            reply_markup=InlineKeyboardMarkup(earn_keyboard)
        )

    except Exception as e:
        print(f"Delivery Error: {e}")

# ----------------- FILE MANAGER (/myfiles) -----------------
async def my_files_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return

    files = list(files_col.find().limit(15))
    total_files = files_col.count_documents({})
    total_batches = batch_col.count_documents({})

    if not files:
        await update.message.reply_text("📂 डेटाबेस में कोई फाइल नहीं है।")
        return

    lines = [f"🗂 **Database File Manager**", f"📊 Total Files: `{total_files}` | Batches: `{total_batches}`\n"]
    keyboard = []
    for idx, f in enumerate(files, 1):
        f_id = f["_id"]
        f_type = f.get("item_type", "file")
        name = (f.get("title") or f.get("caption") or f.get("text") or f_id).strip().replace("\n", " ")[:35]
        price = f.get("price", 10)
        lines.append(f"{idx}. **{name}** (`{f_id}`) — `{f_type}` | ₹{price}")
        keyboard.append([InlineKeyboardButton(f"🗑️ Delete: {name[:20]} ({f_id})", callback_data=f"del_file_{f_id}")])

    keyboard.append([InlineKeyboardButton("⚠️ Clear ALL Files from DB", callback_data="del_all_files")])
    await update.message.reply_text("\n".join(lines), reply_markup=InlineKeyboardMarkup(keyboard), parse_mode="Markdown")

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
            await query.answer("❌ आपने अभी तक सभी चैनल ज्वाइन नहीं किए हैं!", show_alert=True)
        else:
            await query.answer("✅ वेरिफिकेशन सफल!")
            context.args = [param] if param not in ["NO_PARAM", "None"] else []
            await start(update, context)
        return

    if data.startswith("pay_manual_req:"):
        order_id = data.split(":", 1)[1]
        order = pending_payments_col.find_one({"_id": order_id})
        if not order or order["user_id"] != uid:
            await query.answer("❌ ऑर्डर नहीं मिला।", show_alert=True)
            return

        await query.answer("✅ एडमिन को रिक्वेस्ट भेज दी गई है!", show_alert=True)
        await query.edit_message_text(
            f"⏳ **Approval Pending**\n\nOrder ID: `{order_id}`\nएडमिन द्वारा पेमेंट कन्फर्म होते ही आपको फ़ाइल मिल जाएगी।"
        )

        admin_kb = InlineKeyboardMarkup([
            [
                InlineKeyboardButton("✅ Approve", callback_data=f"adm_pay_ok:{order_id}"),
                InlineKeyboardButton("❌ Reject", callback_data=f"adm_pay_no:{order_id}")
            ]
        ])
        title, _ = get_item_title_and_price(order["item_id"], order["item_type"])
        await context.bot.send_message(
            chat_id=ADMIN_ID,
            text=(
                f"💳 **New Manual Payment Request**\n\n"
                f"👤 User ID: `{uid}`\n"
                f"🎬 Item: {title} (`{order['item_id']}`)\n"
                f"💰 Amount: ₹{order['amount']}\n"
                f"🆔 Order: `{order_id}`"
            ),
            reply_markup=admin_kb,
            parse_mode="Markdown"
        )
        return

    if data.startswith("pay_gw_check:"):
        order_id = data.split(":", 1)[1]
        order = pending_payments_col.find_one({"_id": order_id})
        if not order or order["user_id"] != uid:
            await query.answer("❌ ऑर्डर नहीं मिला।", show_alert=True)
            return

        is_paid = await verify_gateway_payment(order_id)
        if is_paid:
            grant_paid_access(uid, order["item_id"], mode="gateway")
            pending_payments_col.update_one({"_id": order_id}, {"$set": {"status": "paid"}})
            await query.answer("✅ पेमेंट कन्फर्म!", show_alert=True)
            await query.edit_message_text("✅ **पेमेंट सफल!** आपकी फ़ाइल भेजी जा रही है...")
            await send_requested_item_direct(context, uid, {"id": order["item_id"], "type": order["item_type"]})
        else:
            await query.answer("⏳ पेमेंट अभी पेंडिंग या अनवेरिफाइड है।", show_alert=True)
        return

    if uid != ADMIN_ID:
        await query.answer("⛔ केवल एडमिन के लिए।", show_alert=True)
        return

    if data.startswith("adm_pay_ok:"):
        order_id = data.split(":", 1)[1]
        order = pending_payments_col.find_one({"_id": order_id})
        if not order:
            await query.answer("ऑर्डर नहीं मिला।", show_alert=True)
            return

        pending_payments_col.update_one({"_id": order_id}, {"$set": {"status": "paid"}})
        grant_paid_access(order["user_id"], order["item_id"], mode="manual")
        await query.answer("✅ अप्रूव किया गया!", show_alert=True)
        await query.edit_message_text(f"✅ Approved Order `{order_id}` for user `{order['user_id']}`.")

        await context.bot.send_message(
            chat_id=order["user_id"],
            text="✅ **आपका पेमेंट अप्रूव हो गया है!** अब आपकी फ़ाइल भेजी जा रही है..."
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
                text=f"❌ आपका पेमेंट (`{order_id}`) अप्रूव नहीं हो सका। कृपया सही पेमेंट के बाद पुनः प्रयास करें।"
            )
        await query.answer("❌ रिजेक्ट किया गया।", show_alert=True)
        await query.edit_message_text(f"❌ Rejected Order `{order_id}`.")
        return

    if data.startswith("del_file_"):
        f_id = data.replace("del_file_", "", 1)
        res1 = files_col.delete_one({"_id": f_id})
        res2 = batch_col.delete_one({"_id": f_id})

        if res1.deleted_count > 0 or res2.deleted_count > 0:
            await query.answer(f"✅ {f_id} डिलीट हो गया!", show_alert=True)
        else:
            await query.answer("⚠️ पहले ही डिलीट हो चुका है।", show_alert=True)

        files = list(files_col.find().limit(15))
        if not files:
            await query.message.edit_text("📂 डेटाबेस अब पूरी तरह खाली है।")
            return

        lines = [f"🗂 **Database File Manager** (Remaining: `{files_col.count_documents({})}`)\n"]
        keyboard = []
        for idx, f in enumerate(files, 1):
            fid = f["_id"]
            ftype = f.get("item_type", "file")
            name = (f.get("title") or f.get("caption") or f.get("text") or fid).strip().replace("\n", " ")[:35]
            lines.append(f"{idx}. **{name}** (`{fid}`) — `{ftype}`")
            keyboard.append([InlineKeyboardButton(f"🗑️ Delete: {name[:20]} ({fid})", callback_data=f"del_file_{fid}")])

        keyboard.append([InlineKeyboardButton("⚠️ Clear ALL Files from DB", callback_data="del_all_files")])
        await query.message.edit_text("\n".join(lines), reply_markup=InlineKeyboardMarkup(keyboard), parse_mode="Markdown")

    elif data == "del_all_files":
        files_col.delete_many({})
        batch_col.delete_many({})
        await query.answer("🗑️ सभी फाइल्स डिलीट कर दी गईं!", show_alert=True)
        await query.message.edit_text("🗑️ डेटाबेस की सभी फाइल्स और बैचेस सफलतापूर्वक साफ़ कर दिए गए हैं!")

# ----------------- ADMIN COMMANDS -----------------
async def admin_panel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return
    text = (
        f"🛠 **Admin Commands Guide:**\n\n"
        f"`/stats` - Total users, files & batches\n"
        f"`/genlink` - Reply to file/message to get single link\n"
        f"`/batch` - Start/finish multi-file batch link\n"
        f"`/myfiles` - View files with name & delete them\n"
        f"`/setprice <id> <rupees>` - Set price for a file/batch\n"
        f"`/togglepay` - ON/OFF Paid mode (`{get_pay_enabled()}`)\n"
        f"`/setpaymode manual|gateway` - Switch payment mode (`{get_pay_mode()}`)\n"
        f"`/setupi <your_upi_id>` - Set personal UPI ID (`{get_upi_id()}`)\n"
        f"`/togglead` - ON/OFF Ad mode (`{get_ad_status()}`)\n"
        f"`/setearnlink <url>` - Set earning link\n"
        f"`/sendad`, `/stopbroadcast`, `/deletebroadcast`\n"
        f"`/addchannel`, `/delchannel`, `/channels`"
    )
    await update.message.reply_text(text, parse_mode="Markdown")

async def set_price_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return
    if len(context.args) < 2:
        await update.message.reply_text("⚠️ Use: `/setprice <file_or_batch_id> <amount>` (e.g., `/setprice a1b2c3d4 15`)", parse_mode="Markdown")
        return
    item_id = context.args[0].strip()
    try:
        amount = int(float(context.args[1].strip()))
    except ValueError:
        await update.message.reply_text("⚠️ कृपया सही नंबर में प्राइस डालें।")
        return

    r1 = files_col.update_one({"_id": item_id}, {"$set": {"price": amount}})
    r2 = batch_col.update_one({"_id": item_id}, {"$set": {"price": amount}})
    if r1.matched_count or r2.matched_count:
        await update.message.reply_text(f"✅ `{item_id}` का प्राइस **₹{amount}** सेट कर दिया गया है।", parse_mode="Markdown")
    else:
        await update.message.reply_text(f"⚠️ ID `{item_id}` नहीं मिली।", parse_mode="Markdown")

async def toggle_pay_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return
    new_val = not get_pay_enabled()
    settings_col.update_one({"_id": "pay_enabled"}, {"$set": {"status": new_val}}, upsert=True)
    await update.message.reply_text(f"💳 Payment Mode is now **{'ENABLED 🟢' if new_val else 'DISABLED 🔴'}**", parse_mode="Markdown")

async def set_pay_mode_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return
    if not context.args or context.args[0].lower() not in ["manual", "gateway"]:
        await update.message.reply_text("⚠️ Use: `/setpaymode manual` या `/setpaymode gateway`", parse_mode="Markdown")
        return
    mode = context.args[0].lower()
    settings_col.update_one({"_id": "pay_mode"}, {"$set": {"mode": mode}}, upsert=True)
    await update.message.reply_text(f"⚙️ Payment verification mode set to **`{mode}`**.", parse_mode="Markdown")

async def set_upi_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return
    if not context.args:
        await update.message.reply_text(f"⚠️ Use: `/setupi <your_upi_id>`\nCurrent: `{get_upi_id()}`", parse_mode="Markdown")
        return
    upi = context.args[0].strip()
    settings_col.update_one({"_id": "upi_id"}, {"$set": {"upi": upi}}, upsert=True)
    await update.message.reply_text(f"✅ Personal UPI ID updated to `{upi}`.", parse_mode="Markdown")

async def set_earn_link(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return
    if not context.args:
        await update.message.reply_text(f"⚠️ Use: `/setearnlink <URL>`\nCurrent: `{get_current_earn_link()}`", parse_mode="Markdown")
        return
    new_link = context.args[0].strip()
    settings_col.update_one({"_id": "earn_link"}, {"$set": {"link": new_link}}, upsert=True)
    await update.message.reply_text(f"✅ Earning Link Updated: `{new_link}`", parse_mode="Markdown")

async def toggle_ad(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return
    new_status = not get_ad_status()
    settings_col.update_one({"_id": "ad_status"}, {"$set": {"status": new_status}}, upsert=True)
    await update.message.reply_text(f"⚙️ Ads Mode is now **{'ENABLED 🟢' if new_status else 'DISABLED 🔴'}**", parse_mode="Markdown")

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

        title = (msg.caption or msg.text or (msg.document.file_name if msg.document else "") or unique_id).strip()[:60]
        files_col.insert_one({
            "_id": unique_id,
            "title": title,
            "price": 10,
            "item_type": item_type,
            "file_id": file_id,
            "caption": msg.caption or "",
            "text": msg.text or ""
        })
        await update.message.reply_text(
            f"✅ **Single Link Created:** `{title}`\n\n`https://t.me/{BOT_USERNAME}?start={unique_id}`\n💡 प्राइस बदलने के लिए: `/setprice {unique_id} 15`",
            parse_mode="Markdown"
        )
        return
    admin_states[update.effective_user.id] = "WAITING_FOR_SINGLE_FILE"
    await update.message.reply_text("📥 **Send or forward the media/text now...**", parse_mode="Markdown")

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
        batch_col.insert_one({"_id": batch_id, "title": f"Batch ({len(files)} items)", "price": 10, "files": files})
        del batch_sessions[admin_id]
        await update.message.reply_text(
            f"🎉 **Batch Created ({len(files)} items)!**\n\n`https://t.me/{BOT_USERNAME}?start={batch_id}`\n💡 प्राइस बदलने के लिए: `/setprice {batch_id} 20`",
            parse_mode="Markdown"
        )
    else:
        batch_sessions[admin_id] = []
        await update.message.reply_text("📦 **Batch Mode Started!** Send files, then type `/batch` again to finish.")

async def handle_admin_messages(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    if not msg or msg.from_user.id != ADMIN_ID:
        return
    admin_id = msg.from_user.id

    if admin_states.get(admin_id) == "WAITING_FOR_SINGLE_FILE":
        unique_id = str(uuid.uuid4())[:8]
        item_type, file_id = "text", None
        if msg.document: item_type, file_id = "document", msg.document.file_id
        elif msg.video: item_type, file_id = "video", msg.video.file_id
        elif msg.photo: item_type, file_id = "photo", msg.photo[-1].file_id
        elif msg.text: item_type = "text"

        title = (msg.caption or msg.text or (msg.document.file_name if msg.document else "") or unique_id).strip()[:60]
        files_col.insert_one({
            "_id": unique_id,
            "title": title,
            "price": 10,
            "item_type": item_type,
            "file_id": file_id,
            "caption": msg.caption or "",
            "text": msg.text or ""
        })
        del admin_states[admin_id]
        await update.message.reply_text(
            f"✅ **Single Link Created:** `{title}`\n\n`https://t.me/{BOT_USERNAME}?start={unique_id}`",
            parse_mode="Markdown"
        )
        return

    if admin_id in batch_sessions:
        unique_id = str(uuid.uuid4())[:8]
        item_type, file_id = "text", None
        if msg.document: item_type, file_id = "document", msg.document.file_id
        elif msg.video: item_type, file_id = "video", msg.video.file_id
        elif msg.photo: item_type, file_id = "photo", msg.photo[-1].file_id
        elif msg.text: item_type = "text"

        title = (msg.caption or msg.text or (msg.document.file_name if msg.document else "") or unique_id).strip()[:60]
        files_col.insert_one({
            "_id": unique_id,
            "title": title,
            "price": 10,
            "item_type": item_type,
            "file_id": file_id,
            "caption": msg.caption or "",
            "text": msg.text or ""
        })
        batch_sessions[admin_id].append(unique_id)
        await update.message.reply_text(f"➕ Item #{len(batch_sessions[admin_id])} (`{title}`) added to Batch.")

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
    await status_msg.edit_text(f"✅ **Broadcast Completed!**\n🎯 Success: {success}\n❌ Failed: {failed}", parse_mode="Markdown")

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

    await status_msg.edit_text(f"✅ **Broadcast Deletion Completed!**\nDeleted {deleted_total} messages.")

async def stats_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return
    await update.message.reply_text(
        f"📊 **Stats:**\n👥 Users: {users_col.count_documents({})}\n📁 Files: {files_col.count_documents({})}\n📦 Batches: {batch_col.count_documents({})}\n💳 Paid Accesses: {paid_access_col.count_documents({})}"
    )

async def add_channel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return
    if not context.args:
        await update.message.reply_text("⚠️ Use: `/addchannel @channel`", parse_mode="Markdown")
        return
    raw = context.args[0].strip()
    target = "@" + raw.split("t.me/")[-1].replace("+", "").replace("/", "") if "t.me/" in raw else (int(raw) if raw.replace("-", "").isdigit() else raw)
    try:
        chat = await context.bot.get_chat(target)
        channels_col.update_one({"_id": chat.id}, {"$set": {"link": chat.invite_link or f"https://t.me/{chat.username}", "title": chat.title}}, upsert=True)
        await update.message.reply_text(f"✅ Channel **{chat.title}** added successfully!")
    except Exception as e:
        await update.message.reply_text(f"❌ Error: {e}")

async def del_channel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return
    if not context.args:
        await update.message.reply_text("⚠️ Use: `/delchannel @channel` or Channel ID", parse_mode="Markdown")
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
        await update.message.reply_text(f"✅ Channel `{raw_input}` removed!")
    else:
        await update.message.reply_text(f"⚠️ Channel `{raw_input}` not found.")

async def list_channels(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return
    chs = list(channels_col.find())
    if not chs:
        await update.message.reply_text("📑 No force-sub channels found.")
        return
    text = "📢 **Active Force-Sub Channels:**\n" + "\n".join([f"• {c.get('title')} (`{c['_id']}`)" for c in chs])
    await update.message.reply_text(text, parse_mode="Markdown")

# ----------------- MAIN -----------------
def main():
    app = ApplicationBuilder().token(TOKEN).build()

    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("admin", admin_panel))
    app.add_handler(CommandHandler("togglead", toggle_ad))
    app.add_handler(CommandHandler("togglepay", toggle_pay_cmd))
    app.add_handler(CommandHandler("setpaymode", set_pay_mode_cmd))
    app.add_handler(CommandHandler("setupi", set_upi_cmd))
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
    app.add_handler(MessageHandler(filters.ALL & (~filters.COMMAND), handle_admin_messages))

    print("Bot started successfully with complete code.")
    app.run_polling(drop_pending_updates=True)

if __name__ == "__main__":
    main()
