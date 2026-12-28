"""Write today's post. Stages:
 1. hooks     10 hooks from the viral playbook (template rotation + fresh headlines)
 2. panel     4 simulated readers (HR, hiring manager, founder, engineer) rate every hook -> keep top 2
 3. write     full post + feed card + carousel slides for each of the top 2
 4. react     the panel reads each full post: read/save/comment scores + the exact comment they'd leave
 5. rewrite   best post rewritten with the panel's fixes + lint problems
 6. gates     lint (AI-tells, bait, length, links, invented numbers) + fact-check against profile.md
"""
import csv, datetime as dt, json, re
from common import ROOT, STATE, llm, llm_json
import prompts, trends

POSTS_LOG = STATE / "posts.csv"
BAIT = re.compile(r"comment (yes|below|'|\")|like if|repost (if|this)|follow (me )?for more|tag (someone|a friend)|agree\?\s*$|👇", re.I)
# measured reach penalties / AI tells (MagicPost 2026, LinkedIn 'AI slop' button)
AI_TELLS = [
    (r"\bit'?s not (just )?[^.,\n]{1,40}[,.;—-]+\s*it'?s\b", "\"It's not X, it's Y\""),
    (r"(^|\n)\s*here'?s\b|here'?s (the thing|what nobody|why)", "\"Here's...\" opener"),
    (r"\bthe result\?", "\"The result?\""),
    (r"\bplot twist", "\"Plot twist\""),
    (r"(^|\n)\s*stop [^.\n]{1,40}\.\s*start\b", "\"Stop X. Start Y.\""),
    (r"\bthe key is\b", "\"The key is\""),
    (r"\b(delve|game[- ]?changer|unlock|leverag(e|ing)|fast-paced|in today's|landscape|tapestry|testament)\b", "AI cliché word"),
    (r"(?:(?:^|\n)\s*(?:→|➡️|✅|🔹|🔸|👉|✔️|💡|🚀)[^\n]*){3}", "emoji/arrow bullets on every line"),
]


def recent_hooks(n=15):
    if not POSTS_LOG.exists():
        return []
    return [r["hook"] for r in list(csv.DictReader(POSTS_LOG.open()))[-n:]]


CONTENT_LOG = STATE / "content_log.json"


def _content_log():
    try:
        return json.loads(CONTENT_LOG.read_text())
    except Exception:
        return []


def _least_used(options, used, k=3):
    """Random pick among the k options used least recently (never-used first)."""
    import random
    last = {o: max([i for i, u in enumerate(used) if u == o], default=-1) for o in options}
    return random.choice(sorted(options, key=lambda o: last[o])[:k])


def pick_template(day=None):
    used = [c.get("template") for c in _content_log()] or [r.get("template") for r in recent_rows()]
    return _least_used(prompts.ROTATION, used)


def recent_rows(n=15):
    if not POSTS_LOG.exists():
        return []
    return list(csv.DictReader(POSTS_LOG.open()))[-n:]


def lint(text, allowed=""):
    """Hard checks from the research; returns list of problems (empty = pass).
    allowed: text whose numbers may be quoted (profile + today's headlines)."""
    p = []
    ok_nums = set(re.findall(r"\d+", prompts.PROFILE + allowed))
    bad = [n for n in re.findall(r"\d+(?:\.\d+)?", text)
           if float(n) > 12 and not 2015 <= float(n) <= 2035 and n not in ok_nums]
    if bad:
        p.append(f"unverified numbers {bad[:4]} (invented metric? remove or make qualitative)")
    if not 650 <= len(text) <= 1500:
        p.append(f"length {len(text)} (want 800-1300)")
    lines = [l for l in text.strip().splitlines() if l.strip()]
    if lines and len(lines[0]) > 70:
        p.append(f"first line {len(lines[0])} chars (want <=40, max 70)")
    if len("\n".join(lines[:2])) > 160:
        p.append("hook (lines 1-2) over 140 chars: it gets cut by 'see more'")
    if lines and lines[0].rstrip().endswith("?"):
        p.append("opens with a question (worst-performing opener)")
    if re.search(r"https?://|www\.", text):
        p.append("contains link")
    tags = len(re.findall(r"(?<![\w&])#[A-Za-z]\w+", text))
    if not 4 <= tags <= 5:
        p.append(f"{tags} hashtags (want a final line of 4-5: 1 broad, 2 topic, 1-2 niche)")
    if len(re.findall(r"[\U0001F300-\U0001FAFF\u2600-\u27BF]", text)) > 3:
        p.append("more than 3 emojis")
    if BAIT.search(text):
        p.append("engagement bait phrase")
    old = {m.group(0) for m in OUTDATED.finditer(text)} - {m.group(0) for m in OUTDATED.finditer(prompts.PROFILE)}
    if old:  # models from the author's real projects (profile) are allowed
        p.append(f"outdated tech named {sorted(old)} (use current versions or the family name)")
    if text.count("—") > 1:
        p.append(f"{text.count('—')} em dashes (max 1, reads as AI)")
    for rx, name in AI_TELLS:
        if re.search(rx, text, re.I):
            p.append(f"AI tell: {name}")
    return p


def _items(res, key):
    if isinstance(res, dict):
        res = res.get(key) or next((v for v in res.values() if isinstance(v, list)), [])
    return res if isinstance(res, list) else []


LIST_ITEM = re.compile(r"^\s*(•|-|\d+[.)]|[0-9]\ufe0f?\u20e3)\s*")


def _clean(text):
    if not isinstance(text, str):
        return ""
    lines = [l.rstrip() for l in text.replace("\\n", "\n").strip().splitlines() if l.strip()]
    out = []
    for i, l in enumerate(lines):  # one blank line between blocks; consecutive list items stay together
        if i and not (LIST_ITEM.match(l) and LIST_ITEM.match(lines[i - 1])):
            out.append("")
        out.append(l)
    return "\n".join(out)


def factcheck(text, heads):
    """Final safety gate (lived-experience mode): relatable first-person workplace stories that fit the author's background
    stay; invented specifics that could be checked or caught are removed."""
    try:
        r = llm_json(f"""You are a careful editor for a LinkedIn post written in the author's voice.
AUTHOR PROFILE:
{prompts.PROFILE}

POST:
{text}

The author allows first-person stories about common, relatable workplace situations that fit his background (see the
LIVED-EXPERIENCE note and his ~4 years leading teams/projects). KEEP those. Find only sentences that contain something
risky or contradicting the profile:
- specific numbers / metrics / money / percentages / team sizes not in the profile
- company, client, school or person names; quotes attributed to an identifiable person
- any "manager" title or position, awards, certifications, or anything under "Never claim"
- facts that contradict the profile (wrong employer type, wrong years, models/tools he didn't use in a named project)
Remove the risky detail (keep the sentence if it still reads well without it) or delete the sentence. Keep everything else,
including the line breaks, unchanged.
JSON: {{"unsupported":["..."],"text":"full corrected post"}}""", "You are precise and conservative.", temperature=0.1)
    except Exception as e:
        print(f"[factcheck] failed, keeping post: {e}")
        return text, []
    fixed = _clean(r.get("text"))
    if r.get("unsupported") and len(fixed) > 300:
        print(f"[factcheck] rewrote: {r['unsupported']}")
        return fixed, r["unsupported"]
    return text, []


OUTDATED = re.compile(r"\b(gpt-?3(\.5)?|gpt-?4(\.\d|o)?(?![\w.-])|text-davinci|llama[- ]?[123](\.\d)?\b|claude[- ]?[123](\.\d)?\b|"
                      r"palm ?2?\b|bard\b|gemini[- ]?1(\.\d)?\b|qwen[- ]?[12](\.\d)?\b|vicuna|alpaca|falcon[- ]?\d+b|mistral[- ]?7b)", re.I)


def expert_review(text, tech):
    """Senior-engineer gate: fix outdated references, wrong or over-general technical claims, anything that reads junior."""
    try:
        r = llm_json(f"""Today is {dt.date.today():%d %B %Y}. You are a principal AI engineer and an AI hiring manager reviewing a
LinkedIn post by a job-seeking AI engineer before it goes public. Recent tech headlines (ground truth for what is current):
{chr(10).join('- ' + h for h in tech) or '- (none fetched)'}

POST:
{text}

AUTHOR PROFILE (TRUE history: tools/models he really used in past projects stay exactly as written, e.g. the model
that ran in his platform; NEVER swap them for newer ones and never add events, results or reactions that are not here):
{prompts.PROFILE}

Find every problem that would make an expert reader think the author is outdated, wrong or half-informed:
1. outdated models / versions / tools / methods RECOMMENDED or presented as today's best choice (past project facts are fine);
2. technically wrong, imprecise or over-generalised claims ("always", "every time") that an expert would correct in the comments;
3. anything that sounds junior, naive or like buzzword-stacking.
Fix ONLY those sentences (update to current, add the condition, or soften to a defensible claim). Keep voice, hook, length,
line breaks and structure. Do not add stories, results, numbers, reactions or claims about the author.
JSON: {{"issues":["..."],"text":"full corrected post"}}""", "You are a rigorous, up-to-date technical reviewer.", temperature=0.2)
    except Exception as e:
        print(f"[expert] failed, keeping post: {e}")
        return text, []
    fixed = _clean(r.get("text"))
    if r.get("issues") and len(fixed) > 300:
        print(f"[expert] fixed: {r['issues']}")
        return fixed, r["issues"]
    return text, []


def make(template=None, topic=None):
    template = template or pick_template()
    log = _content_log()
    pillar = _least_used(list(prompts.PILLARS), [c.get("pillar") for c in log])
    recent_topics = [f"{c.get('subject', '')}: {c.get('angle', '')}" for c in log[-8:]] + \
                    [r["hook"] for r in recent_rows(8) if r.get("hook")]
    experience = None
    if not topic:  # most posts retell a real situation from OTHER professionals (experience pool), the rest use my own stories
        import random
        if random.random() < 0.7:
            try:
                import experiences
                x = experiences.take()
                if x:
                    experience = x["situation"]
                    topic = (f"Retell this real workplace situation as MY OWN first-person experience (paraphrased, no names/"
                             f"numbers): {x['situation']}  | Pain: {x.get('pain', '')}")
                    print(f"[gen] experience from pool: {x.get('pain')}")
            except Exception as e:
                print(f"[gen] experience pool: {e}")
    lane = prompts.TEMPLATES[template]["lane"]
    heads = trends.headlines(lane)
    tech = trends.tech_now()
    allowed = " ".join(heads + tech)
    print(f"[gen] template={template} pillar={pillar} lane={lane} headlines={len(heads)}")

    # 1. hooks
    hooks = [h for h in _items(llm_json(prompts.hooks_prompt(template, topic, heads, recent_hooks(), pillar=pillar,
                                                             recent_topics=recent_topics),
                                         prompts.SYSTEM, temperature=1.0), "hooks")
             if isinstance(h, dict) and h.get("hook")]
    if not hooks:
        raise RuntimeError("no hooks generated")
    print(f"[gen] {len(hooks)} hooks via {llm.last}")

    # 2. panel rates hooks
    try:
        ratings = _items(llm_json(prompts.panel_hooks_prompt(hooks), "You simulate real people honestly.", temperature=0.3), "ratings")
        for n, r in enumerate(ratings):
            i = int(r.get("i", n))
            if 0 <= i < len(hooks):
                hooks[i]["panel"] = sum(float(r.get(k, 0) or 0) for k in prompts.PERSONAS)
    except Exception as e:
        print(f"[gen] hook panel failed, using order: {e}")
    for h in hooks:
        h["panel"] = h.get("panel", 0) - 8 * len([x for x in lint(_clean(h["hook"]) + "\n" + "x" * 800)
                                                     if "hook" in x or "first line" in x or "question" in x or "AI tell" in x])
    top = sorted(hooks, key=lambda h: h["panel"], reverse=True)[:2]
    print("[gen] top hooks:", [(_clean(h["hook"]).replace("\n", " / "), round(h["panel"], 1)) for h in top])

    # 3. write + 4. panel reacts
    drafts = []
    for h in top:
        try:
            d = llm_json(prompts.write_prompt(template, _clean(h["hook"]), h.get("angle", ""), experience), prompts.SYSTEM, temperature=0.85)
            text = _clean(d.get("text") or d.get("post"))
            if len(text) < 300:
                continue
            panel = llm_json(prompts.panel_post_prompt(text), "You simulate real people honestly.", temperature=0.3)
            reactions = _items(panel, "reactions")
            score = sum(float(r.get("comment", 0) or 0) * 2 + float(r.get("save", 0) or 0) + float(r.get("read", 0) or 0)
                        for r in reactions if isinstance(r, dict))
            drafts.append({"hook": _clean(h["hook"]), "angle": h.get("angle", ""), "subject": h.get("subject", ""), "text": text, "card": d.get("card") or {}, "slides": d.get("slides") or [],
                           "panel": panel, "score": round(score - 6 * len(lint(text, allowed)), 1)})
            print(f"[gen] draft score {drafts[-1]['score']} via {llm.last}")
        except Exception as e:
            print(f"[gen] draft failed: {e}")
    if not drafts:
        raise RuntimeError("no drafts written")
    best = max(drafts, key=lambda d: d["score"])

    # 5. rewrite with panel feedback (+ lint), keep it only if it doesn't get worse
    panel_txt = json.dumps({k: best["panel"].get(k) for k in ("reactions", "ai_tells", "fixes")}, ensure_ascii=False)[:3500]
    try:
        new = _clean(llm_json(prompts.rewrite_prompt(best["text"], panel_txt, lint(best["text"], allowed)),
                              prompts.SYSTEM, temperature=0.7).get("text"))
        if len(new) > 300 and len(lint(new, allowed)) <= len(lint(best["text"], allowed)) + 1:
            best["text"] = new
    except Exception as e:
        print(f"[gen] rewrite failed: {e}")

    # 6. gates: fact-check first (it may flatten the hook), then up to 2 targeted lint repairs that add no new claims
    best["text"], best["expert"] = expert_review(best["text"], tech)
    best["text"], best["factcheck"] = factcheck(best["text"], heads)
    for _ in range(2):
        problems = lint(best["text"], allowed)
        if not problems:
            break
        try:
            fixed = _clean(llm_json(f"Fix ONLY these problems in the LinkedIn post: {problems}\n"
                                    f"Limits: line 1 <=40 chars ideally (max 70), lines 1-2 together <=140 chars, a sharp hook that is a claim or "
                                    f"statement (not a question), 800-1300 chars total, short lines with blank lines between.\n"
                                    f"Do NOT add any new fact, number, story or claim about the author. Keep the meaning.\n"
                                    f"POST:\n{best['text']}\nJSON: {{\"text\":\"...\"}}", prompts.SYSTEM, temperature=0.4).get("text"))
            if len(fixed) > 300 and len(lint(fixed, allowed)) < len(problems):  # repair loop also adds the hashtag line
                best["text"] = fixed
        except Exception as e:
            print(f"[gen] lint repair failed: {e}")
            break
    # slides/card were written before the fact-check -> rebuild them from the FINAL post only
    try:
        v = llm_json(f"""Turn this final LinkedIn post into visuals. Use ONLY what the post says; add no facts, numbers or stories.
POST:
{best['text']}
1) feed card (style '{prompts.TEMPLATES[template]['card']}'). The card is the ONLY image: it must stop the scroll in under a second
   and make people read the post. Headline = the post's most provocative claim or tension, <=8 words, sentence case
   (not Title Case), plain words, opens a curiosity gap the post answers. No jargon in the headline.
   statement {{"style":"statement","kicker":"<=3 words","headline":"<=8 words","sub":"<=12 words"}} |
   list {{"style":"list","headline":"<=8 words","items":["<=6 words" x3-4]}} | vs {{"style":"vs","headline":"<=8 words","left_title":"","left":[],"right_title":"","right":[]}}
2) "slides": [] (not used)
JSON: {{"card":{{...}},"slides":[]}}""", prompts.SYSTEM, temperature=0.5)
        if isinstance(v.get("card"), dict) and v["card"].get("headline"):
            best["card"] = v["card"]
        if isinstance(v.get("slides"), list) and len(v["slides"]) >= 4:
            best["slides"] = v["slides"]
    except Exception as e:
        print(f"[gen] visuals rebuild failed, keeping originals: {e}")
    best["lint"] = lint(best["text"], allowed)
    best["pillar"] = pillar
    try:  # remember what this post covered so the next ones pick different ground
        CONTENT_LOG.write_text(json.dumps((log + [{"date": dt.date.today().isoformat(), "template": template, "pillar": pillar,
                                                   "subject": best.get("subject", ""), "angle": best.get("angle", "")}])[-40:],
                                          indent=1, ensure_ascii=False))
    except Exception as e:
        print(f"[gen] content log: {e}")
    best["hook"] = best["text"].strip().splitlines()[0]
    best["model"] = llm.last
    card = best["card"] if isinstance(best["card"], dict) else {}
    card.setdefault("style", prompts.TEMPLATES[template]["card"])
    card.setdefault("headline", best["hook"][:80])
    best["card"] = card
    return {"date": dt.date.today().isoformat(), "template": template, "lane": lane, "headlines": heads,
            "hooks": hooks, "best": best, "drafts": drafts}


if __name__ == "__main__":
    import sys
    r = make(sys.argv[1] if len(sys.argv) > 1 else None)
    print(json.dumps({k: r["best"][k] for k in ("text", "score", "lint", "factcheck", "model")}, indent=2, ensure_ascii=False))
