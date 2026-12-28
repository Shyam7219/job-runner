"""AI cover illustrations (no text in the image — our template draws the headline so spelling is always right).
Providers tried in order (all free, no card):
  1. FLUX 3 Klein on Hugging Face ZeroGPU Space (Elo ~1039, best free quality; ~2-3 images/day per HF account)
  2. Cloudflare Workers AI FLUX.2 klein-9b (official API, 10k neurons/day ≈ 6 images) -> flux-1-schnell
Returns a local PNG/JPG path, or None (pipeline then uses the plain designed card)."""
import base64, json, os, urllib.request
from pathlib import Path
from common import UA, env, http

# always a REAL-looking photograph: variety comes from subject, setting and composition, never from cartoon/3D styles
ART_STYLE = ("authentic real-life photograph, shot on a full-frame camera with a 35mm or 50mm lens, natural available light, "
             "true-to-life colours, realistic skin texture and imperfections, natural grain, candid and unposed, "
             "documentary / photojournalism feel, one clear focal point, the lower third calm and simple (a headline is overlaid there). "
             "NOT an illustration, NOT a 3D render, NOT cartoon, NOT CGI, no plastic skin, no oversaturated or neon colours, "
             "no fantasy elements, absolutely no text, letters, words, logos, watermarks or UI screenshots")

# photographic approaches the art director can draw on (inspiration, not a limit)
VISUALS = [
    ("candid_moment", "a candid real moment between people at work that captures the post's tension", "photojournalism, natural window light"),
    ("environmental_portrait", "one person in their real work environment whose expression carries the emotion", "environmental portrait, 50mm, shallow depth of field"),
    ("detail_macro", "a close-up of one real object or hands doing something that symbolises the problem", "macro photo, natural light, real textures"),
    ("desk_overhead", "an overhead view of a real, lived-in desk whose objects tell the story", "top-down photo, daylight, slightly messy and real"),
    ("wide_establishing", "a wide real scene (office floor, server room, metro, chai stall, meeting room) with a small human element", "wide-angle documentary photo"),
    ("over_shoulder", "an over-the-shoulder view of someone facing the situation (screen content blurred, unreadable)", "candid photo, natural light, bokeh"),
    ("street_india", "a real Indian city or office-commute scene that connects to the post's theme", "street photography, golden hour or overcast daylight"),
    ("still_life_metaphor", "a real physical still life that works as a metaphor (e.g. a cold cup of chai beside a laptop at 2 a.m.)", "natural light still-life photo, muted tones"),
]


def art_brief(post, template="", avoid=()):
    """Dynamic art direction: the LLM invents the visual concept that best fits THIS post's message and emotion.
    VISUALS is only an idea menu; recent looks are avoided so covers never feel repetitive."""
    from common import llm_json, load
    recent = [r for r in ((load("visual_log.json", []) or [])[-6:] + list(avoid)) if r]
    menu = "; ".join(f"{v[1]} ({v[2]})" for v in VISUALS)
    r = llm_json(f"""You are the art director of a top LinkedIn creator. Design the cover picture for this post.
1. Find the ONE idea a reader should get from the picture in under a second. It must show the post's ACTUAL subject
   (e.g. a cloud GPU bill -> servers / invoices / a finance review; notice periods -> a resignation handover; interviews ->
   an interview room), not just a mood. Someone seeing only the picture should guess the topic.
2. Invent a REAL PHOTOGRAPH that expresses exactly that for THIS post and its type ({template or 'general'}): a moment a
   photojournalist could actually capture. Vary subject, setting, framing and light, never the realism.
   Photo approaches for inspiration only, not a limit: {menu}
3. It must look clearly different (subject / setting / framing) from these recent covers: {recent or 'none yet'}
Rules: must look like a genuine photo taken by a person, not AI art: natural light, real textures, ordinary believable
people (often Indian, in Indian workplaces), real objects, no fantasy, no glowing effects, no floating objects, no
cartoon/3D/illustration, no perfect stock-photo smiles. Avoid the cliche of a tired person / empty office at night;
prefer daylight and varied places (meeting rooms, cafes, homes, commutes, factory floors, campuses) unless the post needs night. Scroll-stopping through a real, relatable moment. One clear
focal point, specific to the topic. No text, letters, logos, readable screens, or real people/brands.
POST:
{post}
Also give 5 stock-photo search queries (2-4 plain words each) that describe a VISIBLE real scene a photographer could
shoot: 2 literal (people/place of the post's subject, e.g. "job interview panel office"), 2 human emotion in that setting
(e.g. "nervous candidate interview"), 1 real-object metaphor. Never use words with another meaning on stock sites
(model, agent, token, pipeline, cloud, chain, transformer, vector, python, kernel); no brand or AI jargon.
JSON: {{"idea":"<=12 words","look":"<=6 words naming the shot, e.g. 'candid meeting room, window light'","scene":"40-70 word image prompt","queries":["...","...","..."]}}""",
                 "You are an award-winning art director.", temperature=1.0)
    art_brief.queries = [q for q in r.get("queries", []) if isinstance(q, str)][:5]
    return r.get("look", "custom"), r.get("scene", ""), r.get("idea", "")


art_brief.queries = []


# ---------------------------------------------------------------- real photos (Pexels, free, no attribution required)
def pexels(queries, per=12):
    """Portrait-ish real photos for the queries. Returns [{id, thumb, full, alt, by}]."""
    import urllib.parse
    from common import http
    out, seen = [], set()
    for q in queries:
        try:
            r = http("https://api.pexels.com/v1/search?" + urllib.parse.urlencode(
                {"query": q, "per_page": per, "orientation": "portrait", "size": "large"}),
                headers={"Authorization": env("PEXELS_API_KEY")}, timeout=30)
        except Exception as e:
            print(f"[pexels] {q}: {e}")
            continue
        for p in r.get("photos", []):
            if p["id"] not in seen:
                seen.add(p["id"])
                out.append({"id": p["id"], "thumb": p["src"]["medium"], "full": p["src"]["large2x"],
                            "alt": p.get("alt", ""), "by": p.get("photographer", ""), "q": q})
    return out


def pixabay(queries, per=20):
    """Pixabay: free real photos, no attribution required, key shown instantly at pixabay.com/api/docs after login."""
    import urllib.parse
    from common import http
    out = []
    for q in queries:
        try:
            r = http("https://pixabay.com/api/?" + urllib.parse.urlencode(
                {"key": env("PIXABAY_API_KEY"), "q": q, "image_type": "photo", "orientation": "vertical",
                 "per_page": per, "safesearch": "true", "order": "popular"}), timeout=30)
        except Exception as e:
            print(f"[pixabay] {q}: {e}")
            continue
        # cdn.pixabay.com sizes (_640 / _960_720) are not rate-limited like the pixabay.com/get links
        out += [{"id": f"px{h['id']}", "thumb": h["previewURL"].replace("_150.", "_640."),
                 "full": h["previewURL"].replace("_150.", "_960_720."),
                 "alt": h.get("tags", ""), "by": h.get("user", ""), "q": q} for h in r.get("hits", [])]
    return out


def stock(queries):
    """First provider with results: Pexels -> Pixabay (both free keys)."""
    for name, fn, ok in (("Pexels", pexels, env("PEXELS_API_KEY")), ("Pixabay", pixabay, env("PIXABAY_API_KEY"))):
        if ok:
            c = fn(queries)
            if c:
                for x in c:
                    x["src"] = name
                return c
    return []


def _fetch(url, timeout=60):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def vision_rank(post, idea, images_bytes, model="gemini-3.6-flash"):
    """Gemini looks at the candidate pictures and scores each 0-10 for: shows the post's subject, looks like a real
    natural photo (not AI/stock-cheesy), scroll-stopping, no visible text/logos. Returns list of scores (same order)."""
    import base64, json as _j
    from common import http
    parts = [{"text": f"""LinkedIn post (first 900 chars):\n{post[:900]}\nIntended picture idea: {idea}
Score EACH of the {len(images_bytes)} images 0-10 as the post's cover photo. Criteria, all required for a high score:
relevance (a viewer would guess the topic from the image), looks like a REAL natural photo (penalise AI-looking, plastic,
over-staged stock smiles), emotionally scroll-stopping, no readable text/logos/watermarks, a clear subject.
JSON: {{"scores":[n, ...]}} in image order."""}]
    for b in images_bytes:
        parts.append({"inline_data": {"mime_type": "image/jpeg", "data": base64.b64encode(b).decode()}})
    r = http(f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
             {"contents": [{"role": "user", "parts": parts}],
              "generationConfig": {"temperature": 0.1, "responseMimeType": "application/json"}},
             {"x-goog-api-key": env("GEMINI_API_KEY")}, timeout=180)
    txt = "".join(x.get("text", "") for x in r["candidates"][0]["content"]["parts"] if not x.get("thought"))
    s = _j.loads(txt).get("scores", [])
    return [float(x) for x in s][:len(images_bytes)]


VISION_MODELS = ["gemini-3.6-flash", "gemini-3.8-flash", "gemini-4-hydrogen"]
_DEAD = set()  # providers whose DAILY free quota is used up in this run: skip them instead of waiting


def _daily_out(e):
    s = str(e).lower()
    return "used up your daily" in s or "zerogpu" in s or "per day" in s or "quota" in s and "day" in s


def _gemini_vision(prompt, imgs):
    """Gemini vision with model fallback + backoff on 429/503 (free-tier per-minute limits)."""
    import base64 as b64m, json as _j, time as _t
    parts = [{"text": prompt}] + [{"inline_data": {"mime_type": "image/jpeg", "data": b64m.b64encode(b).decode()}} for b in imgs]
    err = None
    for attempt in range(2):
        for model in VISION_MODELS:
            if "gemini" in _DEAD:
                break
            try:
                r = http(f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
                         {"contents": [{"role": "user", "parts": parts}],
                          "generationConfig": {"temperature": 0.2, "responseMimeType": "application/json"}},
                         {"x-goog-api-key": env("GEMINI_API_KEY")}, timeout=180)
                return _j.loads("".join(x.get("text", "") for x in r["candidates"][0]["content"]["parts"] if not x.get("thought")))
            except Exception as e:
                err = e
                if _daily_out(e):
                    _DEAD.add("gemini")
        if "cf" not in _DEAD:
            try:  # free Cloudflare vision model when Gemini's per-minute / daily limit is hit
                return _cf_vision(prompt, imgs)
            except Exception as e:
                err = e
                if _daily_out(e):
                    _DEAD.add("cf")
        if {"gemini", "cf"} <= _DEAD:
            break
        _t.sleep(30)
    raise RuntimeError(f"vision failed: {str(err)[:200]}")


def _cf_vision(prompt, imgs, model="@cf/mistralai/mistral-small-3.1-24b-instruct"):
    import base64 as b64m, json as _j, re as _re
    content = [{"type": "text", "text": prompt + "\nReply with the JSON only."}] + [
        {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + b64m.b64encode(b).decode()}} for b in imgs]
    r = http(f"https://api.cloudflare.com/client/v4/accounts/{env('CF_ACCOUNT_ID')}/ai/run/{model}",
             {"messages": [{"role": "user", "content": content}], "max_tokens": 800},
             {"Authorization": f"Bearer {env('CF_API_TOKEN')}"}, timeout=180)
    txt = str((r.get("result") or {}).get("response", ""))
    dec = _j.JSONDecoder()
    for m in _re.finditer(r"\{", txt):  # first parseable JSON object in the reply
        try:
            obj, _ = dec.raw_decode(txt[m.start():])
            if isinstance(obj, dict):
                return obj
        except ValueError:
            import ast
            depth, end = 0, None
            for k, ch in enumerate(txt[m.start():]):  # python-dict style reply ({'scores': [...]})
                depth += (ch == "{") - (ch == "}")
                if depth == 0:
                    end = m.start() + k + 1
                    break
            try:
                obj = ast.literal_eval(txt[m.start():end]) if end else None
                if isinstance(obj, dict):
                    return obj
            except Exception:
                continue
    raise RuntimeError(f"cf vision: no JSON in {txt[:120]}")


def best_cover(post, template, out, avoid=()):
    """Retrieve -> rerank -> edit -> final judge.
    1. art brief + 5 search queries; real photos from Pixabay/Pexels (up to ~60) + 1 pure AI candidate in parallel
    2. Gemini vision scores every thumbnail (batches of 10) -> top 2 real photos
    3. Gemini looks at each top photo + the post and writes an edit instruction; FLUX 3 Klein edits the photo so it
       shows the post's subject and hooks the eye while staying a believable photo
    4. Gemini compares all finalists side by side (originals, edits, AI) and picks the one that best stops the scroll.
    Returns (path or None, look, source)."""
    from concurrent.futures import ThreadPoolExecutor
    from common import load, save
    look, scene, idea = art_brief(post, template, avoid)
    queries = art_brief.queries
    print(f"[art] {look} | {idea} | queries {queries}")
    tmp = Path(out).parent
    used = set(load("used_photos.json", []) or [])
    with ThreadPoolExecutor(4) as ex:
        ai_job = ex.submit(cover, scene, str(tmp / "cand_ai.png"))  # stage 1b: pure AI candidate
        cands = [c for c in stock(queries) if c["id"] not in used][:30] if queries else []

        def thumb(c):
            try:
                return c, _fetch(c["thumb"], 30)
            except Exception:
                return c, None
        thumbs = [(c, b) for c, b in ex.map(thumb, cands) if b]
        # stage 2: rerank every candidate with vision, 10 per call
        crit = f"""LinkedIn post (start):\n{post[:900]}\nPicture idea: {idea}
Score EACH image 0-10 as this post's cover. High scores need ALL of: a viewer would guess the post's topic from it,
it stops a scroll (a person, emotion, tension or a striking real detail), looks like a natural real photo, clear subject,
no readable text/logos/watermarks. Generic desk/coffee/laptop stock = max 4.
JSON: {{"scores":[n,...]}} in image order."""
        batches = [thumbs[k:k + 10] for k in range(0, len(thumbs), 10)]
        scored, no_vision = [], False
        try:
            for batch, res in zip(batches, ex.map(lambda bt: _gemini_vision(crit, [b for _, b in bt]), batches)):
                scored += list(zip(res.get("scores", []), batch))
            scored.sort(key=lambda x: -float(x[0]))
        except Exception as e:  # vision quota gone: Pixabay's own relevance order, no AI edits
            print(f"[rerank] vision unavailable ({str(e)[:80]}), using search order")
            no_vision = True
            scored = [(6, x) for x in thumbs]
        print(f"[rerank] {len(thumbs)} photos, top:", [(s, c["alt"][:35]) for s, (c, _) in scored[:4]])
        top = [c for s, (c, _) in scored[:2] if float(s) >= 6]  # only photos already on-topic are worth editing
        ai2_job = None
        if not top:  # stock had nothing on-topic: let a second, differently framed AI photo compete instead
            look2, scene2, _ = art_brief(post, template, list(avoid) + [look])
            ai2_job = ex.submit(cover, scene2, str(tmp / "cand_ai2.png"))
        finalists = []  # (label, path, source)
        for k, c in enumerate(top):
            p = str(tmp / f"cand_real{k}.jpg")
            try:
                Path(p).write_bytes(_fetch(c["full"]))
                finalists.append((f"real{k}", p, f"real photo · {c['src']}/{c['by']}", c))
            except Exception as e:
                print(f"[rerank] download failed: {e}")

        # stage 3: vision-guided edit of each top real photo
        def make_edit(f):
            label, p, src, c = f
            try:
                ins = _gemini_vision(f"""You art-direct a LinkedIn cover. Post (start):\n{post[:900]}\nIdea the cover must convey: {idea}
Look at this real photo and write ONE edit instruction (25-60 words) for an image-editing model that keeps it a
believable natural photograph but makes it clearly about THIS post and more eye-catching: change or add 1-3 concrete
elements (people's expression, an object, the setting, the lighting/contrast), keep the lower third simple.
The instruction must NOT ask for any text, words, labels, speech bubbles, model names, logos or readable screens.
JSON: {{"instruction":"..."}}""", [Path(p).read_bytes()]).get("instruction", "")
                ep, model = edit_photo(f"{ins} Keep it photorealistic and natural, true-to-life colours. Do not add any text, "
                                       f"letters, numbers, labels, speech bubbles or logos anywhere.", p,
                                       str(tmp / f"cand_edit_{label}.png"))
                return (f"edit_{label}", ep, f"{src} + AI edit ({model})", c) if ep else None
            except Exception as e:
                print(f"[edit] {label}: {e}")
                return None
        if not no_vision:
            finalists += [f for f in ex.map(make_edit, list(finalists)[:1]) if f]  # edit the best one (saves quota)
        ai = ai_job.result()
        if ai:
            finalists.append(("ai", ai, f"AI photo ({cover.last})", None))
        ai2 = ai2_job.result() if ai2_job else None
        if ai2:
            finalists.append(("ai2", ai2, f"AI photo ({cover.last})", None))
    if not finalists:
        return None, look, "none"
    # stage 4: final judge sees all finalists together
    if no_vision or len(finalists) == 1:
        win = finalists[0]
        label, p, src, c = win
        Path(out).write_bytes(Path(p).read_bytes())
        if c:
            save("used_photos.json", (list(used) + [c["id"]])[-500:])
        cover.last = src
        return out, look, src
    try:
        res = _gemini_vision(f"""Post (start):\n{post[:900]}\nIdea: {idea}
These {len(finalists)} images are candidate covers. Score each 0-10: would an Indian HR person, hiring manager, founder
or engineer stop scrolling AND instantly connect it to this post? Penalise anything that looks fake/AI-plastic,
distorted hands/faces, garbled text, or generic stock. JSON: {{"scores":[n,...],"why":"one line on the winner"}}""",
                             [Path(p).read_bytes() for _, p, _, _ in finalists])
        sc = [float(x) for x in res.get("scores", [])][:len(finalists)]
        print("[final]", [(f[0], s) for f, s in zip(finalists, sc)], "|", res.get("why", ""))
        win = finalists[max(range(len(sc)), key=lambda k: sc[k])] if sc else finalists[0]
    except Exception as e:
        print(f"[final] judge failed: {e}")
        win = finalists[0]
    label, p, src, c = win
    Path(out).write_bytes(Path(p).read_bytes())
    if c:
        save("used_photos.json", (list(used) + [c["id"]])[-500:])
    cover.last = src
    return out, look, src

def log_visual(name):
    from common import load, save
    save("visual_log.json", ((load("visual_log.json", []) or []) + [name])[-20:])


def _hf_space(space, api, data, timeout=300):
    """Call a Gradio Space via its REST API (POST -> event id -> SSE result). Returns the result list."""
    base = f"https://{space}.hf.space/gradio_api/call/{api}"
    h = {"Authorization": f"Bearer {env('HF_TOKEN')}"} if env("HF_TOKEN") else {}
    ev = http(base, {"data": data}, h, timeout=60)["event_id"]
    req = urllib.request.Request(f"{base}/{ev}", headers={"User-Agent": UA, **h})
    event = None
    with urllib.request.urlopen(req, timeout=timeout) as r:
        for raw in r:
            line = raw.decode(errors="replace").strip()
            if line.startswith("event:"):
                event = line[6:].strip()
            elif line.startswith("data:") and event in ("complete", "error"):
                payload = line[5:].strip()
                if event == "error":
                    raise RuntimeError(f"{space}: {payload[:300]}")
                return json.loads(payload)
    raise RuntimeError(f"{space}: stream ended without result")


def _download(url, out):
    h = {"Authorization": f"Bearer {env('HF_TOKEN')}"} if env("HF_TOKEN") else {}
    _, body = http(url, headers=h, raw=True, timeout=120)
    Path(out).write_bytes(body)
    return out


def flux3_klein(prompt, out):
    res = _hf_space("black-forest-labs-flux-3-image-klein", "generate",
                    [prompt, [], "Distilled (16 steps)", 0, True, 1088, 1360, 16, 1.0, False])
    img = res[0]
    url = img.get("url") if isinstance(img, dict) else img
    if isinstance(img, dict) and not url and img.get("path"):
        url = f"https://black-forest-labs-flux-3-image-klein.hf.space/gradio_api/file={img['path']}"
    return _download(url, out)


KLEIN = "black-forest-labs-flux-3-image-klein"


def _hf_upload(space, path):
    """Upload a local file to a Gradio Space; returns its server path."""
    b = os.urandom(12).hex()
    body = (f'--{b}\r\nContent-Disposition: form-data; name="files"; filename="in.jpg"\r\n'
            f"Content-Type: image/jpeg\r\n\r\n").encode() + Path(path).read_bytes() + f"\r\n--{b}--\r\n".encode()
    h = {"Content-Type": f"multipart/form-data; boundary={b}", "User-Agent": UA}
    if env("HF_TOKEN"):
        h["Authorization"] = f"Bearer {env('HF_TOKEN')}"
    req = urllib.request.Request(f"https://{space}.hf.space/gradio_api/upload", body, h)
    with urllib.request.urlopen(req, timeout=120) as r:
        return json.load(r)[0]


def flux3_edit(prompt, src, out):
    """Edit a real photo with FLUX 3 Klein (reference image + instruction)."""
    p = _hf_upload(KLEIN, src)
    res = _hf_space(KLEIN, "generate", [prompt, [{"image": {"path": p, "meta": {"_type": "gradio.FileData"}}, "caption": None}],
                                        "Distilled (16 steps)", 0, True, 1088, 1360, 16, 1.0, False])
    img = res[0]
    url = img.get("url") if isinstance(img, dict) else img
    if isinstance(img, dict) and not url and img.get("path"):
        url = f"https://{KLEIN}.hf.space/gradio_api/file={img['path']}"
    return _download(url, out)


def cloudflare_edit(prompt, src, out, model="@cf/black-forest-labs/flux-2-klein-9b"):
    acct, tok = env("CF_ACCOUNT_ID"), env("CF_API_TOKEN")
    b = os.urandom(12).hex()
    body = b"".join(f'--{b}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode()
                    for k, v in {"prompt": prompt, "width": "1088", "height": "1360"}.items())
    body += (f'--{b}\r\nContent-Disposition: form-data; name="input_image_0"; filename="in.jpg"\r\n'
             f"Content-Type: image/jpeg\r\n\r\n").encode() + Path(src).read_bytes() + f"\r\n--{b}--\r\n".encode()
    r = http(f"https://api.cloudflare.com/client/v4/accounts/{acct}/ai/run/{model}", body,
             {"Authorization": f"Bearer {tok}", "Content-Type": f"multipart/form-data; boundary={b}"}, timeout=180)
    b64 = (r.get("result") or {}).get("image")
    if not b64:
        raise RuntimeError(f"Cloudflare edit: {str(r)[:200]}")
    Path(out).write_bytes(base64.b64decode(b64))
    return out


def edit_photo(prompt, src, out):
    for name, fn in (("flux3-klein-edit", flux3_edit), ("cf-flux2-edit", cloudflare_edit)):
        if ("hf" if name.startswith("flux3") else "cf") in _DEAD:
            continue
        try:
            p = fn(prompt, src, out)
            if Path(p).stat().st_size > 10_000:
                return p, name
        except Exception as e:
            print(f"[edit] {name} failed: {str(e)[:150]}")
            if _daily_out(e):
                _DEAD.add("hf" if name.startswith("flux3") else "cf")
    return None, None


def cloudflare(prompt, out, model="@cf/black-forest-labs/flux-2-klein-9b"):
    acct, tok = env("CF_ACCOUNT_ID"), env("CF_API_TOKEN")
    if not (acct and tok):
        raise RuntimeError("Cloudflare not configured")
    url = f"https://api.cloudflare.com/client/v4/accounts/{acct}/ai/run/{model}"
    auth = {"Authorization": f"Bearer {tok}"}
    if "flux-2" in model:  # FLUX.2 models take multipart form input
        b = os.urandom(12).hex()
        fields = {"prompt": prompt, "width": "1088", "height": "1360"}
        body = b"".join(f'--{b}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode() for k, v in fields.items())
        body += f"--{b}--\r\n".encode()
        r = http(url, body, {**auth, "Content-Type": f"multipart/form-data; boundary={b}"}, timeout=180)
    else:
        r = http(url, {"prompt": prompt, "steps": 8}, auth, timeout=180)
    b64 = (r.get("result") or {}).get("image")
    if not b64:
        raise RuntimeError(f"Cloudflare: no image in response {str(r)[:200]}")
    Path(out).write_bytes(base64.b64decode(b64))
    return out


def cover(scene, out):
    """scene: short visual description from the LLM. Tries providers in order; returns path or None."""
    prompt = f"{scene}. {ART_STYLE}"
    for name, fn in [(n, f) for n, f in [("flux3-klein", lambda: flux3_klein(prompt, out)),
                     ("cf-flux2-klein-9b", lambda: cloudflare(prompt, out)),
                     ("cf-flux1-schnell", lambda: cloudflare(prompt, out, "@cf/black-forest-labs/flux-1-schnell"))]
                     if ("hf" if n.startswith("flux3") else "cf") not in _DEAD]:
        try:
            p = fn()
            if Path(p).stat().st_size > 10_000:
                print(f"[image] {name} ok")
                cover.last = name
                return p
        except Exception as e:
            print(f"[image] {name} failed: {str(e)[:200]}")
            if _daily_out(e):
                _DEAD.add("hf" if name.startswith("flux3") else "cf")
    return None


cover.last = ""

if __name__ == "__main__":
    import sys
    print(cover(sys.argv[1] if len(sys.argv) > 1 else
                "a focused young Indian AI engineer at night in a glass office, holographic data pipeline glowing in mint green "
                "between the engineer and a whiteboard of system diagrams, Pune city lights behind", "out/imgtest/cover_test.png"))


# ---------------------------------------------------------------- meme-style dialogue card (relatable pain)
MEME_TEMPLATES = {"relatable_pain", "red_flag", "hiring_signal", "india_workplace"}
MEME_PILLARS = {"interview_lesson", "hiring_process", "career_journey", "india_workplace", "communication_growth",
                "automation_lessons", "advice_for_juniors"}


def wants_meme(template, pillar):
    return template in MEME_TEMPLATES or pillar in MEME_PILLARS


def meme_script(post):
    """Up to 3 tries until every line is short enough to read in a glance."""
    best = None
    for _ in range(3):
        s = _meme_script(post)
        lines = [x for r in s.get("rows", []) + [s.get("final", [])] for x in r]
        long = [x for x in lines if len(str(x).split()) > 7 or str(x).lower().startswith(("they ", "he ", "she "))]
        if not long and len(lines) == 8:
            return s
        best = best or s
        print(f"[meme] retry, too long: {long[:2]}")
    return best


def _meme_script(post):
    """Escalating 'I did X -> we need Y' argument meme. Second pass = a 4-person reader panel that fixes anything
    a non-engineer wouldn't get in 2 seconds."""
    from common import llm_json
    draft = llm_json(f"""Turn the core pain of this LinkedIn post into a 4-row argument meme that EVERY reader relates to
in 2 seconds: candidates, HR/recruiters, hiring managers and founders all see their own week in it.
POST:
{post}
FORMAT (copy this logic exactly, it is what makes these memes viral):
- title: the shared situation, 2-6 words + colon, e.g. "Modern tech hiring process:", "Every interview loop:".
- LEFT = the person trying (candidate / employee / engineer). RIGHT = the person judging (interviewer / company / manager).
- Both sides SPEAK in direct speech, first person, like a real conversation: LEFT "I ...", RIGHT "We need ..." /
  "Just tell me ..." / "Sorry, ...". Never narration ("They said...", "They wanted...").
- rows 1-3: LEFT proudly states something reasonable they did/have; RIGHT moves the goalpost with a classic line.
  e.g. ["I have strong projects", "We need DSA"], ["I solved 1000 LeetCode", "We need experience"].
- final row: LEFT has done EVERYTHING asked -> RIGHT gives the ironic classic answer
  e.g. ["I have everything you asked for", "We're moving forward with other candidates"].
- Every line <= 7 words, everyday words a recruiter or founder understands. NO jargon, NO model names, NO acronyms
  except very common ones (AI, HR, DSA).
- Funny but fair: no insults, no company names, no swearing. Tie it to the post's real idea.
- left_who / right_who: short visual description (age, look, clothes), Indian office context.
JSON: {{"title":"...","left_who":"...","right_who":"...","rows":[["left","right"],["left","right"],["left","right"]],
"final":["left","right"]}}""", "You write the most relatable workplace memes in India.", temperature=0.9)
    try:
        fixed = llm_json(f"""Four readers check this meme script: an HR recruiter, a hiring manager, a startup founder and a
junior engineer, all in India. Would EACH of them get it in 2 seconds and smile or nod? Fix any line with jargon,
confusing roles (LEFT must be the one trying, RIGHT the one judging), weak escalation or a flat punchline. Keep the
format and the 7-word limit. Return the improved script in the same JSON shape.
SCRIPT: {draft}""", "You are a sharp meme editor.", temperature=0.4)
        if fixed.get("rows") and fixed.get("final"):
            return {**draft, **fixed}
    except Exception as e:
        print(f"[meme] review skipped: {e}")
    return draft


def _portrait(who, mood, facing, out, ref=None):
    """Realistic waist-up photo of one meme character; with ref, keep the same person and change the expression."""
    base = (f"candid realistic photo, waist-up, {who}, {mood}, very expressive face, body turned {facing}, "
            f"in a real Indian office, natural light, shallow depth of field, true-to-life colours, no text, no logos")
    if ref:
        p, _ = edit_photo(f"same person, same clothes and setting, now {mood}, very expressive. Photorealistic. No text.", ref, out)
        if p:
            return p
    return cover(base, out)


def meme_card(post, out_png):
    """Script -> 4 realistic portraits (2 people x 2 moods, the finals edited from the base for consistency) -> card.
    Returns (png or None, script)."""
    from concurrent.futures import ThreadPoolExecutor
    import render
    s = meme_script(post)
    if not (s.get("rows") and s.get("final")):
        return None, s
    tmp = Path(out_png).parent
    with ThreadPoolExecutor(2) as ex:
        fa = ex.submit(_portrait, s.get("left_who", "young Indian software engineer"), "arguing passionately, hands raised",
                       "to the right", str(tmp / "meme_a.png"))
        fb = ex.submit(_portrait, s.get("right_who", "senior Indian manager"), "shouting back, frowning", "to the left",
                       str(tmp / "meme_b.png"))
        a, b = fa.result(), fb.result()
    if not (a and b):
        return None, s
    with ThreadPoolExecutor(2) as ex:
        fa = ex.submit(_portrait, s.get("left_who"), "exasperated, throwing hands up in disbelief", "to the right",
                       str(tmp / "meme_a_end.png"), a)
        fb = ex.submit(_portrait, s.get("right_who"), "pointing firmly, smug and dismissive", "to the left",
                       str(tmp / "meme_b_end.png"), b)
        a_end, b_end = fa.result(), fb.result()
    png = render.render_meme(s, {"a": a, "b": b, "a_end": a_end, "b_end": b_end}, out_png)
    cover.last = "meme card"
    return str(png), s


# ---------------------------------------------------------------- dynamic image FORMAT per post
FORMATS = {
    "meme_dialogue": "4-row argument meme between two people, escalating to a punchline (hiring, workplace conflicts)",
    "expectation_reality": "two real photos: Expectation vs Reality (career moves, tools, jobs, AI hype vs truth)",
    "choice_meme": "one person rejects option A and happily picks option B (contrarian takes, better habits)",
    "photo_cover": "one strong real photo with the headline (stories, builds, emotional moments)",
    "tweet_card": "a tweet-style card with one punchy, quotable line (opinions, hot takes, lessons)",
}


def pick_format(post, template="", pillar=""):
    """LLM ranks the formats that fit THIS post; the best one not used in the last 3 posts wins."""
    from common import llm_json, load
    recent = [x for x in (load("format_log.json", []) or [])[-3:]]
    try:
        r = llm_json(f"""Pick the image formats that would make THIS LinkedIn post stop the scroll and feel instantly relatable.
Formats: {json.dumps(FORMATS)}
Post type: {template} / theme: {pillar}
POST:\n{post[:1500]}
Return the 3 best-fitting formats, best first. JSON: {{"ranked":["...","...","..."]}}""", "You are a viral content art director.", temperature=0.4)
        ranked = [f for f in r.get("ranked", []) if f in FORMATS]
    except Exception:
        ranked = []
    ranked += [f for f in FORMATS if f not in ranked]
    choice = next((f for f in ranked if f not in recent), ranked[0])
    print(f"[format] ranked {ranked[:3]} recent {recent} -> {choice}")
    return choice


def log_format(f):
    from common import load, save
    save("format_log.json", ((load("format_log.json", []) or []) + [f])[-20:])


def _two_photos(s, tmp, keys=("top_scene", "bottom_scene")):
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(2) as ex:
        fs = [ex.submit(cover, s.get(k, ""), str(tmp / f"fmt_{k}.png")) for k in keys]
        return [f.result() for f in fs]


def expect_card(post, out_png):
    import render
    from common import llm_json
    s = llm_json(f"""Make an "Expectation vs Reality" image for this post that everyone (candidates, HR, managers, founders)
relates to in 2 seconds. title: 2-6 words + colon. top/bottom captions <= 8 everyday words, no jargon. Labels default
"Expectation"/"Reality" (or a sharper pair like "On the JD"/"In the interview"). Scenes: realistic candid photo prompts
(Indian workplace, natural light, expressive people, no text in the photo).
POST:\n{post[:1500]}
JSON: {{"title":"...","top_label":"...","top":"...","bottom_label":"...","bottom":"...","top_scene":"...","bottom_scene":"..."}}""",
                 "You make the most relatable workplace memes in India.", temperature=0.9)
    a, b = _two_photos(s, Path(out_png).parent)
    if not (a and b):
        return None
    return str(render.render_expect(s, [a, b], out_png))


def choice_card(post, out_png):
    import render
    from common import llm_json
    s = llm_json(f"""Make a two-row "reject this / prefer that" image for this post: one person (same person in both rows)
turns away from option A and happily points at option B. Everyone in tech hiring/work should relate in 2 seconds.
title: 2-6 words + colon. reject/prefer: <= 8 everyday words each, no jargon.
who: short visual description of the person (Indian professional). 
POST:\n{post[:1500]}
JSON: {{"title":"...","reject":"...","prefer":"...","who":"..."}}""", "You make the most relatable workplace memes in India.", temperature=0.9)
    tmp = Path(out_png).parent
    a = _portrait(s.get("who", "Indian software engineer"), "turning away with a disgusted 'no' gesture, hand raised",
                  "to the right", str(tmp / "fmt_no.png"))
    if not a:
        return None
    b = _portrait(s.get("who"), "smiling and pointing approvingly, delighted", "to the right", str(tmp / "fmt_yes.png"), a)
    return str(render.render_choice(s, [a, b or a], out_png)) if b else None


def tweet_card(post, out_png, theme=0):
    import render
    from common import llm_json
    s = llm_json(f"""Write the single most quotable, screenshot-worthy line from this post (or a sharper version of its core idea)
that HR, managers, founders and engineers would all nod at. Max 30 words, plain English, can be 2 short lines.
meta: a 3-6 word tag like "Lesson from 4 years in tech".
POST:\n{post[:1500]}
JSON: {{"line":"...","meta":"..."}}""", "You write viral one-liners.", temperature=0.8)
    return str(render.render_tweet(s, out_png, theme))


def make_visual(fmt, post, template, out_png, theme, card, avoid=()):
    """Build the chosen format; any failure (quota, bad output) falls back to the photo cover, then a designed card.
    Returns (png, format_used, source)."""
    import render
    try:
        if fmt == "design":
            png, concept = design_visual(post, out_png, avoid)
            if png:
                log_visual(concept)
                return png, concept or "custom design", f"AI design · {cover.last}"
        png = {"meme_dialogue": lambda: meme_card(post, out_png)[0],
               "expectation_reality": lambda: expect_card(post, out_png),
               "choice_meme": lambda: choice_card(post, out_png),
               "tweet_card": lambda: tweet_card(post, out_png, theme)}.get(fmt, lambda: None)()
        if png:
            return png, fmt, fmt.replace("_", " ")
    except Exception as e:
        print(f"[format] {fmt} failed: {e}")
    photo, src = None, "designed card"
    try:
        photo, look, src = best_cover(post, template, str(Path(out_png).with_name(Path(out_png).stem + "_photo.jpg")), avoid)
        if photo:
            log_visual(look)
    except Exception as e:
        print(f"[cover] failed, designed card: {e}")
    render.render(card, out_png, theme=theme, bg_image=photo)
    return str(out_png), "photo_cover", src


# ---------------------------------------------------------------- fully dynamic design (no fixed formats)
DESIGN_SYSTEM = "You are a world-class creative director for viral LinkedIn visuals in India. You design in HTML/CSS."


def _sanitize(html_):
    import re as _re
    html_ = _re.sub(r"(?is)<script.*?</script>|<iframe.*?</iframe>|<link[^>]*>|<meta[^>]*>", "", html_)
    html_ = _re.sub(r"(?i)\son\w+\s*=\s*(\"[^\"]*\"|'[^']*')", "", html_)
    return _re.sub(r"(?i)https?://[^\s\"')]+", "", html_)  # no external resources


def design_visual(post, out_png, avoid=(), feedback=""):
    """The LLM invents the whole visual for THIS post: concept, layout (any number of panels/rows/labels), captions,
    colours, and 0-4 realistic photos with the exact emotion each person shows. We generate the photos (same person kept
    consistent via image editing), render the HTML, then a vision judge checks it; one revision if it scores low.
    Returns (png or None, concept)."""
    import render
    from common import llm_json, load
    from concurrent.futures import ThreadPoolExecutor
    recent = [r for r in ((load("visual_log.json", []) or [])[-6:] + list(avoid)) if r]
    spec = llm_json(f"""Design the single image for this LinkedIn post. Goal: stop the scroll in under a second and make
candidates, HR, managers and founders all feel "this is so me" -> they comment.
1. Find the post's core EMOTION and the moment that carries it (frustration, relief, irony, pride, fear, disbelief...).
2. Invent the visual concept that shows that emotion best for THIS post. Anything goes: a meme of your own design,
   a multi-panel story, a before/after, a single powerful photo, a chat/notification mock, a chart that tells a joke,
   a labelled photo, a quote card, a checklist on a photo... Never copy a famous meme's characters or pictures.
   It must look clearly different from these recent visuals: {recent or 'none'}.
3. Real emotions: people in photos are realistic Indian professionals with a specific, readable expression and body
   language (describe it precisely). Photos never contain text.
4. Write the layout as HTML/CSS for a 1080x1350 canvas (body content only, inline <style> allowed). Put photos as
   CSS backgrounds or <img> with src="{{{{IMG1}}}}", "{{{{IMG2}}}}"... Big readable text (captions >= 36px, titles
   >= 44px), max ~45 words of text in total, everyday words, no jargon. Leave the bottom 44px empty (a footer goes there).
   Text must never cover a person's face. Use NO numbers in the image unless that exact number is in the post.
   No scripts, no external URLs or fonts (use Inter/Arial/Impact).
{('FIX THESE ISSUES FROM THE LAST TRY: ' + feedback) if feedback else ''}
POST:
{post[:1800]}
JSON: {{"concept":"<=10 words","emotion":"...","images":[{{"id":"IMG1","prompt":"40-70 word realistic photo prompt with the exact expression","same_person_as":null}}],"html":"..."}}
images: 0-4 items; set "same_person_as":"IMG1" when a later photo shows the same person with a different emotion.""",
                    DESIGN_SYSTEM, temperature=1.0, max_tokens=8000)
    html_ = _sanitize(str(spec.get("html", "")))
    imgs = [x for x in spec.get("images", []) if isinstance(x, dict) and x.get("id")][:4]
    if not html_ or len(html_) < 80:
        return None, ""
    tmp = Path(out_png).parent
    got = {}

    def gen(x):
        p = str(tmp / f"dv_{x['id']}.png")
        return x["id"], cover(f"{x.get('prompt', '')}. {ART_STYLE}", p)
    with ThreadPoolExecutor(4) as ex:  # independent photos first, then same-person edits from their reference
        for k, p in ex.map(gen, [x for x in imgs if not x.get("same_person_as")]):
            got[k] = p
    for x in [x for x in imgs if x.get("same_person_as")]:
        ref = got.get(x["same_person_as"])
        p = str(tmp / f"dv_{x['id']}.png")
        ep, _ = edit_photo(f"Same person, same clothes and setting. {x.get('prompt', '')} Photorealistic. No text.", ref, p) \
            if ref else (None, None)
        got[x["id"]] = ep or cover(f"{x.get('prompt', '')}. {ART_STYLE}", p)
    if any(not got.get(x["id"]) for x in imgs):
        print("[design] photo generation failed")
        return None, spec.get("concept", "")
    for k, p in got.items():
        html_ = html_.replace("{{" + k + "}}", Path(p).resolve().as_uri())
    png = render._shoot(render._page("", f'<div style="position:absolute;inset:0 0 44px 0;overflow:hidden">{html_}</div>'),
                        out_png)
    if not feedback:  # vision check of the rendered design; one revision when it's weak
        try:
            v = _gemini_vision(f"""This is the image for a LinkedIn post. POST (start): {post[:700]}
Score 0-10: instantly understood, shows a real emotion, relatable to candidates/HR/managers/founders, text fully readable
(no overflow, no overlap, no cut-off, never covering a face), photos look natural, looks polished, no numbers that are
not in the post. JSON: {{"score":n,"issues":"short list"}}""",
                               [Path(png).read_bytes()])
            print(f"[design] {spec.get('concept')} score {v.get('score')} | {v.get('issues')}")
            if float(v.get("score", 10)) < 7:
                p2, c2 = design_visual(post, out_png, avoid, feedback=str(v.get("issues", "")))
                if p2:
                    return p2, c2
                Path(out_png).write_bytes(Path(png).read_bytes()) if Path(png) != Path(out_png) else None
        except Exception as e:
            print(f"[design] vision check skipped: {e}")
    return str(png), spec.get("concept", "")
