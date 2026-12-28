"""Pipeline B — find recent high-signal LinkedIn posts from HR / founders / managers / AI leaders,
draft a comment for each, send to Telegram for 1-tap approval. YOU post the comment (LinkedIn bans comment bots).
Uses public web search only (never your logged-in LinkedIn session).
   python3 discover.py            search + draft + send to Telegram
   python3 discover.py --dry-run  print only
"""
import json, argparse, hashlib, html, re, time, urllib.parse
from common import env, http, llm_json, load, save, tg_send
import prompts

# Each query targets an audience you want to be seen by. df=w -> past week.
NOJOB = ' -"we are hiring" -"we\'re hiring" -"apply now" -"job opening" -"openings"'  # discussions only, never job ads
QUERIES = [
    ('HR', 'site:linkedin.com/posts recruiter candidates "unpopular opinion" OR "hot take" OR "honest truth"' + NOJOB),
    ('HR', 'site:linkedin.com/posts HR interview candidates ghosting OR "red flag" OR feedback' + NOJOB),
    ('HR', 'site:linkedin.com/posts "talent acquisition" AI resume OR interview opinion' + NOJOB),
    ('Founder', 'site:linkedin.com/posts founder AI startup "lesson" OR "mistake" OR "learned" India' + NOJOB),
    ('Founder', 'site:linkedin.com/posts founder "AI agents" "unpopular opinion" OR "hot take" OR "reality"' + NOJOB),
    ('Manager', 'site:linkedin.com/posts "engineering manager" AI team "lesson" OR "mistake" OR "learned"' + NOJOB),
    ('Manager', 'site:linkedin.com/posts "hiring manager" interview candidates AI opinion' + NOJOB),
    ('AI leader', 'site:linkedin.com/posts RAG OR LLM production "lessons" OR "mistakes" OR "what I learned"' + NOJOB),
    ('AI leader', 'site:linkedin.com/posts "agentic AI" OR "AI agents" "unpopular opinion" OR "hot take"' + NOJOB),
    ('Corporate', 'site:linkedin.com/posts India employees layoffs OR appraisal OR "notice period" OR "toxic manager"' + NOJOB),
]


def search(q):
    """Recent (past week) web results for q. Returns [(url, title, snippet)] of linkedin.com/posts URLs.
    Order: Serper.dev (Google results, 2,500 free queries) -> Google Custom Search (100/day free) -> DuckDuckGo (keyless, often bot-blocked)."""
    keep = lambda rows: [(u.split("?")[0], t, s) for u, t, s in rows if "linkedin.com/posts/" in u]
    if env("SERPER_API_KEY"):
        r = http("https://google.serper.dev/search", {"q": q, "gl": "in", "num": 10, "tbs": "qdr:w"},
                 {"X-API-KEY": env("SERPER_API_KEY")})
        return keep([(o.get("link", ""), o.get("title", ""), o.get("snippet", "")) for o in r.get("organic", [])])
    if env("GOOGLE_CSE_KEY") and env("GOOGLE_CSE_CX"):
        r = http("https://www.googleapis.com/customsearch/v1?" + urllib.parse.urlencode(
            {"key": env("GOOGLE_CSE_KEY"), "cx": env("GOOGLE_CSE_CX"), "q": q, "dateRestrict": "w1", "num": 10}))
        return keep([(o.get("link", ""), o.get("title", ""), o.get("snippet", "")) for o in r.get("items", [])])
    return ddg(q)


def ddg(q):
    """DuckDuckGo HTML endpoint (no key). Returns [(url, title, snippet)]. Frequently returns a bot-check page (HTTP 202)."""
    _, body = http("https://html.duckduckgo.com/html/", urllib.parse.urlencode({"q": q, "df": "w"}).encode(),
                   {"Content-Type": "application/x-www-form-urlencoded"}, raw=True, timeout=30)
    page = body.decode(errors="replace")
    out = []
    for m in re.finditer(r'class="result__a" href="([^"]+)"[^>]*>(.*?)</a>.*?class="result__snippet"[^>]*>(.*?)</a>', page, re.S):
        href = html.unescape(m.group(1))
        if "uddg=" in href:
            href = urllib.parse.unquote(urllib.parse.parse_qs(urllib.parse.urlparse(href).query)["uddg"][0])
        if "linkedin.com/posts/" in href:
            strip = lambda s: html.unescape(re.sub("<.*?>", "", s)).strip()
            out.append((href.split("?")[0], strip(m.group(2)), strip(m.group(3))))
    return out


def public_post(url):
    """Best-effort anonymous read of the public post page (og:description = post text). Often blocked; that's fine."""
    try:
        _, body = http(url, raw=True, timeout=15)
        t = body.decode(errors="replace")
        d = re.search(r'<meta property="og:description" content="([^"]*)"', t)
        n = re.search(r'"interactionCount"\s*:\s*(\d+)', t)
        return html.unescape(d.group(1)) if d else "", int(n.group(1)) if n else 0
    except Exception:
        return "", 0


# AI job posts: commenting under the hiring post puts the author in front of the recruiter / founder directly
JOB_QUERIES = [
    ("Recruiter", 'site:linkedin.com/posts hiring "AI engineer" OR "GenAI engineer" OR "LLM engineer" India OR remote'),
    ("Founder", 'site:linkedin.com/posts founder "we are hiring" GenAI OR LLM OR "AI agents"'),
    ("Recruiter", 'site:linkedin.com/posts hiring "machine learning engineer" OR "applied AI" OR "MLOps engineer" Pune OR Bengaluru OR remote'),
    ("Manager", 'site:linkedin.com/posts "my team is hiring" OR "we\'re hiring" AI OR LLM OR "data scientist"'),
]
AI_ROLE = re.compile(r"\b(ai|genai|gen ai|llm|ml|machine learning|mlops|llmops|nlp|data scien\w*|applied scien\w*|agentic|"
                     r"ai agents?|computer vision|deep learning)\b[^.\n]{0,30}\b(engineers?|developers?|scientists?|leads?|"
                     r"architects?|specialists?|roles?|positions?|hires?)\b", re.I)
NOT_TARGET = re.compile(r"\b(intern(ship)?|faculty|professor|teacher|trainer|salesforce|sales|bpo|telecaller|"
                        r"python developer|backend (engineer|developer)|full[- ]?stack)\b", re.I)
JOB_AD = re.compile(r"we.?re hiring|we are hiring|#hiring|job opening|apply (now|here|via)|send (your )?(cv|resume)|"
                    r"\bjd\b|vacanc|openings?\b|immediate joiner|years? of experience|\bctc\b|roles? available|"
                    r"\bjobs?\b|hiring for|looking for (a|an) |join our team|\(remote\)|position:|location:", re.I)
AI_TOPIC = re.compile(r"\b(ai|genai|gen ai|llms?|ml|machine learning|rag|agents?|agentic|data scien\w*|gpt|nlp|deep learning)\b", re.I)


def worth_commenting(f):
    """Discussions only: job ads get no real conversation, and without the full text the comment can't be specific."""
    blob = " ".join([f["url"].replace("-", " "), f["title"], f.get("text", "")])
    return not JOB_AD.search(blob) and len(f.get("text", "")) >= 250  # need the real post text to comment well


def is_ai_job(f):
    """An AI-titled job post (target roles only: AI/LLM/ML/GenAI/agentic/NLP/data science/MLOps)."""
    blob = " ".join([f["url"].replace("-", " ").replace("_", " "), f["title"], f.get("text", "")])
    return bool(JOB_AD.search(blob) or re.search(r"\bhiring\b", blob, re.I)) and bool(AI_ROLE.search(blob)) \
        and not NOT_TARGET.search(f["title"] + " " + f["url"]) and len(f.get("text", "")) >= 150


def find(max_posts=8, max_jobs=0):
    seen = load("seen_posts.json", {})
    found = []
    half = int(time.time() // 3600) % 2  # alternate halves each run
    for kind, qs in (("talk", QUERIES[half::2] if max_posts else []), ("job", JOB_QUERIES if max_jobs else [])):
        for aud, q in qs:
            try:
                for url, title, snip in search(q):
                    pid = hashlib.md5(url.encode()).hexdigest()[:10]
                    if pid in seen or any(f["id"] == pid for f in found):
                        continue
                    found.append({"id": pid, "aud": aud, "url": url, "title": title, "snippet": snip, "kind": kind})
            except Exception as e:
                print(f"[search] {aud}: {e}")
            time.sleep(2)  # be polite
    talks = [f for f in found if f["kind"] == "talk"][:max_posts * 2]
    jobs = [f for f in found if f["kind"] == "job"][:max_jobs * 3]
    found = talks + jobs
    for f in found:
        text, n = public_post(f["url"])
        f["text"] = text or f["snippet"]
        c = re.search(r"(\d[\d,]*)\s+comments?", f["title"] + " " + f["snippet"], re.I)  # Google shows "99 comments"
        f["engagement"] = max(n, int(c.group(1).replace(",", "")) * 5 if c else 0)
        time.sleep(1.5)
    ok = lambda f: is_ai_job(f) if f["kind"] == "job" else worth_commenting(f)
    for f in found:
        if not ok(f):
            print(f"[skip {f['kind']}: {'not an AI role' if f['kind'] == 'job' else 'job ad or no text'}] {f['title'][:80]}")
            seen[f["id"]] = time.strftime("%Y-%m-%d")
    save("seen_posts.json", seen)
    talks = sorted([f for f in found if f["kind"] == "talk" and ok(f)], key=lambda f: f.get("engagement", 0), reverse=True)
    jobs = [f for f in found if f["kind"] == "job" and ok(f)]
    return talks[:max_posts * 2] + jobs[:max_jobs * 2]


_TECH = []


def _tech():
    if not _TECH:
        import trends
        _TECH.extend(trends.tech_now() or ["(none fetched)"])
    return _TECH


def review_comments(p, comments):
    """Senior-expert + 'would anyone care' gate. Returns (comments, fit) where fit 0-10 = worth joining this thread."""
    import datetime as dt
    try:
        r = llm_json(f"""Today is {dt.date.today():%d %B %Y}. You are a principal AI engineer and a LinkedIn creator with a
large following, checking comments a job-seeking AI engineer will post under a {p['aud']}'s post. Current tech headlines:
{chr(10).join('- ' + h for h in _tech())}
POST: {p['title']}\n{p['text'][:1800]}
COMMENTS: {json.dumps(comments, ensure_ascii=False)}
1) "fit" 0-10: is this a real discussion where a sharp comment from an AI engineer gets noticed by the author and readers?
   (job ads, announcements, event promos, company PR, reshared news with no opinion = 0-3)
2) Make each comment one the AUTHOR would want to reply to: it must react to a SPECIFIC point in this post (so it's
   obvious he read it), add one fresh angle in plain words, 1-3 short sentences, 120-280 characters, peer-to-peer tone.
   Remove: resume-style lines ("From building...", "In my work on...", "Having built..."), jargon stacking, lecturing,
   summarising the post back, generic praise, outdated tech, wrong or over-general claims, anything not true per profile.
JSON: {{"fit":0,"comments":["...","..."],"issues":["..."]}}""", prompts.COMMENT_SYSTEM, temperature=0.3)
        fixed = [c.strip() for c in r.get("comments", []) if isinstance(c, str) and len(c.strip()) > 50]
        fit = float(r.get("fit", 5) or 0)
        if r.get("issues"):
            print(f"[review] fit {fit} {p['url']}: {r['issues'][:3]}")
        return (fixed if len(fixed) == len(comments) else comments), fit
    except Exception as e:
        print(f"[review] failed, keeping drafts: {e}")
    return comments, 5.0


def draft_job_comment(p, note=""):
    import datetime as dt
    r = llm_json(f"""Today is {dt.date.today():%d %B %Y}. A {p['aud']} posted this AI job on LinkedIn:
TITLE: {p['title']}
TEXT: {p['text'][:2500]}
{('Rewrite note: ' + note) if note else ''}
Goal: the poster notices the author and opens his profile. Write 2 comments:
 1. "interest": genuine interest in THIS role + ONE concrete, true proof point from the profile that matches a specific
    requirement in the post (name the requirement) + a light close like "Would love to be considered" or "Happy to share more".
 2. "question": one sharp, specific question about the role (problem, stack, team, eval/production setup) that shows he
    understands the work, then a short line of interest.
1-3 sentences, 150-300 characters, confident not desperate. No "please check my profile", no "DM me", no salary, no
"I have applied" (never claim an application), no buzzword piles, nothing untrue per the profile.
Also "fit" 0-10: how well this role matches the author's profile (AI/LLM/GenAI role, level) AND whether he can take it
from Pune, India: India onsite/hybrid or remote open to India = can score high; a preferred/required other country,
US-only hours, visa/citizenship needs = max 3.
"where": location / remote as stated in the post ("not stated" if absent).
JSON: {{"fit":0,"where":"...","comments":["...","..."]}}""", prompts.COMMENT_SYSTEM, temperature=0.7)
    p["fit"] = float(r.get("fit", 5) or 0)
    p["where"] = r.get("where", "")
    return [c.strip() for c in r.get("comments", []) if isinstance(c, str)][:2]


def draft_comment(p, note=""):
    if p.get("kind") == "job":
        return draft_job_comment(p, note)
    r = llm_json(f"""A {p['aud']} posted this on LinkedIn:
TITLE: {p['title']}
TEXT: {p['text'][:2500]}
{('Rewrite note: ' + note) if note else ''}
Write 2 comments a smart peer would leave, each reacting to a SPECIFIC line or idea in THIS post:
 1. "add": agree with one point and add a non-obvious, concrete angle the author didn't mention.
 2. "ask": a curious question or a friendly, respectful counter-point that invites the author to reply.
1-3 short sentences, 120-280 characters, plain conversational English. Don't make it about yourself; mention your own
work only if it's a 5-word aside that truly fits. No jargon piles, no summarising the post, no praise openers.
JSON: {{"comments":["...","..."]}}""", prompts.COMMENT_SYSTEM, temperature=0.9)
    comments, fit = review_comments(p, r["comments"])
    p["fit"] = fit
    return comments


def run(dry=False, max_posts=None):
    max_posts = max_posts or int(env("COMMENTS_PER_RUN", "6"))
    n_jobs = round(max_posts * float(env("JOB_SHARE", "0.5")))  # half AI job posts, half discussions
    n_talk = max_posts - n_jobs
    posts = find(n_talk, n_jobs)  # extra candidates: weak ones get dropped by the fit check
    drafts = load("comment_drafts.json", {})
    seen = load("seen_posts.json", {})
    sent = []
    for p in posts:
        quota = n_jobs if p.get("kind") == "job" else n_talk
        if sum(1 for s in sent if s.get("kind") == p.get("kind")) >= quota:
            continue
        try:
            p["comments"] = draft_comment(p)
        except Exception as e:
            print(f"[draft] {p['url']}: {e}")
            continue
        seen[p["id"]] = time.strftime("%Y-%m-%d")
        if p.get("fit", 5) < (7 if p.get("kind") == "job" else 6):
            print(f"[skip: low fit {p['fit']}] {p['title'][:80]}")
            continue
        drafts[p["id"]] = p
        sent.append(p)
        head = (f"💼 AI JOB · {p['aud']} · role fit {p['fit']:.0f}/10 · {p.get('where') or 'location not stated'}\n"
                if p.get("kind") == "job" else f"💬 {p['aud']} post · thread score {p['fit']:.0f}/10\n")
        tip = "\n\n👉 After commenting: apply / send the poster a short DM (comment first, DM 1h later)." if p.get("kind") == "job" else ""
        msg = (head +
               f"{p['title'][:150]}\n{p['url']}\n\n"
               + "\n\n".join(f"Option {i + 1}:\n{c}" for i, c in enumerate(p["comments"])) + tip)
        if dry:
            print(msg, "\n" + "-" * 60)
        else:
            tg_send(msg, [[{"text": "✅ Commented (1)", "callback_data": f"c1:{p['id']}"},
                           {"text": "✅ Commented (2)", "callback_data": f"c2:{p['id']}"}],
                          [{"text": "🔁 Rewrite", "callback_data": f"cr:{p['id']}"},
                           {"text": "⏭ Skip", "callback_data": f"cs:{p['id']}"}]])
    if not dry:
        save("comment_drafts.json", drafts)
        save("seen_posts.json", seen)
    print(f"[discover] {len(sent)} posts drafted")
    try:  # feed the post generator's experience pool with the real stories we just read (no extra searches)
        import experiences
        experiences.add_from_posts(posts)
    except Exception as e:
        print(f"[exp] {e}")
    if not dry and not sent:
        tg_send("🔍 No post worth commenting on this round (only job ads / weak threads). Next search later today.")
    return sent


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("-n", type=int)
    a = ap.parse_args()
    run(a.dry_run, a.n)
