"""Responsive branded web player with HTTP byte-range streaming from Telegram.

NOTE: every byte watched here passes through THIS server (counts as its outbound bandwidth).
STREAM_MONTHLY_LIMIT_GB protects free plans. Telegram's own in-app player uses no server bandwidth.
"""
import asyncio
import html
import logging
import mimetypes
import os
import re
from string import Template
from urllib.parse import quote, urlparse

from aiohttp import web

import config

log = logging.getLogger("streaming")
CHUNK_SIZE = 1024 * 1024  # Pyrogram stream_media uses 1 MiB chunks.

PAGE = Template(r'''<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="theme-color" content="#050711"><title>$brand | $title</title>
<style>
:root{--bg:#050711;--card:#0a0f1f;--line:#1b2338;--btn:#131a2c;--txt:#f1f4fb;--mut:#9aa6bd;--r1:#ff4d6d;--r2:#ff8a3d}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--txt);font:16px/1.5 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;min-height:100vh}
a{color:inherit;text-decoration:none}
.top{display:flex;justify-content:space-between;align-items:center;padding:18px 20px;border-bottom:1px solid var(--line);position:relative}
.brand{font:700 clamp(24px,6vw,34px) ui-monospace,Menlo,Consolas,monospace;background:linear-gradient(90deg,var(--r1),var(--r2));-webkit-background-clip:text;background-clip:text;color:transparent}
.burger{background:none;border:0;color:var(--txt);font-size:30px;cursor:pointer;line-height:1}
.menu{display:none;position:absolute;right:14px;top:62px;background:var(--card);border:1px solid var(--line);border-radius:14px;padding:8px;min-width:210px;z-index:9;box-shadow:0 14px 40px #000a}
.menu.open{display:block}.menu a{display:block;padding:11px 14px;border-radius:10px;font-weight:600}.menu a:hover{background:var(--btn)}
.tag{text-align:center;color:var(--mut);font-weight:650;letter-spacing:.3px;margin:22px 12px 20px;font-size:clamp(15px,3.6vw,19px)}.tag b{color:var(--r1);font-weight:650}
.wrap{width:min(960px,100% - 28px);margin:0 auto}
.player{border:2px solid #232c44;border-radius:22px;overflow:hidden;background:#000;box-shadow:0 18px 60px #0009}
video{display:block;width:100%;max-height:70vh;aspect-ratio:16/9;background:#000;object-fit:contain}
.card{margin:22px 0;background:var(--card);border:1px solid var(--line);border-radius:20px;padding:clamp(16px,4vw,30px)}
h1{margin:0 0 14px;font-size:clamp(20px,4.6vw,30px);line-height:1.25;overflow-wrap:anywhere}
.badge{display:inline-flex;gap:8px;align-items:center;color:var(--r1);border:1px solid #5a2236;background:#1b0d18;border-radius:10px;padding:8px 14px;font-weight:650;margin-bottom:18px}
.q{display:flex;gap:8px;flex-wrap:wrap;margin:0 0 18px;align-items:center}.q span{color:var(--mut);font-weight:600;margin-right:4px}
.q a{padding:7px 14px;border-radius:999px;border:1px solid var(--line);background:var(--btn);font-weight:650;font-size:14px}.q a.on{background:linear-gradient(90deg,var(--r1),var(--r2));border-color:transparent;color:#190610}
.btn{display:flex;align-items:center;justify-content:center;gap:10px;min-height:54px;margin-top:12px;border-radius:12px;border:1px solid #28324b;background:var(--btn);font-weight:700;font-size:17px;padding:10px 16px;text-align:center}
.btn.dl{background:linear-gradient(90deg,#f43f5e,#e11d48);border-color:transparent}.btn.tg{background:#12334a;border-color:#1e5b86}
.row{display:flex;gap:12px;flex-wrap:wrap}.row .btn{flex:1 1 220px}
.warn{color:#f5b301;text-align:center;margin:26px 8px 6px;font-size:17px}
.uni{margin:56px 0 34px;text-align:center}.uni h2{font-size:clamp(30px,8vw,50px);margin:0 0 20px;background:linear-gradient(90deg,var(--r1),var(--r2));-webkit-background-clip:text;background-clip:text;color:transparent}
.uni .grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:14px}
.uni .grid a{background:var(--card);border:1px solid var(--line);border-radius:16px;padding:20px;font-weight:700}.uni small{display:block;color:var(--mut);font-weight:500;margin-top:4px}
footer{text-align:center;color:#6b778e;font-size:12px;padding:0 0 28px}
</style></head><body>
<div class="top"><a class="brand" href="$home">$brand</a><button class="burger" onclick="document.getElementById('m').classList.toggle('open')" aria-label="Menu">&#9776;</button>
<nav class="menu" id="m">$menu</nav></div>
<div class="tag">Stream Effortlessly, <b>Anytime, Anywhere</b></div>
<main class="wrap">
<div class="player"><video id="v" controls playsinline preload="metadata" src="$stream"></video></div>
<section class="card"><h1>$title</h1>
<div class="badge">&#9201; Now Streaming</div>
$qualities
<a class="btn dl" href="$dl">&#11015; Download</a>
<a class="btn" href="$vlc">&#128992; VLC Player</a>
<a class="btn" href="$mx">&#128309; MX Player</a>
<a class="btn" href="$more">&#8943; More Players</a>
$tgbtn
$joins
</section>
$warn
<section class="uni"><h2>Explore Our Universe</h2><div class="grid">$cards</div></section>
</main><footer>Link is time-limited &middot; $brand</footer>
<script>var v=document.getElementById('v');v.addEventListener('error',function(){});</script>
</body></html>''')


def _quality_rank(movie):
    m = re.search(r"(\d{3,4})p", movie.get("quality") or "")
    if m:
        return int(m.group(1))
    return 2160 if "4K" in (movie.get("quality") or "") else 0


def _channel_url():
    if config.CHANNEL_URL:
        return config.CHANNEL_URL
    return f"https://t.me/{quote(config.CHANNEL_USERNAME)}" if config.CHANNEL_USERNAME else ""


def _page(movie, token, siblings, bot_username):
    esc = html.escape
    brand = esc(config.CHANNEL_NAME or "My Movie Channel")
    title = esc(movie.get("file_name") and re.sub(r"\.\w{2,4}$", "", movie["file_name"]) or movie.get("clean_name") or "Now Playing")
    if movie.get("clean_name"):
        title = esc(movie["clean_name"] + (f" {movie['quality']}" if movie.get("quality") else ""))
    fid = quote(movie["file_unique_id"])
    stream = f"/stream/{quote(token)}?f={fid}"
    dl = f"{stream}&dl=1"
    host = urlparse(config.PUBLIC_BASE_URL).netloc
    ext = f"{host}{stream}"
    vlc = f"intent://{ext}#Intent;scheme=https;type=video/*;package=org.videolan.vlc;end"
    mx = f"intent://{ext}#Intent;scheme=https;type=video/*;package=com.mxtech.videoplayer.ad;end"
    more = f"intent://{ext}#Intent;scheme=https;type=video/*;action=android.intent.action.VIEW;end"

    q_html = ""
    if len(siblings) > 1:
        pills = "".join(
            f'<a class="{"on" if s["file_unique_id"] == movie["file_unique_id"] else ""}" '
            f'href="/watch/{quote(token)}?f={quote(s["file_unique_id"])}">{esc(s.get("quality") or s.get("size_text") or "Original")}</a>'
            for s in sorted(siblings, key=_quality_rank))
        q_html = f'<div class="q"><span>Quality:</span>{pills}</div>'

    links = []   # (label, url, sub)
    cu = _channel_url()
    if cu:
        links.append((f"Join {config.CHANNEL_NAME}", cu, "Main channel"))
    if config.BACKUP_CHANNEL_URL:
        links.append((f"Join {config.BACKUP_CHANNEL_NAME}", config.BACKUP_CHANNEL_URL, "Backup channel, in case main is down"))
    if bot_username:
        links.append(("Request a Movie", f"https://t.me/{bot_username}", "Search & request on our bot"))
    joins = "".join(f'<a class="btn" href="{esc(u, quote=True)}" target="_blank" rel="noopener">&#128226; {esc(l)}</a>'
                    for l, u, _ in links[:2])
    menu = "".join(f'<a href="{esc(u, quote=True)}" target="_blank" rel="noopener">{esc(l)}</a>' for l, u, _ in links) or "<a href='#'>&nbsp;</a>"
    cards = "".join(f'<a href="{esc(u, quote=True)}" target="_blank" rel="noopener">{esc(l)}<small>{esc(s)}</small></a>'
                    for l, u, s in links)
    tgbtn = (f'<a class="btn tg" href="https://t.me/{bot_username}?start=file_{fid}">&#9654; Play in Telegram (fastest, no browser)</a>'
             if bot_username else "")
    name = (movie.get("file_name") or "") + " " + (movie.get("clean_name") or "")
    warn = ""
    if re.search(r"eac3|ddp|dd\+|hevc|x265|h\.?265|\.mkv", name, re.I):
        warn = ('<div class="warn">&#9888; Browser may not support this audio/video codec (EAC3/HEVC). '
                'If no sound or picture, please use External Players.</div>')
    return PAGE.safe_substitute(
        brand=brand, title=title, stream=stream, dl=dl, vlc=vlc, mx=mx, more=more, qualities=q_html,
        tgbtn=tgbtn, joins=joins, menu=menu, cards=cards, warn=warn, home=esc(cu or "#", quote=True))


def _parse_range(header, size):
    if not header:
        return 0, size - 1, False
    match = re.fullmatch(r"bytes=(\d*)-(\d*)", header.strip())
    if not match:
        raise ValueError("Invalid range")
    first, last = match.groups()
    if not first and not last:
        raise ValueError("Invalid range")
    if not first:
        length = int(last)
        if length <= 0:
            raise ValueError("Invalid range")
        start, end = max(0, size - length), size - 1
    else:
        start = int(first)
        end = min(int(last), size - 1) if last else size - 1
    if start >= size or end < start:
        raise ValueError("Unsatisfiable range")
    return start, end, True


async def start_web(client, database):
    app = web.Application(client_max_size=1024 * 1024)
    stream_slots = asyncio.Semaphore(config.STREAM_MAX_CONCURRENT)
    me = await client.get_me()
    bot_username = me.username or ""

    async def alive(_request):
        return web.json_response({"status": "ok", "service": "moviebot-streaming"})

    async def resolve(request):
        if not config.STREAM_ACTIVE:
            raise web.HTTPServiceUnavailable(text="Online streaming is currently turned off.")
        token = request.match_info["token"]
        grant = await database.get_stream_token(token)
        if not grant:
            raise web.HTTPGone(text="This watch link has expired. Open the bot and request a fresh link.")
        movie = await database.get_movie(grant["file_unique_id"])
        if not movie:
            raise web.HTTPGone(text="This media is no longer available.")
        alt_id = request.query.get("f")
        if alt_id and alt_id != movie["file_unique_id"]:   # quality switch: only same-title files allowed
            alt = await database.get_movie(alt_id)
            if alt and alt.get("is_video") and alt.get("search_name") == movie.get("search_name"):
                movie = alt
        if not movie.get("is_video"):
            raise web.HTTPUnsupportedMediaType(text="This item is not a video.")
        return token, grant, movie

    async def watch(request):
        token, _grant, movie = await resolve(request)
        siblings = await database.siblings(movie.get("search_name", ""))
        if not any(s["file_unique_id"] == movie["file_unique_id"] for s in siblings):
            siblings.append(movie)
        return web.Response(text=_page(movie, token, siblings, bot_username), content_type="text/html")

    async def stream(request):
        _token, grant, movie = await resolve(request)
        cap = config.STREAM_MONTHLY_LIMIT_GB * 1024 ** 3
        if cap and await database.stream_bytes_month() >= cap:
            raise web.HTTPServiceUnavailable(
                text="Monthly web-streaming bandwidth limit reached. Please use the Telegram bot to get the file.")
        size = int(movie.get("file_size") or 0)
        if size <= 0:
            raise web.HTTPServiceUnavailable(text="File size is unknown; re-index this video.")
        try:
            start, end, partial = _parse_range(request.headers.get("Range"), size)
        except ValueError:
            return web.Response(status=416, headers={"Content-Range": f"bytes */{size}"})
        length = end - start + 1
        mime = movie.get("mime_type") or mimetypes.guess_type(movie.get("file_name") or "")[0] or "video/mp4"
        headers = {"Accept-Ranges": "bytes", "Content-Length": str(length), "Content-Type": mime,
                   "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"}
        if partial:
            headers["Content-Range"] = f"bytes {start}-{end}/{size}"
        if request.query.get("dl"):
            fname = quote(movie.get("file_name") or "video.mp4")
            headers["Content-Disposition"] = f"attachment; filename*=UTF-8''{fname}"
        if request.method == "HEAD":
            return web.Response(status=206 if partial else 200, headers=headers)

        response = web.StreamResponse(status=206 if partial else 200, headers=headers)
        if start == 0:
            await database.track_event("stream_sessions")
        await response.prepare(request)
        first_chunk, last_chunk, skip, remaining = start // CHUNK_SIZE, end // CHUNK_SIZE, start % CHUNK_SIZE, length
        try:
            async with stream_slots:
                async for chunk in client.stream_media(
                    movie["file_id"], offset=first_chunk, limit=last_chunk - first_chunk + 1,
                ):
                    if skip:
                        chunk, skip = chunk[skip:], 0
                    if len(chunk) > remaining:
                        chunk = chunk[:remaining]
                    if chunk:
                        await response.write(chunk)
                        remaining -= len(chunk)
                    if remaining <= 0:
                        break
            if remaining:
                log.warning("Stream ended early for media %s (%s bytes missing)", grant["file_unique_id"], remaining)
        except (ConnectionResetError, asyncio.CancelledError):
            raise
        except Exception as exc:
            log.exception("Streaming failed: %s", exc)
            try:
                await response.write_eof()
            except Exception:
                pass
            return response
        finally:
            sent_bytes = length - remaining
            if sent_bytes > 0:   # count what was really sent, even if the viewer disconnected
                try:
                    await asyncio.shield(database.add_stream_bytes(sent_bytes))
                except BaseException:
                    pass
        await response.write_eof()
        return response

    app.router.add_get("/", alive)
    app.router.add_get("/watch/{token}", watch)
    app.router.add_get("/stream/{token}", stream)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", int(os.environ.get("PORT", 8080)))
    await site.start()
    return runner
