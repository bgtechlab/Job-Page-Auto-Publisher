"""
Automatic Job Page discovery + publishing.
Runs from GitHub Actions every 3 hours. Manual URL publishing remains available
through the same workflow_dispatch input.
"""
import json
import os
from datetime import datetime, timezone

import requests

import auto_publish
from auto_publish import (
    SOURCE_URL,
    JOBS_JSON_URL,
    HEADERS,
    IST,
    parse_homepage,
    rank,
    publish,
)

STATE_FILE = "job_discovery_state.json"
MAX_TRIES = 3


def load_state():
    if not os.path.exists(STATE_FILE):
        return {"done_urls": [], "last_success": None}
    with open(STATE_FILE, encoding="utf-8") as f:
        state = json.load(f)
    if not isinstance(state, dict) or not isinstance(state.get("done_urls", []), list):
        raise ValueError("job_discovery_state.json format is invalid; refusing to reset dedupe history.")
    state.setdefault("done_urls", [])
    state.setdefault("last_success", None)
    return state


def save_state(state):
    state["done_urls"] = state["done_urls"][-2000:]
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2, ensure_ascii=False)


def telegram(message):
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    chat = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    print(message)
    if not token or not chat:
        return
    try:
        response = requests.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            data={"chat_id": chat, "text": message},
            timeout=15,
        )
        response.raise_for_status()
    except requests.RequestException as exc:
        print(f"Telegram notification failed: {type(exc).__name__}")


def send_video(video_state, page_url):
    if auto_publish.start_video(page_url):
        video_state["pending_video"].remove(page_url)
        auto_publish.save_state(video_state)


def retry_pending_videos():
    video_state = auto_publish.load_state()
    for page_url in list(video_state["pending_video"]):
        send_video(video_state, page_url)


def queue_video(page_url, category):
    """BK GrowUp video: har slot (subah/dopahar/sham) me ek. State auto_publish ke saath saanjha hai."""
    now = datetime.now(IST)
    today = now.strftime("%Y-%m-%d")
    slot = auto_publish.current_slot(now)
    video_state = auto_publish.load_state()
    if not slot or slot in video_state["days"].get(today, {}):
        print(f"Video nahi: slot={slot} (slot ke bahar ya is slot ki video ho chuki)")
        return
    video_state["days"].setdefault(today, {})[slot] = category
    video_state["pending_video"].append(page_url)
    auto_publish.save_state(video_state)
    send_video(video_state, page_url)


def main():
    retry_pending_videos()
    state = load_state()

    response = requests.get(SOURCE_URL, headers=HEADERS, timeout=30)
    response.raise_for_status()
    items = parse_homepage(response.content)
    if not items:
        raise RuntimeError("FreeJobAlert homepage se koi supported job article nahi mila.")

    site_response = requests.get(JOBS_JSON_URL, headers=HEADERS, timeout=30)
    site_response.raise_for_status()
    site_jobs = site_response.json()
    if not isinstance(site_jobs, list):
        raise RuntimeError("Website jobs.json list format mein nahi hai; duplicate-safe publishing roki gayi.")

    candidates = rank(
        items,
        set(state["done_urls"]),
        [job.get("title", "") for job in site_jobs if isinstance(job, dict)],
        set(),
    )

    print(f"Discovered links: {len(items)} | New eligible jobs: {len(candidates)}")
    for candidate in candidates[:15]:
        print(f"[{candidate['score']}] {candidate['category']}: {candidate['title']}")

    if not candidates:
        print("No new eligible job found. Nothing published.")
        return

    for candidate in candidates[:MAX_TRIES]:
        print(f"Publishing: {candidate['title']} ({candidate['url']})")
        page_url = publish(candidate["url"])
        if not page_url:
            print("Publish failed; URL is not marked as completed and can be retried next cycle.")
            continue

        state["done_urls"].append(candidate["url"])
        state["last_success"] = {
            "title": candidate["title"],
            "source_url": candidate["url"],
            "page_url": page_url,
            "published_at": datetime.now(timezone.utc).isoformat(),
        }
        save_state(state)
        telegram(f"✅ New job page published\n{candidate['title']}\n{page_url}")
        queue_video(page_url, candidate["category"])
        return

    telegram("⚠️ Automatic job discovery chali, lekin is run mein publish nahi ho paya. GitHub Actions logs dekhein.")
    raise RuntimeError("All eligible job publishing attempts failed.")


if __name__ == "__main__":
    main()
