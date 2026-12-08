import json
import os
import re
import time
import urllib.request
from bs4 import BeautifulSoup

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
MAX_PER_CHANNEL_PER_RUN = 2
MIN_TEXT_LENGTH = 35


def load_state():
    if os.path.exists(STATE_FILE):
        with open(STATE_FILE, "r") as f:
            return json.load(f)
    return {}


def save_state(state):
    with open(STATE_FILE, "w") as f:
        json.dump(state, f, indent=2)


def clean_paragraph(text, limit=600):
    # Clean up messy spacing while keeping it readable as a single neat paragraph
    compact = re.sub(r"\s+", " ", text).strip()
    if len(compact) <= limit:
        return compact
    cut = compact[:limit].rsplit(" ", 1)[0]
    return f"{cut}..."


def fetch_channel(channel):
    url = f"https://t.me/s/{channel}"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    html = urllib.request.urlopen(req, timeout=20).read().decode("utf-8")
    soup = BeautifulSoup(html, "html.parser")

    posts = []
    for wrap in soup.select(".tgme_widget_message_wrap"):
        msg = wrap.select_one(".tgme_widget_message")
        if not msg or not msg.get("data-post"):
            continue

        post_key = msg["data-post"]
        msg_id = int(post_key.split("/")[-1])

        text_el = msg.select_one(".tgme_widget_message_text")
        raw_text = text_el.get_text(" ", strip=True) if text_el else ""

        images = []
        for photo in msg.select(".tgme_widget_message_photo_wrap"):
            style = photo.get("style", "")
            match = re.search(r"url\(['\"]?(https?://[^'\")]+)['\"]?\)", style)
            if match:
                images.append(match.group(1))

        videos = []
        for vid in msg.select("video"):
            src = vid.get("src")
            if src:
                videos.append(src)

        posts.append({
            "id": msg_id,
            "link": f"https://t.me/{post_key}",
            "text": raw_text,
            "images": images,
            "videos": videos,
        })

    return sorted(posts, key=lambda x: x["id"])


def is_worth_sending(post):
    stripped = re.sub(r"https?://\S+", "", post["text"]).strip()
    if len(stripped) < MIN_TEXT_LENGTH and not post["image"] and not post["videos"]:
        return False
    if len(stripped) < 20 and (post["images"] or post["videos"]):
        return False
    return True


def send_to_discord(channel, post):
    paragraph = clean_paragraph(post["text"])
    has_media = bool(post["images"] or post["videos"])

    lines = [f"**@{channel}** • [Source](<{post['link']}>)"]
    if paragraph:
        lines.append(paragraph)

    if has_media:
        lines.append("━━━━━━━━━━━━━━━━━━━━")
        # Videos go in content so Discord renders their native video player
        for v in post["videos"]:
            lines.append(v)

    # Images go in embeds (up to 4) so Discord renders them cleanly below the separator
    embeds = [{"image": {"url": img}} for img in post["images"][:4]]

    payload = {
        "content": "\n".join(lines),
        "embeds": embeds,
    }

    req = urllib.request.Request(
        WEBHOOK_URL,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "User-Agent": "Mozilla/5.0"},
    )
    urllib.request.urlopen(req, timeout=15)
    time.sleep(2.2)


def main():
    state = load_state()
    first_run = len(state) == 0

    for channel in CHANNELS:
        try:
            posts = fetch_channel(channel)
            if not posts:
                continue

            last_seen = state.get(channel, 0)

            if first_run:
                candidates = posts[-2:]
            else:
                candidates = [p for p in posts if p["id"] > last_seen]

            if not candidates:
                continue

            newest_id = max(p["id"] for p in candidates)
            filtered = [p for p in candidates if is_worth_sending(p)]

            for post in filtered[-MAX_PER_CHANNEL_PER_RUN:]:
                send_to_discord(channel, post)

            state[channel] = max(last_seen, newest_id)
        except Exception as e:
            print(f"Error on {channel}: {e}")

    save_state(state)


if __name__ == "__main__":
    main()
