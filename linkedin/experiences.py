"""Experience pool: real workplace situations lived by OTHER professionals (viral LinkedIn posts, Reddit threads via
Google), so posts aren't limited to the author's own profile stories. The generator retells one situation per post in
the author's first-person voice (lived-experience mode, the author's choice): paraphrased, details changed, no names or
numbers, never copied sentences.
   python3 experiences.py        refresh the pool and print it"""
import datetime as dt, hashlib, json, random, time
from common import llm_json, load, save
import discover

POOL = "experience_pool.json"
QUERIES = [
    'site:linkedin.com/posts "my manager" OR "my team lead" story lesson software',
    'site:linkedin.com/posts "interview" "they asked" rejected story engineer India',
    'site:linkedin.com/posts "2 AM" OR "production" OR "deployment" incident story engineer',
    'site:linkedin.com/posts "notice period" OR "counter offer" OR "resignation" story India',
    'site:linkedin.com/posts "client" "deadline" "weekend" story project',
    'site:linkedin.com/posts "appraisal" OR "promotion" OR "hike" story employee India',
    'site:linkedin.com/posts recruiter "candidate" "ghosted" OR "no-show" story',
    'site:linkedin.com/posts founder "hired" "mistake" story startup',
    'site:linkedin.com/posts "junior" OR "fresher" "first job" story learned',
    'site:linkedin.com/posts "layoff" OR "laid off" story what happened next',
    'site:reddit.com/r/developersIndia manager OR interview OR appraisal OR layoff',
    'site:reddit.com/r/cscareerquestions OR site:reddit.com/r/ExperiencedDevs story manager team',
]


def add_from_posts(posts):
    """Reuse the viral posts the comment pipeline already read (no extra searches)."""
    raw = [{"id": p["id"], "url": p["url"], "title": p.get("title", ""), "text": p.get("text", "")[:2000]}
           for p in posts if p.get("kind") != "job" and len(p.get("text", "")) >= 200]
    return _extract(raw) if raw else None


def refresh(n_queries=5, keep=60):
    """Search a few rotating queries, read the posts, keep situations that fit an AI/software engineer with ~4 years."""
    pool = load(POOL, []) or []
    seen = {p["id"] for p in pool}
    start = int(time.time() // 3600) % len(QUERIES)
    raw = []
    for q in (QUERIES[start:] + QUERIES[:start])[:n_queries]:
        try:
            for url, title, snip in discover.search(q):
                pid = hashlib.md5(url.encode()).hexdigest()[:10]
                if pid in seen:
                    continue
                seen.add(pid)
                text = ""
                if "linkedin.com/posts/" in url:
                    text, _ = discover.public_post(url)
                raw.append({"id": pid, "url": url, "title": title, "text": (text or snip)[:2000]})
        except Exception as e:
            print(f"[exp] search: {e}")
        time.sleep(1.5)
    raw = [r for r in raw if len(r["text"]) >= 120][:16]
    return _extract(raw, keep) if raw else pool


def _extract(raw, keep=60):
    pool = load(POOL, []) or []
    have = {p["id"] for p in pool}
    raw = [r for r in raw if r["id"] not in have]
    if not raw:
        return pool
    try:
        res = llm_json(f"""For each item, extract the real-life workplace SITUATION it describes (what happened, who was
involved by role, the pain, the turn, the lesson). Skip job ads, promotions, pure advice lists with no situation, and
anything that couldn't plausibly happen to an AI/software engineer with ~4 years who has led teams and projects in India.
ITEMS: {json.dumps([{"i": k, "title": r["title"], "text": r["text"]} for k, r in enumerate(raw)], ensure_ascii=False)}
JSON: {{"keep":[{{"i":0,"situation":"3-5 sentences, roles not names, no numbers","pain":"<=10 words",
"relates":["candidate","HR","manager","founder","engineer"]}}]}}""", "You extract stories precisely.", temperature=0.2)
        for k in res.get("keep", []):
            i = int(k.get("i", -1))
            if 0 <= i < len(raw) and k.get("situation"):
                pool.append({"id": raw[i]["id"], "url": raw[i]["url"], "situation": k["situation"], "pain": k.get("pain", ""),
                             "relates": k.get("relates", []), "added": dt.date.today().isoformat(), "used": ""})
    except Exception as e:
        print(f"[exp] extract: {e}")
    pool = pool[-keep:]
    save(POOL, pool)
    print(f"[exp] pool {len(pool)} situations ({sum(1 for p in pool if not p['used'])} unused)")
    return pool


def take():
    """An unused situation (newest first, a little randomness); refreshes the pool when it runs dry."""
    pool = load(POOL, []) or []
    fresh = [p for p in pool if not p.get("used")]
    if len(fresh) < 3:
        pool = refresh()
        fresh = [p for p in pool if not p.get("used")]
    if not fresh:
        return None
    pick = random.choice(fresh[-8:])
    pick["used"] = dt.date.today().isoformat()
    save(POOL, pool)
    return pick


if __name__ == "__main__":
    for p in refresh(n_queries=6):
        print("-", p["pain"], "|", p["situation"][:140])
