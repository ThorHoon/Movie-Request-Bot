import asyncio
import html
import logging
import re

from pyrogram import filters
from pyrogram.errors import (FloodWait, InputUserDeactivated, PeerIdInvalid, RPCError,
                             UserIsBlocked)
from pyrogram.types import BotCommand, BotCommandScopeChat, BotCommandScopeDefault

import config
from database import db
from helpers import build_caption, extract_media_data, strip_html

log = logging.getLogger(__name__)

USER_COMMANDS = [
    BotCommand("start", "Start the bot"),
    BotCommand("help", "How to use the bot"),
    BotCommand("favorites", "View your saved files"),
    BotCommand("myrequests", "Track your movie requests"),
]
OWNER_COMMANDS = USER_COMMANDS + [
    BotCommand("poster_on", "Turn ON HD poster & TMDB details in search"),
    BotCommand("poster_off", "Turn OFF poster (text only results)"),
    BotCommand("set_caption", "text — Set file caption ({title} {quality} {watermark})"),
    BotCommand("set_watermark", "text/off — Set watermark text (keeps its link)"),
    BotCommand("set_hyperlink", "link/off — Set hyperlink on whole caption or turn off"),
    BotCommand("shortener_on", "Turn ON link shortener verification"),
    BotCommand("shortener_off", "Turn OFF link shortener verification"),
    BotCommand("set_shortener", "domain api — Set shortener domain & API key"),
    BotCommand("shortener_time", "6h/12h/24h/48h/72h — Verification validity"),
    BotCommand("autodelete_on", "Auto delete files in PM: ON"),
    BotCommand("autodelete_off", "Auto delete files in PM: OFF"),
    BotCommand("autodelete_time", "1m/5m/30m/1h — PM file delete time"),
    BotCommand("group_clean_time", "1m/3m/5m/10m/off — Group search cleanup time"),
    BotCommand("fsub_on", "Turn ON force subscribe"),
    BotCommand("fsub_off", "Turn OFF force subscribe"),
    BotCommand("set_fsub_channel", "chat_id [join|request] [invite_link]"),
    BotCommand("set_fsub_group", "chat_id [join|request] [invite_link]"),
    BotCommand("status", "View all current settings"),
    BotCommand("index", "last_msg_id [first_id] — Index old files from source"),
    BotCommand("stopindex", "Stop running index"),
    BotCommand("stats", "Users & files count"),
    BotCommand("analytics", "Searches, downloads & requests (7 days)"),
    BotCommand("requests", "List pending movie requests"),
    BotCommand("request_done", "Mark a request completed: /request_done ID"),
    BotCommand("request_reject", "Reject a request: /request_reject ID"),
    BotCommand("broadcast", "Reply to a message to broadcast it"),
]


async def set_bot_commands(app):
    await app.set_bot_commands(USER_COMMANDS, scope=BotCommandScopeDefault())
    try:
        await app.set_bot_commands(OWNER_COMMANDS, scope=BotCommandScopeChat(chat_id=config.OWNER_ID))
    except RPCError as e:
        log.warning("Owner command menu not set (start the bot once from the owner account): %s", e)


FMT_TYPES = {"BOLD", "ITALIC", "UNDERLINE", "STRIKETHROUGH", "SPOILER", "CODE", "PRE",
             "TEXT_LINK", "BLOCKQUOTE"}
ALLOWED_SHORT = {"6h": 6, "12h": 12, "24h": 24, "48h": 48, "72h": 72}
ALLOWED_AUTODEL = {"1m": 60, "5m": 300, "30m": 1800, "1h": 3600}
ALLOWED_GROUP = {"1m": 60, "3m": 180, "5m": 300, "10m": 600, "off": 0}
INDEX_STATE = {"running": False, "cancel": False}


def get_arg(message, allow_format=False):
    text = message.text or ""
    if allow_format and message.entities and any(e.type.name in FMT_TYPES for e in message.entities):
        text = message.text.html
    parts = text.split(None, 1)
    return parts[1].strip() if len(parts) > 1 else ""


def fmt_secs(n):
    if not n:
        return "OFF"
    return f"{n // 3600}h" if n % 3600 == 0 else (f"{n // 60}m" if n % 60 == 0 else f"{n}s")


def onoff(v):
    return "✅ ON" if v else "❌ OFF"


def register_admin(app):
    owner = filters.private & filters.user(config.OWNER_ID)

    def cmd(*names):
        return owner & filters.command(list(names))

    async def usage(message, text):
        await message.reply_text(f"ℹ️ <b>Usage:</b>\n{text}", quote=True)

    async def toggle(message, key, value, text):
        await db.set_setting(key, value)
        await message.reply_text(text, quote=True)

    async def preview_ok(message, new_settings):
        """Render a sample caption; returns False if Telegram rejects the HTML."""
        s = await db.get_settings()
        s.update(new_settings)
        sample = build_caption(s, "Pushpa 2 2024", "1080p WEB-DL", "2.10 GB")
        if not sample:
            return True
        try:
            await message.reply_text(f"👀 <b>Preview:</b>\n\n{sample}", quote=True,
                                     disable_web_page_preview=True)
            return True
        except RPCError as e:
            await message.reply_text(f"❌ Invalid HTML / format, nothing saved.\n<code>{html.escape(str(e))}</code>",
                                     quote=True)
            return False

    # ---------------------------------------------------------- poster
    @app.on_message(cmd("poster_on"))
    async def poster_on(c, m):
        await toggle(m, "poster_enabled", True, "✅ HD poster & TMDB details <b>ON</b>.")

    @app.on_message(cmd("poster_off"))
    async def poster_off(c, m):
        await toggle(m, "poster_enabled", False, "❌ Poster <b>OFF</b>. Search results will be text only.")

    # ---------------------------------------------------------- caption
    @app.on_message(cmd("set_caption"))
    async def set_caption(c, m):
        arg = get_arg(m, allow_format=True)
        if not arg:
            return await usage(m, "<code>/set_caption 🎬 &lt;b&gt;{title}&lt;/b&gt; | {quality}\\n{watermark}</code>\n"
                                  "Placeholders: <code>{title}</code> <code>{quality}</code> <code>{watermark}</code> "
                                  "(optional <code>{size}</code>). HTML allowed. This overwrites the old caption.")
        arg = arg.replace("\\n", "\n")
        if await preview_ok(m, {"caption_format": arg}):
            await db.set_setting("caption_format", arg)
            await m.reply_text("✅ Caption format updated.", quote=True)

    @app.on_message(cmd("set_watermark"))
    async def set_watermark(c, m):
        arg = get_arg(m, allow_format=True)
        if not arg:
            return await usage(m, "<code>/set_watermark @MyChannel</code>\n<code>/set_watermark off</code>\n"
                                  "An existing hyperlink on the watermark is kept unless you send a new one.")
        if arg.lower() == "off":
            await db.set_setting("watermark_text", "")
            return await m.reply_text("✅ Watermark disabled.", quote=True)
        new = arg
        old = (await db.get_settings()).get("watermark_text") or ""
        link = re.search(r'<a\s+href="([^"]+)"[^>]*>.*?</a>', old, re.I | re.S)
        if link and not re.search(r"<a\b", arg, re.I):
            new = f'<a href="{link.group(1)}">{arg}</a>'
        if await preview_ok(m, {"watermark_text": new}):
            await db.set_setting("watermark_text", new)
            await m.reply_text("✅ Watermark updated.", quote=True)

    @app.on_message(cmd("set_hyperlink"))
    async def set_hyperlink(c, m):
        arg = get_arg(m)
        if not arg:
            return await usage(m, "<code>/set_hyperlink https://t.me/MyChannel</code>\n<code>/set_hyperlink off</code>")
        if arg.lower() == "off":
            await db.set_setting("caption_hyperlink", "")
            return await m.reply_text("✅ Caption hyperlink removed.", quote=True)
        if not arg.startswith(("http://", "https://", "tg://")):
            return await m.reply_text("❌ Link must start with http:// or https://", quote=True)
        if await preview_ok(m, {"caption_hyperlink": arg}):
            await db.set_setting("caption_hyperlink", arg)
            await m.reply_text("✅ Whole caption is now a clickable link.", quote=True)

    # ---------------------------------------------------------- shortener
    @app.on_message(cmd("shortener_on"))
    async def sh_on(c, m):
        await toggle(m, "shortener_enabled", True, "✅ Shortener verification <b>ON</b>.")

    @app.on_message(cmd("shortener_off"))
    async def sh_off(c, m):
        await toggle(m, "shortener_enabled", False, "❌ Shortener verification <b>OFF</b>.")

    @app.on_message(cmd("set_shortener"))
    async def set_shortener(c, m):
        args = m.command[1:]
        if len(args) < 2:
            return await usage(m, "<code>/set_shortener domain.com YOUR_API_KEY</code>")
        await db.set_setting("shortener_domain", args[0])
        await db.set_setting("shortener_api", args[1])
        try:
            await m.delete()   # hide the API key
        except Exception:
            pass
        await c.send_message(m.chat.id, f"✅ Shortener set: <code>{html.escape(args[0])}</code> (API key saved)")

    @app.on_message(cmd("shortener_time"))
    async def shortener_time(c, m):
        a = (m.command[1].lower() if len(m.command) > 1 else "")
        if a not in ALLOWED_SHORT:
            return await usage(m, "<code>/shortener_time 6h</code>  (6h, 12h, 24h, 48h, 72h)")
        await toggle(m, "shortener_time", ALLOWED_SHORT[a], f"✅ Verification valid for <b>{a}</b>.")

    # ---------------------------------------------------------- auto delete
    @app.on_message(cmd("autodelete_on"))
    async def ad_on(c, m):
        await toggle(m, "autodelete_enabled", True, "✅ PM auto-delete <b>ON</b>.")

    @app.on_message(cmd("autodelete_off"))
    async def ad_off(c, m):
        await toggle(m, "autodelete_enabled", False, "❌ PM auto-delete <b>OFF</b>.")

    @app.on_message(cmd("autodelete_time"))
    async def ad_time(c, m):
        a = (m.command[1].lower() if len(m.command) > 1 else "")
        if a not in ALLOWED_AUTODEL:
            return await usage(m, "<code>/autodelete_time 5m</code>  (1m, 5m, 30m, 1h)")
        await toggle(m, "autodelete_time", ALLOWED_AUTODEL[a], f"✅ PM files delete after <b>{a}</b>.")

    @app.on_message(cmd("group_clean_time"))
    async def gc_time(c, m):
        a = (m.command[1].lower() if len(m.command) > 1 else "")
        if a not in ALLOWED_GROUP:
            return await usage(m, "<code>/group_clean_time 5m</code>  (1m, 3m, 5m, 10m, off)")
        await toggle(m, "group_clean_time", ALLOWED_GROUP[a], f"✅ Group cleanup: <b>{a}</b>.")

    # ---------------------------------------------------------- force sub
    @app.on_message(cmd("fsub_on"))
    async def fs_on(c, m):
        await toggle(m, "fsub_enabled", True, "✅ Force-Sub <b>ON</b>.")

    @app.on_message(cmd("fsub_off"))
    async def fs_off(c, m):
        await toggle(m, "fsub_enabled", False, "❌ Force-Sub <b>OFF</b>.")

    async def _set_fsub(c, m, key):
        """Configure membership mode or request-to-join mode with the exact admin invite link.

        Syntax: /set_fsub_channel -1001234567890 join [invite_link]
                /set_fsub_channel -1001234567890 request https://t.me/+...
        Legacy syntax with only chat ID / @username remains join-required.
        """
        arg = get_arg(m)
        if not arg:
            return await usage(m,
                f"<code>/{m.command[0]} -1001234567890 join</code> — actual membership required\n"
                f"<code>/{m.command[0]} -1001234567890 request https://t.me/+...</code> — join request is enough\n"
                "Bot must be admin and able to receive join-request updates. Add the exact invite link for private chats.")
        if arg.lower() == "off":
            await db.set_setting(key, "")
            await db.set_setting(f"{key}_mode", "join")
            await db.set_setting(f"{key}_link", "")
            return await m.reply_text("✅ Removed.", quote=True)
        parts = arg.split()
        raw_target = parts[0]
        mode = "join"
        link = ""
        if len(parts) > 1 and parts[1].lower() in ("join", "request"):
            mode = parts[1].lower()
            link = parts[2] if len(parts) > 2 else ""
        elif len(parts) > 1:
            link = parts[1]
        if mode == "request" and not re.match(r"^https?://t\.me/(?:\+|joinchat/)", link):
            return await usage(m, f"<code>/{m.command[0]} -1001234567890 request https://t.me/+YourInviteCode</code>\n"
                                  "Request mode needs the exact request-to-join invite link.")
        target = int(raw_target) if raw_target.lstrip("-").isdigit() else raw_target
        try:
            chat = await c.get_chat(target)
        except RPCError as e:
            return await m.reply_text(f"❌ Cannot access that chat. Add the bot as admin first.\n<code>{html.escape(str(e))}</code>",
                                      quote=True)
        await db.set_setting(key, str(chat.id))
        await db.set_setting(f"{key}_mode", mode)
        await db.set_setting(f"{key}_link", link)
        mode_text = "📝 Request-to-Join: sending request is enough; approval is not required." if mode == "request" else "🔒 Join-required: user must actually be a member."
        await m.reply_text(
            f"✅ Saved: <b>{html.escape(chat.title or str(chat.id))}</b> (<code>{chat.id}</code>)\n"
            f"Mode: <b>{mode.upper()}</b>\n{mode_text}\n\n"
            "For request mode, keep the bot as admin with permission to receive join requests.", quote=True)

    @app.on_message(cmd("set_fsub_channel"))
    async def fs_channel(c, m):
        await _set_fsub(c, m, "fsub_channel")

    @app.on_message(cmd("set_fsub_group"))
    async def fs_group(c, m):
        await _set_fsub(c, m, "fsub_group")

    # ---------------------------------------------------------- status / stats
    @app.on_message(cmd("status"))
    async def status(c, m):
        s = await db.get_settings()
        api = s["shortener_api"]
        masked = (api[:3] + "***" + api[-2:]) if len(api) > 6 else ("set" if api else "—")
        text = (
            "⚙️ <b>Current Settings</b>\n\n"
            f"🖼 Poster: {onoff(s['poster_enabled'])}\n"
            f"📝 Caption: <code>{html.escape(s['caption_format'])}</code>\n"
            f"💧 Watermark: <code>{html.escape(s['watermark_text'] or 'OFF')}</code>\n"
            f"🔗 Caption link: <code>{html.escape(s['caption_hyperlink'] or 'OFF')}</code>\n\n"
            f"🔐 Shortener: {onoff(s['shortener_enabled'])}\n"
            f"   Domain: <code>{html.escape(s['shortener_domain'] or '—')}</code>\n"
            f"   API: <code>{html.escape(masked)}</code>\n"
            f"   Valid for: {s['shortener_time']}h\n\n"
            f"🗑 PM auto-delete: {onoff(s['autodelete_enabled'])} ({fmt_secs(s['autodelete_time'])})\n"
            f"🧹 Group cleanup: {fmt_secs(s['group_clean_time'])}\n\n"
            f"📢 Force-Sub: {onoff(s['fsub_enabled'])}\n"
            f"   Channel: <code>{s['fsub_channel'] or '—'}</code> ({s.get('fsub_channel_mode', 'join')})\n"
            f"   Group: <code>{s['fsub_group'] or '—'}</code> ({s.get('fsub_group_mode', 'join')})"
        )
        await m.reply_text(text, quote=True, disable_web_page_preview=True)

    @app.on_message(cmd("stats"))
    async def stats(c, m):
        await m.reply_text(f"📊 <b>Stats</b>\n\n👥 Users: <b>{await db.count_users()}</b>\n"
                           f"🎬 Files: <b>{await db.count_movies()}</b>", quote=True)

    @app.on_message(cmd("analytics"))
    async def analytics(c, m):
        data = await db.analytics(7)
        await m.reply_text(
            "📈 <b>Last 7 Days Analytics</b>\n\n"
            f"🔎 Searches: <b>{data.get('searches', 0)}</b>\n"
            f"📥 Downloads: <b>{data.get('downloads', 0)}</b>\n"
            f"📩 Requests: <b>{data.get('requests', 0)}</b>\n"
            f"▶ Online streams: <b>{data.get('stream_sessions', 0)}</b>\n\n"
            f"👥 Total users: <b>{await db.count_users()}</b>\n"
            f"🎬 Indexed files: <b>{await db.count_movies()}</b>", quote=True)

    @app.on_message(cmd("requests"))
    async def requests_list(c, m):
        items = await db.list_requests("pending", 20)
        if not items:
            return await m.reply_text("✅ No pending requests.", quote=True)
        lines = ["📩 <b>Pending Movie Requests</b>"]
        for item in items:
            lines.append(
                f"\n• <b>{html.escape(item.get('title', 'Unknown'))}</b> "
                f"— <code>{item['_id']}</code>\n  User: <code>{item['user_id']}</code>"
            )
        lines.append("\n\nUse /request_done ID or /request_reject ID.")
        await m.reply_text("".join(lines)[:4000], quote=True)

    async def _handle_request(c, m, status):
        rid = m.command[1].strip() if len(m.command) > 1 else ""
        if not rid:
            return await usage(m, f"<code>/{m.command[0]} REQUEST_ID</code>")
        item = await db.get_request(rid)
        if not item:
            return await m.reply_text("❌ Request not found or expired.", quote=True)
        result = await db.update_request_status(rid, status, m.from_user.id)
        if not result.modified_count:
            return await m.reply_text("ℹ️ This request has already been handled.", quote=True)
        label = "completed" if status == "completed" else "rejected"
        try:
            await c.send_message(
                item["user_id"],
                f"📩 Your request for <b>{html.escape(item['title'])}</b> has been <b>{label}</b> by the admin."
            )
        except Exception as e:
            log.info("Could not notify request user %s: %s", item["user_id"], e)
        await m.reply_text(f"✅ Request <code>{rid}</code> marked {label}.", quote=True)

    @app.on_message(cmd("request_done"))
    async def request_done(c, m):
        await _handle_request(c, m, "completed")

    @app.on_message(cmd("request_reject"))
    async def request_reject(c, m):
        await _handle_request(c, m, "rejected")

    # ---------------------------------------------------------- index
    @app.on_message(cmd("stopindex"))
    async def stop_index(c, m):
        INDEX_STATE["cancel"] = True
        await m.reply_text("🛑 Stopping index...", quote=True)

    @app.on_message(cmd("index"))
    async def index_cmd(c, m):
        if INDEX_STATE["running"]:
            return await m.reply_text("⚠️ Indexing is already running. Use /stopindex to stop.", quote=True)
        last_id, first_id = None, 1
        r = m.reply_to_message
        if r:
            last_id = getattr(r, "forward_from_message_id", None) or (
                r.id if r.chat and r.chat.id == config.SOURCE_CHAT_ID else None)
        nums = []
        for a in m.command[1:]:
            a = a.rstrip("/").split("/")[-1]
            if a.isdigit():
                nums.append(int(a))
        if nums:
            last_id = nums[0]
            if len(nums) > 1:
                first_id = max(1, min(nums[1], last_id))
        if not last_id:
            return await usage(m, "Bots cannot read channel history, so tell me the newest message ID:\n"
                                  "<code>/index 5230</code> (index 1 → 5230)\n<code>/index 5230 1000</code> (5230 → 1000)\n"
                                  "or reply to a <b>forwarded</b> last message of the source channel with /index.\n"
                                  "Tip: copy a post link, the number at the end is its ID.")
        INDEX_STATE.update(running=True, cancel=False)
        status_msg = await m.reply_text("⏳ Indexing started...", quote=True)
        saved = dup = skipped = batches = 0
        try:
            for start in range(last_id, first_id - 1, -100):
                if INDEX_STATE["cancel"]:
                    break
                ids = list(range(start, max(start - 100, first_id - 1), -1))
                msgs = []
                while True:
                    try:
                        msgs = await c.get_messages(config.SOURCE_CHAT_ID, ids)
                        break
                    except FloodWait as e:
                        await asyncio.sleep(e.value + 1)
                    except Exception as e:
                        log.warning("index batch error: %s", e)
                        break
                for msg in msgs or []:
                    if not msg or msg.empty:
                        continue
                    data = extract_media_data(msg)
                    if not data:
                        skipped += 1
                    elif await db.save_movie(data):
                        saved += 1
                    else:
                        dup += 1
                batches += 1
                if batches % 5 == 0:
                    try:
                        await status_msg.edit_text(f"⏳ Indexing... at ID {start}\n✅ New: {saved} | ♻️ Duplicate: {dup} | ⏭ Skipped: {skipped}")
                    except FloodWait as e:
                        await asyncio.sleep(e.value)
                    except Exception:
                        pass
                await asyncio.sleep(1)
        finally:
            was_cancel = INDEX_STATE["cancel"]
            INDEX_STATE.update(running=False, cancel=False)
        await status_msg.edit_text(f"{'🛑 Stopped' if was_cancel else '✅ Index complete'}\n\n"
                                   f"✅ New: {saved}\n♻️ Duplicate: {dup}\n⏭ Skipped (non-video): {skipped}")

    # ---------------------------------------------------------- broadcast
    @app.on_message(cmd("broadcast"))
    async def broadcast(c, m):
        if not m.reply_to_message:
            return await usage(m, "Reply to any message with <code>/broadcast</code>")
        ids = await db.all_user_ids()
        note = await m.reply_text(f"📢 Broadcasting to {len(ids)} users...", quote=True)
        ok = fail = 0
        for uid in ids:
            try:
                await m.reply_to_message.copy(uid)
                ok += 1
            except FloodWait as e:
                await asyncio.sleep(e.value + 1)
                try:
                    await m.reply_to_message.copy(uid)
                    ok += 1
                except Exception:
                    fail += 1
            except (UserIsBlocked, InputUserDeactivated, PeerIdInvalid):
                await db.remove_user(uid)
                fail += 1
            except Exception:
                fail += 1
            await asyncio.sleep(0.05)
        await note.edit_text(f"✅ Broadcast done\n\n📬 Sent: {ok}\n❌ Failed/Removed: {fail}")
