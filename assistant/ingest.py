#!/usr/bin/env python3
"""Turn raw items (mails, call transcripts, WhatsApp/LinkedIn chats) into applications, events,
contacts and reply drafts, using the LLM.

  python3 ingest.py            # process everything new
  python3 ingest.py --limit 20
  python3 ingest.py --retry    # also retry items that failed before
"""
import argparse, json, time
from datetime import datetime, timezone

from common import kv_get, db, llm, llm_json, log, norm, now

from me import INGEST_PROFILE as PROFILE   # personal: private

SYSTEM = f"""You are the personal job-search assistant of this candidate:
{PROFILE}

You read ONE item (an email, a phone-call transcript, a WhatsApp chat or a LinkedIn conversation) and extract
structured facts. Be precise and conservative: only state what the item actually says. Never invent companies,
dates or roles. Times in India are IST (+05:30); output ISO 8601 with offset, e.g. 2026-12-16T15:00:00+05:30."""

PROMPT = """Today is {today} (IST).
Source: {source} | direction: {direction} | when: {ts} | counterpart: {counterpart}
Title/subject: {title}
Extra: {meta}
---- CONTENT ----
{text}
---- END ----

Return JSON with exactly these keys:
{{
 "relevant": true/false,              // false for newsletters, generic job-alert digests, OTPs, ads, personal chats
 "applications": [                    // jobs the candidate APPLIED to, confirmed by this item (a confirmation mail, a
                                      // "you applied for N jobs" digest -> list each one). Empty if none.
   {{"company": "", "role": "", "platform": "naukri|linkedin|company_site|shine|hirist|indeed|instahyre|cutshort|wellfound|email|referral|other",
     "location": "", "job_url": ""}}
 ],
 "status_updates": [                  // a change in an EXISTING application's status
   {{"company": "", "role": "", "status": "viewed|shortlisted|assessment|interview|offer|rejected|withdrawn"}}
 ],
 "events": [                          // anything worth tracking
   {{"kind": "shortlist|assessment|interview_invite|interview_reschedule|interview_cancel|rejection|offer|recruiter_outreach|recruiter_call|followup_needed|info",
     "company": "", "role": "",
     "event_at": null or ISO time of the interview/assessment/deadline,
     "summary": "one or two plain sentences: who, what, key details (salary/CTC asked, notice, round name, interviewer, link names)",
     "action": "what the candidate must do next, or empty string",
     "due_at": null or ISO deadline for that action}}
 ],
 "contact": null or {{"name": "", "company": "", "role": "recruiter|hiring manager|interviewer|founder|other"}},
 "needs_reply": true/false,           // an inbound recruiter message/question the candidate has NOT answered yet
 "reply_draft": null or "a short, polite, natural reply in the candidate's voice answering what was asked, using the profile facts. Plain text, no markdown. Only for whatsapp/linkedin."
}}"""


def upsert_application(con, a, ts, status=None, create=True):
    company, role = (a.get("company") or "").strip(), (a.get("role") or "").strip()
    if not company:
        return None
    key = f"{norm(company)}|{norm(role)}"
    row = con.execute("SELECT * FROM applications WHERE key=?", (key,)).fetchone()
    if not row and not role:   # status update without role: match the company's latest application
        row = con.execute("SELECT * FROM applications WHERE key LIKE ? ORDER BY applied_at DESC LIMIT 1",
                          (norm(company) + "|%",)).fetchone()
    if row:
        if status and status != row["status"]:
            con.execute("UPDATE applications SET status=?, last_update_at=? WHERE id=?", (status, ts, row["id"]))
        return row["id"]
    if not create:
        return None
    cur = con.execute(
        "INSERT INTO applications(key,company,role,platform,job_url,location,applied_at,status,last_update_at) VALUES(?,?,?,?,?,?,?,?,?)",
        (key, company, role, a.get("platform") or "other", a.get("job_url") or "", a.get("location") or "",
         ts, status or "applied", ts))
    return cur.lastrowid


def apply_result(con, item, r):
    ts = item["ts"]
    for a in r.get("applications") or []:
        upsert_application(con, a, ts)
    for s in r.get("status_updates") or []:
        upsert_application(con, s, ts, status=s.get("status"))
    for e in r.get("events") or []:
        if not (e.get("summary") or "").strip():
            continue
        if e.get("kind") in ("interview", "interview_scheduled", "interview_link"):   # LLM off-schema labels
            e["kind"] = "interview_invite"
        st = {"shortlist": "shortlisted", "assessment": "assessment", "interview_invite": "interview",
              "interview_reschedule": "interview", "rejection": "rejected", "offer": "offer"}.get(e.get("kind"))
        # outreach/calls only link to an application that already exists; status events may create one
        app_id = upsert_application(con, e, ts, status=st, create=bool(st)) if e.get("company") else None
        con.execute("""INSERT INTO events(item_id,application_id,company,role,kind,happened_at,event_at,summary,action,due_at,status,created_at)
                       VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (item["id"], app_id, e.get("company"), e.get("role"), e.get("kind"), ts, e.get("event_at"),
                     e["summary"], e.get("action") or "", e.get("due_at"),
                     "open" if (e.get("action") or e.get("event_at")) else "done", now()))
    c = r.get("contact")
    if c and item["counterpart"]:
        con.execute("""INSERT INTO contacts(key,name,company,role,channel,last_contact_at) VALUES(?,?,?,?,?,?)
                       ON CONFLICT(key) DO UPDATE SET name=COALESCE(NULLIF(excluded.name,''),name),
                       company=COALESCE(NULLIF(excluded.company,''),company), role=COALESCE(NULLIF(excluded.role,''),role),
                       last_contact_at=MAX(COALESCE(last_contact_at,''),excluded.last_contact_at)""",
                    (item["counterpart"], c.get("name") or "", c.get("company") or "", c.get("role") or "",
                     item["source"], ts))
    if r.get("needs_reply") and r.get("reply_draft") and item["source"] in ("whatsapp", "linkedin"):
        dup = con.execute("SELECT 1 FROM drafts WHERE to_key=? AND status='pending'", (item["counterpart"],)).fetchone()
        if not dup:
            con.execute("INSERT INTO drafts(channel,to_key,to_name,text,item_id,status,created_at) VALUES(?,?,?,?,?,?,?)",
                        (item["source"], item["counterpart"], (c or {}).get("name") or item["counterpart"],
                         r["reply_draft"], item["id"], "pending", now()))


def process_item(con, item, today=None):
    """Run the LLM on one item, apply the result, mark it processed. Returns the LLM result
    (dict) or raises after marking the item failed (-1)."""
    today = today or datetime.now().strftime("%a %d %b %Y %H:%M")
    meta = json.loads(item["meta"] or "{}")
    meta.pop("labels", None)
    try:
        r = llm_json(PROMPT.format(today=today, source=item["source"], direction=item["direction"], ts=item["ts"],
                                   counterpart=item["counterpart"], title=item["title"],
                                   meta=json.dumps(meta)[:500], text=(item["text"] or "")[:7000]),
                     SYSTEM, temperature=0.1, max_tokens=3000)
        if r.get("relevant"):
            apply_result(con, item, r)
        con.execute("UPDATE items SET processed=1 WHERE id=?", (item["id"],))
        con.commit()
        return r
    except Exception:
        con.execute("UPDATE items SET processed=-1 WHERE id=?", (item["id"],))
        con.commit()
        raise


def process_pending(source=None, ids=None, limit=500, retry=False, pause=1.5):
    """Process unprocessed items (optionally only one source / given item ids).
    Returns list of (item_id, result or None on failure)."""
    con = db()
    # user wants updates only from the start date onward: older items are skipped (processed=2), never sent to the LLM
    start = kv_get("start_from") or "2026-12-14"
    n = con.execute("UPDATE items SET processed=2 WHERE processed IN (0,-1) AND ts < ?", (start,)).rowcount
    con.commit()
    if n:
        log(f"ingest: skipped {n} items older than {start}")
    states = "(0,-1)" if retry else "(0)"
    q, args = f"SELECT * FROM items WHERE processed IN {states}", []
    if source:
        q += " AND source=?"
        args.append(source)
    if ids:
        q += f" AND id IN ({','.join('?' * len(ids))})"
        args += list(ids)
    rows = con.execute(q + " ORDER BY ts LIMIT ?", (*args, limit)).fetchall()
    log(f"ingest: {len(rows)} items to process")
    today = datetime.now().strftime("%a %d %b %Y %H:%M")
    out, ok, fail, rel = [], 0, 0, 0
    for i, item in enumerate(rows):
        try:
            r = process_item(con, item, today)
            rel += bool(r.get("relevant"))
            ok += 1
            out.append((item["id"], r))
        except Exception as e:
            fail += 1
            log(f"ingest: failed {item['id'][:60]}: {str(e)[:150]}")
            out.append((item["id"], None))
        if pause and i < len(rows) - 1:
            time.sleep(pause)  # stay under free-tier rate limits
    log(f"ingest: done {ok} ({rel} relevant), failed {fail}, model {llm.last}")
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=500)
    ap.add_argument("--retry", action="store_true")
    args = ap.parse_args()
    process_pending(limit=args.limit, retry=args.retry)


if __name__ == "__main__":
    main()
