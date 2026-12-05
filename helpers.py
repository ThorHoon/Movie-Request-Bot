import asyncio
import html
import io
import json
import logging
import os
import re
import time
import unicodedata
import uuid
from collections import OrderedDict
from datetime import date, datetime
from difflib import SequenceMatcher
from urllib.parse import quote

import aiohttp
from PIL import Image, ImageDraw, ImageFont

import config

log = logging.getLogger(__name__)

# =====================================================================
# Text utils
# =====================================================================


def strip_html(text):
    return html.unescape(re.sub(r"<[^>]+>", "", text or "")).strip()


def human_size(size):
    try:
        size = float(size)
    except (TypeError, ValueError):
        return "N/A"
    if size >= 1024 ** 3:
        return f"{size / 1024 ** 3:.2f} GB"
    return f"{max(size / 1024 ** 2, 1):.0f} MB"


# =====================================================================
# Caption cleaner
# =====================================================================
URL_RE = re.compile(
    r"(?:https?://|www\.|t\.me/|telegram\.me/)\S+"
    r"|\b[\w-]+\.(?:com|net|org|xyz|club|site|info|link|cc|app|top|vip)\b\S*",
    re.I,
)
USER_RE = re.compile(r"@\w+")
EXT_RE = re.compile(r"\.(?:mkv|mp4|avi|mov|webm|m4v|ts|flv|wmv|mpg|mpeg|zip|rar)\s*$", re.I)
YEAR_BRACKET_RE = re.compile(r"[\(\[]\s*((?:19|20)\d{2})\s*[\)\]]")
BRACKET_RE = re.compile(r"[\[\(\{][^\]\)\}]*[\]\)\}]")
SEP_RE = re.compile(r"[._+\-,|~:;!]+")
SEASON_FILE_RE = re.compile(
    r"\b(?:s(\d{1,2})\s?e(\d{1,3})|s(\d{1,2})|season\s?(\d{1,2}))\b", re.I
)
JUNK_RE = re.compile(
    r"\b(?:480p|576p|720p|1080p|1440p|2160p|4k|uhd|hdrip|hd rip|webrip|web rip|web dl|webdl|"
    r"blu ray|bluray|brrip|bdrip|dvdrip|dvdscr|hdtc|hdts|hdcam|camrip|hdtv|x264|x265|h264|h265|"
    r"hevc|avc|10bit|aac\d*|ddp\d*|dd\d*|ac3|dts|atmos|esubs?|msubs?|subs?|hindi|english|tamil|"
    r"telugu|malayalam|kannada|bengali|punjabi|marathi|dual|multi|audio|proper|repack|uncut|"
    r"extended|amzn|hotstar|zee5|sonyliv|complete|\d+(?:\.\d+)?\s?(?:gb|mb))\b",
    re.I,
)

RES_PATTERNS = [
    ("4K", r"\b(?:4k|2160p|uhd)\b"),
    ("1080p", r"\b1080p\b"),
    ("720p", r"\b720p\b"),
    ("480p", r"\b480p\b"),
    ("360p", r"\b360p\b"),
]
SRC_PATTERNS = [
    ("WEB-DL", r"\bweb[\s\-]?dl\b"),
    ("WEBRip", r"\bweb[\s\-]?rip\b"),
    ("BluRay", r"\b(?:blu[\s\-]?ray|bdrip|brrip)\b"),
    ("HDRip", r"\bhd[\s\-]?rip\b"),
    ("HDTV", r"\bhdtv\b"),
    ("DVDRip", r"\bdvdrip\b"),
    ("HDCAM", r"\b(?:hdcam|hdtc|camrip)\b"),
]


def extract_quality(text):
    text = re.sub(r"[_.]+", " ", text or "")
    res = next((n for n, p in RES_PATTERNS if re.search(p, text, re.I)), "")
    src = next((n for n, p in SRC_PATTERNS if re.search(p, text, re.I)), "")
    return " ".join(x for x in (res, src) if x)


def _title_from(raw):
    s = URL_RE.sub(" ", raw or "")
    s = USER_RE.sub(" ", s)
    s = EXT_RE.sub("", s.strip())
    s = YEAR_BRACKET_RE.sub(r" \1 ", s)
    s = BRACKET_RE.sub(" ", s)
    s = re.sub(r"[\[\]\(\)\{\}]", " ", s)
    s = SEP_RE.sub(" ", s)
    s = re.sub(r"\s+", " ", s).strip()

    tag, cut = None, len(s)
    m = SEASON_FILE_RE.search(s)
    if m:
        if m.group(1):
            tag = f"S{int(m.group(1)):02d}E{int(m.group(2)):02d}"
        else:
            tag = f"S{int(m.group(3) or m.group(4)):02d}"
        cut = m.start()
    j = JUNK_RE.search(s)
    if j:
        cut = min(cut, j.start())
    title = re.sub(r"[^\w\s':&]", "", s[:cut]).strip()
    title = re.sub(r"\s+", " ", title)
    if title and (title.isupper() or title.islower()):
        title = " ".join(w.capitalize() for w in title.split())
    return title, tag


GENERIC_NAMES = {"video", "file", "movie", "document", "vid", "untitled", "download"}


def parse_media_text(file_name, caption):
    first_line = next((l for l in (caption or "").splitlines() if l.strip()), "")
    quality = extract_quality(f"{file_name} {caption}")
    title, tag = "", None
    for raw in (file_name, first_line):
        title, tag = _title_from(raw)
        if title and title.lower() not in GENERIC_NAMES:
            break
        title, tag = "", None
    clean = f"{title} {tag or ''}".strip() if title else ""
    season = int(tag[1:3]) if (title and tag) else None
    return {"clean_name": clean, "quality": quality, "season": season}


VIDEO_EXTS = (".mkv", ".mp4", ".avi", ".mov", ".webm", ".m4v", ".ts", ".flv", ".wmv", ".mpg", ".mpeg")


def extract_media_data(message):
    """Return dict ready for db.save_movie() or None if message isn't a video file."""
    media = message.video or message.document
    if not media:
        return None
    file_name = getattr(media, "file_name", None) or ""
    mime = getattr(media, "mime_type", None) or ""
    is_video = bool(message.video) or mime.startswith("video")
    if not is_video and not file_name.lower().endswith(VIDEO_EXTS):
        return None
    parsed = parse_media_text(file_name, str(message.caption or ""))
    size = media.file_size or 0
    return {
        "file_id": media.file_id,
        "file_unique_id": media.file_unique_id,
        "file_name": file_name,
        "clean_name": parsed["clean_name"],
        "quality": parsed["quality"],
        "season": parsed["season"],
        "file_size": size,
        "size_text": human_size(size),
        "is_video": is_video,
        "width": getattr(media, "width", 0) or 0,
        "height": getattr(media, "height", 0) or 0,
        "duration": getattr(media, "duration", 0) or 0,
        "mime_type": mime,
        # The source message is needed for MTProto range streaming in the web player.
        "source_chat_id": message.chat.id,
        "source_message_id": message.id,
    }


# =====================================================================
# Caption / watermark / hyperlink builder (ParseMode.HTML)
# =====================================================================


def build_caption(settings, title, quality="", size_text=""):
    wm = (settings.get("watermark_text") or "").strip()
    if wm.lower() == "off":
        wm = ""
    if not title:
        text = wm
    else:
        fmt = settings.get("caption_format") or config.DEFAULT_CAPTION
        text = (
            fmt.replace("{title}", html.escape(title[:150]))
            .replace("{quality}", html.escape(quality or "N/A"))
            .replace("{size}", size_text or "")
            .replace("{watermark}", wm)
        ).strip()
    link = (settings.get("caption_hyperlink") or "").strip()
    if text and link:
        inner = re.sub(r"</?a\b[^>]*>", "", text, flags=re.I)
        text = f'<a href="{html.escape(link, quote=True)}">{inner}</a>'
    if len(text) > 1024:
        text = strip_html(text)[:1024]
    return text


# =====================================================================
# Query parser
# =====================================================================
SEASON_QUERY_RE = re.compile(
    r"\b(?:s(?:eason)?\s*0*(\d{1,2}))(?:\s*e(?:p(?:isode)?)?\s*0*(\d{1,3}))?\b", re.I
)


def parse_query(query):
    """'Breaking Bad S05E01' -> ('breaking bad', 5)"""
    season = None
    m = SEASON_QUERY_RE.search(query or "")
    if m:
        season = int(m.group(1))
        query = (query[: m.start()] + " " + query[m.end():])
    clean = re.sub(r"[^\w\s]", " ", query or "", flags=re.UNICODE)
    return re.sub(r"\s+", " ", clean).strip(), season


# =====================================================================
# TMDB (season accurate + unreleased detector)
# =====================================================================
TMDB = "https://api.themoviedb.org/3"
IMG = "https://image.tmdb.org/t/p/w780"
_TMDB_CACHE = {}
UNRELEASED_STATUS = {"Planned", "In Production", "Post Production", "Rumored"}


def _norm(t):
    chars = []
    for char in (t or "").casefold():
        category = unicodedata.category(char)
        chars.append(char if category[0] in ("L", "N", "M") else " ")
    return re.sub(r"\s+", " ", "".join(chars)).strip()


def _similar(query, *names):
    q = _norm(query)
    best = 0.0
    for n in names:
        n = _norm(n)
        if not n:
            continue
        if q and q in n:
            return 1.0
        best = max(best, SequenceMatcher(None, q, n).ratio())
    return best


def _fmt_date(d):
    try:
        return datetime.strptime(d, "%Y-%m-%d").strftime("%d %b %Y")
    except (TypeError, ValueError):
        return "Coming Soon / Not Fixed Yet"


def _is_released(date_str, status):
    if not date_str:
        return False
    try:
        d = date.fromisoformat(date_str)
    except ValueError:
        return False
    if d > date.today():
        return False
    if status in UNRELEASED_STATUS:
        return False
    return True


async def _get(session, path, **params):
    params["api_key"] = config.TMDB_API_KEY
    async with session.get(f"{TMDB}{path}", params=params) as r:
        if r.status != 200:
            return None
        return await r.json()


async def _tmdb_lookup(query, season):
    timeout = aiohttp.ClientTimeout(total=15)
    async with aiohttp.ClientSession(timeout=timeout) as s:
        data = await _get(s, "/search/multi", query=query, include_adult="false")
        results = [
            r for r in (data or {}).get("results", [])
            if r.get("media_type") in ("movie", "tv")
            and _similar(
                query, r.get("title"), r.get("name"), r.get("original_title"), r.get("original_name")
            ) >= 0.6
        ]
        if not results:
            return None
        pick = results[0]
        if season:
            pick = next((r for r in results if r["media_type"] == "tv"), pick)
        mtype, tid = pick["media_type"], pick["id"]

        det = await _get(s, f"/{mtype}/{tid}")
        if not det:
            return None
        langs = [l.get("english_name") for l in det.get("spoken_languages", []) if l.get("english_name")]
        language = ", ".join(langs[:3]) or (det.get("original_language") or "N/A").upper()
        status = det.get("status") or ""

        if mtype == "movie":
            title = det.get("title") or pick.get("title")
            raw_date = det.get("release_date") or ""
            poster = det.get("poster_path")
            rating_v, votes = det.get("vote_average"), det.get("vote_count")
            released = _is_released(raw_date, status)
            season_used = None
        else:
            title = det.get("name") or pick.get("name")
            if season:
                season_used = season
                sd = await _get(s, f"/tv/{tid}/season/{season}")
                if sd:
                    title = f"{title} (Season {season})"
                    raw_date = sd.get("air_date") or ""
                    poster = sd.get("poster_path") or det.get("poster_path")
                    rating_v = sd.get("vote_average") or det.get("vote_average")
                    votes = det.get("vote_count")
                    released = _is_released(raw_date, status if status in UNRELEASED_STATUS else "")
                else:   # season does not exist on TMDB yet
                    title = f"{title} (Season {season})"
                    raw_date, poster = "", det.get("poster_path")
                    rating_v, votes, released = None, 0, False
            else:
                season_used = None
                raw_date = det.get("first_air_date") or ""
                poster = det.get("poster_path")
                rating_v, votes = det.get("vote_average"), det.get("vote_count")
                released = _is_released(raw_date, status if status in UNRELEASED_STATUS else "")

        rating = f"{float(rating_v):.1f}/10" if rating_v and votes else "N/A"
        return {
            "tmdb_id": tid,
            "media_type": mtype,
            "title": title or query.title(),
            "date": _fmt_date(raw_date),
            "raw_date": raw_date,
            "released": released,
            "language": language,
            "rating": rating,
            "season": season_used,
            "poster_url": f"{IMG}{poster}" if poster else None,
        }


async def tmdb_search(query, season=None):
    if not config.TMDB_API_KEY or not query:
        return None
    q = re.sub(r"\b(?:19|20)\d{2}\b", " ", query)
    q = re.sub(r"\s+", " ", q).strip() or query
    key = (q.lower(), season)
    hit = _TMDB_CACHE.get(key)
    if hit and time.time() - hit[0] < 3600:
        return hit[1]
    try:
        data = await _tmdb_lookup(q, season)
    except Exception as e:  # network / API error: do not cache
        log.warning("TMDB error: %s", e)
        return None
    _TMDB_CACHE[key] = (time.time(), data)
    if len(_TMDB_CACHE) > 300:
        _TMDB_CACHE.pop(next(iter(_TMDB_CACHE)))
    return data


# =====================================================================
# Pillow: watermarked poster + <200KB thumbnail
# =====================================================================
_FONTS = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    "/usr/share/fonts/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/TTF/DejaVuSans-Bold.ttf",
    "DejaVuSans-Bold.ttf",
    "arial.ttf",
]
_POSTER_CACHE = OrderedDict()


def _font(size):
    for p in _FONTS:
        try:
            return ImageFont.truetype(p, size)
        except OSError:
            continue
    try:
        return ImageFont.load_default(size)
    except TypeError:
        return ImageFont.load_default()


def _process_poster(raw, wm):
    img = Image.open(io.BytesIO(raw)).convert("RGB")
    if wm:
        draw = ImageDraw.Draw(img)
        w, h = img.size
        size = max(16, w // 16)
        font = _font(size)
        bbox = draw.textbbox((0, 0), wm, font=font)
        while (bbox[2] - bbox[0]) > w * 0.9 and size > 10:
            size -= 2
            font = _font(size)
            bbox = draw.textbbox((0, 0), wm, font=font)
        tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
        margin = max(10, w // 40)
        x, y = w - tw - margin - bbox[0], h - th - margin - bbox[1]
        off = max(2, w // 300)
        draw.text((x + off, y + off), wm, font=font, fill=(0, 0, 0))
        draw.text((x, y), wm, font=font, fill=(255, 255, 255))
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=90, optimize=True)
    hd = buf.getvalue()

    t = img.copy()
    t.thumbnail((320, 320))
    q = 85
    while True:
        tb = io.BytesIO()
        t.save(tb, "JPEG", quality=q, optimize=True)
        if tb.tell() < 200 * 1024 or q <= 20:
            break
        q -= 10
    return hd, tb.getvalue()


async def make_poster_files(poster_url, watermark_text):
    """Returns (hd_path, thumb_path). Call cleanup_files() when done."""
    wm = strip_html(watermark_text or "")
    if wm.lower() == "off":
        wm = ""
    key = (poster_url, wm)
    if key not in _POSTER_CACHE:
        timeout = aiohttp.ClientTimeout(total=20)
        async with aiohttp.ClientSession(timeout=timeout) as s:
            async with s.get(poster_url) as r:
                r.raise_for_status()
                raw = await r.read()
        loop = asyncio.get_running_loop()
        _POSTER_CACHE[key] = await loop.run_in_executor(None, _process_poster, raw, wm)
        while len(_POSTER_CACHE) > 40:
            _POSTER_CACHE.popitem(last=False)
    hd, th = _POSTER_CACHE[key]
    os.makedirs(config.TMP_DIR, exist_ok=True)
    uid = uuid.uuid4().hex
    hd_path = os.path.join(config.TMP_DIR, f"{uid}_poster.jpg")
    th_path = os.path.join(config.TMP_DIR, f"{uid}_thumb.jpg")
    with open(hd_path, "wb") as f:
        f.write(hd)
    with open(th_path, "wb") as f:
        f.write(th)
    return hd_path, th_path


def cleanup_files(*paths):
    for p in paths:
        if p:
            try:
                os.remove(p)
            except OSError:
                pass


# =====================================================================
# URL shortener
# =====================================================================
async def shorten_url(domain, api_key, url):
    domain = (domain or "").replace("https://", "").replace("http://", "").strip("/")
    if not domain or not api_key:
        return None
    try:
        timeout = aiohttp.ClientTimeout(total=15)
        async with aiohttp.ClientSession(timeout=timeout) as s:
            async with s.get(
                f"https://{domain}/api", params={"api": api_key, "url": url, "format": "text"}
            ) as r:
                text = (await r.text()).strip()
        if r.status != 200:
            return None
        if text.startswith("http"):
            return text
        data = json.loads(text)
        return data.get("shortenedUrl") or data.get("short_url") or data.get("shortlink")
    except Exception as e:
        log.warning("Shortener error: %s", e)
        return None
