"""Render a card dict to a 1080x1350 PNG (best LinkedIn feed ratio) with headless Chrome. No pip deps."""
import html, os, subprocess, sys
from pathlib import Path
from common import ROOT, env

CHROME = env("CHROME_PATH", "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
THEMES = [  # bg, fg, accent, accent2, card, line
    ("#0B1020", "#F5F7FF", "#7CF29A", "#FFB86B", "#161C33", "#262E4D"),
    ("#FFF8EE", "#141414", "#FF4D2E", "#2E5BFF", "#FFFFFF", "#E8DCC8"),
    ("#0E2A23", "#F2FFF9", "#FFD84D", "#7FD1FF", "#163A31", "#245246"),
    ("#F3F5FF", "#0D1333", "#4B4DFF", "#FF3D7F", "#FFFFFF", "#D9DEF5"),
]


def _e(s):
    return html.escape(str(s or ""))


def _hl(s):
    """Highlight the last 1-2 words of a headline in the accent colour."""
    w = _e(s).split()
    k = 2 if len(w) > 5 else 1
    return " ".join(w[:-k]) + " <em>" + " ".join(w[-k:]) + "</em>" if len(w) > 1 else _e(s)


def body(card):
    st = card.get("style", "statement")
    if st == "list":
        items = "".join(f'<div class="item"><div class="n">{i}</div><div>{_e(t)}</div></div>'
                        for i, t in enumerate(card.get("items", [])[:6], 1))
        return f'<h1 style="font-size:76px">{_hl(card.get("headline"))}</h1><div class="items">{items}</div>'
    if st == "vs":
        col = lambda c, t, xs: f'<div class="col {c}"><h2>{_e(t)}</h2><ul>{"".join(f"<li>{_e(x)}</li>" for x in xs[:4])}</ul></div>'
        return (f'<h1 style="font-size:78px">{_hl(card.get("headline"))}</h1><div class="vs">'
                + col("l", card.get("left_title"), card.get("left", []))
                + col("r", card.get("right_title"), card.get("right", [])) + "</div>")
    kicker = f'<div class="kicker">{_e(card.get("kicker"))}</div>' if card.get("kicker") else ""
    return f'{kicker}<h1>{_hl(card.get("headline"))}</h1><div class="sub">{_e(card.get("sub"))}</div>'


def render(card, out_png, theme=0, bg_image=None):
    bg, fg, acc, acc2, cardbg, line = THEMES[theme % len(THEMES)]
    if bg_image:  # dark theme reads best over photos
        bg, fg, acc, acc2, cardbg, line = THEMES[0] if theme % 2 == 0 else THEMES[2]
        card = {**card, "style": "statement"}
        card.setdefault("sub", "")
    hlen = len(card.get("headline", ""))
    name = env("AUTHOR_NAME", "")
    page = (ROOT / "templates/card.html").read_text()
    for k, v in dict(BG=bg, FG=fg, ACC=acc, ACC2=acc2, CARD=cardbg, LINE=line,
                     H1=str(118 if hlen < 45 else 100 if hlen < 70 else 84), BODY=body(card), NAME=_e(name),
                     INITIALS="".join(p[0] for p in name.split()[:2]).upper(),
                     ROLE=_e(env("AUTHOR_ROLE", "AI Engineer · LLMs · RAG · Agents")),
                     BODYCLASS="hasimg" if bg_image else "",
                     H1IMG=str(80 if hlen < 45 else 68 if hlen < 70 else 58),
                     PHOTO='<div class="photo"></div><div class="shade"></div>' if bg_image else "",
                     BGIMG=Path(bg_image).resolve().as_uri() if bg_image else "").items():
        page = page.replace("{{" + k + "}}", v)
    out_png = Path(out_png).resolve()
    tmp = out_png.with_suffix(".html")
    tmp.write_text(page)
    subprocess.run([CHROME, "--headless=new", "--disable-gpu", "--hide-scrollbars", "--force-device-scale-factor=1",
                    "--window-size=1080,1350", "--virtual-time-budget=4000", f"--screenshot={out_png}", tmp.as_uri()],
                   check=False, capture_output=True, timeout=90)  # Chrome sometimes exits non-zero AFTER writing the PNG
    return out_png


def _shoot(page, out_png):
    out_png = Path(out_png).resolve()
    tmp = out_png.with_suffix(".html")
    tmp.write_text(page)
    if out_png.exists():
        out_png.unlink()
    subprocess.run([CHROME, "--headless=new", "--disable-gpu", "--hide-scrollbars", "--force-device-scale-factor=1",
                    "--window-size=1080,1350", "--virtual-time-budget=4000", f"--screenshot={out_png}", tmp.as_uri()],
                   check=False, capture_output=True, timeout=90)  # Chrome sometimes exits non-zero AFTER writing the PNG
    if not out_png.exists() or out_png.stat().st_size < 5000:
        raise RuntimeError("Chrome did not write the image")
    return out_png


_BASE = """<!doctype html><html><head><meta charset="utf-8"><style>*{box-sizing:border-box;margin:0;padding:0}
body{width:1080px;height:1350px;overflow:hidden;font-family:Inter,"Helvetica Neue",Arial,sans-serif}
.cap{font-family:Impact,"Arial Black",sans-serif;color:#fff;text-align:center;font-size:50px;line-height:1.1;
text-shadow:-3px -3px 0 #000,3px -3px 0 #000,-3px 3px 0 #000,3px 3px 0 #000,0 3px 0 #000,0 -3px 0 #000,3px 0 0 #000,-3px 0 0 #000}
.foot{position:absolute;left:0;right:0;bottom:0;height:42px;display:flex;align-items:center;justify-content:flex-end;
padding:0 22px;font-size:18px;color:#777;font-weight:600}%CSS%</style></head><body>%BODY%
<div class="foot">%FOOT%</div></body></html>"""


def _page(css, body):
    foot = _e(env("AUTHOR_NAME", "")) + " · " + _e(env("AUTHOR_ROLE", "AI Engineer · LLMs · RAG · Agents"))
    return _BASE.replace("%CSS%", css).replace("%BODY%", body).replace("%FOOT%", foot)


def render_expect(s, imgs, out_png):
    """Expectation vs Reality: two stacked real photos with big labels and outlined captions."""
    css = """body{background:#fff}.t{height:96px;display:flex;align-items:center;padding:0 30px;font-size:46px;font-weight:800;color:#111}
.row{position:relative;height:584px;margin:0 6px 6px;background-size:cover;background-position:center 25%}
.lab{position:absolute;top:18px;left:18px;background:#fff;color:#111;font-weight:900;font-size:34px;padding:8px 18px;border-radius:8px}
.row .cap{position:absolute;left:20px;right:20px;bottom:22px}"""
    body = f'<div class="t">{_e(s.get("title", ""))}</div>'
    for img, lab, cap in ((imgs[0], s.get("top_label", "Expectation"), s.get("top", "")),
                          (imgs[1], s.get("bottom_label", "Reality"), s.get("bottom", ""))):
        body += (f'<div class="row" style="background-image:url(\'{Path(img).resolve().as_uri()}\')">'
                 f'<div class="lab">{_e(lab)}</div><div class="cap">{_e(cap)}</div></div>')
    return _shoot(_page(css, body), out_png)


def render_choice(s, imgs, out_png):
    """Two-row choice meme (original): a person rejects one option and approves the other."""
    css = """body{background:#fff}.t{height:96px;display:flex;align-items:center;padding:0 30px;font-size:46px;font-weight:800;color:#111}
.row{display:flex;height:584px;margin:0 6px 6px}.ph{width:50%;background-size:cover;background-position:center 20%}
.tx{width:50%;display:flex;align-items:center;justify-content:center;padding:34px;font-size:52px;font-weight:800;line-height:1.15;color:#111;text-align:center}
.no .tx{background:#FDECEA}.yes .tx{background:#E8F7EE}"""
    body = f'<div class="t">{_e(s.get("title", ""))}</div>'
    for img, txt, cls in ((imgs[0], s.get("reject", ""), "no"), (imgs[1], s.get("prefer", ""), "yes")):
        body += (f'<div class="row {cls}"><div class="ph" style="background-image:url(\'{Path(img).resolve().as_uri()}\')"></div>'
                 f'<div class="tx">{_e(txt)}</div></div>')
    return _shoot(_page(css, body), out_png)


def render_tweet(s, out_png, theme=0):
    """Tweet-style statement card: one punchy line people screenshot and share (no image AI needed)."""
    dark = theme % 2 == 0
    bg, fg, sub = ("#0F1419", "#E7E9EA", "#8B98A5") if dark else ("#FFFFFF", "#0F1419", "#536471")
    name = env("AUTHOR_NAME", "")
    ini = "".join(p[0] for p in name.split()[:2]).upper()
    line = s.get("line", "")
    size = 74 if len(line) < 90 else 62 if len(line) < 150 else 52
    css = f"""body{{background:{bg};color:{fg}}}.w{{position:absolute;inset:0;display:flex;flex-direction:column;justify-content:center;padding:90px}}
.h{{display:flex;align-items:center;gap:22px;margin-bottom:46px}}.av{{width:96px;height:96px;border-radius:50%;background:#1D9BF0;color:#fff;
font-weight:900;font-size:40px;display:flex;align-items:center;justify-content:center}}.n b{{display:block;font-size:40px}}.n span{{font-size:32px;color:{sub}}}
.l{{font-size:{size}px;line-height:1.22;font-weight:600;white-space:pre-line}}.m{{margin-top:46px;font-size:30px;color:{sub}}}"""
    body = (f'<div class="w"><div class="h"><div class="av">{ini}</div><div class="n"><b>{_e(name)}</b>'
            f'<span>{_e(s.get("handle", "AI Engineer"))}</span></div></div><div class="l">{_e(line)}</div>'
            f'<div class="m">{_e(s.get("meta", ""))}</div></div>')
    return _shoot(_page(css, body), out_png)


def render_meme(script, faces, out_png):
    """Meme-style dialogue card: title + rows of (left, right) panels with outlined captions.
    faces: dict with 'a', 'b' (base photos) and optional 'a_end', 'b_end' (final-row reactions)."""
    rows = list(script["rows"]) + [script["final"]]
    n = len(rows)
    rowh = (1350 - 118 - 42 - 6 * n) // n
    crops = ["center 20%/cover", "center 18%/118%", "center 15%/132%", "center 20%/cover"]
    panels = ""
    for k, (lt, rt) in enumerate(rows):
        last = k == n - 1
        a = faces.get("a_end") if last and faces.get("a_end") else faces["a"]
        b = faces.get("b_end") if last and faces.get("b_end") else faces["b"]
        pos = crops[0] if last else crops[k % 3]
        for img, txt in ((a, lt), (b, rt)):
            panels += (f'<div class="p" style="background:url(\'{Path(img).resolve().as_uri()}\') {pos};background-repeat:no-repeat;'
                       f'background-color:#222"><div class="cap">{_e(txt)}</div></div>')
    title = script.get("title", "")
    page = (ROOT / "templates/meme.html").read_text()
    for k, v in dict(TITLE=_e(title), PANELS=panels, ROWH=str(rowh), TSIZE=str(54 if len(title) < 34 else 44),
                     CSIZE=str(36 if n <= 4 else 32), NAME=_e(env("AUTHOR_NAME", "")),
                     ROLE=_e(env("AUTHOR_ROLE", "AI Engineer · LLMs · RAG · Agents"))).items():
        page = page.replace("{{" + k + "}}", v)
    out_png = Path(out_png).resolve()
    tmp = out_png.with_suffix(".html")
    tmp.write_text(page)
    subprocess.run([CHROME, "--headless=new", "--disable-gpu", "--hide-scrollbars", "--force-device-scale-factor=1",
                    "--window-size=1080,1350", "--virtual-time-budget=4000", f"--screenshot={out_png}", tmp.as_uri()],
                   check=False, capture_output=True, timeout=90)  # Chrome sometimes exits non-zero AFTER writing the PNG
    return out_png


if __name__ == "__main__":  # quick visual test of all three styles
    demos = [
        {"style": "statement", "kicker": "Unpopular opinion", "headline": "Most RAG demos would fail in production",
         "sub": "Retrieval is easy. Permissions, citations and evaluation are the real job."},
        {"style": "list", "headline": "6 things I'd never do again with LLMs",
         "items": ["Ship without a golden set", "Trust one judge prompt", "Ignore latency budgets",
                   "Chunk by fixed tokens", "Skip permission filters", "Log nothing"]},
        {"style": "vs", "headline": "RAG vs fine-tuning: when each wins", "left_title": "RAG",
         "left": ["Facts change weekly", "Need citations", "Many data owners"], "right_title": "Fine-tune",
         "right": ["Fixed style or format", "Latency matters", "Narrow task"]},
    ]
    for i, c in enumerate(demos):
        print(render(c, ROOT / f"out/demo_{c['style']}.png", theme=i))


# ---------------------------------------------------------------- carousel (PDF document post = swipeable on LinkedIn)
CAROUSEL_CSS = """
@page{size:1080px 1350px;margin:0}
*{margin:0;padding:0;box-sizing:border-box}
body{font-family:Inter,-apple-system,Helvetica,sans-serif}
.s{width:1080px;height:1350px;padding:120px 96px 90px;display:flex;flex-direction:column;page-break-after:always;
   background:{{BG}};color:{{FG}};position:relative;overflow:hidden}
.main{flex:1;display:flex;flex-direction:column;justify-content:center}
.num{font-size:34px;font-weight:900;color:{{ACC}};letter-spacing:2px;margin-bottom:40px}
.cover h1{font-size:{{H1}}px;font-weight:900;line-height:1.06;letter-spacing:-2px}
h1 em{font-style:normal;color:{{ACC}}}
.cover .sub{margin-top:48px;font-size:42px;line-height:1.35;font-weight:500;opacity:.82}
h2{font-size:76px;font-weight:900;line-height:1.1;letter-spacing:-1.5px}
.body{margin-top:48px;font-size:46px;line-height:1.4;font-weight:500;opacity:.88}
.swipe{position:absolute;right:96px;bottom:200px;font-size:34px;font-weight:800;color:{{ACC}}}
.bar{position:absolute;left:0;bottom:0;height:12px;background:{{ACC}}}
.foot{display:flex;align-items:center;gap:24px;border-top:3px solid {{LINE}};padding-top:36px}
.av{width:76px;height:76px;border-radius:50%;background:{{ACC}};color:{{BG}};font-weight:900;font-size:32px;
    display:flex;align-items:center;justify-content:center}
.who b{display:block;font-size:34px}.who span{font-size:26px;opacity:.7}
.last h2{color:{{ACC}}}
"""


def render_carousel(card, slides, question, out_pdf, theme=0, bg_image=None):
    """Cover (from card) + content slides + closing question slide -> one PDF (LinkedIn document post)."""
    bg, fg, acc, acc2, cardbg, line = THEMES[theme % len(THEMES)]
    name = env("AUTHOR_NAME", "")
    role = env("AUTHOR_ROLE", "AI Engineer · LLMs · RAG · Agents")
    ini = "".join(p[0] for p in name.split()[:2]).upper()
    foot = f'<div class="foot"><div class="av">{ini}</div><div class="who"><b>{_e(name)}</b><span>{_e(role)}</span></div></div>'
    slides = [s for s in slides if isinstance(s, dict) and (s.get("title") or s.get("body"))][:8]
    total = len(slides) + 2
    bar = lambda i: f'<div class="bar" style="width:{int(1080 * i / total)}px"></div>'
    head = card.get("headline") or (slides[0]["title"] if slides else "")
    kicker = f'<div class="num">{_e(card.get("kicker"))}</div>' if card.get("kicker") else ""
    photo = (f'<div style="position:absolute;inset:0;background:url(\'{Path(bg_image).resolve().as_uri()}\') center/cover;z-index:0"></div>'
             f'<div style="position:absolute;inset:0;z-index:0;background:linear-gradient(180deg,rgba(0,0,0,0) 42%,{bg}D9 56%,{bg} 64%)"></div>'
             if bg_image else "")
    pages = [f'<section class="s cover">{photo}<div class="main" style="position:relative;z-index:1;{"justify-content:flex-end" if bg_image else ""}">{kicker}<h1>{_hl(head)}</h1>'
             f'<div class="sub">{_e(card.get("sub", ""))}</div></div><div class="swipe" style="z-index:1">Swipe →</div>'
             f'<div style="position:relative;z-index:1">{foot}</div>{bar(1)}</section>']
    for i, s in enumerate(slides, 2):
        pages.append(f'<section class="s"><div class="main"><div class="num">{i - 1:02d}</div><h2>{_e(s.get("title"))}</h2>'
                     f'<div class="body">{_e(s.get("body"))}</div></div>{foot}{bar(i)}</section>')
    pages.append(f'<section class="s last"><div class="main"><div class="num">YOUR TURN</div><h2>{_e(question)}</h2>'
                 f'<div class="body">Tell me in the comments.</div></div>{foot}{bar(total)}</section>')
    css = CAROUSEL_CSS
    for k, v in dict(BG=bg, FG=fg, ACC=acc, LINE=line, H1=str(112 if len(head) < 45 else 92)).items():
        css = css.replace("{{" + k + "}}", v)
    html_doc = ('<!doctype html><html><head><meta charset="utf-8"><link href="https://fonts.googleapis.com/css2?'
                'family=Inter:wght@500;700;800;900&display=swap" rel="stylesheet"><style>' + css + "</style></head><body>"
                + "".join(pages) + "</body></html>")
    out_pdf = Path(out_pdf).resolve()
    tmp = out_pdf.with_suffix(".html")
    tmp.write_text(html_doc)
    subprocess.run([CHROME, "--headless=new", "--disable-gpu", "--no-pdf-header-footer", "--virtual-time-budget=5000",
                    f"--print-to-pdf={out_pdf}", tmp.as_uri()], check=True, capture_output=True, timeout=90)
    return out_pdf, total
