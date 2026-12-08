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


def load_state():
    if os.path.exists(STATE_FILE):
        with open(STATE_FILE, "r") as f:
            return json.load(f)
    return {}


def save_state(state):
    with open(STATE_FILE, "w") as f:
        json.dump(state, f, indent=2)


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

        post_key = msg["data-post"]  # e.g. "ClashReport/12345"
        msg_id = int(post_key.split("/")[-1])

        text_el = msg.select_one(".tgme_widget_message_text")
        text = text_el.get_text("\n", strip=True) if text_el else ""

        # Extract images from background-image style
        images = []
        for photo in msg.select(".tgme_widget_message_photo_wrap"):
            style = photo.get("style", "")
            match = re.search(r"url\(['\"]?(https?://[^'\")]+)['\"]?\)", style)
            if match:
                images.append(match.group(1))

        # Extract video file URLs if present in web preview
        videos = []
        for vid in msg.select("video"):
            src = vid.get("src")
            if src:
                videos.append(src)

        posts.append({
            "id": msg_id,
            "link": f"https://t.me/{post_key}",
            "text": text,
            "images": images,
            "videos": videos,
        })

    return sorted(posts, key=lambda x: x["id"])


def send_to_discord(channel, post):
    content_parts = [f"**@{channel}** — <{post['link']}>"]
    if post["text"]:
        content_parts.append(post["text"][:1700])
    for v in post["videos"]:
        content_parts.append(f"Video: {v}")

    embeds = [{"image": {"url": img}} for img in post["images"][:4]]

    payload = {
        "content": "\n".join(content_parts),
        "embeds": embeds,
    }

    req = urllib.request.Request(
        WEBHOOK_URL,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "User-Agent": "Mozilla/5.0"},
    )
    urllib.request.urlopen(req, timeout=15)
    time.sleep(2.2)  # Stay safely under Discord rate limits


def main():
    state = load_state()
    first_run = len(state) == 0

    for channel in CHANNELS:
        try:
            posts = fetch_channel(channel)
            if not posts:
                continue

            last_seen = state.get(channel, 0)

            # On the very first run, only send the latest 2 posts per channel so Discord isn't flooded
            if first_run:
                new_posts = posts[-2:]
            else:
                new_posts = [p for p in posts if p["id"] > last_seen]

            for post in new_posts:
                send_to_discord(channel, post)
                last_seen = max(last_seen, post["id"])

            state[channel] = last_seen
        except Exception as e:
            print(f"Error on {channel}: {e}")

    save_state(state)


if __name__ == "__main__":
    main()
