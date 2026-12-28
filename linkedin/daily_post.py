"""Pipeline A — one post a day.
   python3 daily_post.py            generate + render + publish (POST_MODE=auto) or send for approval (POST_MODE=approve)
   python3 daily_post.py --dry-run  generate + render only, nothing published
   python3 daily_post.py --template a_vs_b --topic "agents vs workflows"
"""
import argparse, csv, datetime as dt, json, shutil
from common import OUT, ROOT, STATE, env, load, save, tg_document, tg_photo, tg_send
import generate, images, render

POSTS_LOG = generate.POSTS_LOG


def log(row):
    new = not POSTS_LOG.exists()
    with POSTS_LOG.open("a", newline="") as f:
        w = csv.DictWriter(f, ["date", "template", "lane", "hook", "score", "status", "url", "png"])
        if new:
            w.writeheader()
        w.writerow(row)


def _abs(path):
    return "" if not path else (path if str(path).startswith("/") else str(ROOT / path))


DRAFTS = STATE / "drafts"


def save_draft(dr):
    """Every draft keeps its own file so each Telegram button acts on ITS draft (not just the latest one)."""
    DRAFTS.mkdir(exist_ok=True)
    save(f"drafts/{dr['id']}.json", dr)
    latest = load("pending_post.json", None) or {}
    if dr.get("status", "pending") == "pending":
        save("pending_post.json", dr)
    elif latest.get("id") == dr["id"]:
        save("pending_post.json", None)
    for old in sorted(DRAFTS.glob("*.json"))[:-25]:  # keep the last 25 drafts
        for f in DRAFTS.glob(old.stem + "*"):
            f.unlink()


def get_draft(did=None):
    return load(f"drafts/{did}.json", None) if did else load("pending_post.json", None)


def waiting_drafts(n=5):
    out = []
    for f in sorted(DRAFTS.glob("*.json"), reverse=True) if DRAFTS.exists() else []:
        dr = json.loads(f.read_text())
        if dr.get("status", "pending") == "pending":
            out.append(dr)
    return out[:n]


def publish(draft):
    import li_api
    urn, url = li_api.post(draft["text"], _abs(draft["png"]), alt=draft.get("hook", ""),
                           pdf_path=_abs(draft.get("pdf")), doc_title=draft.get("doc_title", ""))
    log({**{k: draft.get(k, "") for k in ("date", "template", "lane", "hook", "score", "png")}, "status": "posted", "url": url})
    if draft.get("id"):
        draft["status"], draft["url"] = "posted", url
        save_draft(draft)
    tg_send(f"✅ Posted: {url}\n\n⏱ Next 90 min matter most: reply to every comment with a real answer or a follow-up question.\n"
            f"Likely comments (from the test panel) so you can reply fast:\n{draft.get('predicted', '')}")
    return url


def buttons(did):
    s = f":{did}" if did else ""
    return [[{"text": "🚀 Publish", "callback_data": "pub" + s}, {"text": "🔁 Rewrite", "callback_data": "regen" + s}],
            [{"text": "🎨 New image", "callback_data": "newimg" + s}, {"text": "📷 Real photo instead", "callback_data": "swapimg" + s}],
            [{"text": "⏭ Skip", "callback_data": "skippost" + s}]]


def send_pending(draft, caption="📝 Waiting for your approval"):
    tg_photo(_abs(draft["png"]), caption)
    if draft.get("pdf"):
        tg_document(_abs(draft["pdf"]), "Carousel preview")
    tg_send(draft["text"] + (f"\n\n— Test panel predicts —\n{draft['predicted']}" if draft.get("predicted") else "")
            + "\n\n✏️ /rewrite <how> · /edit <your text> (apply to the newest draft)", buttons(draft.get("id")))


def _gates(text):
    """Same honesty + expert gates as a fresh post, for text changed after generation."""
    import trends
    text, _ = generate.factcheck(text, [])
    text, _ = generate.expert_review(text, trends.tech_now())
    return text


def revise(note, did=None):
    """Rewrite the waiting draft following the user's instruction; keep its image."""
    import prompts
    from common import llm_json
    d = get_draft(did)
    if not d:
        return tg_send("No draft waiting. Tap 📝 New post.")
    new = generate._clean(llm_json(f"Rewrite this LinkedIn post following the author's instruction: {note}\n"
                                   f"Keep it honest: no new facts, numbers or stories about the author unless in his profile.\n"
                                   f"POST:\n{d['text']}\nJSON: {{\"text\":\"...\"}}", prompts.SYSTEM, temperature=0.6).get("text"))
    if len(new) < 300:
        return tg_send("❌ Rewrite came back empty. Try again with a different instruction.")
    d["text"] = _gates(new)
    save_draft(d)
    send_pending(d, f"🔁 Rewritten: {note}")


def edit_text(text, did=None):
    d = get_draft(did)
    if not d:
        return tg_send("No draft waiting. Tap 📝 New post.")
    d["text"] = text.strip()
    save_draft(d)
    problems = generate.lint(d["text"])
    send_pending(d, "✏️ Your text is in. " + (f"Notes (fix if you want): {problems[:3]}" if problems else "Looks clean."))


def new_image(switch=False, did=None):
    """🎨 New image: a completely new design for the same post (avoids the current concept)."""
    d = get_draft(did)
    if not d:
        return tg_send("No draft waiting. Tap 📝 New post.")
    DRAFTS.mkdir(exist_ok=True)
    out = DRAFTS / f"{d.get('id', 'latest')}.png"
    card = d.get("card") or {"style": "statement", "headline": d.get("doc_title") or d["hook"][:80]}
    png, used, src = images.make_visual("photo_cover" if switch else "design", d["text"], d.get("template", ""), str(out),
                                        dt.date.today().toordinal(), card, avoid=[d.get("visual", "")])
    if images._DEAD >= {"hf", "cf"}:
        tg_send("🎨 Today's free image AI quota is used up, so the picture is simpler. Try again tomorrow for a full design.")
    d.update({"visual": used, "image_model": src, "png": f"state/drafts/{d.get('id', 'latest')}.png"})
    save_draft(d)
    send_pending(d, f"🎨 New image · {used}")


# lint problems that must never go out without a human look (honesty / platform penalties)
BLOCKING = ("unverified numbers", "engagement bait", "contains link")


def run(dry=False, template=None, topic=None):
    r = generate.make(template, topic)
    b = r["best"]
    day_dir = OUT / r["date"]
    day_dir.mkdir(exist_ok=True)
    theme = dt.date.today().toordinal()
    photo, png = None, None
    if env("AI_IMAGES", "1") == "1":  # the AI designs a new visual for every post from its emotion; photo cover as fallback
        png, b["visual"], img_src = images.make_visual("design", b["text"], r["template"], str(day_dir / "card.png"), theme, b["card"])
    png = png or render.render(b["card"], day_dir / "card.png", theme=theme, bg_image=photo)
    pdf, pages = None, 0
    if env("CAROUSEL", "0") == "1" and len(b.get("slides") or []) >= 4:  # off: one scroll-stopping image only
        lines = [l for l in b["text"].strip().splitlines() if l.strip() and not l.strip().startswith("#")]
        question = next((l for l in reversed(lines) if l.strip().endswith("?")), "What would you add?")
        try:
            pdf, pages = render.render_carousel(b["card"], b["slides"], question, day_dir / "carousel.pdf", theme=theme, bg_image=photo)
        except Exception as e:
            print(f"[carousel] render failed, using image: {e}")
    predicted = "\n".join(f"• {x.get('who')}: {x.get('their_comment')}" for x in (b.get("panel") or {}).get("reactions", [])
                          if isinstance(x, dict) and x.get("their_comment"))[:1200]
    draft = {"date": r["date"], "template": r["template"], "lane": r["lane"], "hook": b["hook"], "text": b["text"],
             "score": b.get("score", ""), "lint": b["lint"], "png": str(png), "pdf": str(pdf) if pdf else "",
             "doc_title": b["card"].get("headline", "")[:200], "predicted": predicted, "model": b.get("model", ""),
             "card": b["card"], "photo": "", "visual": b.get("visual", ""),
             "image_model": (img_src if png and env("AI_IMAGES", "1") == "1" else "designed card")}
    (day_dir / "post.json").write_text(json.dumps({**r, "draft": draft}, indent=2, ensure_ascii=False, default=str))
    (day_dir / "post.txt").write_text(b["text"])
    print(f"\n----- {r['template']} | score {draft['score']} | {draft['model']} | lint {b['lint'] or 'ok'} -----\n{b['text']}"
          f"\n\nimage: {png}\ncarousel: {pdf or '-'} ({pages} pages)\n\npredicted comments:\n{predicted}")
    if dry:
        return draft
    try:
        import li_api
        _, days = li_api.token()
        if days < 7:
            tg_send(f"⚠️ LinkedIn login expires in {days:.0f} days. Send /renew here to renew it from your phone.")
    except Exception as e:
        tg_send(f"⚠️ LinkedIn: {e}")
    blocking = [x for x in b["lint"] if x.startswith(BLOCKING)]
    mode = env("POST_MODE", "auto")
    if mode == "approve" or blocking:
        DRAFTS.mkdir(exist_ok=True)
        did = draft["id"] = dt.datetime.now().strftime("%m%d%H%M%S")
        draft["status"] = "pending"
        shutil.copy(png, DRAFTS / f"{did}.png")
        draft["png"] = f"state/drafts/{did}.png"
        if pdf:
            shutil.copy(pdf, DRAFTS / f"{did}.pdf")
            draft["pdf"] = f"state/drafts/{did}.pdf"
        if photo:
            shutil.copy(photo, DRAFTS / f"{did}_photo.jpg")
            draft["photo"] = f"state/drafts/{did}_photo.jpg"
        save_draft(draft)
        why = f"⚠️ Held for review: {blocking}\n" if blocking else ""
        quota = ("\n⚠️ Free image-AI quota used up today: picture chosen without AI checks. Tap 🎨 New image tomorrow "
                 "for a better one.") if images._DEAD else ""
        send_pending(draft, f"{why}📝 New post ({r['template']})\n✍️ {draft['model']} · 🎨 {draft['image_model']}{quota}")
        log({**{k: draft[k] for k in ("date", "template", "lane", "hook", "score", "png")}, "status": "pending", "url": ""})
    else:
        try:
            publish(draft)
        except Exception as e:
            log({**{k: draft[k] for k in ("date", "template", "lane", "hook", "score", "png")}, "status": f"failed: {e}"[:200], "url": ""})
            tg_send(f"❌ Auto-post failed: {e}\nDraft saved in {day_dir}")
            raise
    return draft


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--template")
    ap.add_argument("--topic")
    a = ap.parse_args()
    run(a.dry_run, a.template, a.topic)
