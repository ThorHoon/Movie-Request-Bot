# Movie Request Bot — Premium Upgrade

This upgrade preserves the original Pyrogram + MongoDB (Motor) + TMDB architecture.

## Included improvements

- Unicode-aware local movie search normalization (including Hindi and other scripts).
- Safer force-subscription handling: an unknown membership-check result no longer silently grants access.
- Separate force-sub modes: actual membership (`join`) or verified pending Request-to-Join (`request`).
- Request mode accepts Telegram ChatJoinRequest updates as proof; the user does not need to wait for admin approval.
- Request notifications are marked sent only after at least one admin/log destination accepts the message.
- Duplicate pending requests by the same user/title are consolidated.
- Request lifecycle: pending, completed, rejected; admins can manage requests and users can track them.
- User favorites: save a search result with ⭐ and open `/favorites` later.
- Seven-day aggregate analytics for searches, delivered files, and notified requests.
- More explicit configuration validation at startup.
- Cleaner application shutdown and HTTP health-server cleanup.
- Bounded retention for request and analytics records; existing search/token expiry remains.
- Reproducible dependency ranges in `requirements.txt`.
- Responsive branded web player with HTTP byte-range streaming from indexed Telegram source-channel videos.
- Browser playback plus Android VLC / MX Player intent links and a direct stream URL.
- Time-limited, high-entropy watch links; optional channel name and Telegram username branding.
- Web-stream concurrency cap and expired-link cleanup through MongoDB TTL.

## Environment variables

Required:

- `API_ID`
- `API_HASH`
- `BOT_TOKEN`
- `MONGO_URI`
- `OWNER_ID`
- `SOURCE_CHAT_ID`

Optional:

- `DB_NAME` (default `MovieRequestBot`)
- `TMDB_API_KEY`
- `DUMP_CHANNEL_ID`
- `LOG_CHANNEL_ID`
- `CUSTOM_WATERMARK`
- `DEFAULT_CAPTION`
- `GROUP_DELETE_TIME` (seconds; default 300)
- `PM_DELETE_TIME` (seconds; default 300)
- `TMP_DIR` (default `/tmp/moviebot`)
- `THUMB_REUPLOAD_MAX_MB` (default 0; keep disabled unless you understand the bandwidth/storage cost)
- `PORT` (default 8080)
- `PUBLIC_BASE_URL` (required to show Watch buttons; public HTTPS URL of this deployment)
- `CHANNEL_NAME` (branding shown on the player page)
- `CHANNEL_USERNAME` (without `@`; optional Telegram channel link)
- `STREAM_TOKEN_HOURS` (1–168; default 24)
- `STREAM_MAX_CONCURRENT` (1–30; default 5)

The bot must have access to the source channel. For normal force-sub checks it needs suitable membership visibility in the configured channel/group. For thumbnail dump mode, grant the necessary permissions in the dump channel.

### Force-sub: Join-required vs Request-to-Join

The owner can choose a different rule for each configured channel/group:

- **Join-required (default):** user must actually become a member. Merely opening the invite link is not enough.
- **Request-to-Join:** the bot accepts only a real Telegram `ChatJoinRequest` update for that user and chat. Submitting the request is enough; the user does not need to wait for admin approval. A button click or manually claiming that a request was sent is not accepted as proof.

Examples (replace the chat ID and invite URL with your own):

```text
/set_fsub_channel -1001234567890 join https://t.me/+YourJoinInvite
/set_fsub_channel -1001234567890 request https://t.me/+YourRequestInvite
/set_fsub_group -1001234567890 request https://t.me/+YourRequestInvite
```

Legacy `/set_fsub_channel -1001234567890` syntax continues to mean `join` mode. To remove a gate, use `/set_fsub_channel off` or `/set_fsub_group off`. For request mode, add the bot as an administrator with permission to invite users / manage invite links so Telegram delivers join-request updates to it. The bot stores genuine requests for up to 30 days. If a user cancels a pending request, Telegram does not provide a dependable cancellation update to the bot; re-test the invite flow if you change the channel's invite configuration.

## User commands

- `/start` — start/search entry point
- `/help` — usage help
- `/favorites` — saved files
- `/myrequests` — recent request status

Search results and favorites also show **▶ Watch** when `PUBLIC_BASE_URL` is configured. The bot first applies its force-subscription / shortener checks, then creates a private time-limited player URL. The page is responsive on phones, tablets, laptops and desktops. The browser uses HTML5 video; VLC and MX Player buttons use Android app intents, while the direct stream URL can be pasted into an external player's network-stream option.

## Owner commands added

- `/analytics` — seven-day search/download/request/online-stream totals
- `/requests` — pending requests
- `/request_done REQUEST_ID` — mark completed and notify requester
- `/request_reject REQUEST_ID` — reject and notify requester

Existing owner commands for captions, watermark, poster, shortener, force-sub, indexing, broadcast and stats remain.

## Install and run

Use Python 3.10–3.12 in a clean virtual environment unless your hosting provider explicitly supports the chosen interpreter and dependency versions.

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python -m py_compile config.py database.py helpers.py admin.py bot.py keep_alive.py streaming.py
python bot.py
```

On Windows PowerShell, activate with `.venv\\Scripts\\Activate.ps1`.

## Important deployment notes

1. Configure environment variables in the hosting dashboard; do not put credentials in source files.
2. Keep the MongoDB connection string private and restrict database network access.
3. Set the bot as an admin in the source channel if required for your indexing workflow.
4. Test force-subscription with a normal test account and confirm bot admin permissions.
5. Test a small broadcast first; large broadcasts remain subject to Telegram rate limits.
6. Take a MongoDB backup before deploying this update.
7. Set `PUBLIC_BASE_URL` to the app's public **HTTPS** domain, and set `CHANNEL_NAME` / `CHANNEL_USERNAME` to your channel branding. Configure TLS at your hosting provider or reverse proxy.
8. Re-index videos already in the source channel so the bot stores their source message IDs. Older database entries without source message metadata cannot be streamed until re-indexed.
9. Only configure distribution for media you have permission or rights to distribute.

## Validation status

All Python source files pass `py_compile` in the build environment. Streaming requires the Pyrogram MTProto session to have access to the source channel and a host with enough bandwidth / outbound transfer capacity. Telegram source files are streamed in 1 MiB chunks with HTTP Range support; supported browser codecs vary (MP4/H.264 is broadly supported, while MKV and some codecs may need VLC/MX Player). A live Telegram/MongoDB integration test was not run here because Pyrogram and Motor are not installed in this execution environment and no bot credentials/database connection were supplied. Install `requirements.txt` and test against a staging bot/database before production deployment.


## Streaming bandwidth warning
Web streaming passes every byte through your server (counts as Render outbound bandwidth). `STREAM_MONTHLY_LIMIT_GB` (default 3) stops web streaming once the cap is reached. Leave `PUBLIC_BASE_URL` empty to disable streaming completely. Normal Telegram delivery uses file_id and uses no server bandwidth.

## Player page extras
Optional env vars: `CHANNEL_URL`, `BACKUP_CHANNEL_NAME`, `BACKUP_CHANNEL_URL`. The player shows a quality switch when the same title is indexed in several qualities, plus a "Play in Telegram" button (zero server bandwidth).

## Deploy (Render)
Build: `pip install -r requirements.txt` | Start: `python bot.py` | set `PYTHON_VERSION=3.11.9`.
Never commit real credentials; use Render Environment Variables (see `.env.example`).


## Streaming switch
Web streaming is **off** unless `STREAM_ENABLED=true` and `PUBLIC_BASE_URL` are both set. When off: no Watch buttons, `/watch` and `/stream` return 503, so no bandwidth can be used.
