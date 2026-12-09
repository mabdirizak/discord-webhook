from urllib.parse import quote
import json
import os
import re
import time
import urllib.error
import urllib.request
from datetime import datetime

from bs4 import BeautifulSoup

# ----------------------------------------------------------------------------
# CONFIG
# ----------------------------------------------------------------------------
CHANNELS = [
    "ClashReport",
    "me_observer_TG",
    "DDGeopolitics",
    "intelslava",
    "The_Europe_Update",
    "Alibk3",
    "Munasarmaxamedcabdi",
    "myLordBebo",
    "medmannews",
    "AMK_Mapping",
    "rwapodcast",
    "iManJamaNetwork",
    "Middle_East_Spectator",
    "codkaCQS",
    "tabzlive",
]

WEBHOOK_URL = os.environ.get("DISCORD_WEBHOOK", "")
VIDEO_WORKER_URL = os.environ.get(
    "VIDEO_WORKER_URL", ""
).rstrip("/")
STATE_FILE = "seen.json"

FIRST_RUN_POSTS = 3      # posts sent per channel the first time it is seen
MAX_NEW_PER_RUN = 7      # safety cap per channel per run (newest are kept)
MAX_TEXT = 4096          # Discord limit for the WHOLE card text (extras included)
SEND_DELAY = 3           # seconds between Discord messages
TITLE_MAX = 120          # first line becomes a card title if it is this short

# Invisible spacer used to force two blank lines inside a card (Discord trims plain
# blank lines). If the gaps ever do not show, try "\u2800" instead of "\u200b".
SPACER = "\u200b"
GAP = f"\n{SPACER}\n{SPACER}\n"        # two blank lines between sections
TRAIL_GAP = f"\n{SPACER}\n{SPACER}"     # two blank lines before the image gallery
IMAGES_PER_MESSAGE = 10  # Discord allows 10 embeds per message
MAX_IMAGES = 40          # hard safety cap per post; extras continue in follow-up messages
VIDEOS_IN_CARD = 10      # more videos than this continue in a follow-up message
MAX_VIDEOS = 40

# Health check: warn in Discord if nothing has been delivered for this long
SILENCE_ALERT_HOURS = 24
ALERT_COOLDOWN_HOURS = 24
META_KEY = "_meta"

# One colour per channel so you can tell sources apart at a glance
PALETTE = [
    0xE74C3C, 0x3498DB, 0x2ECC71, 0xF1C40F, 0x9B59B6,
    0xE67E22, 0x1ABC9C, 0xE91E63, 0x95A5A6, 0x5865F2,
]
COLORS = {ch: PALETTE[i % len(PALETTE)] for i, ch in enumerate(CHANNELS)}

HEADERS = {"User-Agent": "Mozilla/5.0"}


# ----------------------------------------------------------------------------
# STATE
# ----------------------------------------------------------------------------
def load_state():
    if os.path.exists(STATE_FILE):
        try:
            with open(STATE_FILE, "r") as f:
                return json.load(f)
        except json.JSONDecodeError:
            return {}
    return {}


def save_state(state):
    with open(STATE_FILE, "w") as f:
        json.dump(state, f, indent=2, sort_keys=True)


# ----------------------------------------------------------------------------
# TELEGRAM SCRAPING
# ----------------------------------------------------------------------------
def extract_text(text_el):
    """Convert the Telegram HTML message into Discord-friendly markdown."""
    if text_el is None:
        return ""

    for br in text_el.find_all("br"):
        br.replace_with("\n")

    for a in text_el.find_all("a"):
        href = a.get("href", "")
        label = a.get_text()
        if href.startswith("http") and label.strip() and label.strip() != href:
            a.replace_with(f"[{label.strip()}]({href})")
        else:
            a.replace_with(label)

    for b in text_el.find_all(["b", "strong"]):
        inner = b.get_text().strip()
        if inner:
            b.replace_with(f"**{inner}**")

    for i in text_el.find_all(["i", "em"]):
        inner = i.get_text().strip()
        if inner:
            i.replace_with(f"*{inner}*")

    text = text_el.get_text()
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def background_url(el):
    if el is None:
        return None
    style = el.get("style", "")
    m = re.search(r"url\(['\"]?(https?://[^'\")]+)['\"]?\)", style)
    return m.group(1) if m else None


def dedupe(items):
    seen, out = set(), []
    for item in items:
        if item and item not in seen:
            seen.add(item)
            out.append(item)
    return out


def parse_channel(channel, html):
    soup = BeautifulSoup(html, "html.parser")

    title_el = soup.select_one(".tgme_channel_info_header_title")
    title = title_el.get_text(strip=True) if title_el else channel
    avatar_el = soup.select_one(".tgme_header_link img, .tgme_page_photo_image img")
    avatar = avatar_el.get("src") if avatar_el else None

    posts = []
    for wrap in soup.select(".tgme_widget_message_wrap"):
        msg = wrap.select_one(".tgme_widget_message")
        if not msg or not msg.get("data-post"):
            continue

        post_key = msg["data-post"]
        msg_id = int(post_key.split("/")[-1])
        post_link = f"https://t.me/{post_key}"

        text = extract_text(msg.select_one(".tgme_widget_message_text"))

        # ALL photos in the post (albums included)
        images = []
        for photo in msg.select(".tgme_widget_message_photo_wrap"):
            images.append(background_url(photo))
        if not any(images):
            for prev in msg.select(".link_preview_image, .link_preview_right_image"):
                images.append(background_url(prev))
        images = dedupe(images)

        # ALL videos in the post (albums included). Each has its own Telegram
        # page link; a direct file link only exists for videos the preview exposes.
        videos = []
        used_src = set()
        for player in msg.select(".tgme_widget_message_video_player, "
                                 ".tgme_widget_message_roundvideo_player"):
            vid = player.select_one("video")
            src = vid.get("src") if vid else None
            thumb = background_url(player.select_one(
                ".tgme_widget_message_video_thumb, .tgme_widget_message_roundvideo_thumb"))
            href = player.get("href") or post_link
            videos.append({"src": src, "link": href, "thumb": thumb})
            if src:
                used_src.add(src)
        for vid in msg.select("video"):
            src = vid.get("src")
            if src and src not in used_src:
                videos.append({"src": src, "link": post_link, "thumb": None})
                used_src.add(src)

        forwarded_el = msg.select_one(".tgme_widget_message_forwarded_from")
        forwarded = forwarded_el.get_text(" ", strip=True) if forwarded_el else None

        time_el = msg.select_one(".tgme_widget_message_date time")
        ts = time_el.get("datetime") if time_el else None

        views_el = msg.select_one(".tgme_widget_message_views")
        views = views_el.get_text(strip=True) if views_el else None

        posts.append({
            "id": msg_id,
            "channel": channel,
            "title": title,
            "avatar": avatar,
            "link": post_link,
            "text": text,
            "images": images,
            "videos": videos,
            "forwarded": forwarded,
            "time": ts,
            "views": views,
        })

    return sorted(posts, key=lambda p: p["id"])


def fetch_channel(channel):
    url = f"https://t.me/s/{channel}"
    req = urllib.request.Request(url, headers=HEADERS)
    html = urllib.request.urlopen(req, timeout=20).read().decode("utf-8")
    return parse_channel(channel, html)


# ----------------------------------------------------------------------------
# DISCORD FORMATTING
# ----------------------------------------------------------------------------
def unix_time(iso):
    if not iso:
        return None
    try:
        return int(datetime.fromisoformat(iso).timestamp())
    except ValueError:
        return None


def trim(text, limit):
    if len(text) <= limit:
        return text
    return text[:limit].rsplit(" ", 1)[0].rstrip() + "…"


def strip_markdown(text):
    """Plain text for the card title (titles don't render markdown)."""
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)
    return re.sub(r"[*_`]", "", text).strip()


def split_headline(text):
    """If the post starts with a short line followed by more text, split it off."""
    if "\n" not in text:
        return None, text
    first, rest = text.split("\n", 1)
    rest = rest.strip()
    plain = strip_markdown(first)
    if plain and TITLE_MAX and len(plain) <= TITLE_MAX and rest:
        return plain, rest
    return None, text


def browser_link(link):
    """t.me/channel/123 -> t.me/s/channel/123 (public web preview of that post)."""
    return link.replace("https://t.me/", "https://t.me/s/", 1)



def video_lines(videos):
    lines = []
    shown = videos[:MAX_VIDEOS]

    for i, v in enumerate(shown, 1):
        label = f"Video {i}" if len(videos) > 1 else "Video"
        web = browser_link(v["link"])

        if v["src"] and VIDEO_WORKER_URL:
            player = (
                f"{VIDEO_WORKER_URL}/watch"
                f"?src={quote(v['src'], safe='')}"
            )
            lines.append(
                f"▶️ **{label}** · [▶ Play Video]({player}) "
                f"· [Telegram page]({web})"
            )

        elif v["src"]:
            lines.append(
                f"▶️ **{label}** · [Direct video]({v['src']}) "
                f"· [Telegram page]({web})"
            )

        else:
            lines.append(
                f"▶️ **{label}** · [Watch in browser]({web})"
            )

    if len(videos) > len(shown):
        lines.append(
            f"*+{len(videos) - len(shown)} more videos on Telegram*"
        )

    return lines



def gallery_embeds(link, images, color, first=None, group_offset=0):
    """Image embeds. Discord merges up to 4 embeds sharing one url into a gallery,
    so each group of 4 gets its own url. `first` is an existing embed that carries
    the first image itself."""
    embeds = []
    for g in range(0, len(images), 4):
        group = images[g:g + 4]
        gi = group_offset + g // 4
        url = link if gi == 0 else f"{link}?g={gi + 1}"
        for n, img in enumerate(group):
            if first is not None and g == 0 and n == 0:
                first["image"] = {"url": img}
                first["url"] = url
                continue
            e = {"url": url, "image": {"url": img}}
            if n == 0:
                e["color"] = color
            embeds.append(e)
    return embeds


def chunk_lines(lines, limit=3800):
    chunks, cur = [], ""
    for line in lines:
        if cur and len(cur) + len(line) + 1 > limit:
            chunks.append(cur)
            cur = ""
        cur += ("\n" if cur else "") + line
    if cur:
        chunks.append(cur)
    return chunks


def build_payloads(post):
    """Returns a list of webhook payloads: the main card first, then continuation
    messages for any photos / videos that do not fit in one Discord message."""
    channel = post["channel"]
    ts = unix_time(post["time"])
    color = COLORS.get(channel, 0x5865F2)

    # Photos first, then video thumbnails so every video also has a visible preview
    images = dedupe(post["images"] + [v["thumb"] for v in post["videos"]])[:MAX_IMAGES]
    main_images = images[:IMAGES_PER_MESSAGE]
    extra_images = images[IMAGES_PER_MESSAGE:]

    all_video_lines = video_lines(post["videos"])
    card_video_lines = all_video_lines[:VIDEOS_IN_CARD]
    extra_video_lines = all_video_lines[VIDEOS_IN_CARD:]

    body = post["text"]
    if not body:
        if post["videos"]:
            body = "🎥 *Video post*"
        elif images:
            body = "🖼️ *Photo post*"
        else:
            body = "*(no text)*"

    headline, body = split_headline(body)

    prefix = f"↪️ *{post['forwarded']}*\n\n" if post["forwarded"] else ""

    meta = []
    if ts:
        meta.append(f"🕒 <t:{ts}:R>")
    if post["views"]:
        meta.append(f"👁 {post['views']}")
    meta.append(f"[Open on Telegram ↗]({post['link']})")

    # Layout: text, info line, [2 blank lines] videos, [2 blank lines] images
    suffix = "\n\n" + " · ".join(meta)
    if card_video_lines:
        suffix += GAP + "\n".join(card_video_lines)
    if extra_images or extra_video_lines:
        sep = "\n\n" if card_video_lines else GAP
        suffix += sep + "*More photos / videos continue in the messages below.*"
    if main_images:
        suffix += TRAIL_GAP

    # Reserve room for prefix + suffix so the card never exceeds Discord's limit
    budget = max(MAX_TEXT - len(prefix) - len(suffix) - 5, 300)
    description = prefix + trim(body, budget) + suffix

    author = {"name": f"{post['title']}  ·  @{channel}", "url": f"https://t.me/{channel}"}
    if post["avatar"]:
        author["icon_url"] = post["avatar"]

    card = {
        "author": author,
        "description": description,
        "color": color,
        "url": post["link"],
        "footer": {"text": "Telegram"},
    }
    if headline:
        card["title"] = trim(headline, 250)
    if post["time"]:
        card["timestamp"] = post["time"]  # exact date/time in your timezone

    embeds = [card]
    if main_images:
        embeds += gallery_embeds(post["link"], main_images, color, first=card)
    payloads = [{"content": "", "embeds": embeds[:10]}]

    # Continuation messages for photos beyond the first 10
    total = len(images)
    for k, start in enumerate(range(0, len(extra_images), IMAGES_PER_MESSAGE), 1):
        chunk = extra_images[start:start + IMAGES_PER_MESSAGE]
        first_no = IMAGES_PER_MESSAGE + start + 1
        last_no = first_no + len(chunk) - 1
        label = {
            "author": {k_: v_ for k_, v_ in author.items() if k_ != "icon_url"},
            "description": (f"📷 Photos {first_no}–{last_no} of {total} · "
                            f"[Open on Telegram ↗]({post['link']})"),
            "color": color,
        }
        embeds2 = [label] + gallery_embeds(
            post["link"], chunk, color, first=label, group_offset=3 * k)
        payloads.append({"content": "", "embeds": embeds2[:10]})

    # Continuation message(s) for videos beyond the first 10
    for text in chunk_lines(extra_video_lines):
        payloads.append({"content": "", "embeds": [{
            "author": {k_: v_ for k_, v_ in author.items() if k_ != "icon_url"},
            "description": f"{text}\n\n[Open on Telegram ↗]({post['link']})",
            "color": color,
        }]})

    return payloads


def build_payload(post):
    return build_payloads(post)[0]


# ----------------------------------------------------------------------------
# DISCORD SENDING
# ----------------------------------------------------------------------------
def webhook_request(payload):
    """POST JSON to the webhook. Returns HTTP status (200 on success, 0 on network failure)."""
    data = json.dumps(payload).encode("utf-8")
    headers = {"Content-Type": "application/json", "User-Agent": "Mozilla/5.0"}
    for _ in range(4):
        req = urllib.request.Request(WEBHOOK_URL, data=data, headers=headers)
        try:
            urllib.request.urlopen(req, timeout=20)
            return 200
        except urllib.error.HTTPError as e:
            if e.code == 429:
                try:
                    wait = float(json.loads(e.read()).get("retry_after", 5))
                except Exception:
                    wait = 5
                print(f"Rate limited, waiting {wait}s")
                time.sleep(wait + 0.5)
                continue
            return e.code
        except Exception as e:
            print(f"Network error: {e}")
            time.sleep(2)
    return 0


def send_to_discord(post):
    payloads = build_payloads(post)
    code = webhook_request(payloads[0])

    if code == 400:
        # Discord rejected the card itself: send a plain title + link instead
        print(f"Card rejected (400) for {post['link']}, sending plain fallback")
        code = webhook_request({"content": f"**{post['title']}** · {post['link']}"})
        if code == 400:
            print(f"Giving up on {post['link']}")
            return True  # permanent problem: don't retry forever

    if not (200 <= code < 300):
        print(f"Discord HTTP {code} for {post['link']}")
        return False

    time.sleep(SEND_DELAY)

    # Continuation messages: failures are logged but never cause a re-send of the
    # main card (that would duplicate it)
    for extra in payloads[1:]:
        c = webhook_request(extra)
        if not (200 <= c < 300):
            print(f"Continuation message failed ({c}) for {post['link']}")
        time.sleep(SEND_DELAY)
    return True


# ----------------------------------------------------------------------------
# HEALTH CHECK
# ----------------------------------------------------------------------------
def send_health_alert(hours_silent, fetch_errors):
    now = int(time.time())
    if fetch_errors >= len(CHANNELS):
        cause = ("Every Telegram channel failed to load on this run, so Telegram may be "
                 "blocking the scraper or the network is down.")
        color = 0xE74C3C
    elif fetch_errors:
        cause = (f"{fetch_errors} of {len(CHANNELS)} channels failed to load on this run, "
                 "but the rest loaded fine and just had nothing new.")
        color = 0xE67E22
    else:
        cause = ("All channels loaded fine but none had new posts. "
                 "This is probably just a quiet day, but check if it looks wrong.")
        color = 0xF1C40F

    payload = {
        "embeds": [{
            "title": "⚠️ News feed health check",
            "description": (f"No new posts have been delivered for about "
                            f"**{int(hours_silent)} hours**.\n\n{cause}\n\n🕒 <t:{now}:f>"),
            "color": color,
            "footer": {"text": "Telegram → Discord bot"},
        }]
    }
    return webhook_request(payload) == 200


def check_health(state, sent_count, fetch_errors):
    now = int(time.time())
    meta = state.setdefault(META_KEY, {})
    meta.setdefault("last_sent", now)
    meta.setdefault("last_alert", 0)

    if sent_count > 0:
        meta["last_sent"] = now
        return

    hours_silent = (now - meta["last_sent"]) / 3600
    hours_since_alert = (now - meta["last_alert"]) / 3600

    if hours_silent >= SILENCE_ALERT_HOURS and hours_since_alert >= ALERT_COOLDOWN_HOURS:
        if send_health_alert(hours_silent, fetch_errors):
            meta["last_alert"] = now


# ----------------------------------------------------------------------------
# MAIN
# ----------------------------------------------------------------------------
def main():
    state = load_state()
    to_send = []
    fetch_errors = 0

    for channel in CHANNELS:
        try:
            posts = fetch_channel(channel)
        except Exception as e:
            print(f"Error fetching {channel}: {e}")
            fetch_errors += 1
            continue
        if not posts:
            continue

        if channel not in state:
            new_posts = posts[-FIRST_RUN_POSTS:]
        else:
            new_posts = [p for p in posts if p["id"] > state[channel]]
            new_posts = new_posts[-MAX_NEW_PER_RUN:]

        to_send.extend(new_posts)
        state[channel] = max(state.get(channel, 0), posts[-1]["id"])

    # Send in true chronological order across all channels
    to_send.sort(key=lambda p: p["time"] or "")

    failed = {}
    for post in to_send:
        if not send_to_discord(post):
            ch = post["channel"]
            failed[ch] = min(failed.get(ch, post["id"] - 1), post["id"] - 1)

    for ch, last_ok in failed.items():
        state[ch] = min(state[ch], last_ok)

    sent_count = len(to_send) - len(failed)
    check_health(state, sent_count, fetch_errors)

    save_state(state)
    print(f"Sent {sent_count} post(s). Fetch errors: {fetch_errors}.")


if __name__ == "__main__":
    main()
