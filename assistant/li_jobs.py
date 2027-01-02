#!/usr/bin/env python3
"""LinkedIn hiring posts -> tailored email + resume, fully automatic, tracked in Mission Control.

  python3 li_jobs.py daily                 # 08:40 job: scrape last 24 h, then tick
  python3 li_jobs.py tick                  # every 15 min: classify new posts, send a few, track replies/bounces/opens
  python3 li_jobs.py scrape --range past-month [--scrolls 15]
  python3 li_jobs.py import FILE.jsonl     # load posts printed by li_posts.js
  python3 li_jobs.py classify [--limit N]
  python3 li_jobs.py send [--max N] [--dry-run] [--force-window]
  python3 li_jobs.py track
  python3 li_jobs.py stats

Pipeline per post: li_posts.js finds posts that contain an email -> LLM decides if it is a genuine AI/ML hiring
post that fits (role, experience, location, no fee/scam) and writes a short email from TRUE profile facts only
-> sender mails it from Gmail with the best-matching resume attached (daily cap, office hours, random gaps,
one mail per address ever) -> tracker reads replies / bounces from the mail items already in the DB and opens
from the pixel endpoint (TRACK_BASE in .env, optional).
"""
import argparse, hashlib, json, os, random, re, smtplib, ssl, subprocess, sys, time, urllib.parse, urllib.request
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from email.utils import make_msgid, formataddr
from pathlib import Path

import threading
from concurrent.futures import ThreadPoolExecutor, as_completed

import common
from common import db, env, log, norm, now

# parallel LLM workers: rate limits are per model, so each worker leans on a different model first
WORKER_MODELS = [m.strip() for m in env("LIJ_WORKERS", "groq:openai/gpt-oss-120b,gemini:gemini-3.8-flash,groq:qwen/qwen3.8-27b").split(",") if m.strip()]
_tl = threading.local()


def llm_json(prompt, system="", temperature=0.2, max_tokens=4500):
    pref = getattr(_tl, "model", None)
    if pref:
        prov, _, model = pref.partition(":")
        for attempt in range(2):
            try:
                txt = common._li._call(prov, model, prompt + "\n\nReturn ONLY valid JSON, no prose, no code fences.",
                                       system, temperature, max_tokens, True) or ""
                txt = re.sub(r"<think>.*?</think>", "", txt, flags=re.S)
                m = re.search(r"[\[{].*[\]}]", txt, re.S)
                if m:
                    return json.loads(m.group(0))
                break
            except Exception as e:
                if "429" in str(e) and attempt == 0:
                    time.sleep(20); continue
                break
    return common.llm_json(prompt, system, temperature=temperature, max_tokens=max_tokens)   # fallback chain

ROOT = Path(__file__).resolve().parent
RESUMES = ROOT.parent / "DELIVERABLES" / "send"
IST = timezone(timedelta(hours=5, minutes=30))

DAILY_CAP = int(env("LIJ_DAILY_CAP", "60"))          # mails per IST day
PER_TICK = int(env("LIJ_PER_TICK", "3"))             # mails per 15-min tick
WINDOW = (9, 21)                                     # send only 09:00-20:59 IST
MAX_AGE_DAYS = int(env("LIJ_MAX_AGE_DAYS", "20"))    # ignore posts older than this
CLOUD = env("LIJ_CLOUD") == "1"                       # running in GitHub Actions: the ONLY sender
SENDER = "cloud" if CLOUD else env("LIJ_SENDER", "mac")  # Mac with LIJ_SENDER=cloud only scrapes + syncs, never mails
SUPPRESS = Path(env("LIJ_SUPPRESS") or (Path(__file__).resolve().parent / "data" / "li_suppress.txt"))
GH_REPO = env("LIJ_GH_REPO", "Shyam7219/job-runner")
STATE_BRANCH = "outreach-state"
if CLOUD:
    PER_TICK_GAP = (15, 35)
else:
    PER_TICK_GAP = (60, 150)
TRACK_BASE = env("TRACK_BASE", "").rstrip("/")       # open-tracking endpoint (Apps Script web app); empty = off

from me import RESUME_CHOICES, NAME, FIRST, PHONE, LINKEDIN, EMAIL, PROFILE, SUBJECT_TAIL, DETAILS   # personal: private

SYSTEM = """You screen LinkedIn hiring posts for one job seeker and, when a post fits, write the application email.
Be strict and honest. Never invent experience, skills, numbers or companies that are not in the profile.
Return ONLY valid JSON."""

PROMPT = """CANDIDATE PROFILE
{profile}

LINKEDIN POST (posted ~{age} ago by {author}{headline})
---
{text}
---

Decide and return JSON with these keys:
"genuine_hiring": true only if this post advertises a real open job and asks candidates to send a resume/CV by email.
   false for: job seekers, course/training/bootcamp/internship-for-fee, "service charges"/registration fee/payment of any kind,
   MLM, mass resume databases, generic "DM me", posts with no clear role.
"company": hiring company ("" if not stated; recruitment agency name if only that is known)
"role": the single best-matching job title from the post for this candidate
"ai_role": true only if that role is AI / ML / GenAI / LLM / Agentic AI / NLP / Data Scientist / MLOps / Computer Vision.
   false for TRAINER / teaching / faculty / instructor / mentor-for-students roles (delivering training, lesson plans),
   and false for plain backend, frontend, full-stack without AI, Java, data analyst, BI, QA, DevOps, SAP, sales, etc.
"experience": required experience as written ("" if not stated)
"experience_fit": true if the MINIMUM asked is 5 years or less and the role is not fresher/intern-only (e.g. 2-5, 3-6, 4+, 5+, 3-8,
   not stated -> true; 0-2, fresher, 6+, 7+, 8-12 -> false)
"location": as written ("" if not stated)
"work_mode": "remote" | "hybrid" | "onsite" | "unknown"
"location_fit": true ONLY if the post explicitly says the job can be done from Pune (Pune office, or a location list that
   includes Pune, or "PAN India" / anywhere in India) OR it is remote / work-from-home that a person living in India can do - this INCLUDES foreign companies
   hiring remote worldwide / anywhere / global / APAC / contractors from India. false if: location not stated; only other
   Indian cities on-site/hybrid (Bangalore, Hyderabad, Mumbai, Delhi, Chennai...); on-site/hybrid abroad; or remote
   restricted to US/EU/UK/Canada residents, US work authorization, US time-zone residency, citizenship or visa.
"apply_email": the email address the post says to send resumes to (exactly as in the post, normalised to plain a@b.c form),
   "" if none. If several, pick the one for this role/region.
"subject_rule": the exact subject format the post demands ("" if none)
"asked_details": list of details the post asks to include (e.g. "current CTC", "notice period", "total experience")
"greeting_name": first name of the person to address if the post is by an individual recruiter/manager, else ""
"resume": one of {resume_keys}: genai = general AI/GenAI engineer; llm_rag = LLM/RAG/fine-tuning heavy; agentic = agents/
   agentic AI; ml = classic ML engineer; mlops = MLOps/LLMOps/ML platform; ds = data scientist; nlp_docai = NLP/document AI/OCR;
   senior = Senior/Lead AI engineer titles; fullstack = full-stack AI engineer.
"decision": "send" only if genuine_hiring AND ai_role AND experience_fit AND location_fit AND apply_email; else "skip".
"reason": one short line why.
If decision is "send", ALSO return:
"subject": follow subject_rule exactly if given (fill in role/name/experience); else
   "Application for <role> - {subject_tail}"
"body": plain-text email, 110-170 words, warm and professional, simple English. Structure:
   greeting ("Hi <greeting_name>," or "Hello,"); one line saying he saw their LinkedIn post for <role>{company_hint};
   2-3 short "- " bullet lines matching the post's requirements with TRUE profile facts only (skip a requirement rather than
   claim it); one line: resume attached and he is available to talk this week; then a details block with exactly the
   asked_details among: {details} - if nothing asked, include only experience,
   notice period and location; sign-off "Best regards," then on separate lines: {name}, {phone}, {linkedin}.
   Put ONE blank line between: greeting, intro line, bullets, closing line, details block, sign-off. The details block
   ALWAYS includes "Notice period: Immediate joiner".
   No emojis, no markdown, no placeholders like [Company], no "I hope this email finds you well"."""

FEE = re.compile(r"(service charges?|registration (fee|charges?)|processing fee|pay(ment)? (of|for) (the )?(training|registration)|"
                 r"security deposit|fees? applicable)", re.I)
US_ONLY = re.compile(r"\b(W-?2|C2C|corp(oration)? to corp|H-?1B|STEM OPT|OPT|green card|GC holders?|USC|US citizens?|"
                     r"\w+ locals? only|EAD|1099)\b")
ABROAD = re.compile(r"(,\s*(AL|AZ|CA|CO|CT|DE|FL|GA|IL|IN|KS|KY|MA|MD|MI|MN|MO|NC|NJ|NV|NY|OH|OK|OR|PA|SC|TN|TX|UT|VA|WA|WI)\b|"
                    r"\b(USA|US|U\.S\.|United States|Canada|UK|United Kingdom|London|Dubai|UAE|Singapore|Germany|Australia|Europe)\b)")
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")

SCHEMA = """
CREATE TABLE IF NOT EXISTS li_posts (
  id TEXT PRIMARY KEY,               -- sha1 of normalised post text
  author TEXT, author_url TEXT, headline TEXT, age TEXT, posted_est TEXT,
  text TEXT, query TEXT, scraped_at TEXT,
  status TEXT DEFAULT 'new',         -- new | skip | old | queued | sending | sent | failed | dup
  reason TEXT, company TEXT, role TEXT, location TEXT, work_mode TEXT, experience TEXT,
  email TEXT, resume TEXT, subject TEXT, body TEXT, classified_at TEXT,
  sent_at TEXT, msg_id TEXT, token TEXT, error TEXT,
  opened_at TEXT, opens INTEGER DEFAULT 0, replied_at TEXT, reply_item TEXT, bounced_at TEXT, application_id INTEGER
);
CREATE INDEX IF NOT EXISTS li_posts_status ON li_posts(status);
CREATE INDEX IF NOT EXISTS li_posts_email ON li_posts(email);
CREATE TABLE IF NOT EXISTS li_runs (id INTEGER PRIMARY KEY, ts TEXT, kind TEXT, range TEXT, cards INTEGER, found INTEGER,
                                    new INTEGER, status TEXT, note TEXT);
"""


def con_():
    con = db()
    con.executescript(SCHEMA)
    have = {r[1] for r in con.execute("PRAGMA table_info(li_posts)")}
    for c in ("post_url", "comment", "dm", "site_url", "site_email", "site_at"):   # comment queue (27 Dec) + company-site email (2 Jan 2027)
        if c not in have:
            con.execute(f"ALTER TABLE li_posts ADD COLUMN {c} TEXT")
    return con


def ist_now():
    return datetime.now(IST)


def age_to_dt(age, ref):
    """'45m' '5h' '3d' '2w' '1mo' -> estimated post time (UTC) from scrape time `ref`."""
    m = re.match(r"^(\d+)\s*(mo|yr|s|m|h|d|w)$", (age or "").strip())
    if not m:
        return None
    n, u = int(m.group(1)), m.group(2)
    delta = {"s": timedelta(seconds=n), "m": timedelta(minutes=n), "h": timedelta(hours=n), "d": timedelta(days=n),
             "w": timedelta(weeks=n), "mo": timedelta(days=30 * n), "yr": timedelta(days=365 * n)}[u]
    return ref - delta


def post_id(text):
    t = re.sub(r"\W+", " ", (text or "").lower()).strip()[:400]
    return hashlib.sha1(t.encode()).hexdigest()[:16]


# ---------------------------------------------------------------- scrape / import
def import_lines(lines, con, kind="import", rng=""):
    new = cards = found = 0
    status, note = "ok", ""
    for line in lines:
        try:
            o = json.loads(line)
        except Exception:
            continue
        if o.get("type") == "status":
            if o.get("status") not in ("ok",):
                status, note = o.get("status", ""), o.get("reason", "")
            cards, found = o.get("cards", cards), o.get("found", found)
            continue
        if o.get("type") != "post":
            continue
        ref = datetime.fromisoformat(o["scraped_at"].replace("Z", "+00:00"))
        pdt = datetime.fromisoformat(o["posted_at"]) if o.get("posted_at") else age_to_dt(o.get("age"), ref)
        st = "new"
        if pdt and ref - pdt > timedelta(days=MAX_AGE_DAYS):
            st = "old"
        pid = post_id(o.get("text"))
        cur = con.execute(
            "INSERT OR IGNORE INTO li_posts(id,author,author_url,headline,age,posted_est,text,query,scraped_at,status,reason,post_url) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (pid, o.get("author", ""), o.get("author_url", ""), o.get("headline", ""), o.get("age", ""),
             pdt.isoformat(timespec="seconds") if pdt else "", o.get("text", ""), o.get("query", ""),
             o["scraped_at"], st, f"older than {MAX_AGE_DAYS} days" if st == "old" else "", o.get("post_url", "")))
        new += cur.rowcount
    con.execute("INSERT INTO li_runs(ts,kind,range,cards,found,new,status,note) VALUES(?,?,?,?,?,?,?,?)",
                (now(), kind, rng, cards, found, new, status, note))
    con.commit()
    return new


def scrape(rng="past-24h", scrolls=8, force=False):
    cmd = ["node", str(ROOT / "li_posts.js"), "--range", rng, "--scrolls", str(scrolls)] + (["--force"] if force else [])
    log("li_jobs: scraping LinkedIn posts", rng)
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=3600, cwd=ROOT)
    for attempt in range(3):        # offline, or LinkedIn profile busy (messages reader): wait and retry
        busy = p.returncode == 5 or "ProcessSingleton" in p.stderr or "profile in use" in p.stderr
        offline = "ERR_INTERNET" in p.stderr or "ERR_NAME_NOT_RESOLVED" in p.stderr
        if p.returncode in (0, 2, 4) or not (busy or offline):
            break
        log(f"li_jobs: {'profile busy' if busy else 'offline'}, retrying scrape in 4 min"); time.sleep(240)
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=3600, cwd=ROOT)
    sys.stderr.write(p.stderr[-3000:])
    with con_() as con:
        new = import_lines(p.stdout.splitlines(), con, kind="scrape", rng=rng)
    log(f"li_jobs: scrape exit {p.returncode}, {new} new post(s)")
    return new


# ---------------------------------------------------------------- classify + compose
def clean_email(e):
    e = (e or "").strip().strip(".,;:()[]<>").lower()
    e = re.sub(r"\s*(\[at\]|\(at\))\s*", "@", e)
    e = re.sub(r"\s*(\[dot\]|\(dot\))\s*", ".", e)
    return e if EMAIL_RE.fullmatch(e) else ""


def min_years(exp):
    """Smallest year count asked for in the experience text ('5+ Years', '5-12', 'Minimum of 5-7'), else None."""
    m = re.search(r"(\d+(?:\.\d+)?)\s*(?:\+|-|–|to|yrs|years|year)", exp or "", re.I)
    return float(m.group(1)) if m else None


COMMENT_PROMPT = """CANDIDATE PROFILE
{profile}

LINKEDIN HIRING POST (posted ~{age} ago by {author}{headline}). It has NO email address, so the candidate will COMMENT on it by hand.
<<<
{text}
>>>

Decide if it is worth commenting: a genuine hiring post (not a job seeker, not a course/training/paid service, not a recruiter
asking for agencies) for an AI / ML / GenAI / LLM / Data Science role, located in Pune or remote within India (PAN-India remote OK),
asking a minimum of 5 years or less.
If yes, write:
- comment: ONE public comment, 1-3 short lines, specific to this post's role/stack (use the post's own words), that says he is
  interested, his strongest matching proof in a few words, "Pune, immediate joiner", and ends with "Email: {email}". No phone
  number, no hashtags, no emojis, nothing he did not do.
- dm: a short LinkedIn DM (3-5 lines) to the poster: greeting with their first name, the role, 2 matching proofs from the profile,
  immediate joiner, ask for the next step, mention his email {email}. Sign "{first}".
JSON: {{"worth": true/false, "reason": "", "company": "", "role": "", "location": "", "work_mode": "remote|hybrid|onsite|unknown",
"experience": "", "comment": "", "dm": ""}}"""


def comment_one(row):
    """Post without an email -> worth a hand comment? returns a classify-style dict with decision comment|skip."""
    text = row["text"] or ""
    if FEE.search(text) or US_ONLY.search(text):
        return {"decision": "skip", "reason": "fees / US staffing post"}
    r = llm_json(COMMENT_PROMPT.format(profile=PROFILE, age=row["age"] or "?", author=row["author"] or "?",
                                       headline=f" ({row['headline']})" if row["headline"] else "", text=text[:6000],
                                       email=env("GMAIL_USER") or EMAIL, first=FIRST),
                 "You screen LinkedIn hiring posts for one job seeker. Return only JSON.", temperature=0.3, max_tokens=1500)
    loc = r.get("location") or ""
    ok = bool(r.get("worth")) and bool((r.get("comment") or "").strip())
    if ok and not (re.search(r"pune|remote|work from home|wfh|pan[ -]?india|anywhere in india", loc + " " + (r.get("work_mode") or ""), re.I)):
        ok, r["reason"] = False, f"not Pune / remote: {loc or 'not stated'}"
    if ok and (mn := min_years(r.get("experience"))) is not None and mn > 5:
        ok, r["reason"] = False, f"needs {mn:g}+ years"
    if ok and re.search(r"\+?91[\s-]?\d{5}|\d{10}", r.get("comment") or ""):
        r["comment"] = re.sub(r"\+?91[\s-]?\d{5}\s?\d{5}|\b\d{10}\b", "", r["comment"])       # never a phone number in public
    r["decision"] = "comment" if ok else "skip"
    r["apply_email"] = ""
    return r


# target roles only (memory: never plain backend/Python dev): these titles skip unless they also name core AI/ML work
OFF_ROLE = re.compile(r"\.net|java\b|php|animator|animation|designer|artist|video|content writer|sales|marketing|bde|business development|"
                      r"support engineer|tester|\bqa\b|quality|devops|sre\b|frontend|front-end|android|ios|flutter|react|angular|"
                      r"salesforce|sap\b|servicenow|data entry|annotat|tutor|trainer|teacher|faculty|intern\b|backend|back-end", re.I)
CORE_AI = re.compile(r"\b(ml|machine learning|llm|genai|gen ai|generative|agentic|agent|nlp|data scientist|rag|deep learning|computer vision|mlops)\b", re.I)


def classify_one(con, row, exp_override=False):
    text = row["text"] or ""
    flat0 = re.sub(r"\s*(\[at\]|\(at\))\s*", "@", text, flags=re.I)
    if not EMAIL_RE.search(re.sub(r"\s*(\[dot\]|\(dot\))\s*", ".", flat0, flags=re.I)):
        return comment_one(row)
    if FEE.search(text):
        return {"decision": "skip", "reason": "mentions fees / service charges (likely paid placement)"}
    if US_ONLY.search(text):
        return {"decision": "skip", "reason": "US staffing post (W2/C2C/visa/locals)"}
    r = llm_json(PROMPT.format(profile=PROFILE, age=row["age"] or "?", author=row["author"] or "?",
                               headline=f" ({row['headline']})" if row["headline"] else "", text=text[:6000],
                               resume_keys=", ".join(RESUME_CHOICES), phone=PHONE, linkedin=LINKEDIN,
                               name=NAME, subject_tail=SUBJECT_TAIL, details=DETAILS,
                               company_hint=" (name the company if known)")
                 + ("\n\nIMPORTANT: experience_fit is TRUE for this post (its minimum is 5 years or less; 5+ / 5-8 / 5-12 all count "
                    "as fit for a 4-year candidate). Decide only on the other criteria, and write the email if they pass."
                    if exp_override else ""),
                 SYSTEM, temperature=0.2, max_tokens=4500)
    # hard rule (user): a minimum of 5 years or less is a fit. The LLM often skips "5+" roles anyway -> re-ask once.
    if (not exp_override and r.get("decision") != "send" and r.get("experience_fit") is False
            and r.get("genuine_hiring") is not False and r.get("ai_role") is not False and r.get("location_fit") is not False
            and (mn := min_years(r.get("experience"))) is not None and mn <= 5):
        return classify_one(con, row, exp_override=True)
    # the model sometimes writes "candidate meets it" and still says skip (Nearskill, 2 Jan 2027): trust its own checks
    flags = ("genuine_hiring", "ai_role", "experience_fit", "location_fit")
    if r.get("decision") != "send" and all(r.get(f) is True for f in flags) and clean_email(r.get("apply_email")) \
            and r.get("subject") and len(r.get("body") or "") >= 200:
        r["decision"], r["reason"] = "send", "all checks pass (model said skip by mistake)"
    email = clean_email(r.get("apply_email"))
    # the address must really be in the post (no LLM-invented addresses)
    flat = re.sub(r"\s*(\[at\]|\(at\))\s*", "@", text, flags=re.I)
    flat = re.sub(r"\s*(\[dot\]|\(dot\))\s*", ".", flat, flags=re.I).lower()
    if email and email not in flat:
        r["decision"], r["reason"] = "skip", f"email {email} not found in post text"
    r["apply_email"] = email
    loc = r.get("location") or ""
    if r.get("decision") == "send" and ABROAD.search(loc) and not re.search(r"india|pune|worldwide|anywhere|global|apac|asia", loc, re.I):
        r["decision"], r["reason"] = "skip", f"location outside India: {loc}"
    # hard rule (user, 20 Dec 2026): ONLY Pune or remote - location must say so explicitly
    if r.get("decision") == "send" and not (re.search(r"pune|remote|work from home|wfh|pan[ -]?india|all india|anywhere in india|any location in india", loc, re.I)
                                            or (r.get("work_mode") == "remote" and (not ABROAD.search(loc) or re.search(r"india|worldwide|anywhere|global|apac|asia", loc, re.I)))):
        r["decision"], r["reason"] = "skip", f"not Pune / remote: {loc or 'location not stated'}"
    role = r.get("role") or ""
    if r.get("decision") == "send" and OFF_ROLE.search(role) and not CORE_AI.search(role):
        r["decision"], r["reason"] = "skip", f"not an AI engineer role: {role}"
    if r.get("decision") == "send":
        body = r.get("body") or ""
        if not r.get("subject") or len(body) < 200 or re.search(r"\[[A-Za-z ]+\]|<[a-z ]+>", body):
            r["decision"], r["reason"] = "skip", "email draft failed checks (empty/placeholder)"
        if r.get("resume") not in RESUME_CHOICES:
            r["resume"] = "genai"
    return r


FREE_MAIL = re.compile(r"@(gmail|yahoo|outlook|hotmail|proton|protonmail|rediffmail|icloud|live|aol|zoho|yandex)\.", re.I)


def company_key(company, email):
    c = re.sub(r"\b(pvt|private|ltd|limited|llp|llc|inc|technologies|technology|solutions|software|systems|services|group|india|world|consulting)\b",
               "", (company or "").lower())
    c = re.sub(r"[^a-z0-9]", "", c)
    if c:
        return c
    return "" if not email or FREE_MAIL.search(email) else email.split("@")[-1].lower()


def same_company_sent(con, row):
    key = company_key(row["company"], row["email"])
    if not key:
        return ""
    since = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()
    dom = "" if FREE_MAIL.search(row["email"] or "") else (row["email"] or "").split("@")[-1].lower()
    for r in con.execute("SELECT company, email FROM li_posts WHERE status='sent' AND sent_at>=? AND id<>?", (since, row["id"])):
        if company_key(r["company"], r["email"]) == key or (dom and (r["email"] or "").lower().endswith("@" + dom)):
            return r["email"]
    return ""


def classify(limit=45):
    with con_() as con:
        rows = con.execute("SELECT * FROM li_posts WHERE status='new' ORDER BY COALESCE(NULLIF(posted_est,''),scraped_at) DESC "
                           "LIMIT ?", (limit,)).fetchall()
    if not rows:
        return 0

    budget = float(env("LIJ_CLASSIFY_BUDGET") or (420 if CLOUD else 0))   # cloud: save Actions minutes, rest waits for next run
    deadline = time.time() + budget if budget else None

    def work(i, row):
        if deadline and time.time() > deadline:
            return row, None, TimeoutError("time budget used: next run")
        _tl.model = WORKER_MODELS[i % len(WORKER_MODELS)]
        try:
            return row, classify_one(None, row), None
        except Exception as e:
            return row, None, e

    done = 0
    with ThreadPoolExecutor(len(WORKER_MODELS)) as ex, con_() as con:
        futs = [ex.submit(work, i, row) for i, row in enumerate(rows)]
        for f in as_completed(futs):
            row, r, e = f.result()
            if e is not None:
                if not isinstance(e, TimeoutError): log("li_jobs: classify failed", row["id"], str(e)[:120])
                if isinstance(e, TimeoutError) or re.search(r"Errno 8|nodename|urlopen error|timed out|Network is unreachable|ConnectionReset", str(e)):
                    continue                     # offline: not the post's fault, retry next tick without a strike
                fails = int((re.match(r"classify_fail:(\d+)", row["error"] or "") or [0, 0])[1]) + 1
                con.execute("UPDATE li_posts SET error=?, status=? WHERE id=?",
                            (f"classify_fail:{fails}", "failed" if fails >= 3 else "new", row["id"]))
                con.commit()
                continue
            st = {"send": "queued", "comment": "comment"}.get(r.get("decision"), "skip")
            email = r.get("apply_email", "")
            if st == "queued":
                prev = con.execute("SELECT id FROM li_posts WHERE email=? AND id<>? AND status IN ('queued','sending','sent')",
                                   (email, row["id"])).fetchone()
                if prev:
                    st, r["reason"] = "dup", f"already queued/sent to {email}"
            con.execute("UPDATE li_posts SET status=?, reason=?, company=?, role=?, location=?, work_mode=?, experience=?, "
                        "email=?, resume=?, subject=?, body=?, classified_at=?, comment=?, dm=? WHERE id=?",
                        (st, (r.get("reason") or "")[:300], r.get("company", ""), r.get("role", ""), r.get("location", ""),
                         r.get("work_mode", ""), r.get("experience", ""), email, r.get("resume", ""),
                         r.get("subject", ""), r.get("body", ""), now(), r.get("comment", ""), r.get("dm", ""), row["id"]))
            con.commit()
            done += 1
    log(f"li_jobs: classified {done}/{len(rows)} with {len(WORKER_MODELS)} parallel workers")
    return done


# ---------------------------------------------------------------- send
def suppress(addr, why=""):
    f = SUPPRESS
    have = f.read_text().lower().split() if f.exists() else []
    if addr and addr.lower() not in have:
        with f.open("a") as fh:
            fh.write(f"{addr.lower()}\n")
        log(f"li_jobs: suppressed {addr} ({why})")


def suppressed(con):
    s = set()
    f = SUPPRESS                              # one address or @domain per line: never mail these
    if f.exists():
        s |= {l.strip().lower() for l in f.read_text().splitlines() if l.strip() and not l.startswith("#")}
    return s


def build_message(row, token):
    msg = EmailMessage()
    msg["From"] = formataddr((NAME, env("GMAIL_USER")))
    msg["To"] = row["email"]
    msg["Subject"] = row["subject"]
    msg["Message-ID"] = make_msgid(domain="gmail.com")
    body = row["body"].strip() + "\n"
    msg.set_content(body)
    html = "<div style=\"font-family:Arial,sans-serif;font-size:14px;line-height:1.5\">" + \
        "".join(f"<p style=\"margin:0 0 10px\">{esc(p).replace(chr(10), '<br>')}</p>" for p in body.split("\n\n")) + "</div>"
    if TRACK_BASE:
        html += f'<img src="{TRACK_BASE}?t={token}" width="1" height="1" alt="" style="border:0;width:1px;height:1px">'
    msg.add_alternative(html, subtype="html")
    pdf = RESUMES / RESUME_CHOICES.get(row["resume"], RESUME_CHOICES["genai"])
    msg.add_attachment(pdf.read_bytes(), maintype="application", subtype="pdf", filename=pdf.name)
    return msg


def esc(s):
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def sent_today(con):
    start = ist_now().replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc).isoformat()
    return con.execute("SELECT COUNT(*) FROM li_posts WHERE sent_at>=?", (start,)).fetchone()[0]


def send(max_n=PER_TICK, dry=False, force_window=False):
    if SENDER == "cloud" and not CLOUD:
        return 0                                  # the cloud run is the only sender (no double mails)
    h = ist_now().hour
    if not force_window and not (WINDOW[0] <= h < WINDOW[1]):
        log("li_jobs: outside send window"); return 0
    user, pw = env("GMAIL_USER"), env("GMAIL_APP_PASSWORD")
    if not (user and pw):
        log("li_jobs: GMAIL_USER / GMAIL_APP_PASSWORD missing"); return 0
    with con_() as con:
        left = DAILY_CAP - sent_today(con)
        if left <= 0:
            log("li_jobs: daily cap reached"); return 0
        rows = con.execute("SELECT * FROM li_posts WHERE status='queued' ORDER BY COALESCE(NULLIF(posted_est,''),scraped_at) DESC "
                           "LIMIT ?", (min(max_n, left),)).fetchall()
        if not rows:
            return 0
        sup = suppressed(con)
        n = 0
        smtp = None
        for i, row in enumerate(rows):
            email = row["email"]
            if email in sup or "@" + email.split("@")[-1] in sup:
                con.execute("UPDATE li_posts SET status='skip', reason='suppressed' WHERE id=?", (row["id"],)); continue
            if con.execute("SELECT 1 FROM li_posts WHERE email=? AND status='sent'", (email,)).fetchone():
                con.execute("UPDATE li_posts SET status='dup', reason='address already mailed' WHERE id=?", (row["id"],)); continue
            prev = same_company_sent(con, row)
            if prev:          # one mail per company per 30 days (Kansoft got 3 recruiters for 1 role, 1 Jan 2027)
                con.execute("UPDATE li_posts SET status='dup', reason=? WHERE id=?", (f"company already mailed ({prev})", row["id"])); continue
            token = hashlib.sha1((row["id"] + email).encode()).hexdigest()[:12]
            try:
                msg = build_message(row, token)
            except Exception as e:                 # e.g. resume PDF missing: fail this row only
                con.execute("UPDATE li_posts SET status='failed', error=? WHERE id=?", (f"build: {e}"[:200], row["id"])); con.commit()
                alert("build_fail", f"Could not build the email for {row['company']}: {e}"); continue
            if dry:
                log(f"DRY  -> {email} | {row['subject']} | {RESUME_CHOICES[row['resume']]}"); n += 1; continue
            try:
                if smtp is None:
                    smtp = smtplib.SMTP_SSL("smtp.gmail.com", 465, context=ssl.create_default_context(), timeout=60)
                    smtp.login(user, pw)
                con.execute("UPDATE li_posts SET status='sending' WHERE id=?", (row["id"],)); con.commit()
                smtp.send_message(msg)
                ts = now()
                con.execute("UPDATE li_posts SET status='sent', sent_at=?, msg_id=?, token=?, error='' WHERE id=?",
                            (ts, msg["Message-ID"], token, row["id"]))
                con.commit()                      # marked sent BEFORE anything else can fail -> never re-sent
                n += 1
                log(f"li_jobs: SENT -> {email} ({row['company']} / {row['role']})")
                try:
                    aid = record_application(con, row, ts)
                    con.execute("UPDATE li_posts SET application_id=? WHERE id=?", (aid, row["id"]))
                except Exception as e:
                    log("li_jobs: application record failed", str(e)[:120])
            except smtplib.SMTPRecipientsRefused as e:
                con.execute("UPDATE li_posts SET status='failed', error=? WHERE id=?", (str(e)[:200], row["id"]))
            except Exception as e:
                con.execute("UPDATE li_posts SET status='queued', error=? WHERE id=?", (str(e)[:200], row["id"]))
                con.commit()
                log("li_jobs: send error", str(e)[:160])
                alert("send_error", f"Email sending failed: {str(e)[:200]}. Mails are waiting in the queue."); break
            con.commit()
            if i < len(rows) - 1:
                time.sleep(random.uniform(*PER_TICK_GAP))      # human-like spacing
        if smtp:
            try: smtp.quit()
            except Exception: pass
    return n


def record_application(con, row, ts):
    from ingest import upsert_application
    company = row["company"] or (row["email"].split("@")[-1].split(".")[0].title())
    aid = upsert_application(con, {"company": company, "role": row["role"] or "AI Engineer", "platform": "email",
                                   "job_url": row["author_url"] or "", "location": row["location"] or ""}, ts)
    if aid:
        con.execute("UPDATE applications SET notes=TRIM(COALESCE(notes,'') || ' ' || ?) WHERE id=?",
                    (f"[LinkedIn post by {row['author']}; resume emailed to {row['email']} on {ts[:10]}]", aid))
        con.execute("INSERT INTO events(item_id,application_id,company,role,kind,happened_at,summary,action,status,created_at) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (f"li_post:{row['id']}", aid, company, row["role"], "application", ts,
                     f"Resume emailed to {row['email']} from LinkedIn post by {row['author']}", "", "done", ts))
    return aid


# ---------------------------------------------------------------- track
def track():
    with con_() as con:
        sent = con.execute("SELECT * FROM li_posts WHERE status='sent'").fetchall()
        upd = 0
        for r in sent:
            if not r["replied_at"]:
                subj = re.sub(r"^\s*(re|fwd?)\s*:\s*", "", r["subject"] or "", flags=re.I)[:60]
                it = con.execute("SELECT id, ts FROM items WHERE source='gmail' AND ts>? AND "
                                 "(lower(counterpart)=? OR (title LIKE ? AND title LIKE 'Re:%')) "
                                 "AND lower(counterpart) NOT GLOB '*canned*' AND lower(counterpart) NOT GLOB '*no*reply*' "
                                 "AND lower(counterpart) NOT GLOB '*auto*' AND lower(counterpart) NOT GLOB 'mailer-daemon*' "
                                 "AND lower(substr(text,1,400)) NOT GLOB '*successfully received your application*' "
                                 "AND lower(substr(text,1,400)) NOT GLOB '*automatic reply*' AND lower(title) NOT GLOB '*automatic reply*' "
                                 "ORDER BY ts LIMIT 1",
                                 (r["sent_at"], r["email"], f"%{subj}%")).fetchone()
                if it:
                    con.execute("UPDATE li_posts SET replied_at=?, reply_item=? WHERE id=?", (it["ts"], it["id"], r["id"])); upd += 1
            if not r["bounced_at"]:
                it = con.execute("SELECT ts FROM items WHERE source='gmail' AND ts>? AND (lower(counterpart) LIKE 'mailer-daemon%' "
                                 "OR lower(counterpart) LIKE 'postmaster%') AND lower(text) LIKE ? LIMIT 1",
                                 (r["sent_at"], f"%{r['email']}%")).fetchone()
                if it:
                    con.execute("UPDATE li_posts SET bounced_at=? WHERE id=?", (it["ts"], r["id"])); upd += 1
                    suppress(r["email"], "bounced")
        if TRACK_BASE and sent:
            try:
                with urllib.request.urlopen(f"{TRACK_BASE}?list=1&k={env('TRACK_KEY', '')}", timeout=30) as f:
                    opens = json.loads(f.read().decode())      # {token: [first_iso, count]}
                for r in sent:
                    o = opens.get(r["token"] or "")
                    if o and (o[1] or 0) != (r["opens"] or 0):
                        con.execute("UPDATE li_posts SET opened_at=COALESCE(opened_at,?), opens=? WHERE id=?",
                                    (o[0], o[1], r["id"])); upd += 1
            except Exception as e:
                log("li_jobs: open tracking fetch failed", str(e)[:120])
        con.commit()
    if upd:
        log(f"li_jobs: tracker updated {upd} row(s)")
    return upd


def stats():
    with con_() as con:
        q = lambda s, *a: con.execute(s, a).fetchone()[0]
        d = {"posts": q("SELECT COUNT(*) FROM li_posts"),
             "by_status": dict(con.execute("SELECT status, COUNT(*) FROM li_posts GROUP BY status").fetchall()),
             "sent": q("SELECT COUNT(*) FROM li_posts WHERE sent_at IS NOT NULL"),
             "sent_today": sent_today(con),
             "opened": q("SELECT COUNT(*) FROM li_posts WHERE opened_at IS NOT NULL"),
             "replied": q("SELECT COUNT(*) FROM li_posts WHERE replied_at IS NOT NULL"),
             "bounced": q("SELECT COUNT(*) FROM li_posts WHERE bounced_at IS NOT NULL")}
    print(json.dumps(d, indent=2))
    return d


def _lock():
    import fcntl
    f = open(ROOT / "data" / "li_jobs.lock", "w")
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        log("li_jobs: another run holds the lock - skipping"); sys.exit(0)
    return f


def scraped_recently(hours=None):
    """True if no scrape is due: 2 successful scrapes today (IST, from 06:00), or the last one < 6 h ago.
    -> a morning run (~8:40) and an afternoon run (~14:40+), each over the last 24 h."""
    with con_() as con:
        since = ist_now().replace(hour=6, minute=0, second=0, microsecond=0).astimezone(timezone.utc).isoformat()
        rows = con.execute("SELECT ts FROM li_runs WHERE kind='scrape' AND status='ok' AND ts>=? ORDER BY ts DESC", (since,)).fetchall()
        if len(rows) >= 2:
            return True
        return bool(rows) and datetime.now(timezone.utc) - datetime.fromisoformat(rows[0][0]) < timedelta(hours=6)


def alert(key, text):
    """Tell Shyam about a problem: once per key per IST day. Email to his own Gmail (phone) + macOS notification."""
    day = ist_now().strftime("%Y-%m-%d")
    with con_() as con:
        sent = json.loads(kv_get_(con, "lij_alerts") or "{}")
        if sent.get(key) == day:
            return
        sent[key] = day
        kv_set_(con, "lij_alerts", json.dumps(sent)); con.commit()
    log("li_jobs: ALERT", key, text)
    try:
        if not CLOUD:
            subprocess.run(["osascript", "-e", f'display notification {json.dumps(text[:200])} with title "Job outreach problem"'], timeout=10)
    except Exception:
        pass
    try:
        if common._tg_token() and env("TELEGRAM_CHAT_ID"):
            common.tg_send(f"⚠️ Job outreach ({'cloud' if CLOUD else 'Mac'}): {text}"); return
    except Exception as e:
        log("li_jobs: telegram alert failed", str(e)[:100])
    user, pw = env("GMAIL_USER"), env("GMAIL_APP_PASSWORD")
    if user and pw and key != "send_error":       # if Gmail itself is broken, email can't be the channel
        try:
            m = EmailMessage(); m["From"] = user; m["To"] = user; m["Subject"] = f"⚠️ Job outreach: {text[:70]}"
            m.set_content(text + "\n\nOpen Mission Control: http://127.0.0.1:8765")
            with smtplib.SMTP_SSL("smtp.gmail.com", 465, context=ssl.create_default_context(), timeout=60) as sm:
                sm.login(user, pw); sm.send_message(m)
        except Exception as e:
            log("li_jobs: alert email failed", str(e)[:120])


def kv_get_(con, k):
    r = con.execute("SELECT v FROM kv WHERE k=?", (k,)).fetchone()
    return r[0] if r else None


def kv_set_(con, k, v):
    con.execute("INSERT INTO kv(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, v))


def health(fix=True):
    """Every known failure scenario in one place. Returns [(key, problem text)]; fix=True also repairs what it safely can."""
    P = []
    nowu = datetime.now(timezone.utc)
    with con_() as con:
        last = con.execute("SELECT MAX(ts) FROM li_runs WHERE kind='scrape' AND status='ok'").fetchone()[0]
        if not last or nowu - datetime.fromisoformat(last) > timedelta(hours=30):
            P.append(("no_scrape", f"No successful LinkedIn scrape since {last[:16] if last else 'ever'} (Mac asleep, offline, or LinkedIn logged out?)"))
        stuck = con.execute("SELECT id, company, email FROM li_posts WHERE status='sending'").fetchall()
        for r in stuck:                           # process died mid-send: we cannot know if it went out -> never resend
            if fix:
                con.execute("UPDATE li_posts SET status='failed', error='unconfirmed: process stopped during send - check Gmail Sent' WHERE id=?", (r["id"],))
            P.append(("stuck_send", f"Email to {r['email']} ({r['company']}) may not have gone out - check Gmail Sent"))
        n_new = con.execute("SELECT COUNT(*) FROM li_posts WHERE status='new' AND scraped_at < ?",
                            ((nowu - timedelta(hours=12)).isoformat(),)).fetchone()[0]
        if n_new:
            P.append(("classify_stuck", f"{n_new} posts waiting > 12 h to be checked (AI models down or rate-limited?)"))
        qerr = con.execute("SELECT COUNT(*) FROM li_posts WHERE status='queued' AND COALESCE(error,'')<>''").fetchone()[0]
        h = ist_now().hour
        if qerr and WINDOW[0] + 1 <= h < WINDOW[1]:
            P.append(("queue_errors", f"{qerr} queued emails hit a send error (Gmail app password / internet?)"))
        lastmail = None if CLOUD else con.execute("SELECT MAX(ts) FROM items WHERE source='gmail'").fetchone()[0]
        if not CLOUD and (not lastmail or nowu - datetime.fromisoformat(lastmail) > timedelta(hours=24)):
            P.append(("gmail_sync", "Gmail sync has not seen a new email for 24 h - replies/bounces are not being tracked"))
        if fix:
            con.commit()
    for k, f in RESUME_CHOICES.items():
        if not (RESUMES / f).exists():
            P.append(("resume_missing", f"Resume file missing: DELIVERABLES/send/{f}"))
    if not (env("GMAIL_USER") and env("GMAIL_APP_PASSWORD")):
        P.append(("no_gmail", "GMAIL_USER / GMAIL_APP_PASSWORD missing in assistant/.env"))
    if not CLOUD and SENDER == "cloud":
        cl = kv_get_cached("lij_cloud_pull")
        if not cl or nowu - datetime.fromisoformat(cl) > timedelta(hours=7):
            P.append(("cloud_down", f"Cloud outreach has not updated since {cl[:16] if cl else 'ever'} (GitHub Actions stopped?)"))
    for name in ([] if CLOUD else ["li_posts_state.json", "li_state.json"]):
        try:
            st = json.loads((ROOT / "data" / name).read_text())
            cu = st.get("cooldown_until")
            if cu and datetime.fromisoformat(cu.replace("Z", "+00:00")) > nowu:
                P.append(("li_cooldown", f"LinkedIn paused until {cu[:16]} UTC: {st.get('cooldown_reason', '?')} - open LinkedIn in Chrome once and check for a verification prompt"))
        except Exception:
            pass
    try:
        if CLOUD: raise RuntimeError("no launchd in cloud")
        out = subprocess.run(["launchctl", "list"], capture_output=True, text=True, timeout=10).stdout
        for svc in ("lijobs", "lijobs-daily", "mail", "caffeinate"):
            if f"com.shyam.assistant.{svc}" not in out:
                P.append(("svc_" + svc, f"Background service com.shyam.assistant.{svc} is not loaded"))
    except Exception:
        pass
    with con_() as con:
        kv_set_(con, "lij_health", json.dumps({"at": nowu.isoformat(timespec="seconds"), "problems": [p for _, p in P]})); con.commit()
    for k, txt in P:
        alert(k, txt)
    return P


def daily_report():
    """One summary email to himself at ~20:45 IST, so he sees the day without opening anything."""
    with con_() as con:
        if kv_get_(con, "lij_report_day") == ist_now().strftime("%Y-%m-%d"):
            return
        since = ist_now().replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc).isoformat()
        q = lambda sql: con.execute(sql, (since,)).fetchone()[0]
        if CLOUD is False and SENDER == "cloud": return   # the cloud run sends the daily report
        scraped = q("SELECT COUNT(*) FROM li_posts WHERE scraped_at>=?")
        sent = con.execute("SELECT company, role, email FROM li_posts WHERE status='sent' AND sent_at>=?", (since,)).fetchall()
        reps = con.execute("SELECT company, role FROM li_posts WHERE replied_at>=?", (since,)).fetchall()
        queued = con.execute("SELECT COUNT(*) FROM li_posts WHERE status='queued'").fetchone()[0]
        hl = json.loads(kv_get_(con, "lij_health") or "{}").get("problems", [])
        kv_set_(con, "lij_report_day", ist_now().strftime("%Y-%m-%d")); con.commit()
    lines = [f"Today: {scraped} new hiring posts checked, {len(sent)} emails sent, {len(reps)} replies, {queued} queued for tomorrow.", ""]
    lines += ["Sent:"] + [f"  - {r['company']} - {r['role']} ({r['email']})" for r in sent] if sent else ["Sent: none"]
    if reps: lines += ["", "Replies:"] + [f"  - {r['company']} - {r['role']}" for r in reps]
    lines += ["", "Health: all OK" if not hl else "Problems:\n" + "\n".join("  - " + p for p in hl)]
    user, pw = env("GMAIL_USER"), env("GMAIL_APP_PASSWORD")
    try:
        m = EmailMessage(); m["From"] = user; m["To"] = user
        m["Subject"] = f"📊 Job outreach today: {len(sent)} sent, {len(reps)} replies" + (" ⚠️" if hl else "")
        m.set_content("\n".join(lines))
        with smtplib.SMTP_SSL("smtp.gmail.com", 465, context=ssl.create_default_context(), timeout=60) as sm:
            sm.login(user, pw); sm.send_message(m)
        log("li_jobs: daily report emailed")
    except Exception as e:
        log("li_jobs: daily report failed", str(e)[:120])


def kv_get_cached(k):
    with con_() as con:
        return kv_get_(con, k)


def track_imap(days=30):
    """Cloud reply/bounce tracking straight from Gmail (IMAP, app password) - no local Gmail sync needed."""
    import imaplib, email as _email
    user, pw = env("GMAIL_USER"), env("GMAIL_APP_PASSWORD")
    if not (user and pw):
        return 0
    since = (datetime.now(timezone.utc) - timedelta(days=days))
    with con_() as con:
        rows = con.execute("SELECT * FROM li_posts WHERE status='sent' AND sent_at>=?", (since.isoformat(),)).fetchall()
    if not rows:
        return 0
    M = imaplib.IMAP4_SSL("imap.gmail.com", 993, timeout=60); M.login(user, pw); M.select('"[Gmail]/All Mail"', readonly=True)
    D = since.strftime("%d-%b-%Y"); upd = 0
    def fetch(ids, n=40):
        for i in ids[-n:]:
            typ, d = M.fetch(i, "(BODY.PEEK[HEADER.FIELDS (FROM SUBJECT DATE)] BODY.PEEK[TEXT]<0.3000>)")
            hb = next((x[1] for x in d if isinstance(x, tuple) and b"HEADER" in x[0]), b"")
            tb = next((x[1] for x in d if isinstance(x, tuple) and b"TEXT" in x[0]), b"")
            hdr = _email.message_from_bytes(hb)
            subj = str(_email.header.make_header(_email.header.decode_header(hdr.get("Subject", ""))))
            yield hdr, subj, str(hdr.get("From", "")).lower(), tb.decode("utf-8", "replace").lower()
    bounces = []
    typ, ids = M.search(None, f'(SINCE {D} OR FROM "mailer-daemon" FROM "postmaster")')
    for hdr, subj, frm, body in fetch(ids[0].split(), 60):
        bounces.append(body)
    with con_() as con:
        for r in rows:
            addr = (r["email"] or "").lower()
            if not r["replied_at"]:
                typ, ids = M.search(None, f'(SINCE {D} FROM "{addr}")')
                for hdr, subj, frm, body in fetch(ids[0].split(), 5):
                    if re.search(r"canned|no-?reply|auto|mailer-daemon", frm) or re.search(
                            r"automatic reply|auto.?reply|out of office|received your application|thank you for applying|"
                            r"thank you for sharing your profile|we have received your", subj.lower() + " " + body[:600]):
                        continue
                    try:
                        ts = _email.utils.parsedate_to_datetime(hdr.get("Date")).astimezone(timezone.utc).isoformat(timespec="seconds")
                    except Exception:
                        ts = now()
                    if ts > (r["sent_at"] or ""):
                        con.execute("UPDATE li_posts SET replied_at=?, reply_item=? WHERE id=?", (ts, f"imap:{subj[:80]}", r["id"])); upd += 1
                        break
            if not r["bounced_at"] and any(addr in b for b in bounces):
                con.execute("UPDATE li_posts SET bounced_at=? WHERE id=?", (now(), r["id"])); upd += 1
                suppress(addr, "bounced")
        con.commit()
    M.logout()
    if upd: log(f"li_jobs: imap tracking updated {upd}")
    return upd


def site_emails(max_n=20):
    """Comment-queue posts (no email in the post) -> company website -> email published there -> normal tailored mail."""
    import li_sitemail
    with con_() as con:
        rows = con.execute("SELECT * FROM li_posts WHERE status='comment' AND site_at IS NULL "
                           "ORDER BY COALESCE(NULLIF(posted_est,''),scraped_at) DESC LIMIT ?", (max_n,)).fetchall()
        sup = suppressed(con)
    found = queued = 0
    for row in rows:
        company = row["company"] or ""
        try:
            site, email, _ = li_sitemail.find_email(row["text"], company, env("SERPER_API_KEY"), log)
        except Exception as e:
            site, email = "", ""
            log("li_jobs: site lookup failed", str(e)[:120])
        with con_() as con:
            con.execute("UPDATE li_posts SET site_url=?, site_email=?, site_at=? WHERE id=?", (site, email, now(), row["id"]))
            con.commit()
            if not email:
                continue
            found += 1
            if email in sup or con.execute("SELECT 1 FROM li_posts WHERE email=? AND status IN ('queued','sending','sent')", (email,)).fetchone():
                continue
        d = dict(row)
        d["text"] = (row["text"] or "") + f"\n\nApply by email (published on the company's own website {site}): {email}"
        try:
            r = classify_one(None, d)
        except Exception as e:
            log("li_jobs: site classify failed", str(e)[:120]); continue
        if r.get("decision") != "send" or clean_email(r.get("apply_email")) != email:
            continue
        with con_() as con:
            con.execute("UPDATE li_posts SET status='queued', reason=?, company=?, role=?, location=?, work_mode=?, experience=?, "
                        "email=?, resume=?, subject=?, body=?, classified_at=? WHERE id=?",
                        (f"no email in post; found {email} on {site}", r.get("company", "") or company, r.get("role", ""),
                         r.get("location", ""), r.get("work_mode", ""), r.get("experience", ""), email, r.get("resume", ""),
                         r.get("subject", ""), r.get("body", ""), now(), row["id"]))
            con.commit()
        queued += 1
    if rows:
        log(f"li_jobs: site lookup {len(rows)} posts -> {found} emails on company sites -> {queued} queued to send")
    return queued


def profile_url(r):
    """Poster's LinkedIn profile: author_url if it is a profile, else derived from the post URL slug."""
    for u in (r["author_url"] or "", r["post_url"] or ""):
        m = re.search(r"linkedin\.com/in/([^/?#]+)", u)
        if m:
            return f"https://www.linkedin.com/in/{m.group(1)}/"
        m = re.search(r"linkedin\.com/posts/([^_/?#]+)_", u)
        if m:
            return f"https://www.linkedin.com/in/{m.group(1)}/"
    return ""


def name_matches(r, url):
    """Post URL slugs belong to the post's real author; the card's name can be a resharer -> only greet by name if it matches."""
    first = re.sub(r"[^a-z]", "", ((r["author"] or "").split() or [""])[0].lower())
    return bool(first) and len(first) >= 3 and first in url.lower().replace("-", "")


def connect_note(r, use_name=True):
    first = ((r["author"] or "").split() or [""])[0] if use_name else ""
    role = r["role"] or "AI role"
    at = f" at {r['company']}" if r["company"] else ""
    note = (f"Hi{' ' + first if first else ''}, saw your post for the {role}{at}. I'm an AI engineer (4 yrs: RAG, LangGraph agents, LLM fine-tuning), "
            f"Pune, immediate joiner. Would love to connect and share my profile. {env('GMAIL_USER') or EMAIL}")
    return note[:300]


def connects(days=1):
    """Daily CSV of posters to connect with (posts that had no email): profile link + ready 300-char note."""
    import csv
    since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    with con_() as con:
        rows = con.execute("SELECT * FROM li_posts WHERE classified_at>=? AND (status IN ('comment','commented') "
                           "OR (status IN ('queued','sending','sent') AND site_email IS NOT NULL AND site_email<>'')) "
                           "ORDER BY classified_at DESC", (since,)).fetchall()
    out, seen = [], set()
    for r in rows:
        u = profile_url(r)
        if not u or u in seen or re.search(r"intern|fresher|trainee", (r["role"] or "") + " " + (r["experience"] or ""), re.I):
            continue
        seen.add(u)
        ok = name_matches(r, u)
        out.append({"name": (r["author"] or "") if ok else "", "profile_url": u, "company": r["company"] or "", "role": r["role"] or "",
                    "location": r["location"] or "", "emailed": r["email"] if r["status"] in ("queued", "sending", "sent") else "",
                    "note": connect_note(r, ok), "post_url": r["post_url"] or ""})
    f = ROOT.parent / "DELIVERABLES" / f"LINKEDIN_CONNECT_{ist_now().date().isoformat()}.csv"
    with open(f, "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=["name", "profile_url", "company", "role", "location", "emailed", "note", "post_url"])
        w.writeheader(); w.writerows(out)
    log(f"li_jobs: {len(out)} connection(s) -> {f.name}")
    return f, len(out)


def link_for(r):
    """Post link: LinkedIn post URL, or a LinkedIn content search on the post's first words (Mac cards may lack the URL)."""
    if r["post_url"]:
        return r["post_url"]
    words = " ".join(re.findall(r"[A-Za-z0-9]+", (r["text"] or ""))[:10])
    return "https://www.linkedin.com/search/results/content/?keywords=" + urllib.parse.quote(words)


def notify_comments(max_n=8):
    """New comment-queue posts -> Telegram (link + ready comment), each post once."""
    with con_() as con:
        sent = set(json.loads(kv_get_(con, "lij_comment_notified") or "[]"))
        rows = [r for r in con.execute("SELECT * FROM li_posts WHERE status='comment' ORDER BY COALESCE(NULLIF(posted_est,''),scraped_at) DESC LIMIT 40")
                if r["id"] not in sent][:max_n]
        for r in rows:
            common.tg_send(f"💬 Comment on this hiring post ({r['role'] or 'AI role'} · {r['company'] or r['author'] or '?'} · {r['location'] or '?'})\n"
                           f"{link_for(r)}\n\nPaste this comment:\n{r['comment']}\n\nDM to {r['author'] or 'the poster'}:\n{r['dm'] or '-'}")
            sent.add(r["id"])
        if rows:
            kv_set_(con, "lij_comment_notified", json.dumps(sorted(sent)[-500:])); con.commit()
            log(f"li_jobs: {len(rows)} comment-queue post(s) sent to Telegram")


def cloud_run():
    """One GitHub Actions run: Mac inbox + login-free sources -> classify -> send -> track -> health -> report."""
    import li_sources
    inbox = Path(env("LIJ_INBOX", "inbox"))
    with con_() as con:
        for f in sorted(inbox.glob("*.jsonl")) if inbox.exists() else []:
            n = import_lines(f.read_text().splitlines(), con, kind="mac-scrape", rng=f.stem)
            log(f"li_jobs: imported {n} new from {f.name}"); f.unlink()
        last = kv_get_(con, "lij_google_at")
        discover = kv_get_(con, "lij_tg_discover_day") != ist_now().date().isoformat()
        if discover:
            kv_set_(con, "lij_tg_discover_day", ist_now().date().isoformat()); con.commit()
    h = ist_now().hour
    # sprint mode (to 7 Jan): Google every run (~2 h, 08-20 IST), rotating 3 query groups -> ~7 runs x ~12 credits/day
    gap = timedelta(minutes=int(env("LIJ_GOOGLE_GAP_MIN", "100")))
    use_google = (not last or datetime.now(timezone.utc) - datetime.fromisoformat(last) > gap) and 8 <= h <= 20
    with con_() as con:
        grp = int(kv_get_(con, "lij_google_group") or 0)
    posts = li_sources.all_sources(env("SERPER_API_KEY"), linkedin=use_google, discover=discover, log=log, group=grp)
    with con_() as con:
        n = import_lines([json.dumps(p) for p in posts], con, kind="scrape", rng="cloud" + ("+google" if use_google else ""))
        if use_google:
            kv_set_(con, "lij_google_at", datetime.now(timezone.utc).isoformat()); kv_set_(con, "lij_google_group", str(grp + 1)); con.commit()
    log(f"li_jobs: cloud sources -> {n} new posts")
    for step in (lambda: send(10), lambda: classify(80), lambda: site_emails(20), lambda: send(10), notify_comments, track_imap, health,
                 lambda: daily_report() if (h, ist_now().minute) >= (20, 30) else None):
        try:
            step()
        except Exception as e:
            log("li_jobs: step crashed", str(e)[:200])
    with con_() as con:                          # single file for git: fold the WAL back in
        con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        con.execute("PRAGMA journal_mode=DELETE")


def _gh(*args, data=None):
    return subprocess.run(["gh", "api", *args], input=data, capture_output=True, text=data is None or isinstance(data, str), timeout=120)


STATE_KEY = env("STATE_KEY")                     # cloud state is AES-256 encrypted in the public runner repo


def _crypt(data: bytes, decrypt=False) -> bytes:
    """openssl AES-256-CBC + PBKDF2 (same command as the runner workflow). No STATE_KEY -> data unchanged."""
    if not STATE_KEY:
        return data
    cmd = ["/usr/bin/openssl", "enc", "-aes-256-cbc", "-pbkdf2", "-iter", "200000", "-pass", "env:STATE_KEY"]
    cmd += ["-d"] if decrypt else ["-salt"]
    p = subprocess.run(cmd, input=data, capture_output=True, timeout=120, env={**os.environ, "STATE_KEY": STATE_KEY})
    if p.returncode != 0:
        raise RuntimeError("openssl failed: " + p.stderr[:200].decode(errors="replace"))
    return p.stdout


def push_inbox():
    """Mac -> cloud: locally scraped posts the cloud has not seen go to outreach-state/inbox/ as one JSONL file."""
    import base64
    with con_() as con:
        rows = con.execute("SELECT * FROM li_posts WHERE status='new'").fetchall()
        if not rows:
            return 0
        lines = [json.dumps({"type": "post", "author": r["author"], "author_url": r["author_url"], "headline": r["headline"],
                             "age": r["age"], "text": r["text"], "query": r["query"], "range": "mac",
                             "scraped_at": r["scraped_at"], "posted_at": r["posted_est"] or ""}) for r in rows]
        name = f"inbox/mac-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S')}.jsonl" + (".enc" if STATE_KEY else "")
        body = json.dumps({"message": "mac scrape", "branch": STATE_BRANCH,
                           "content": base64.b64encode(_crypt("\n".join(lines).encode())).decode()})
        p = _gh("-X", "PUT", f"repos/{GH_REPO}/contents/{name}", "--input", "-", data=body)
        if p.returncode != 0:
            log("li_jobs: push to cloud failed", p.stderr[:200]); return 0
        con.executemany("UPDATE li_posts SET status='cloud', reason='sent to cloud for checking' WHERE id=?", [(r["id"],) for r in rows])
        con.commit()
    log(f"li_jobs: pushed {len(rows)} posts to cloud")
    return len(rows)


COLS = ["author", "author_url", "headline", "age", "posted_est", "text", "query", "scraped_at", "status", "reason", "company", "role",
        "location", "work_mode", "experience", "email", "resume", "subject", "body", "classified_at", "sent_at", "msg_id", "token",
        "error", "opened_at", "opens", "replied_at", "reply_item", "bounced_at", "post_url", "comment", "dm", "site_url", "site_email", "site_at"]


def pull_cloud():
    """cloud -> Mac: copy the cloud DB's li_posts into the local one (dashboard) and log new sends as applications."""
    import sqlite3, tempfile
    p = subprocess.run(["gh", "api", "-H", "Accept: application/vnd.github.raw", f"repos/{GH_REPO}/contents/outreach.db{'.enc' if STATE_KEY else ''}?ref={STATE_BRANCH}"],
                       capture_output=True, timeout=180)
    if p.returncode == 0:
        try:
            p.stdout = _crypt(p.stdout, decrypt=True)
        except Exception as e:
            log("li_jobs: cloud state decrypt failed", str(e)[:200]); return 0
    if p.returncode != 0 or not p.stdout.startswith(b"SQLite format 3"):
        log("li_jobs: cloud pull failed", p.stderr[:200].decode(errors="replace")); return 0
    tmp = Path(tempfile.mkstemp(suffix=".db")[1]); tmp.write_bytes(p.stdout)
    src = sqlite3.connect(tmp); src.row_factory = sqlite3.Row
    n = 0
    with con_() as con:
        for r in src.execute("SELECT * FROM li_posts"):
            old = con.execute("SELECT status, application_id FROM li_posts WHERE id=?", (r["id"],)).fetchone()
            keys = set(r.keys())
            cols = [c for c in COLS if c in keys]
            if old and old["status"] in ("commented", "comment_skip"):     # ticked on the Mac: keep it
                cols = [c for c in cols if c != "status"]
            vals = [r[c] for c in cols]
            if old:
                con.execute(f"UPDATE li_posts SET {', '.join(c + '=?' for c in cols)} WHERE id=?", vals + [r["id"]])
            else:
                con.execute(f"INSERT INTO li_posts(id, {', '.join(cols)}) VALUES(?{', ?' * len(cols)})", [r["id"]] + vals)
            if r["status"] == "sent" and not (old and old["application_id"]):
                try:
                    aid = record_application(con, r, r["sent_at"])
                    con.execute("UPDATE li_posts SET application_id=? WHERE id=?", (aid, r["id"]))
                except Exception as e:
                    log("li_jobs: application record failed", str(e)[:120])
            n += 1
        for r in src.execute("SELECT * FROM li_runs WHERE kind!='mac-scrape' ORDER BY id DESC LIMIT 30"):
            if not con.execute("SELECT 1 FROM li_runs WHERE ts=? AND kind=?", (r["ts"], r["kind"])).fetchone():
                con.execute("INSERT INTO li_runs(ts,kind,range,cards,found,new,status,note) VALUES(?,?,?,?,?,?,?,?)",
                            (r["ts"], r["kind"], r["range"], r["cards"], r["found"], r["new"], r["status"], r["note"]))
        kv_set_(con, "lij_cloud_pull", datetime.now(timezone.utc).isoformat())
        con.commit()
    src.close(); tmp.unlink()
    return n


def tick():
    if SENDER == "cloud" and not CLOUD:            # Mac = feeder: hand posts to the cloud, mirror its results
        for step in (push_inbox, pull_cloud, lambda: connects(1), health):
            try:
                step()
            except Exception as e:
                log("li_jobs: step crashed", str(e)[:200])
        return
    for step in (send, lambda: classify(45), send, track, health,
                 lambda: daily_report() if (ist_now().hour, ist_now().minute) >= (20, 45) else None):     # send first so slow LLM checks never block mailing
        try:
            step()
        except Exception as e:
            log("li_jobs: step crashed", e)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["daily", "tick", "scrape", "import", "classify", "send", "track", "stats", "health", "cloud", "pull", "push", "sites", "connects"])
    ap.add_argument("file", nargs="?")
    ap.add_argument("--range", default="past-24h")
    ap.add_argument("--scrolls", type=int, default=8)
    ap.add_argument("--limit", type=int, default=40)
    ap.add_argument("--max", type=int, default=PER_TICK)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--force-window", action="store_true")
    a = ap.parse_args()
    if a.cmd in ("daily", "tick", "send", "classify", "scrape"):
        _lk = _lock()
    if a.cmd == "daily":
        if a.force or not scraped_recently():
            scrape("past-24h", a.scrolls, a.force)
        else:
            log("li_jobs: no scrape due (2 today, or last < 6 h ago)")
        tick()
    elif a.cmd == "tick":
        tick()
    elif a.cmd == "cloud":
        cloud_run()
    elif a.cmd == "sites":
        site_emails(int(os.environ.get("N", "20")))
    elif a.cmd == "connects":
        print(connects(int(os.environ.get("DAYS", "1"))))
    elif a.cmd == "pull":
        print(pull_cloud(), "rows synced")
    elif a.cmd == "push":
        print(push_inbox(), "posts pushed")
    elif a.cmd == "health":
        for k, t in health(fix=False): print("PROBLEM", k, "-", t)
        print("health check done")
    elif a.cmd == "scrape":
        scrape(a.range, a.scrolls, a.force)
    elif a.cmd == "import":
        with con_() as con:
            print(import_lines(open(a.file), con, kind="import", rng=a.range), "new")
    elif a.cmd == "classify":
        classify(a.limit)
    elif a.cmd == "send":
        print(send(a.max, a.dry_run, a.force_window), "sent")
    elif a.cmd == "track":
        track()
    else:
        stats()


if __name__ == "__main__":
    main()
