"""
Auto Publisher: freejobalert.com se trending topic chunta hai, job page publish karta hai,
aur BK GrowUp ka long video workflow shuru karta hai.

Din me 3 slot (IST): subah 8-12, dopahar 13-17, sham 18-22. Har slot me 1 post + 1 video.
DRY_RUN=true par sirf list dikhata hai, kuch publish nahi karta.
"""
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone

import requests
from bs4 import BeautifulSoup, NavigableString, Comment

SOURCE_URL = "https://www.freejobalert.com/"
STATE_FILE = "auto_state.json"
RESULT_FILE = "publish_result.json"
JOBS_JSON_URL = "https://raw.githubusercontent.com/bgsarkariresult/bgsarkariresult/main/data/jobs.json"
VIDEO_REPO = "bgsarkariresult/Bk-growup-"
IST = timezone(timedelta(hours=5, minutes=30))
SLOTS = {"subah": (8, 12), "dopahar": (13, 17), "sham": (18, 22)}
MIN_SCORE = 3          # isse kam score wala topic "trending" nahi mana jata
MAX_TRIES = 3          # ek topic publish fail ho to agla
HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36"}

SECTION_NAMES = ("closing soon", "new updates", "upcoming last date alerts", "job notifications",
                 "admit card", "admit cards", "results", "state job notifications", "answer keys",
                 "syllabus", "new edu updates", "edu notifications", "edu admit cards", "edu results",
                 "state edu notifications", "edu answer keys", "edu syllabus", "more latest job notifications")

BIG_EXAMS = re.compile(
    r"\b(UPSC|SSC|RRB|Railway|NTPC|ALP|Group\s?D|Police|Constable|IBPS|SBI|RBI|CTET|TET|NTA|NDA|CDS|AFCAT|"
    r"Army|Agniveer|Navy|Air\s?Force|Coast Guard|BSF|CRPF|CISF|UPSSSC|UPPSC|UPESSC|BPSC|BSSC|RPSC|RSSB|"
    r"MPESB|MPPSC|DSSSB|HSSC|Patwari|Teacher|LIC|GDS|Post Office|High Court|EPFO)\b", re.I)
SKIP = re.compile(r"syllabus|exam pattern|answer key|response sheet|university|semester|counselling|routine", re.I)


def category_of(title):
    t = title.lower()
    if any(k in t for k in ("admit card", "hall ticket", "call letter", "city intimation")):
        return "Admit Card"
    if any(k in t for k in ("result", "scorecard", "merit list", "selection list", "cut off")):
        return "Result"
    return "Latest Jobs"


def parse_homepage(html):
    """{url: {"title": ..., "sections": set()}} -- page me upar se niche chalkar section yaad rakhta hai."""
    soup = BeautifulSoup(html, "html.parser")
    items, section = {}, ""
    for node in (soup.body or soup).descendants:
        if isinstance(node, NavigableString):
            if isinstance(node, Comment) or node.find_parent("a"):
                continue
            text = re.sub(r"\s+", " ", node).strip(" :»›→").lower()
            if text in SECTION_NAMES:
                section = text
        elif node.name == "a":
            url = (node.get("href") or "").split("#")[0].split("?")[0].rstrip("/")
            title = re.sub(r"\s+", " ", node.get_text(" ", strip=True))
            title = re.sub(r"^\d+\s*DAYS?\s*LEFT\s*", "", title, flags=re.I)  # "Closing Soon" wala label
            if not re.match(r"https://www\.freejobalert\.com/articles/.+-\d+$", url) or len(title) < 8:
                continue
            item = items.setdefault(url, {"title": title, "sections": set()})
            item["sections"].add(section)
    return items


def score(title, sections):
    points = 0
    if "new updates" in sections:
        points += 3
    if sections & {"closing soon", "upcoming last date alerts"}:
        points += 2
    if BIG_EXAMS.search(title):
        points += 3
    counts = [int(n.replace(",", "")) for n in re.findall(r"\b\d{1,3}(?:,\d{3})+\b|\b\d+\b", title)
              if not re.fullmatch(r"20\d\d", n)]
    biggest = max(counts, default=0)
    points += 2 if biggest >= 1000 else 1 if biggest >= 200 else 0
    vac = re.search(r"\((\d+)\s*(?:vacanc|post)", title, re.I)
    if vac and int(vac.group(1)) < 50:
        points -= 4  # 1-2 pad wali bharti trending nahi hoti
    return points


FILLER = {"online", "offline", "form", "recruitment", "notification", "out", "vacancy", "vacancies",
          "posts", "post", "apply", "for", "the", "of", "and", "download", "released", "various"}


def title_key(title):
    title = re.sub(r"\([^)]*\d[^)]*(vacanc|post)[^)]*\)", " ", title.lower())
    return frozenset(w for w in re.findall(r"[a-z0-9]+", title) if w not in FILLER)


def already_on_site(title, site_titles):
    """Haath se ya pehle publish ho chuka topic dobara na bane."""
    key = title_key(title)
    for other in site_titles:
        o = title_key(other)
        # alag category (Result vs Admit Card) alag post hai
        if category_of(title) != category_of(other) or not (key and o):
            continue
        if len(key & o) / len(key | o) >= 0.75:
            return True
    return False


def rank(items, done_urls, site_titles, done_categories):
    found = []
    for order, (url, item) in enumerate(items.items()):
        title, sections = item["title"], item["sections"]
        if url in done_urls or SKIP.search(title) or already_on_site(title, site_titles):
            continue
        if any("edu" in s for s in sections) or sections & {"answer keys", "syllabus"}:
            continue
        points = score(title, sections)
        if points >= MIN_SCORE:
            cat = category_of(title)
            found.append({"url": url, "title": title, "category": cat, "score": points,
                          "key": (cat in done_categories, -points, order)})
    return sorted(found, key=lambda c: c["key"])


def current_slot(now):
    for name, (start, end) in SLOTS.items():
        if start <= now.hour < end:
            return name
    return None


def load_state():
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return {"done_urls": [], "days": {}, "pending_video": []}


def save_state(state):
    state["done_urls"] = state["done_urls"][-1000:]
    state["days"] = dict(sorted(state["days"].items())[-7:])
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=1, ensure_ascii=False)


def telegram(message):
    token, chat = os.getenv("TELEGRAM_BOT_TOKEN"), os.getenv("TELEGRAM_CHAT_ID")
    print(message)
    if token and chat:
        try:
            requests.post(f"https://api.telegram.org/bot{token}/sendMessage",
                          data={"chat_id": chat, "text": message}, timeout=15)
        except Exception as e:
            print(f"Telegram error: {type(e).__name__}")  # exception me token wala URL ho sakta hai


def github(method, path, **kwargs):
    headers = {"Authorization": f"Bearer {os.getenv('GITHUB_TOKEN', '')}", "Accept": "application/vnd.github+json"}
    return requests.request(method, f"https://api.github.com/repos/{path}", headers=headers, timeout=20, **kwargs)


def start_video(page_url):
    """Page live hone ka intezaar karke BK GrowUp ka long video workflow chalata hai."""
    for _ in range(40):
        try:
            if requests.get(page_url, headers=HEADERS, timeout=15).status_code == 200:
                break
        except requests.RequestException:
            pass
        time.sleep(15)
    else:
        telegram(f"⚠️ Page 10 minute me live nahi hua, video agli baar try hogi:\n{page_url}")
        return False
    r = github("POST", f"{VIDEO_REPO}/dispatches",
               json={"event_type": "run_job_bot", "client_payload": {"post_url": page_url, "video_mode": "long"}})
    if r.status_code != 204:
        telegram(f"❌ BK GrowUp video start nahi hui (GitHub {r.status_code}), agli baar try hogi:\n{page_url}")
        return False
    telegram(f"🎬 BK GrowUp long video shuru:\n{page_url}")
    return True


def publish(url):
    if os.path.exists(RESULT_FILE):
        os.remove(RESULT_FILE)
    subprocess.run([sys.executable, "full_automation_bot.py"], timeout=900,
                   env={**os.environ, "JOB_URL": url, "RESULT_FILE": RESULT_FILE})
    if not os.path.exists(RESULT_FILE):
        return None
    with open(RESULT_FILE, encoding="utf-8") as f:
        return json.load(f)["page_url"]


def main():
    dry_run = os.getenv("DRY_RUN", "true").lower() != "false"
    now = datetime.now(IST)
    today = now.strftime("%Y-%m-%d")
    slot = os.getenv("SLOT") or current_slot(now)
    state = load_state()
    done_today = state["days"].get(today, {})

    if not dry_run:
        # pehle atki hui video
        for page_url in list(state["pending_video"]):
            if start_video(page_url):
                state["pending_video"].remove(page_url)
                save_state(state)
        if not slot or slot in done_today:
            print(f"Kuch nahi karna: slot={slot}, aaj ho chuke={list(done_today)}")
            return

    res = requests.get(SOURCE_URL, headers=HEADERS, timeout=30)
    res.raise_for_status()
    items = parse_homepage(res.content)
    if not items:
        telegram("❌ freejobalert se ek bhi link nahi mila (page badal gaya ya block hua).")
        raise SystemExit(1)
    site = requests.get(JOBS_JSON_URL, timeout=30)
    site.raise_for_status()  # list na mile to publish mat karo, warna duplicate ban sakta hai
    candidates = rank(items, set(state["done_urls"]), [j.get("title", "") for j in site.json()],
                      set(done_today.values()))

    print(f"Links mile: {len(items)} | trending candidates: {len(candidates)}")
    for c in candidates[:15]:
        print(f"  [{c['score']}] {c['category']:<10} {c['title']}  <- {sorted(items[c['url']]['sections'])}")

    if dry_run:
        perms = github("GET", VIDEO_REPO).json().get("permissions", {})
        print(f"Video repo par token ki push permission: {perms.get('push')}")
        print("DRY RUN: kuch publish nahi hua.")
        return

    for c in candidates[:MAX_TRIES]:
        page_url = publish(c["url"])
        state["done_urls"].append(c["url"])  # fail hua link bhi dobara nahi
        if not page_url:
            save_state(state)
            continue
        state["days"].setdefault(today, {})[slot] = c["category"]
        state["pending_video"].append(page_url)
        save_state(state)
        if start_video(page_url):
            state["pending_video"].remove(page_url)
            save_state(state)
        return
    if candidates:
        # sab fail: is slot me aur topic barbaad na hon
        state["days"].setdefault(today, {})[slot] = "fail"
        save_state(state)
        telegram(f"❌ {slot} slot me koi topic publish nahi ho paya. Actions log dekhein.")
    else:
        print("Is baar koi trending topic nahi mila.")


if __name__ == "__main__":
    main()
