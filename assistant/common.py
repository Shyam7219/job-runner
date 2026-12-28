"""Job-search personal assistant: shared DB, config, LLM and Telegram helpers. Stdlib only.

Every source (gmail, calls, whatsapp, linkedin) only does ONE thing: put raw items into the
`items` table with add_item(). ingest.py then reads unprocessed items, asks the LLM what each
one means, and updates `applications`, `events`, `contacts` and `drafts`.
"""
import importlib.util, json, os, re, sqlite3, time, urllib.parse, urllib.request
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"            # personal data: never commit (gitignored)
DATA.mkdir(exist_ok=True)
DB_PATH = Path(os.environ.get("ASSISTANT_DB") or DATA / "assistant.db")   # cloud outreach run points this at its own small DB

# ---------------------------------------------------------------- config
for envfile in (ROOT / ".env", ROOT.parent / "linkedin" / ".env"):   # assistant/.env wins
    if envfile.exists():
        for line in envfile.read_text().splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                k, v = line.split("=", 1)
                v = re.split(r"\s+#", v, 1)[0]
                os.environ.setdefault(k.strip(), v.strip().strip('"'))
env = os.environ.get

# LLM helpers are reused from the LinkedIn pipeline (same keys, same fallback chain)
_spec = importlib.util.spec_from_file_location("li_common", ROOT.parent / "linkedin" / "common.py")
_li = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_li)
os.environ.setdefault("LLM_CHAIN", "groq:openai/gpt-oss-120b,gemini:gemini-3.8-flash,gemini:gemini-3.6-flash,groq:qwen/qwen3.8-27b")
llm, llm_json, http = _li.llm, _li.llm_json, _li.http


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


# ---------------------------------------------------------------- database
SCHEMA = """
CREATE TABLE IF NOT EXISTS items (            -- raw inputs from every source
  id TEXT PRIMARY KEY,                        -- '<source>:<native id>' -> dedupe
  source TEXT NOT NULL,                       -- gmail | call | whatsapp | linkedin | manual
  ts TEXT NOT NULL,                           -- when it happened (ISO, UTC)
  direction TEXT DEFAULT 'in',                -- in | out
  counterpart TEXT,                           -- email / phone / LinkedIn name
  title TEXT,                                 -- subject / chat name / 'call 3m12s'
  text TEXT,                                  -- body / transcript / messages
  meta TEXT DEFAULT '{}',                     -- JSON: labels, urls, file paths, duration...
  processed INTEGER DEFAULT 0,                -- 0 new, 1 done, -1 failed
  added_at TEXT
);
CREATE TABLE IF NOT EXISTS applications (
  id INTEGER PRIMARY KEY,
  key TEXT UNIQUE,                            -- normalised company|role
  company TEXT, role TEXT,
  platform TEXT,                              -- naukri | linkedin | company_site | shine | hirist | indeed | email | referral | other
  job_url TEXT, location TEXT,
  applied_at TEXT,
  status TEXT DEFAULT 'applied',              -- applied | viewed | shortlisted | assessment | interview | offer | rejected | withdrawn
  last_update_at TEXT, notes TEXT
);
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY,
  item_id TEXT, application_id INTEGER,
  company TEXT, role TEXT,
  kind TEXT,          -- application | shortlist | assessment | interview_invite | interview_reschedule | interview_cancel
                      -- | rejection | offer | recruiter_outreach | recruiter_call | followup_needed | info
  happened_at TEXT,   -- when the message/call happened
  event_at TEXT,      -- when the interview/deadline IS (if any)
  summary TEXT,
  action TEXT,        -- what Shyam must do ('' if nothing)
  due_at TEXT,
  status TEXT DEFAULT 'open',                 -- open | done
  created_at TEXT
);
CREATE TABLE IF NOT EXISTS contacts (
  key TEXT PRIMARY KEY,                       -- phone (+91...) or email or 'li:<name>'
  name TEXT, company TEXT, role TEXT,
  channel TEXT, saved INTEGER DEFAULT 0,
  last_contact_at TEXT, notes TEXT
);
CREATE TABLE IF NOT EXISTS drafts (            -- outgoing replies: NEVER sent without approval
  id INTEGER PRIMARY KEY,
  channel TEXT,                               -- whatsapp | linkedin | email
  to_key TEXT, to_name TEXT,
  text TEXT, item_id TEXT,
  status TEXT DEFAULT 'pending',              -- pending | approved | sent | rejected | failed
  created_at TEXT, decided_at TEXT, sent_at TEXT, error TEXT
);
CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT);
"""


class _Con(sqlite3.Connection):
    """Connection that also CLOSES on `with` exit (plain sqlite3 only commits),
    so long-running watchers don't leak file handles."""
    def __exit__(self, et, ev, tb):
        try:
            return super().__exit__(et, ev, tb)
        finally:
            self.close()


def db():
    con = sqlite3.connect(DB_PATH, timeout=30, factory=_Con)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.executescript(SCHEMA)
    return con


def add_item(source, native_id, ts, text, counterpart="", title="", meta=None, direction="in"):
    """Insert one raw item. Returns True if it was new. Re-adding the same id is a no-op."""
    with db() as con:
        cur = con.execute(
            "INSERT OR IGNORE INTO items(id,source,ts,direction,counterpart,title,text,meta,added_at) VALUES(?,?,?,?,?,?,?,?,?)",
            (f"{source}:{native_id}", source, ts, direction, counterpart, title, text, json.dumps(meta or {}), now()))
        return cur.rowcount == 1


def kv_get(k, default=None):
    with db() as con:
        r = con.execute("SELECT v FROM kv WHERE k=?", (k,)).fetchone()
    return json.loads(r["v"]) if r else default


def kv_set(k, v):
    with db() as con:
        con.execute("INSERT OR REPLACE INTO kv(k,v) VALUES(?,?)", (k, json.dumps(v)))


def norm(s):
    return re.sub(r"[^a-z0-9]+", " ", (s or "").lower()).strip()


def norm_phone(p):
    d = re.sub(r"\D", "", p or "")
    if len(d) == 10:
        d = "91" + d
    return "+" + d if d else ""


# ---------------------------------------------------------------- Groq Whisper
def transcribe(path, language=None):
    """Speech-to-text with Groq whisper-large-v3 (free tier). Returns plain text."""
    boundary = "----asst" + str(int(time.time() * 1000))
    fields = {"model": "whisper-large-v3", "response_format": "text", "temperature": "0"}
    if language:
        fields["language"] = language
    body = b""
    for k, v in fields.items():
        body += f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n".encode()
    body += (f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{Path(path).name}\"\r\n"
             "Content-Type: application/octet-stream\r\n\r\n").encode() + Path(path).read_bytes() + b"\r\n"
    body += f"--{boundary}--\r\n".encode()
    req = urllib.request.Request("https://api.groq.com/openai/v1/audio/transcriptions", data=body, headers={
        "Authorization": f"Bearer {env('GROQ_API_KEY')}", "Content-Type": f"multipart/form-data; boundary={boundary}",
        "User-Agent": "job-assistant/1.0"})
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=300) as r:
                return r.read().decode().strip()
        except urllib.error.HTTPError as e:
            if e.code == 429 and attempt < 2:
                time.sleep(30 * (attempt + 1))
                continue
            raise RuntimeError(f"Groq transcription HTTP {e.code}: {e.read()[:300].decode(errors='replace')}") from None


# ---------------------------------------------------------------- Telegram
# A SEPARATE bot (ASSISTANT_TG_TOKEN) is used so approvals never clash with the LinkedIn bot's webhook.
def _tg_token():
    return env("ASSISTANT_TG_TOKEN") or env("TELEGRAM_BOT_TOKEN")


def tg(method, **params):
    for k, v in list(params.items()):
        if isinstance(v, (dict, list)):
            params[k] = json.dumps(v)
    data = urllib.parse.urlencode(params).encode()
    with urllib.request.urlopen(f"https://api.telegram.org/bot{_tg_token()}/{method}", data, timeout=70) as r:
        return json.load(r)["result"]


def tg_send(text, buttons=None):
    if not (_tg_token() and env("TELEGRAM_CHAT_ID")):
        print("[telegram not configured]\n" + text)
        return None
    out = None
    for i in range(0, len(text), 3900):
        kw = {"chat_id": env("TELEGRAM_CHAT_ID"), "text": text[i:i + 3900], "disable_web_page_preview": "true"}
        if buttons and i + 3900 >= len(text):
            kw["reply_markup"] = {"inline_keyboard": buttons}
        out = tg("sendMessage", **kw)
    return out
