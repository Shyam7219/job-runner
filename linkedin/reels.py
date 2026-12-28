"""Viral Instagram reel -> LinkedIn post (Telegram: 🎬 Reel → post, or /reel <instagram link>).
Instagram hides reels behind a login, so reels are found through Google (Serper) and read from the search title/snippet
or the page's public og:description; a seed list from research keeps it working when search is thin. The post is written
as the author's own exploration / experience / opinion (lived-experience mode) and never names or copies the creator."""
import hashlib, html, json, random, re, time
from common import env, http, llm_json, load, save

POOL = "reels_pool.json"
QUERIES = [
    "site:instagram.com/reel AI career women",
    "site:instagram.com/reel women in tech AI job",
    "site:instagram.com/reel ChatGPT at work corporate",
    "site:instagram.com/reel AI replacing jobs fear",
    "site:instagram.com/reel AI tools productivity working professional",
    "site:instagram.com/reel layoffs tech India",
    "site:instagram.com/reel corporate life India manager",
    "site:instagram.com/reel interview rejection tech",
    "site:instagram.com/reel AI engineer day in life",
    "site:instagram.com/reel hiring HR recruiter truth",
]
# found by research (Dec 2026): real reels that went viral in 2026
SEED = [
    ("https://www.instagram.com/reel/DVp_HCZjFgt", "An AI automation engineer was fired by a startup founder within 3 days, in front of a client; she reskilled and now earns far more.", "rejection to comeback"),
    ("https://www.instagram.com/reel/DZXnQBaMStg", "A techie says ChatGPT is saving her job, not eating it: AI made her faster and more valuable at work.", "fear of replacement turned into relief"),
    ("https://www.instagram.com/reel/DXKphAtkbgW", "A famous founder said women are not keeping up with AI and their jobs are more exposed to automation; it sparked a huge backlash.", "fear of being left behind"),
    ("https://www.instagram.com/p/DXMmXE5DELx", "A researcher argues: use AI with purpose and keep thinking for yourself, don't let the chatbot think first.", "losing your own thinking to AI"),
    ("https://www.instagram.com/reel/DXrMMLypjpg", "An AI educator says you cannot out-hustle an algorithm: AI hiring filters reject career gaps and non-traditional paths.", "invisible to AI screeners"),
]


def _serper(q):
    r = http("https://google.serper.dev/search", {"q": q, "gl": "in", "num": 10, "tbs": "qdr:m"},
             {"X-API-KEY": env("SERPER_API_KEY")}, timeout=30)
    return [(o.get("link", ""), o.get("title", ""), o.get("snippet", "")) for o in r.get("organic", [])
            if "instagram.com/" in o.get("link", "")]


def _og(url):
    """Public caption when Instagram serves it without login (often it doesn't)."""
    try:
        _, body = http(url, raw=True, timeout=20)
        t = body.decode(errors="replace")
        m = re.search(r'<meta[^>]+(?:property|name)="og:description"[^>]+content="([^"]*)"', t)
        return html.unescape(m.group(1)) if m else ""
    except Exception:
        return ""


def _extract(items):
    """LLM keeps reels with a clear, relatable professional message and summarises them (no names, no copying)."""
    if not items:
        return []
    r = llm_json(f"""These are Instagram reels (title + caption/snippet). Keep only reels with a clear message about work,
careers, hiring, AI at work, workplace culture or professional growth that Indian professionals would relate to.
For each kept reel: the core message in 1-2 plain sentences (paraphrase, no creator names), the emotion it hits.
ITEMS: {json.dumps([{"i": k, "t": x["title"], "s": x["text"][:600]} for k, x in enumerate(items)], ensure_ascii=False)}
JSON: {{"keep":[{{"i":0,"message":"...","emotion":"..."}}]}}""", "You spot viral professional content.", temperature=0.2)
    out = []
    for k in r.get("keep", []):
        i = int(k.get("i", -1))
        if 0 <= i < len(items) and k.get("message"):
            out.append({**items[i], "message": k["message"], "emotion": k.get("emotion", "")})
    return out


def refresh(n_queries=3):
    pool = load(POOL, None)
    if pool is None:  # first run: seed with researched reels
        pool = [{"id": hashlib.md5(u.encode()).hexdigest()[:10], "url": u, "message": m, "emotion": e, "used": ""}
                for u, m, e in SEED]
    have = {p["id"] for p in pool}
    items = []
    if env("SERPER_API_KEY"):
        start = int(time.time() // 3600) % len(QUERIES)
        for q in (QUERIES[start:] + QUERIES[:start])[:n_queries]:
            try:
                for url, title, snip in _serper(q):
                    pid = hashlib.md5(url.split("?")[0].encode()).hexdigest()[:10]
                    if pid not in have and ("/reel" in url or "/p/" in url):
                        have.add(pid)
                        items.append({"id": pid, "url": url.split("?")[0], "title": title, "text": snip})
            except Exception as e:
                print(f"[reels] {q}: {e}")
    try:
        for x in _extract(items[:15]):
            pool.append({"id": x["id"], "url": x["url"], "message": x["message"], "emotion": x["emotion"], "used": ""})
    except Exception as e:
        print(f"[reels] extract: {e}")
    save(POOL, pool[-80:])
    print(f"[reels] pool {len(pool)} ({sum(1 for p in pool if not p['used'])} unused)")
    return pool


def from_url(url):
    """A reel the user sent: read its public caption, else what Google shows for that URL."""
    url = url.split("?")[0]
    text = _og(url)
    title = ""
    if not text and env("SERPER_API_KEY"):
        try:
            hits = _serper(url)
            if hits:
                _, title, text = hits[0]
        except Exception as e:
            print(f"[reels] lookup: {e}")
    if not text:
        return None
    got = _extract([{"id": hashlib.md5(url.encode()).hexdigest()[:10], "url": url, "title": title, "text": text}])
    return got[0] if got else {"id": "", "url": url, "message": text[:400], "emotion": ""}


def take():
    pool = load(POOL, None) or refresh()
    fresh = [p for p in pool if not p.get("used")]
    if len(fresh) < 2:
        pool = refresh()
        fresh = [p for p in pool if not p.get("used")]
    if not fresh:
        return None
    pick = random.choice(fresh[-10:])
    pick["used"] = time.strftime("%Y-%m-%d")
    save(POOL, pool)
    return pick


def topic_for(reel):
    return (f"Inspired by a viral reel (do NOT mention the reel or its creator). Its message: {reel['message']} "
            f"Emotion: {reel.get('emotion', '')}. Write it as MY OWN exploration, experience or opinion as an AI engineer "
            f"with ~4 years in tech: what I saw, tried or believe about this, with a fresh angle that HR, managers, "
            f"founders and engineers all relate to.")


if __name__ == "__main__":
    for p in refresh():
        print("-", p.get("emotion"), "|", p["message"][:120], "|", p["url"])
