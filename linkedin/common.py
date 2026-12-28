"""Shared config, HTTP, LLM and Telegram helpers. Stdlib only (Python 3.10+)."""
import json, os, re, time, urllib.error, urllib.parse, urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "out"
STATE = ROOT / "state"
OUT.mkdir(exist_ok=True)
STATE.mkdir(exist_ok=True)

_env = ROOT / ".env"
if _env.exists():
    for line in _env.read_text().splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            k, v = line.split("=", 1)
            v = re.split(r"\s+#", v, 1)[0]  # allow trailing '# note' after a value
            os.environ.setdefault(k.strip(), v.strip().strip('"'))

# settings changed from Telegram (/settings) arrive from the Cloudflare Worker as BOT_SETTINGS JSON
BOT = json.loads(os.environ.get("BOT_SETTINGS") or "{}")
for _k, _v in {"POST_MODE": BOT.get("mode"), "COMMENTS_PER_RUN": BOT.get("comments"), "AI_IMAGES": BOT.get("ai_images")}.items():
    if _v not in (None, ""):
        os.environ[_k] = str(_v)
env = os.environ.get
UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"


# ---------------------------------------------------------------- HTTP
def http(url, data=None, headers=None, method=None, timeout=90, raw=False):
    """JSON in/out by default. data: dict -> JSON body, bytes -> raw body."""
    h = {"User-Agent": UA, **(headers or {})}
    if isinstance(data, dict):
        data = json.dumps(data).encode()
        h.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=data, headers=h, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = r.read()
            if raw:
                return r, body
            return json.loads(body) if body.strip() else {}
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"HTTP {e.code} {url.split('?')[0]}: {e.read()[:600].decode(errors='replace')}") from None


# ---------------------------------------------------------------- LLM
# Free models ranked by Arena creative-writing (22 Nov 2026): gemini-4-hydrogen #8, gemini-3.8-flash #10, gpt-oss-120b #276.
DEFAULT_CHAIN = "gemini:gemini-4-hydrogen,gemini:gemini-3.8-flash,gemini:gemini-3.6-flash,groq:openai/gpt-oss-120b,groq:qwen/qwen3.8-27b"
_dead = set()  # models that failed hard this run (404/quota) -> skip


def _call(provider, model, prompt, system, temperature, max_tokens, json_mode):
    if provider == "groq":
        r = http("https://api.groq.com/openai/v1/chat/completions",
                 {"model": model, "temperature": temperature, "max_tokens": max_tokens,
                  **({"response_format": {"type": "json_object"}} if json_mode else {}),
                  "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}]},
                 {"Authorization": f"Bearer {env('GROQ_API_KEY')}"})
        return r["choices"][0]["message"]["content"]
    if provider == "gemini":
        cfg = {"temperature": temperature, "maxOutputTokens": max_tokens}
        if json_mode:
            cfg["responseMimeType"] = "application/json"
        r = http(f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
                 {"systemInstruction": {"parts": [{"text": system}]},
                  "contents": [{"role": "user", "parts": [{"text": prompt}]}], "generationConfig": cfg},
                 {"x-goog-api-key": env("GEMINI_API_KEY")}, timeout=300)
        parts = r["candidates"][0]["content"].get("parts", [])
        return "".join(x.get("text", "") for x in parts if not x.get("thought"))
    if provider == "anthropic":
        r = http("https://api.anthropic.com/v1/messages",
                 {"model": model, "max_tokens": max_tokens, "temperature": temperature, "system": system,
                  "messages": [{"role": "user", "content": prompt}]},
                 {"x-api-key": env("ANTHROPIC_API_KEY"), "anthropic-version": "2023-06-01"})
        return "".join(b.get("text", "") for b in r["content"])
    if provider == "ollama":
        r = http(env("OLLAMA_URL", "http://localhost:11434") + "/api/chat",
                 {"model": model, "stream": False, "options": {"temperature": temperature},
                  "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}]}, timeout=600)
        return r["message"]["content"]
    raise ValueError(f"unknown provider {provider}")


def chain():
    """LLM_CHAIN env = 'provider:model,...' tried in order. Entries whose API key is missing are skipped."""
    keys = {"gemini": "GEMINI_API_KEY", "groq": "GROQ_API_KEY", "anthropic": "ANTHROPIC_API_KEY"}
    out = []
    for item in (env("LLM_CHAIN") or DEFAULT_CHAIN).split(","):
        prov, _, model = item.strip().partition(":")
        if prov in keys and not env(keys[prov]):
            continue
        out.append((prov, model))
    return out


def llm(prompt, system="", temperature=0.9, max_tokens=8000, json_mode=False):
    """Try each model in the chain; a 429 waits once then falls through, 404/400/5xx falls through immediately."""
    errors = []
    for prov, model in chain():
        if (prov, model) in _dead:
            continue
        for attempt in range(2):
            try:
                out = _call(prov, model, prompt, system, temperature, max_tokens, json_mode)
                if out and out.strip():
                    llm.last = f"{prov}:{model}"
                    return out
                raise RuntimeError("empty response")
            except Exception as e:
                msg = str(e)
                errors.append(f"{prov}:{model}: {msg[:140]}")
                if "429" in msg and attempt == 0:
                    wait = 30 if prov == "groq" else 20
                    print(f"[llm] {prov}:{model} rate-limited, waiting {wait}s")
                    time.sleep(wait)
                    continue
                if any(c in msg for c in ("HTTP 404", "HTTP 403", "HTTP 429", "not found", "NOT_FOUND")):
                    _dead.add((prov, model))
                print(f"[llm] {prov}:{model} failed -> next model ({msg[:120]})")
                break
    raise RuntimeError("all models failed: " + " | ".join(errors[-4:]))


llm.last = ""


def llm_json(prompt, system="", **kw):
    """Ask for JSON, tolerate code fences / prose around it."""
    txt = llm(prompt + "\n\nReturn ONLY valid JSON, no prose, no code fences.", system, json_mode=True, **kw)
    txt = re.sub(r"<think>.*?</think>", "", txt, flags=re.S)
    m = re.search(r"[\[{].*[\]}]", txt, re.S)
    if not m:
        raise ValueError(f"no JSON in LLM output: {txt[:300]}")
    return json.loads(m.group(0))


# ---------------------------------------------------------------- Telegram
def tg_ok():
    return bool(env("TELEGRAM_BOT_TOKEN") and env("TELEGRAM_CHAT_ID"))


def tg(method, **params):
    for k, v in list(params.items()):
        if isinstance(v, (dict, list)):
            params[k] = json.dumps(v)
    data = urllib.parse.urlencode(params).encode()
    for n in range(3):  # Telegram sometimes resets the connection from CI runners
        try:
            with urllib.request.urlopen(f"https://api.telegram.org/bot{env('TELEGRAM_BOT_TOKEN')}/{method}", data, timeout=70) as r:
                return json.load(r)["result"]
        except urllib.error.HTTPError:
            raise
        except (urllib.error.URLError, ConnectionError, TimeoutError):
            if n == 2:
                raise
            time.sleep(5 * (n + 1))


def tg_send(text, buttons=None, chat=None, reply_markup=None):
    if not tg_ok():
        print("[telegram not configured]\n" + text)
        return None
    kw = {"chat_id": chat or env("TELEGRAM_CHAT_ID"), "text": text[:4000], "disable_web_page_preview": "true"}
    if buttons:
        kw["reply_markup"] = {"inline_keyboard": buttons}
    elif reply_markup:
        kw["reply_markup"] = reply_markup
    return tg("sendMessage", **kw)


def tg_photo(path, caption="", buttons=None):
    if not tg_ok():
        print(f"[telegram not configured] photo {path}\n{caption}")
        return None
    b = os.urandom(16).hex()
    parts = [("chat_id", env("TELEGRAM_CHAT_ID")), ("caption", caption[:1000])]
    if buttons:
        parts.append(("reply_markup", json.dumps({"inline_keyboard": buttons})))
    body = b"".join(f'--{b}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode() for k, v in parts)
    body += (f'--{b}\r\nContent-Disposition: form-data; name="photo"; filename="card.png"\r\n'
             f"Content-Type: image/png\r\n\r\n").encode() + Path(path).read_bytes() + f"\r\n--{b}--\r\n".encode()
    req = urllib.request.Request(f"https://api.telegram.org/bot{env('TELEGRAM_BOT_TOKEN')}/sendPhoto", body,
                                 {"Content-Type": f"multipart/form-data; boundary={b}"})
    with urllib.request.urlopen(req, timeout=70) as r:
        return json.load(r)["result"]


def tg_document(path, caption=""):
    if not tg_ok():
        print(f"[telegram not configured] document {path}")
        return None
    b = os.urandom(16).hex()
    body = b"".join(f'--{b}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode()
                    for k, v in [("chat_id", env("TELEGRAM_CHAT_ID")), ("caption", caption[:1000])])
    body += (f'--{b}\r\nContent-Disposition: form-data; name="document"; filename="{Path(path).name}"\r\n'
             f"Content-Type: application/pdf\r\n\r\n").encode() + Path(path).read_bytes() + f"\r\n--{b}--\r\n".encode()
    req = urllib.request.Request(f"https://api.telegram.org/bot{env('TELEGRAM_BOT_TOKEN')}/sendDocument", body,
                                 {"Content-Type": f"multipart/form-data; boundary={b}"})
    with urllib.request.urlopen(req, timeout=120) as r:
        return json.load(r)["result"]


# ---------------------------------------------------------------- small state store
def load(name, default):
    f = STATE / name
    return json.loads(f.read_text()) if f.exists() else default


def save(name, obj):
    (STATE / name).write_text(json.dumps(obj, indent=2, ensure_ascii=False))
