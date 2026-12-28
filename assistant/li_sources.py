"""Login-free job-post sources for the cloud outreach run (no LinkedIn session, no account risk).

Each source returns post dicts in the li_posts.js JSONL shape plus `posted_at` (exact UTC ISO time when known):
  {type:'post', author, author_url, headline, age:'', text, query, range, scraped_at, posted_at, source}

  * linkedin_google : Google (Serper) -> public linkedin.com/posts/... pages. Post time decoded from the activity id
                      (top 41 bits = ms since epoch), so Google's indexing delay does not hide old posts.
  * telegram        : public channel previews t.me/s/<channel> (HR emails in almost every post on the AI channels)
  * hn              : Hacker News "Ask HN: Who is hiring?" (founders posting directly; many remote-worldwide)
Only posts that contain an email address are returned. Stdlib only.
"""
import html, json, os, re, time, urllib.parse, urllib.request
from datetime import datetime, timedelta, timezone

UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"
EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}")
AI = re.compile(r"\b(AI|ML|A\.I\.|machine learning|gen ?ai|generative|LLM|NLP|data scien\w*|deep learning|computer vision|"
                r"MLOps|agentic|RAG|prompt engineer\w*)\b", re.I)
MAX_AGE = timedelta(days=int(os.environ.get("LIJ_MAX_AGE_DAYS", "4")))

# Searches: India / Pune / remote first. Each = 1 Serper credit.
LI_QUERIES = [          # 3 rotating groups (queries[g::3]) -> each Google run covers different searches
    'site:linkedin.com/posts hiring "AI Engineer" email',
    'site:linkedin.com/posts hiring "GenAI" OR "Generative AI" "share your resume"',
    'site:linkedin.com/posts hiring "AI Engineer" Pune',
    'site:linkedin.com/posts hiring "Machine Learning Engineer" India email',
    'site:linkedin.com/posts hiring "LLM" engineer India "resume"',
    'site:linkedin.com/posts hiring "Agentic AI" India email',
    'site:linkedin.com/posts hiring "Data Scientist" GenAI India email',
    'site:linkedin.com/posts hiring "AI/ML" "PAN India" OR remote email',
    'site:linkedin.com/posts "immediate joiner" "AI Engineer" email',
    'site:linkedin.com/posts hiring "NLP Engineer" OR "MLOps Engineer" India email',
    'site:linkedin.com/posts hiring "AI Developer" "LPA" email',
    'site:linkedin.com/posts "we are hiring" "Gen AI" Pune OR remote "@gmail.com" OR "careers@" OR "hr@"',
    'site:linkedin.com/posts founder hiring "AI engineer" India "send" OR "email" OR "DM"',
    'site:linkedin.com/posts startup hiring "LLM" OR "GenAI" engineer India email',
    'site:linkedin.com/posts hiring "RAG" OR "LangChain" OR "LangGraph" engineer India email',
    'site:linkedin.com/posts "#hiring" "AI Engineer" "work from home" OR remote India',
    'site:linkedin.com/posts hiring "Python" "AI" engineer Pune email',
    'site:linkedin.com/posts "looking for" "GenAI Engineer" OR "AI Engineer" "drop your CV" OR "share your CV"',
    'site:linkedin.com/posts hiring "AI Engineer" "3-5 years" OR "4+ years" India email',
    'site:linkedin.com/posts hiring "Data Scientist" Pune email',
    'site:linkedin.com/posts hiring "Computer Vision" OR "Document AI" engineer India email',
    'site:linkedin.com/posts "urgent" hiring "GenAI" OR "AI/ML" India email',
    'site:linkedin.com/posts hiring "AI Architect" OR "Lead AI Engineer" India email',
    'site:linkedin.com/posts hiring "Gen AI Developer" "immediate" email',
]
# Instagram / Facebook / Reddit / web: pages need a login, but Google's snippet usually carries the email + location
SNIPPET_QUERIES = [
    ('instagram', 'site:instagram.com hiring "AI Engineer" OR "ML Engineer" OR "GenAI" "resume" email India'),
    ('facebook', 'site:facebook.com hiring "AI Engineer" OR "Machine Learning" OR "Generative AI" "resume" India'),
    ('reddit', 'site:reddit.com hiring "AI Engineer" OR "ML Engineer" OR "GenAI" India email'),
    ('web', '"hiring" "AI Engineer" OR "GenAI Engineer" "send your resume to" India -site:linkedin.com'),
    ('x', 'site:x.com hiring "AI Engineer" OR "GenAI" OR "ML Engineer" India email OR "DM"'),
    ('web', '"hiring" "GenAI" OR "AI Engineer" Pune "send your CV" OR "share your resume" OR "mail your resume" -site:linkedin.com -site:naukri.com'),
]
TG_SEED = [c for c in os.environ.get("LIJ_TG_CHANNELS", "AiIndiaJobs,datascience_jobs,jobs_SQL,datasciencej").split(",") if c]
TG_FILE = os.environ.get("LIJ_TG_FILE", "")          # discovered channels persist here (cloud: state branch)


def tg_channels():
    try:
        d = json.load(open(TG_FILE)) if TG_FILE and os.path.exists(TG_FILE) else {}
    except Exception:
        d = {}
    good = [c for c, v in d.items() if v.get("good")]
    return list(dict.fromkeys(TG_SEED + good))


def _get(url, timeout=25):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": "en-US,en;q=0.9"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "replace")


def _now():
    return datetime.now(timezone.utc)


def _post(source, author, url, text, posted, query):
    return {"type": "post", "source": source, "author": author, "author_url": url, "headline": "", "age": "",
            "text": text.strip(), "query": f"[{source}] {query}", "range": "cloud",
            "scraped_at": _now().isoformat(timespec="seconds"),
            "posted_at": posted.isoformat(timespec="seconds") if posted else ""}


def _fresh(posted):
    return posted is None or _now() - posted <= MAX_AGE


# ---------------------------------------------------------------- LinkedIn via Google
def li_time(url):
    m = re.search(r"(?:activity|ugcPost|share)[-:](\d{18,20})", url)
    if not m:
        return None
    try:
        return datetime.fromtimestamp((int(m.group(1)) >> 22) / 1000, timezone.utc)
    except Exception:
        return None


def _li_page(url):
    """Public post page -> (author, full text). Text from the JSON-LD articleBody, else og/meta description."""
    b = _get(url)
    m = re.search(r'"articleBody"\s*:\s*"((?:[^"\\]|\\.)*)"', b, re.S)
    if m:
        txt = json.loads(f'"{m.group(1)}"')
    else:
        m = re.search(r'<meta (?:name|property)="(?:og:)?description" content="(.*?)"', b, re.S)
        txt = html.unescape(m.group(1)) if m else ""
    a = re.search(r'"author"\s*:\s*\{[^}]*?"name"\s*:\s*"([^"]+)"', b)
    author = a.group(1) if a else re.sub(r"[-_].*", "", url.split("/posts/")[-1]).replace("-", " ").title()
    return author, txt


def linkedin_google(key, queries=None, tbs="qdr:w", log=print, group=None):
    queries = queries or (LI_QUERIES[group % 3::3] if group is not None else LI_QUERIES)
    out, seen, credits = [], set(), 0
    for q in queries:
        try:
            req = urllib.request.Request("https://google.serper.dev/search",
                                         json.dumps({"q": q, "tbs": tbs, "num": 10, "gl": "in"}).encode(),
                                         {"X-API-KEY": key, "Content-Type": "application/json"})
            res = json.load(urllib.request.urlopen(req, timeout=30))
            credits += res.get("credits", 1)
        except Exception as e:
            log(f"[sources] serper failed: {str(e)[:120]}")
            if "403" in str(e) or "401" in str(e) or "credits" in str(e).lower():
                break
            continue
        for r in res.get("organic", []):
            url = r.get("link", "").split("?")[0]
            if "linkedin.com/posts/" not in url or url in seen:
                continue
            seen.add(url)
            posted = li_time(url)
            if not _fresh(posted):
                continue
            try:
                author, txt = _li_page(url)
            except Exception as e:
                txt, author = r.get("snippet", ""), r.get("title", "")[:60]
            if txt and AI.search(txt):
                p = _post("linkedin", author, url, txt, posted, q); p["post_url"] = url
                if not EMAIL.search(txt):
                    p["no_email"] = True                  # -> comment queue (Shyam comments by hand)
                out.append(p)
            time.sleep(1.5)
    log(f"[sources] linkedin via google: {sum(1 for p in out if not p.get('no_email'))} posts with email, "
        f"{sum(1 for p in out if p.get('no_email'))} without (comment queue) ({credits} credits)")
    return out


# ---------------------------------------------------------------- Telegram public channels
def telegram(channels=None, log=print):
    channels = channels or tg_channels()
    out = []
    for ch in channels:
        try:
            b = _get(f"https://t.me/s/{ch}")
        except Exception as e:
            log(f"[sources] telegram {ch}: {str(e)[:80]}"); continue
        for blk in re.split(r'<div class="tgme_widget_message_wrap', b)[1:]:
            m = re.search(r'<div class="tgme_widget_message_text[^"]*"[^>]*>(.*?)</div>', blk, re.S)
            d = re.search(r'<time datetime="([^"]+)"', blk)
            pid = re.search(r'data-post="([^"]+)"', blk)
            if not m:
                continue
            txt = html.unescape(re.sub(r"<br\s*/?>", "\n", m.group(1)))
            txt = re.sub(r"<[^>]+>", "", txt)
            posted = datetime.fromisoformat(d.group(1)) if d else None
            if posted and posted.tzinfo is None:
                posted = posted.replace(tzinfo=timezone.utc)
            if _fresh(posted) and EMAIL.search(txt) and AI.search(txt):
                out.append(_post("telegram", f"Telegram @{ch}", f"https://t.me/{pid.group(1)}" if pid else f"https://t.me/{ch}",
                                 txt, posted, ch))
        time.sleep(1)
    log(f"[sources] telegram: {len(out)} posts with email")
    return out


def _tg_score(ch):
    """(AI posts with email among the last ~20, newest post time) for a public channel; (0, None) if not readable."""
    b = _get(f"https://t.me/s/{ch}")
    msgs = re.findall(r'<div class="tgme_widget_message_text[^"]*"[^>]*>(.*?)</div>', b, re.S)
    dates = [datetime.fromisoformat(d) for d in re.findall(r'<time datetime="([^"]+)"', b)]
    good = sum(1 for m in msgs if EMAIL.search(html.unescape(re.sub("<[^>]+>", " ", m))) and AI.search(m))
    return good, (max(dates) if dates else None), b


def tg_discover(log=print, max_new=25):
    """Find new job channels: follow 'Forwarded from' / t.me links inside the channels we already use, then score each.
    Kept if >= 3 of its last ~20 posts are AI jobs with an email AND it posted in the last 7 days. Re-checked weekly."""
    if not TG_FILE:
        return []
    try:
        state = json.load(open(TG_FILE)) if os.path.exists(TG_FILE) else {}
    except Exception:
        state = {}
    cands = set()
    for ch in tg_channels():
        try:
            b = _get(f"https://t.me/s/{ch}")
        except Exception:
            continue
        for c in re.findall(r'https://t\.me/(?:s/)?([A-Za-z][A-Za-z0-9_]{4,31})(?:[/"?])', b):
            if c.lower() not in {"joinchat", "addstickers", "share", "iv", "proxy", "s"} and c not in TG_SEED:
                cands.add(c)
        time.sleep(1)
    week = (_now() - timedelta(days=7)).isoformat()
    todo = [c for c in sorted(cands) if (state.get(c, {}).get("checked") or "") < week][:max_new]
    added = []
    for c in todo:
        try:
            good, newest, _ = _tg_score(c)
        except Exception:
            good, newest = 0, None
        ok = good >= 3 and newest is not None and _now() - newest.astimezone(timezone.utc) < timedelta(days=7)
        state[c] = {"good": ok, "score": good, "checked": _now().isoformat(timespec="seconds")}
        if ok:
            added.append(c)
        time.sleep(1)
    with open(TG_FILE, "w") as f:
        json.dump(state, f, indent=1, sort_keys=True)
    log(f"[sources] telegram discovery: {len(todo)} channels checked, {len(added)} added {added}; "
        f"{sum(1 for v in state.values() if v.get('good'))} discovered in total")
    return added


# ---------------------------------------------------------------- Google-snippet sources (Instagram / Facebook / Reddit / web)
def snippets_google(key, log=print):
    out, seen = [], set()
    for src, q in SNIPPET_QUERIES:
        try:
            req = urllib.request.Request("https://google.serper.dev/search",
                                         json.dumps({"q": q, "tbs": "qdr:w", "num": 10, "gl": "in"}).encode(),
                                         {"X-API-KEY": key, "Content-Type": "application/json"})
            res = json.load(urllib.request.urlopen(req, timeout=30))
        except Exception as e:
            log(f"[sources] serper ({src}) failed: {str(e)[:100]}"); continue
        for r in res.get("organic", []):
            url = r.get("link", "")
            txt = f"{r.get('title', '')}\n{r.get('snippet', '')}"
            if url in seen or not (EMAIL.search(txt) and AI.search(txt)):
                continue
            seen.add(url)
            out.append(_post(src, r.get("title", "")[:60], url, txt, None, q))
    log(f"[sources] instagram/facebook/reddit/web via google: {len(out)} posts with email")
    return out


# ---------------------------------------------------------------- free remote job boards (worldwide remote -> India OK)
def remote_boards(log=print):
    out = []
    try:
        for j in json.loads(_get("https://remotive.com/api/remote-jobs?search=machine%20learning&limit=60"))["jobs"] + \
                 json.loads(_get("https://remotive.com/api/remote-jobs?search=AI%20engineer&limit=60"))["jobs"]:
            txt = re.sub(r"<[^>]+>", " ", html.unescape(j.get("description", "")))
            posted = datetime.fromisoformat(j["publication_date"]).replace(tzinfo=timezone.utc)
            if _fresh(posted) and EMAIL.search(txt):
                out.append(_post("remotive", j.get("company_name", ""), j.get("url", ""),
                                 f"{j.get('title')} at {j.get('company_name')}\nLocation: {j.get('candidate_required_location')} (remote)\n{txt[:4000]}",
                                 posted, "remotive"))
    except Exception as e:
        log(f"[sources] remotive failed: {str(e)[:100]}")
    try:
        for j in json.loads(_get("https://remoteok.com/api"))[1:]:
            tags = " ".join(j.get("tags", [])) + " " + j.get("position", "")
            txt = re.sub(r"<[^>]+>", " ", html.unescape(j.get("description", "")))
            posted = datetime.fromtimestamp(int(j.get("epoch", 0)), timezone.utc) if j.get("epoch") else None
            if AI.search(tags) and _fresh(posted) and EMAIL.search(txt + " " + j.get("apply_url", "")):
                out.append(_post("remoteok", j.get("company", ""), j.get("url", ""),
                                 f"{j.get('position')} at {j.get('company')}\nLocation: {j.get('location') or 'Remote'} (remote)\n{txt[:4000]}",
                                 posted, "remoteok"))
    except Exception as e:
        log(f"[sources] remoteok failed: {str(e)[:100]}")
    try:
        x = _get("https://weworkremotely.com/categories/remote-programming-jobs.rss")
        for it in re.findall(r"<item>(.*?)</item>", x, re.S):
            g = lambda t: html.unescape((re.search(f"<{t}>(.*?)</{t}>", it, re.S) or [None, ""])[1]).replace("<![CDATA[", "").replace("]]>", "")
            txt = re.sub(r"<[^>]+>", " ", g("description"))
            try:
                from email.utils import parsedate_to_datetime
                posted = parsedate_to_datetime(g("pubDate"))
            except Exception:
                posted = None
            if _fresh(posted) and EMAIL.search(txt) and AI.search(g("title") + txt):
                out.append(_post("weworkremotely", g("title")[:60], g("link"),
                                 f"{g('title')}\nLocation: {g('region') or 'Remote'} (remote)\n{txt[:4000]}", posted, "wwr"))
    except Exception as e:
        log(f"[sources] weworkremotely failed: {str(e)[:100]}")
    log(f"[sources] remote boards (Remotive/RemoteOK/WWR): {len(out)} posts with email")
    return out


# ---------------------------------------------------------------- Indeed India: fresh jobs whose description has an HR email
IND_TERMS = ["AI Engineer", "Generative AI", "LLM engineer", "machine learning engineer", "data scientist", "agentic AI", "AI developer", "MLOps"]
JUNK_MAIL = re.compile(r"accommodat|accessib|support|privacy|noreply|no-reply|donotreply|example\.|\.(png|jpe?g|gif)$|legal|compliance|ethics|security@", re.I)


def indeed_emails(log=print, hours=48):
    try:
        from jobspy import scrape_jobs
    except Exception:
        log("[sources] indeed: python-jobspy not installed"); return []
    out, seen = [], set()
    for term in IND_TERMS:
        for loc, remote in (("Pune, Maharashtra", False), ("India", True)):
            try:
                df = scrape_jobs(site_name=["indeed"], search_term=term, location=loc, results_wanted=30, hours_old=hours,
                                 is_remote=remote, country_indeed="India", description_format="markdown")
            except Exception as e:
                log(f"[sources] indeed '{term}' failed: {str(e)[:80]}"); time.sleep(5); continue
            for r in df.to_dict("records"):
                u = r.get("job_url")
                jd = str(r.get("description") or "")
                if u in seen or not AI.search(str(r.get("title") or "")):
                    continue
                seen.add(u)
                mails = [m.rstrip(".") for m in EMAIL.findall(jd) if not JUNK_MAIL.search(m)]
                if not mails:
                    continue
                try:
                    posted = datetime.fromisoformat(str(r.get("date_posted"))).replace(tzinfo=timezone.utc)
                except Exception:
                    posted = None
                out.append(_post("indeed", str(r.get("company") or ""), str(r.get("job_url_direct") or u),
                                 f"{r.get('title')} at {r.get('company')}\nLocation: {r.get('location')}{' (remote)' if r.get('is_remote') else ''}\nApply by email: {', '.join(dict.fromkeys(mails))}\n{jd[:5000]}",
                                 posted, term))
            time.sleep(2)
    log(f"[sources] indeed (fresh jobs with HR email in JD): {len(out)} posts")
    return out


# ---------------------------------------------------------------- Hacker News "Who is hiring?"
def hn(log=print):
    out = []
    try:
        s = json.loads(_get("https://hn.algolia.com/api/v1/search_by_date?tags=story,author_whoishiring&hitsPerPage=3"))
        story = next(h for h in s["hits"] if "who is hiring" in h["title"].lower())
        since = int((_now() - MAX_AGE).timestamp())
        c = json.loads(_get(f"https://hn.algolia.com/api/v1/search_by_date?tags=comment,story_{story['objectID']}"
                            f"&numericFilters=created_at_i>{since}&hitsPerPage=500"))
        for h in c["hits"]:
            txt = html.unescape(re.sub(r"<p>", "\n\n", h.get("comment_text") or ""))
            txt = re.sub(r"<[^>]+>", "", txt).replace(" [at] ", "@").replace(" [dot] ", ".")
            if not (EMAIL.search(txt) and AI.search(txt)):
                continue
            if not re.search(r"\b(remote|worldwide|anywhere|india|pune|global)\b", txt, re.I):
                continue
            posted = datetime.fromtimestamp(h["created_at_i"], timezone.utc)
            out.append(_post("hn", f"HN {h.get('author', '')}", f"https://news.ycombinator.com/item?id={h['objectID']}",
                             txt, posted, story["title"]))
    except Exception as e:
        log(f"[sources] hn failed: {str(e)[:120]}")
    log(f"[sources] hacker news: {len(out)} posts with email")
    return out


def all_sources(serper_key=None, linkedin=True, discover=False, log=print, group=None, indeed=True):
    """linkedin=True also runs the Google (Serper credit) searches: LinkedIn posts + Instagram/Facebook/Reddit/web snippets."""
    if discover:
        try:
            tg_discover(log=log)
        except Exception as e:
            log(f"[sources] telegram discovery failed: {str(e)[:100]}")
    posts = []
    for fn in (lambda: telegram(log=log), lambda: hn(log=log), lambda: remote_boards(log=log),
               lambda: indeed_emails(log=log) if indeed else []):
        try:
            posts += fn()
        except Exception as e:
            log(f"[sources] source crashed: {str(e)[:120]}")
    if linkedin and serper_key:
        for fn in (lambda: linkedin_google(serper_key, log=log, group=group), lambda: snippets_google(serper_key, log=log)):
            try:
                posts += fn()
            except Exception as e:
                log(f"[sources] source crashed: {str(e)[:120]}")
    return posts


if __name__ == "__main__":
    import sys
    k = os.environ.get("SERPER_API_KEY")
    p = all_sources(k, linkedin="--no-linkedin" not in sys.argv, discover="--discover" in sys.argv)
    for x in p[:8]:
        print(x["source"], x["posted_at"][:16], x["author"][:30], "|", x["text"][:100].replace("\n", " "))
    print(len(p), "posts")
