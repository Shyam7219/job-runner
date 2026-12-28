"""Telegram control bot (keep running; launchd does this). Handles the approval buttons and commands:
   /post      generate today's post now (respects POST_MODE)
   /draft     generate + preview without posting
   /discover  find viral posts + draft comments now
   /status    token expiry, last posts, comments done today
Only TELEGRAM_CHAT_ID can control it."""
import csv, datetime as dt, json, re, time, traceback
from common import ROOT, STATE, env, load, save, tg, tg_send
import daily_post, discover

COMMENTS_LOG = STATE / "comments.csv"
OWNER = int(env("TELEGRAM_CHAT_ID", "0"))


def log_comment(p, text, status):
    new = not COMMENTS_LOG.exists()
    with COMMENTS_LOG.open("a", newline="") as f:
        w = csv.DictWriter(f, ["date", "aud", "url", "status", "comment"])
        if new:
            w.writeheader()
        w.writerow({"date": dt.date.today().isoformat(), "aud": p["aud"], "url": p["url"], "status": status, "comment": text})


def status():
    lines = []
    try:
        import li_api
        t, days = li_api.token()
        lines.append(f"LinkedIn token: {days:.0f} days left" + (" ⚠️ send /renew soon" if days < 7 else ""))
    except Exception as e:
        lines.append(f"LinkedIn: {e}")
    if daily_post.POSTS_LOG.exists():
        for r in list(csv.DictReader(daily_post.POSTS_LOG.open()))[-3:]:
            lines.append(f"{r['date']} {r['status']} {r['template']}: {r['hook'][:60]}")
    if COMMENTS_LOG.exists():
        today = dt.date.today().isoformat()
        n = sum(1 for r in csv.DictReader(COMMENTS_LOG.open()) if r["date"] == today and r["status"] == "commented")
        lines.append(f"Comments today: {n} (target 5-10)")
    return "\n".join(lines)


def on_callback(cq):
    data, msg = cq["data"], cq["message"]
    try:  # the Cloudflare webhook already answered it instantly
        tg("answerCallbackQuery", callback_query_id=cq["id"])
    except Exception:
        pass
    edit = lambda text: tg("editMessageText", chat_id=msg["chat"]["id"], message_id=msg["message_id"], text=text[:4000],
                           disable_web_page_preview="true")
    if data.startswith("tpl:"):
        tg_send(f"📝 Writing a {data[4:].replace('_', ' ')} post. Ready in about 5-10 min.")
        return daily_post.run(template=data[4:])
    act, _, did = data.partition(":")
    if act in ("pub", "regen", "skippost", "newimg", "swapimg"):
        d = daily_post.get_draft(did or None)  # the draft THIS button belongs to
        if not d:
            return tg_send("That draft is no longer available. Tap 📋 Pending draft to see the waiting ones.")
        if d.get("status") == "posted":
            return tg_send(f"Already published: {d.get('url', '')}")
        if act == "pub":
            url = daily_post.publish(d)
            return tg_send(f"🚀 Published: {d['hook'][:80]}\n{url}")
        if act == "newimg":
            return daily_post.new_image(did=d.get("id"))
        if act == "swapimg":
            return daily_post.new_image(switch=True, did=d.get("id"))
        if act == "skippost":
            if d.get("id"):
                d["status"] = "skipped"
                daily_post.save_draft(d)
            else:
                save("pending_post.json", None)
            return edit(f"⏭ Skipped: {d['hook'][:80]}")
        if d.get("id"):
            d["status"] = "replaced"
            daily_post.save_draft(d)
        tg_send("🔁 Writing a fresh version. About 10 min.")
        return daily_post.run(template=d["template"])
    kind, pid = data.split(":", 1)
    drafts = load("comment_drafts.json", {})
    p = drafts.get(pid)
    if not p:
        return edit("Draft expired.")
    if kind in ("c1", "c2"):
        c = p["comments"][int(kind[1]) - 1]
        log_comment(p, c, "commented")
        edit(f"✅ Commented on {p['aud']} post\n{p['url']}\n\n{c}\n\n→ Check back in ~1h and reply to anyone who answers you.")
    elif kind == "cs":
        log_comment(p, "", "skipped")
        edit(f"⏭ Skipped {p['url']}")
    elif kind == "cr":
        p["comments"] = discover.draft_comment(p, "make it sharper, more specific, less formal")
        drafts[pid] = p
        save("comment_drafts.json", drafts)
        tg("editMessageText", chat_id=msg["chat"]["id"], message_id=msg["message_id"],
           text=(f"💬 {p['aud']} post (rewritten)\n{p['url']}\n\n" + "\n\n".join(
               f"Option {i + 1}:\n{c}" for i, c in enumerate(p["comments"])))[:4000],
           disable_web_page_preview="true", reply_markup=json.dumps(msg.get("reply_markup", {})))


MENU = {"keyboard": [[{"text": "📝 New post"}, {"text": "💬 Find posts to comment"}],
                     [{"text": "🎬 Reel → post"}, {"text": "📋 Pending draft"}],
                     [{"text": "📊 Status"}, {"text": "⚙️ Settings"}, {"text": "❓ Help"}]], "resize_keyboard": True, "is_persistent": True}


def resend_pending():
    ds = daily_post.waiting_drafts() or [x for x in [load("pending_post.json", None)] if x]
    if not ds:
        return tg_send("No draft waiting. Tap 📝 New post.", reply_markup=MENU)
    for d in reversed(ds):  # oldest first, each with its own buttons
        daily_post.send_pending(d, f"📝 Waiting: {d['hook'][:70]}")


def on_message(m):
    raw = (m.get("text") or "").strip()
    cmd, arg = (re.split(r"\s+", raw, maxsplit=1) + [""])[:2]
    body = raw[len(cmd):].strip()  # keeps the user's line breaks for /edit
    arg = arg.strip()
    cmd = {"📝 New post": "/post", "💬 Find posts to comment": "/discover", "📋 Pending draft": "/pending",
           "📊 Status": "/status", "🎬 Reel → post": "/reel"}.get(raw, cmd.split("@")[0].lower())
    if cmd == "/post":
        tg_send("✍️ Writing a new post" + (f" on: {arg}" if arg else "") + ". Ready in about 5-10 min.")
        daily_post.run(topic=arg or None)
    elif cmd == "/reel":
        import reels
        r = reels.from_url(arg) if "instagram.com" in arg else reels.take()
        if not r:
            return tg_send("❌ Couldn't read that reel (Instagram hides most captions). Paste its message instead: "
                           "/post <what the reel says>")
        tg_send(f"🎬 Turning this viral reel into your post (about 10 min):\n“{r['message'][:300]}”\n{r['url']}")
        daily_post.run(topic=reels.topic_for(r))
    elif cmd == "/discover":
        tg_send("🔍 Searching viral HR / manager / founder posts. About 3-5 min.")
        discover.run()
    elif cmd == "/pending":
        resend_pending()
    elif cmd == "/rewrite":
        if not arg:
            return tg_send("Tell me how, e.g. /rewrite shorter and more personal, end with a sharper question")
        daily_post.revise(arg)
    elif cmd == "/edit":
        if len(arg) < 100:
            return tg_send("Paste the full post after /edit (your own final text).")
        daily_post.edit_text(body)
    elif cmd == "/newimage":
        daily_post.new_image()
    elif cmd == "/status":
        tg_send(status(), reply_markup=MENU)
    else:
        tg_send("I didn't get that. Send /help to see everything I can do.", reply_markup=MENU)


def handle(u):
    src = u.get("callback_query") or u.get("message") or {}
    chat = (src.get("message", {}).get("chat") or src.get("chat") or {}).get("id")
    if chat != OWNER:
        return
    try:
        on_callback(u["callback_query"]) if "callback_query" in u else on_message(u["message"])
    except Exception as e:
        traceback.print_exc()
        tg_send(f"❌ {e}")


def main(seconds=None):
    """seconds=None: run forever (laptop). seconds=N: poll for N seconds then exit (GitHub Actions)."""
    offset = load("tg_offset.json", 0)
    end = time.time() + seconds if seconds else None
    print("review_bot running", f"for {seconds}s" if seconds else "forever")
    while end is None or time.time() < end:
        try:
            wait = 50 if end is None else max(1, min(50, int(end - time.time())))
            for u in tg("getUpdates", offset=offset, timeout=wait, allowed_updates=["message", "callback_query"]):
                offset = u["update_id"] + 1
                save("tg_offset.json", offset)
                handle(u)
        except Exception as e:
            print("poll error:", e)
            time.sleep(10)


if __name__ == "__main__":
    import os, sys
    if sys.argv[1:2] == ["--update"]:  # one tap/command forwarded by the Cloudflare webhook (cloud mode)
        handle(json.loads(os.environ["TG_UPDATE"]))
        sys.exit()
    main(int(sys.argv[2]) if len(sys.argv) > 2 and sys.argv[1] == "--once" else None)
