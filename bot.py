import json
import os
import re
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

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

WEBHOOK_URL = os.environ["DISCORD_WEBHOOK"]
STATE_FILE = "seen.json"

FIRST_RUN_POSTS = 2      # posts sent per channel the first time it is seen
MAX_NEW_PER_RUN = 10     # safety cap per channel per run (newest are kept)
MAX_TEXT = 4096          # Discord embed description limit is 4096
SEND_DELAY = 2         # seconds between Discord messages

# Health check: warn in Discord if nothing has been delivered for this long
SILENCE_ALERT_HOURS = 24
ALERT_COOLDOWN_HOURS = 24   # don't repeat the warning more often than this
META_KEY = "_meta"          # stored inside seen.json next to the channel IDs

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
    style = el.get("style", "")
    m = re.search(r"url\(['\"]?(https?://[^'\")]+)['\"]?\)", style)
    return m.group(1) if m else None


def fetch_channel(channel):
    url = f"https://t.me/s/{channel}"
    req = urllib.request.Request(url, headers=HEADERS)
    html = urllib.request.urlopen(req, timeout=20).read().decode("utf-8")
    soup = BeautifulSoup(html, "html.parser")

    # Channel display name + avatar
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

        text = extract_text(msg.select_one(".tgme_widget_message_text"))

        images = []
        for photo in msg.select(".tgme_widget_message_photo_wrap"):
            u = background_url(photo)
            if u:
                images.append(u)
        for prev in msg.select(".link_preview_image, .link_preview_right_image"):
            u = background_url(prev)
            if u and not images:
                images.append(u)

        videos = [v["src"] for v in msg.select("video") if v.get("src")]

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
            "link": f"https://t.me/{post_key}",
            "text": text,
            "images": images,
            "videos": videos,
            "forwarded": forwarded,
            "time": ts,
            "views": views,
        })

    return sorted(posts, key=lambda p: p["id"])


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


def build_payload(post):
    channel = post["channel"]
    ts = unix_time(post["time"])

    body = post["text"]
    if not body:
        if post["videos"]:
            body = "🎥 *Video post*"
        elif post["images"]:
            body = "🖼️ *Photo post*"
        else:
            body = "*(no text)*"
    body = trim(body, MAX_TEXT)

    if post["forwarded"]:
        body = f"↪️ *{post['forwarded']}*\n\n{body}"

    # Videos as tidy masked links inside the card (no raw URL clutter)
    if post["videos"]:
        links = [
            f"[▶️ Watch video{'' if len(post['videos']) == 1 else ' ' + str(i)}]({v})"
            for i, v in enumerate(post["videos"][:3], 1)
        ]
        body = f"{body}\n\n{'  ·  '.join(links)}"

    # Footer line inside the description: local-time rendering by Discord
    meta = []
    if ts:
        meta.append(f"🕒 <t:{ts}:t> · <t:{ts}:R>")
    if post["views"]:
        meta.append(f"👁 {post['views']}")
    meta.append(f"[Open on Telegram ↗]({post['link']})")
    description = f"{body}\n\n{' · '.join(meta)}"

    author = {"name": f"{post['title']}  ·  @{channel}", "url": f"https://t.me/{channel}"}
    if post["avatar"]:
        author["icon_url"] = post["avatar"]

    embed = {
        "author": author,
        "description": description,
        "color": COLORS.get(channel, 0x5865F2),
        "url": post["link"],
        "footer": {"text": "Telegram"},
    }
    if post["time"]:
        embed["timestamp"] = post["time"]  # shows full date/time in your timezone

    embeds = [embed]
    if post["images"]:
        embed["image"] = {"url": post["images"][0]}
        # Embeds sharing the same url are merged into one gallery by Discord
        for img in post["images"][1:4]:
            embeds.append({"url": post["link"], "image": {"url": img}})

    return {"content": "", "embeds": embeds}


def send_to_discord(post):
    data = json.dumps(build_payload(post)).encode("utf-8")
    headers = {"Content-Type": "application/json", "User-Agent": "Mozilla/5.0"}

    for attempt in range(4):
        req = urllib.request.Request(WEBHOOK_URL, data=data, headers=headers)
        try:
            urllib.request.urlopen(req, timeout=15)
            time.sleep(SEND_DELAY)
            return True
        except urllib.error.HTTPError as e:
            if e.code == 429:
                try:
                    wait = float(json.loads(e.read()).get("retry_after", 5))
                except Exception:
                    wait = 5
                print(f"Rate limited, waiting {wait}s")
                time.sleep(wait + 0.5)
                continue
            print(f"Discord HTTP {e.code} for {post['link']}")
            return False
        except Exception as e:
            print(f"Discord error for {post['link']}: {e}")
            time.sleep(2)
    return False


# ----------------------------------------------------------------------------
# HEALTH CHECK
# ----------------------------------------------------------------------------
def send_health_alert(hours_silent, fetch_errors):
    now = int(time.time())
    if fetch_errors >= len(CHANNELS):
        cause = (
            "Every Telegram channel failed to load on this run, so Telegram may be "
            "blocking the scraper or the network is down."
        )
        color = 0xE74C3C
    elif fetch_errors:
        cause = (
            f"{fetch_errors} of {len(CHANNELS)} channels failed to load on this run, "
            "but the rest loaded fine and just had nothing new."
        )
        color = 0xE67E22
    else:
        cause = (
            "All channels loaded fine but none had new posts. "
            "This is probably just a quiet day, but check if it looks wrong."
        )
        color = 0xF1C40F

    payload = {
        "embeds": [{
            "title": "⚠️ News feed health check",
            "description": (
                f"No new posts have been delivered for about **{int(hours_silent)} hours**.\n\n"
                f"{cause}\n\n🕒 <t:{now}:f>"
            ),
            "color": color,
            "footer": {"text": "Telegram → Discord bot"},
        }]
    }
    req = urllib.request.Request(
        WEBHOOK_URL,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "User-Agent": "Mozilla/5.0"},
    )
    try:
        urllib.request.urlopen(req, timeout=15)
        return True
    except Exception as e:
        print(f"Health alert failed: {e}")
        return False


def check_health(state, sent_count, fetch_errors):
    now = int(time.time())
    meta = state.setdefault(META_KEY, {})

    # First time ever: start the clock instead of alerting immediately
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

        # Mark everything fetched as seen so skipped old posts never come back
        state[channel] = max(state.get(channel, 0), posts[-1]["id"])

    # Send in true chronological order across all channels
    to_send.sort(key=lambda p: p["time"] or "")

    failed = {}
    for post in to_send:
        if not send_to_discord(post):
            # Roll back so this post is retried on the next run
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
