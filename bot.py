import asyncio
import html
import logging
import math
import os
import re
import uuid

import aiohttp
from pyrogram import Client, filters, idle
from pyrogram.enums import ChatMemberStatus, ChatType, ParseMode
from pyrogram.errors import FloodWait, MessageNotModified, UserNotParticipant
from pyrogram.types import (InlineKeyboardButton as Btn, InlineKeyboardMarkup as Markup,
                            InputMediaDocument, InputMediaVideo)
from pyrogram.handlers import ChatJoinRequestHandler

import config
from admin import register_admin, set_bot_commands
from database import db
from helpers import (build_caption, cleanup_files, extract_media_data, make_poster_files,
                     parse_query, shorten_url, strip_html, tmdb_search)
from streaming import start_web

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("bot")

app = Client(
    "MovieBot",
    api_id=config.API_ID,
    api_hash=config.API_HASH,
    bot_token=config.BOT_TOKEN,
    workers=32,
    in_memory=True,
    parse_mode=ParseMode.HTML,
)
BOT = {"username": ""}
THUMB_SEM = asyncio.Semaphore(2)
BG_TASKS = set()
LINK_CACHE = {}

WELCOME = ("👋 <b>Hello {name}!</b>\n\n🎬 Send me any movie / series name and I will find it for you.\n"
           "For series add the season, e.g. <code>Breaking Bad S05</code>.\n\n"
           "In groups just type the name as well.")
HELP = ("ℹ️ <b>How to use</b>\n\n1️⃣ Type a movie or series name (correct spelling)\n"
        "2️⃣ Tap the file button you want\n3️⃣ The bot sends it in PM\n\n"
        "📺 Series: add season like <code>S01</code> or <code>Season 1</code>.\n"
        "🔍 Not found? You can request it to the admin.")


# ===================================================================== utils
def _task_done(task):
    BG_TASKS.discard(task)
    if task.cancelled():
        return
    error = task.exception()
    if error:
        log.error("Background task failed", exc_info=(type(error), error, error.__traceback__))


def spawn(coro):
    task = asyncio.create_task(coro)
    BG_TASKS.add(task)
    task.add_done_callback(_task_done)
    return task


async def _delete_later(client, chat_id, ids, delay):
    await asyncio.sleep(delay)
    try:
        await client.delete_messages(chat_id, ids)
    except Exception:
        pass


def schedule_delete(client, chat_id, ids, delay):
    if delay and delay > 0:
        spawn(_delete_later(client, chat_id, ids, delay))


def mention(user):
    return f'<a href="tg://user?id={user.id}">{html.escape(user.first_name or "User")}</a>'


def is_group(message):
    return message.chat.type in (ChatType.GROUP, ChatType.SUPERGROUP)


# ===================================================================== auto index
@app.on_message(filters.chat(config.SOURCE_CHAT_ID) & (filters.video | filters.document))
async def auto_index(client, message):
    data = extract_media_data(message)
    if data and await db.save_movie(data):
        log.info("Indexed: %s %s", data["clean_name"], data["quality"])


# ===================================================================== search UI
def build_markup(search_id, items, page, user_id):
    total = max(1, math.ceil(len(items) / config.PAGE_SIZE))
    page %= total
    rows = [[Btn("📥 Get All Files", url=f"https://t.me/{BOT['username']}?start=all_{search_id}")]]
    for it in items[page * config.PAGE_SIZE:(page + 1) * config.PAGE_SIZE]:
        label = f"🎬 {it['s']} | {it['n']} {it['q']}".strip()[:60]
        row = [Btn(label, url=f"https://t.me/{BOT['username']}?start=file_{it['u']}")]
        if config.STREAM_ACTIVE:
            row.append(Btn("▶ Watch", url=f"https://t.me/{BOT['username']}?start=watch_{it['u']}"))
        row.append(Btn("⭐", callback_data=f"fav_{it['u']}"))
        rows.append(row)
    rows.append([
        Btn("⬅️ BACK", callback_data=f"pg_{search_id}_{page - 1}_{user_id}"),
        Btn(f"📄 PAGE {page + 1}/{total}", callback_data="noop"),
        Btn("NEXT ➡️", callback_data=f"pg_{search_id}_{page + 1}_{user_id}"),
    ])
    return Markup(rows)


async def reply_with_poster(message, tmdb, text, markup, settings):
    if tmdb and tmdb.get("poster_url"):
        hd = thumb = None
        try:
            hd, thumb = await make_poster_files(tmdb["poster_url"], settings.get("watermark_text", ""))
            return await message.reply_photo(hd, caption=text, reply_markup=markup, quote=True)
        except Exception as e:
            log.warning("poster failed, falling back to text: %s", e)
        finally:
            cleanup_files(hd, thumb)
    return await message.reply_text(text, reply_markup=markup, quote=True, disable_web_page_preview=True)


def details_text(tmdb):
    return (f"🎬 <b>{html.escape(tmdb['title'])}</b>\n"
            f"📅 <b>Release Date:</b> {tmdb['date']}\n"
            f"🌐 <b>Language:</b> {html.escape(tmdb['language'])}\n"
            f"⭐ <b>Rating:</b> {tmdb['rating']}")


async def send_results(message, query, clean_q, season, results, settings):
    user = message.from_user
    items = [{"u": d["file_unique_id"], "n": d.get("clean_name", ""), "q": d.get("quality", ""),
              "s": d.get("size_text", "")} for d in results[:200]]
    sid = await db.save_search(user.id, query, items)
    markup = build_markup(sid, items, 0, user.id)
    req = f"👤 <b>Requested by:</b> {mention(user)}"
    if settings["poster_enabled"]:
        tmdb = await tmdb_search(clean_q, season)
        if tmdb:
            return await reply_with_poster(message, tmdb, f"{details_text(tmdb)}\n\n{req}", markup, settings)
    text = f"{req}\n🔍 <b>Result for:</b> {html.escape(query)}"
    return await message.reply_text(text, reply_markup=markup, quote=True, disable_web_page_preview=True)


async def send_not_found(message, query, clean_q, season, settings):
    user = message.from_user
    tmdb = await tmdb_search(clean_q, season)
    if tmdb is None:   # Case C
        return await message.reply_text(
            "❌ <b>Wrong Spelling / Not Found!</b>\n\nPlease check the spelling and search again.", quote=True)
    req = f"👤 <b>Requested by:</b> {mention(user)}"
    if tmdb["released"]:   # Case A
        rid = await db.save_request(user.id, tmdb["title"], tmdb["date"], query)
        text = f"{details_text(tmdb)}\n\n😔 Not available in our database yet.\n\n{req}"
        markup = Markup([[Btn("📩 Request to Admin", callback_data=f"req_{rid}")]])
    else:                  # Case B
        text = (f"⏳ <b>Movie/Series Not Released Yet!</b>\n\n🎬 <b>Title:</b> {html.escape(tmdb['title'])}\n"
                f"📅 <b>Release Date:</b> {tmdb['date']}\n\n{req}")
        markup = None
    if settings["poster_enabled"]:
        return await reply_with_poster(message, tmdb, text, markup, settings)
    return await message.reply_text(text, reply_markup=markup, quote=True, disable_web_page_preview=True)


@app.on_message(filters.text & (filters.private | filters.group) & ~filters.regex(r"^/")
                & ~filters.bot & ~filters.via_bot, group=1)
async def search_handler(client, message):
    if not message.from_user:
        return
    query = (message.text or "").strip()
    if len(query) < 2 or len(query) > 80 or len(query.split()) > 10 or "http" in query.lower():
        return
    user = message.from_user
    clean_q, season = parse_query(query)
    if not clean_q:
        return
    try:
        await db.add_user(user.id, user.first_name or "")
        await db.track_event("searches")
        settings = await db.get_settings()
        results = await db.search_movies(clean_q, season)
        if not results:
            without_year = re.sub(r"\b(?:19|20)\d{2}\b", " ", clean_q)
            without_year = re.sub(r"\s+", " ", without_year).strip()
            if without_year and without_year != clean_q:
                results = await db.search_movies(without_year, season)
        if results:
            reply = await send_results(message, query, clean_q, season, results, settings)
        else:
            reply = await send_not_found(message, query, clean_q, season, settings)
    except FloodWait as e:
        await asyncio.sleep(e.value)
        return
    except Exception as e:
        log.exception("search failed: %s", e)
        return
    if is_group(message) and reply:
        schedule_delete(client, message.chat.id, [message.id, reply.id], settings["group_clean_time"])


@app.on_callback_query(filters.regex(r"^pg_"))
async def page_cb(client, cq):
    try:
        _, sid, page, uid = cq.data.split("_")
        if cq.from_user.id != int(uid):
            return await cq.answer("❌ This is not your search! Please search yourself.", show_alert=True)
        doc = await db.get_search(sid)
        if not doc:
            return await cq.answer("⌛ Search expired. Please search again.", show_alert=True)
        await cq.message.edit_reply_markup(build_markup(sid, doc["items"], int(page), int(uid)))
    except MessageNotModified:
        pass
    except Exception as e:
        log.warning("page_cb: %s", e)
    await cq.answer()


@app.on_callback_query(filters.regex(r"^req_"))
async def request_cb(client, cq):
    doc = await db.get_request(cq.data[4:])
    if not doc:
        return await cq.answer("⌛ Expired. Please search again.", show_alert=True)
    if cq.from_user.id != doc["user_id"]:
        return await cq.answer("❌ Only the person who searched can request this.", show_alert=True)
    if not doc.get("sent"):
        u = cq.from_user
        text = (f"📩 <b>New Movie Request</b>\n\n🎬 <b>Name:</b> {html.escape(doc['title'])}\n"
                f"📅 <b>Release Date:</b> {doc['date']}\n🔍 <b>Searched:</b> <code>{html.escape(doc['query'])}</code>\n"
                f"👤 <b>User:</b> {mention(u)} (<code>{u.id}</code>)")
        delivered = False
        for chat in {config.OWNER_ID, config.LOG_CHANNEL_ID}:
            if chat:
                try:
                    await client.send_message(chat, text)
                    delivered = True
                except Exception as e:
                    log.warning("request alert to %s failed: %s", chat, e)
        if not delivered:
            return await cq.answer("⚠️ Admin notification failed. Please try again later.", show_alert=True)
        await db.mark_request_sent(doc["_id"])
        await db.track_event("requests")
    try:
        await cq.message.edit_reply_markup(Markup([[Btn("✅ Requested to Admin", callback_data="noop_req")]]))
    except MessageNotModified:
        pass
    await cq.answer("✅ Request sent to admin!")


@app.on_callback_query(filters.regex(r"^fav_"))
async def favorite_cb(client, cq):
    if not cq.from_user:
        return await cq.answer("Unable to identify user.", show_alert=True)
    result = await db.toggle_favorite(cq.from_user.id, cq.data[4:])
    if result is None:
        return await cq.answer("This file is no longer available.", show_alert=True)
    await cq.answer("⭐ Added to Favorites" if result else "Removed from Favorites")


@app.on_message(filters.command("myrequests") & filters.private)
async def myrequests_cmd(client, message):
    items = await db.list_user_requests(message.from_user.id)
    if not items:
        return await message.reply_text("📩 You have not submitted any movie requests yet.")
    lines = ["📩 <b>Your Recent Requests</b>"]
    for item in items:
        status = item.get("status", "pending").replace("_", " ").title()
        lines.append(f"\n• <b>{html.escape(item.get('title', 'Unknown'))}</b> — {html.escape(status)}")
    await message.reply_text("".join(lines)[:4000])


@app.on_message(filters.command("favorites") & filters.private)
async def favorites_cmd(client, message):
    items = await db.list_favorites(message.from_user.id)
    if not items:
        return await message.reply_text("⭐ Your favorites list is empty. Save a result using the ⭐ button.")
    rows = []
    for item in items:
        movie = await db.get_movie(item["file_unique_id"])
        if movie:
            label = f"🎬 {item.get('title', 'Movie')} {item.get('quality', '')}".strip()[:60]
            row = [Btn(label, url=f"https://t.me/{BOT['username']}?start=file_{item['file_unique_id']}")]
            if config.STREAM_ACTIVE:
                row.append(Btn("▶ Watch", url=f"https://t.me/{BOT['username']}?start=watch_{item['file_unique_id']}"))
            rows.append(row)
    if not rows:
        return await message.reply_text("No saved files are currently available.")
    await message.reply_text("⭐ <b>Your Favorites</b>", reply_markup=Markup(rows))


@app.on_callback_query(filters.regex(r"^noop"))
async def noop_cb(client, cq):
    await cq.answer("✅ Already requested to admin." if cq.data == "noop_req" else "")


# ===================================================================== force sub
async def get_join_link(client, chat_id, settings=None, key=None):
    # Prefer the exact invite link configured by the admin (especially request-to-join links).
    if settings and key:
        custom = settings.get(f"{key}_link")
        if custom:
            return custom
    if LINK_CACHE.get(chat_id):
        return LINK_CACHE[chat_id]
    link = None
    try:
        chat = await client.get_chat(chat_id)
        link = f"https://t.me/{chat.username}" if chat.username else (
            chat.invite_link or await client.export_chat_invite_link(chat_id))
    except Exception as e:
        log.warning("join link error: %s", e)
    if link:
        LINK_CACHE[chat_id] = link
    return link


async def check_fsub(client, user_id, settings):
    if not settings.get("fsub_enabled"):
        return []
    missing = []
    for key, label in (("fsub_channel", "📢 Channel"), ("fsub_group", "👥 Group")):
        chat = settings.get(key)
        if not chat:
            continue
        chat_id = int(chat) if str(chat).lstrip("-").isdigit() else chat
        mode = settings.get(f"{key}_mode", "join")
        if mode == "request":
            # Already a real member (e.g. joined before) is always fine.
            try:
                member = await client.get_chat_member(chat_id, user_id)
                if member.status not in (ChatMemberStatus.LEFT, ChatMemberStatus.BANNED):
                    continue
            except UserNotParticipant:
                pass
            except Exception as e:
                log.warning("fsub member check (request mode) failed: %s", e)
            # Otherwise a real Telegram ChatJoinRequest update is the proof; approval not required.
            if await db.has_fsub_request(chat_id, user_id):
                continue
            link = await get_join_link(client, chat_id, settings, key)
            missing.append((f"📝 Request to Join {label}", link, "request"))
            continue
        try:
            member = await client.get_chat_member(chat_id, user_id)
            if member.status in (ChatMemberStatus.LEFT, ChatMemberStatus.BANNED):
                missing.append((f"{label} — Join Required",
                                await get_join_link(client, chat_id, settings, key), "join"))
        except UserNotParticipant:
            missing.append((f"{label} — Join Required",
                            await get_join_link(client, chat_id, settings, key), "join"))
        except Exception as e:
            log.error("fsub check failed (%s): %s", chat, e)
            # Unknown membership status must never be treated as a successful join.
            missing.append((f"{label} — Check Required",
                            await get_join_link(client, chat_id, settings, key), "error"))
    return missing


async def on_fsub_join_request(client, request):
    """Persist actual pending join requests; never trust a button click as proof."""
    try:
        settings = await db.get_settings()
        if not settings.get("fsub_enabled"):
            return
        chat_id = int(request.chat.id)
        user_id = int(request.from_user.id)
        for key in ("fsub_channel", "fsub_group"):
            configured = settings.get(key)
            if configured and str(configured).lstrip("-").isdigit() and int(configured) == chat_id:
                if settings.get(f"{key}_mode", "join") == "request":
                    await db.record_fsub_request(chat_id, user_id)
                break
    except Exception:
        log.exception("Could not save force-sub join request")


app.add_handler(ChatJoinRequestHandler(on_fsub_join_request))


# ===================================================================== file delivery
def can_rethumb(movie):
    mb = config.THUMB_REUPLOAD_MAX_MB
    return bool(mb > 0 and config.DUMP_CHANNEL_ID and config.TMDB_API_KEY and movie.get("clean_name")
                and 0 < movie.get("file_size", 0) <= mb * 1024 * 1024)


async def rethumb_and_copy(client, user_id, movie, caption, settings, wm_key):
    """DUMP -> edit_message_media(new thumb) -> copy_message to user -> delete from DUMP."""
    q, season = parse_query(movie["clean_name"])
    tmdb = await tmdb_search(q, season)
    if not tmdb or not tmdb.get("poster_url"):
        return None
    hd = thumb = local = None
    dump_id = None
    try:
        hd, thumb = await make_poster_files(tmdb["poster_url"], settings.get("watermark_text", ""))
        async with THUMB_SEM:
            dump = await client.send_cached_media(config.DUMP_CHANNEL_ID, movie["file_id"], caption=caption)
            dump_id = dump.id
            name = re.sub(r"[^\w.\- ]", "_", movie.get("file_name") or "file.mkv")
            local = await client.download_media(
                movie["file_id"], file_name=os.path.join(config.TMP_DIR, f"{uuid.uuid4().hex}_{name}"))
            edited = None
            if movie.get("is_video"):   # 1st preference: video with streaming
                try:
                    edited = await client.edit_message_media(
                        config.DUMP_CHANNEL_ID, dump_id,
                        InputMediaVideo(local, thumb=thumb, caption=caption,
                                        width=movie.get("width", 0), height=movie.get("height", 0),
                                        duration=movie.get("duration", 0), supports_streaming=True))
                except FloodWait:
                    raise
                except Exception as e:
                    log.info("video edit failed, trying document: %s", e)
            if edited is None:          # fallback: document
                edited = await client.edit_message_media(
                    config.DUMP_CHANNEL_ID, dump_id, InputMediaDocument(local, thumb=thumb, caption=caption))
            sent = await client.copy_message(user_id, config.DUMP_CHANNEL_ID, dump_id)  # no "edited" tag
            new_media = edited.video or edited.document
            if new_media:   # next time: instant delivery with the new thumbnail
                await db.set_thumb_cache(movie["file_unique_id"], new_media.file_id, wm_key)
            return sent
    except FloodWait:
        raise
    except Exception as e:
        log.warning("rethumb failed: %s", e)
        return None
    finally:
        if dump_id:
            try:
                await client.delete_messages(config.DUMP_CHANNEL_ID, dump_id)
            except Exception:
                pass
        cleanup_files(hd, thumb, local)


async def send_video_with_cover(user_id, movie, caption, cover_path):
    """Bot API sendVideo: existing file_id + new cover image. No download/re-upload, any file size."""
    form = aiohttp.FormData()
    form.add_field("chat_id", str(user_id))
    form.add_field("video", movie["file_id"])
    form.add_field("caption", caption)
    form.add_field("parse_mode", "HTML")
    form.add_field("supports_streaming", "true")
    for k in ("width", "height", "duration"):
        if movie.get(k):
            form.add_field(k, str(movie[k]))
    form.add_field("cover", "attach://cover_file")
    with open(cover_path, "rb") as f:
        form.add_field("cover_file", f.read(), filename="cover.jpg", content_type="image/jpeg")
    url = f"https://api.telegram.org/bot{config.BOT_TOKEN}/sendVideo"
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30)) as s:
        async with s.post(url, data=form) as r:
            js = await r.json()
    if not js.get("ok"):
        raise RuntimeError(js.get("description", "sendVideo failed"))
    return js["result"]["message_id"]


async def cover_delivery(user_id, movie, caption, settings):
    q, season = parse_query(movie["clean_name"])
    tmdb = await tmdb_search(q, season)
    if not tmdb or not tmdb.get("poster_url"):
        return None
    hd = thumb = None
    try:
        hd, thumb = await make_poster_files(tmdb["poster_url"], settings.get("watermark_text", ""))
        return await send_video_with_cover(user_id, movie, caption, hd)
    except Exception as e:
        log.warning("cover delivery failed, falling back: %s", e)
        return None
    finally:
        cleanup_files(hd, thumb)


async def deliver_file(client, user_id, movie, settings):
    caption = build_caption(settings, movie.get("clean_name", ""), movie.get("quality", ""),
                            movie.get("size_text", ""))
    wm_key = strip_html(settings.get("watermark_text") or "")
    sent = None
    if movie.get("is_video") and movie.get("clean_name") and config.TMDB_API_KEY:
        mid = await cover_delivery(user_id, movie, caption, settings)
        if mid:
            if settings["autodelete_enabled"]:
                schedule_delete(client, user_id, [mid], settings["autodelete_time"])
            return mid
    if movie.get("thumb_file_id") and movie.get("thumb_wm") == wm_key:
        try:
            sent = await client.send_cached_media(user_id, movie["thumb_file_id"], caption=caption)
        except FloodWait:
            raise
        except Exception:
            sent = None
    if sent is None and can_rethumb(movie):
        sent = await rethumb_and_copy(client, user_id, movie, caption, settings, wm_key)
    if sent is None:
        sent = await client.send_cached_media(user_id, movie["file_id"], caption=caption)
    if settings["autodelete_enabled"]:
        schedule_delete(client, user_id, [sent.id], settings["autodelete_time"])
    return sent


async def deliver_safe(client, user_id, movie, settings):
    for _ in range(3):
        try:
            return await deliver_file(client, user_id, movie, settings)
        except FloodWait as e:
            await asyncio.sleep(e.value + 1)
        except Exception as e:
            log.warning("deliver failed: %s", e)
            return None
    return None


async def delete_notice(client, user_id, settings):
    if not settings["autodelete_enabled"]:
        return
    mins = max(1, settings["autodelete_time"] // 60)
    note = await client.send_message(
        user_id, f"⚠️ <b>Files will be deleted in {mins} min.</b> Forward/save them somewhere safe now.")
    schedule_delete(client, user_id, [note.id], settings["autodelete_time"])


async def send_all(client, user_id, items, settings):
    sent = failed = 0
    for it in items:
        try:
            movie = await db.get_movie(it["u"])
            if movie and await deliver_safe(client, user_id, movie, settings):
                sent += 1
                await db.track_event("downloads")
            else:
                failed += 1
        except Exception:
            failed += 1
            log.exception("bulk delivery item failed for user %s", user_id)
        await asyncio.sleep(1)
    await client.send_message(
        user_id, f"📦 <b>Delivery complete</b>\n\n✅ Sent: <b>{sent}</b>\n❌ Unavailable/failed: <b>{failed}</b>"
    )
    if sent:
        await delete_notice(client, user_id, settings)


async def send_payload(client, message, payload, settings):
    user_id = message.from_user.id
    if payload.startswith("file_"):
        movie = await db.get_movie(payload[5:])
        if not movie:
            return await message.reply_text("❌ File not found or removed.")
        wait = await message.reply_text("⏳ Sending your file...")
        sent = await deliver_safe(client, user_id, movie, settings)
        try:
            await wait.delete()
        except Exception:
            pass
        if sent:
            await db.track_event("downloads")
            await delete_notice(client, user_id, settings)
        else:
            await message.reply_text("❌ Could not send the file. Please try again later.")
    elif payload.startswith("watch_"):
        if not config.STREAM_ACTIVE:
            return await message.reply_text(
                "⚠️ Online streaming is currently turned off. Please use the normal download button."
            )
        movie = await db.get_movie(payload[6:])
        if not movie:
            return await message.reply_text("❌ File not found or removed.")
        if not movie.get("is_video"):
            return await message.reply_text("⚠️ This file is not a video, so it cannot be streamed in the browser.")
        cap = config.STREAM_MONTHLY_LIMIT_GB * 1024 ** 3
        if cap and await db.stream_bytes_month() >= cap:
            return await message.reply_text(
                "⚠️ Online streaming limit for this month is reached. Please use the normal download button.")
        token = await db.create_stream_token(user_id, movie["file_unique_id"])
        watch_url = f"{config.PUBLIC_BASE_URL}/watch/{token}"
        channel_line = html.escape(config.CHANNEL_NAME or "My Movie Channel")
        if config.CHANNEL_USERNAME:
            channel_line = f'<a href="https://t.me/{html.escape(config.CHANNEL_USERNAME)}">{channel_line}</a>'
        await message.reply_text(
            f"▶ <b>Online player ready</b>\n\n🎬 <b>{html.escape(movie.get('clean_name') or movie.get('file_name') or 'Video')}</b>\n"
            f"📺 {channel_line}\n\nThis private link expires in {config.STREAM_TOKEN_HOURS} hours.",
            reply_markup=Markup([[Btn("▶ Watch in Browser", url=watch_url)],
                                 [Btn("📺 Open Channel", url=f"https://t.me/{config.CHANNEL_USERNAME}")]
                                 if config.CHANNEL_USERNAME else [Btn("▶ Open Player", url=watch_url)]]),
            disable_web_page_preview=True,
        )
    elif payload.startswith("all_"):
        doc = await db.get_search(payload[4:])
        if not doc:
            return await message.reply_text("⌛ This search expired. Please search again.")
        await message.reply_text(f"📥 Sending <b>{len(doc['items'])}</b> files, please wait...")
        spawn(send_all(client, user_id, doc["items"], settings))


async def handle_delivery(client, message, payload):
    user_id = message.from_user.id
    settings = await db.get_settings()

    missing = await check_fsub(client, user_id, settings)
    if missing:
        rows = [[Btn(label, url=link)] for label, link, _mode in missing if link]
        rows.append([Btn("🔄 I've completed the required step — Check Again", url=f"https://t.me/{BOT['username']}?start={payload}")])
        request_only = any(mode == "request" for _label, _link, mode in missing)
        join_required = any(mode == "join" for _label, _link, mode in missing)
        check_error = any(mode == "error" for _label, _link, mode in missing)
        note = "🚫 <b>Complete the channel requirements to get this file.</b>\n\n"
        if request_only:
            note += "📝 For a Request-to-Join channel, sending the join request is enough. You do NOT need to wait for admin approval.\n"
        if join_required:
            note += "👥 For a Join-required channel/group, you must actually join before continuing.\n"
        if check_error:
            note += "⚠️ Telegram could not verify one of the configured channels. Access remains blocked until verification works. Contact the admin if this continues.\n"
        if any(not link for _label, link, _mode in missing):
            note += "\n⚠️ A join link is unavailable. Please contact the bot admin."
        return await message.reply_text(note, reply_markup=Markup(rows))

    need_verify = (settings["shortener_enabled"] and settings["shortener_domain"] and settings["shortener_api"]
                   and user_id != config.OWNER_ID and not await db.is_verified(user_id))
    if need_verify:
        token = await db.create_token(user_id, payload)
        deep = f"https://t.me/{BOT['username']}?start=verify_{token}"
        short = await shorten_url(settings["shortener_domain"], settings["shortener_api"], deep)
        if short:
            return await message.reply_text(
                "🔐 <b>Verification Required!</b>\n\nTap the button, complete the short verification and come back.\n"
                f"Once verified you can download files for <b>{settings['shortener_time']} hours</b>.",
                reply_markup=Markup([[Btn("✅ Verify Now", url=short)]]))
        log.warning("Shortener failed -> delivering without verification")

    await send_payload(client, message, payload, settings)


# ===================================================================== /start /help
@app.on_message(filters.command("start") & filters.private)
async def start_cmd(client, message):
    user = message.from_user
    await db.add_user(user.id, user.first_name or "")
    payload = message.command[1] if len(message.command) > 1 else ""
    if payload.startswith("verify_"):
        tok = await db.consume_token(payload[7:])
        if not tok or tok["user_id"] != user.id:
            return await message.reply_text("❌ Invalid or expired verification link. Please request the file again.")
        settings = await db.get_settings()
        await db.set_verified(user.id, settings["shortener_time"])
        await message.reply_text(f"✅ <b>Verified!</b> You can download files for {settings['shortener_time']} hours.")
        return await handle_delivery(client, message, tok["payload"])
    if payload.startswith(("file_", "all_", "watch_")):
        return await handle_delivery(client, message, payload)
    await message.reply_text(WELCOME.format(name=html.escape(user.first_name or "there")) +
                             "\n▶ Online watch is available on supported videos.")


@app.on_message(filters.command("help"))
async def help_cmd(client, message):
    await message.reply_text(HELP + "\n\n▶ Tap Watch to open the responsive web player (when configured).\n"
                             "⭐ Use /favorites to view saved files.\n📩 Use /myrequests to track your requests.", quote=True)


register_admin(app)


# ===================================================================== main
async def main():
    config.validate_config()
    os.makedirs(config.TMP_DIR, exist_ok=True)
    web_runner = None
    try:
        await db.init()
        await app.start()
        web_runner = await start_web(app, db)
        me = await app.get_me()
        BOT["username"] = me.username
        await set_bot_commands(app)
        log.info("Bot started as @%s", me.username)
        await idle()
    finally:
        if app.is_connected:
            await app.stop()
        if web_runner:
            await web_runner.cleanup()
        db.client.close()


if __name__ == "__main__":
    asyncio.get_event_loop().run_until_complete(main())
