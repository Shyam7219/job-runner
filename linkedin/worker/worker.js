// Cloudflare Worker (free plan): the always-on control centre for the LinkedIn pipeline. No laptop needed.
//  - Telegram webhook: settings, stories, schedule, pause, LinkedIn login are handled here instantly (stored in KV);
//    post / rewrite / publish / comment actions start the GitHub Actions job (task=update) with the current settings.
//  - Cron every 15 min: starts the daily post / comment search at the times set from Telegram (IST).
//  - /li/callback: LinkedIn login from the phone; /li/token: hands the fresh token to the GitHub job.
// Secrets: TG_TOKEN, TG_SECRET, TELEGRAM_CHAT_ID, GH_TOKEN, GH_REPO, LI_CLIENT_ID, LI_CLIENT_SECRET, WORKER_KEY. KV binding: KV.
const DEFAULTS = { paused: false, mode: "approve", post: "10:30", discover: ["09:15", "17:30"], comments: 6, ai_images: "1", stories: [] };
const TEMPLATES = ["relatable_pain", "story_lesson", "contrarian", "red_flag", "a_vs_b", "arguable_list", "diagnostic", "india_workplace",
  "hiring_signal", "build_breakdown", "prediction"];
const MENU = { keyboard: [[{ text: "📝 New post" }, { text: "💬 Find posts to comment" }],
  [{ text: "🎬 Reel → post" }, { text: "📋 Pending draft" }], [{ text: "📊 Status" }, { text: "⚙️ Settings" }, { text: "❓ Help" }]],
  resize_keyboard: true, is_persistent: true };
const HELP = `Everything runs in the cloud. Tap a button or type:

POSTS
/post — new post now (comes back with Publish / Rewrite / New image / Skip)
/post <topic> — post on your topic, e.g. /post RAG vs fine-tuning
/styles — pick a post style (story, contrarian, A vs B…)
🎬 Reel → post — turn a viral Instagram reel (AI, careers, work) into your post + image
/reel <instagram link> — convert a specific reel you liked
/pending — show the waiting draft again
/rewrite <how> — rewrite the waiting draft, e.g. /rewrite shorter, more personal
/edit <full text> — replace the draft text with your own
/newimage — new picture for the waiting draft

COMMENTS
/discover — find viral HR / manager / founder posts + ready comments

YOUR STORIES (the AI may only tell true stories)
/story <what happened> — add a real story or fact
/stories — list / delete them

SETTINGS
/settings — pause, auto-post vs approve, images, comments per run
/time post 10:30 — daily post time (IST, 15-min steps)
/time comments 09:15,17:30 — comment-search times
/pause · /resume — stop / start the daily automation
/renew — renew the LinkedIn login (every 60 days)
/status — login days left, last posts, comments today`;

const TOASTS = { pub: "🚀 Publishing… about 1 min", regen: "🔁 Rewriting… about 10 min", skippost: "⏭ Skipping…",
  newimg: "🎨 Designing a new image… about 3 min", swapimg: "📷 Making a real-photo version… about 3 min", c1: "✅ Logged", c2: "✅ Logged", cs: "⏭ Skipped", cr: "🔁 Rewriting comment… about 1 min",
  tpl: "📝 Writing a post in that style… about 10 min" };

const tg = (env, method, body) => fetch(`https://api.telegram.org/bot${env.TG_TOKEN}/${method}`, {
  method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(body) });
const say = (env, text, extra = {}) => tg(env, "sendMessage", { chat_id: env.TELEGRAM_CHAT_ID, text: text.slice(0, 4000),
  disable_web_page_preview: true, ...extra });

async function getS(env) { return { ...DEFAULTS, ...(JSON.parse(await env.KV.get("settings") || "{}")) }; }
async function putS(env, s) { await env.KV.put("settings", JSON.stringify(s)); }

const OUTREACH_SLOTS = ["08:45", "10:45", "12:45", "14:45", "16:45", "18:45", "20:45"];

async function dispatch(env, task, update = "") {
  const s = await getS(env);
  const r = await fetch(`https://api.github.com/repos/${env.GH_REPO}/actions/workflows/linkedin.yml/dispatches`, {
    method: "POST",
    headers: { authorization: `Bearer ${env.GH_TOKEN}`, accept: "application/vnd.github+json",
      "user-agent": "linkedin-worker", "content-type": "application/json" },
    body: JSON.stringify({ ref: "main", inputs: { task, update, settings: JSON.stringify(s) } }) });
  if (!r.ok) throw new Error(`GitHub ${r.status}: ${(await r.text()).slice(0, 200)}`);
}

function settingsView(s) {
  const text = `⚙️ Settings
${s.paused ? "⏸ PAUSED — no automatic posts or comment searches" : "▶️ Running"}
📝 Daily post: ${s.post} IST · ${s.mode === "auto" ? "🤖 auto-publish" : "👀 asks you first"}
💬 Comment search: ${s.discover.join(", ")} IST · ${s.comments} posts each
🎨 AI picture: ${s.ai_images === "1" ? "on" : "off (designed card only)"}
📖 Stories saved: ${s.stories.length}

Change times: /time post 10:30 · /time comments 09:15,17:30`;
  const kb = [[{ text: s.paused ? "▶️ Resume" : "⏸ Pause", callback_data: "set:pause" },
    { text: s.mode === "auto" ? "👀 Switch to approve" : "🤖 Switch to auto-publish", callback_data: "set:mode" }],
  [{ text: s.ai_images === "1" ? "🎨 AI picture: turn off" : "🎨 AI picture: turn on", callback_data: "set:img" }],
  [3, 6, 10].map(n => ({ text: (s.comments === n ? "✅ " : "") + `${n} comments/run`, callback_data: `set:c${n}` }))];
  return { text, reply_markup: { inline_keyboard: kb } };
}

function storiesView(s) {
  if (!s.stories.length) return { text: "No stories yet. Add one: /story <what really happened, with the lesson>" };
  return { text: "📖 Your real stories (the AI may use these in first person):\n\n" +
      s.stories.map((x, i) => `${i + 1}. ${x}`).join("\n\n"),
    reply_markup: { inline_keyboard: s.stories.map((_, i) => [{ text: `🗑 Delete ${i + 1}`, callback_data: `dst:${i}` }]) } };
}

const hhmm = t => { // "9:20" -> "09:15" (15-minute slots)
  const m = /^(\d{1,2})[:.](\d{2})$/.exec(t.trim()); if (!m) return null;
  const h = +m[1], mi = Math.floor(+m[2] / 15) * 15; if (h > 23 || +m[2] > 59) return null;
  return `${String(h).padStart(2, "0")}:${String(mi).padStart(2, "0")}`;
};

async function liAuthUrl(env, origin) {
  const state = crypto.randomUUID();
  await env.KV.put("li_state", state, { expirationTtl: 1800 });
  return "https://www.linkedin.com/oauth/v2/authorization?" + new URLSearchParams({ response_type: "code",
    client_id: env.LI_CLIENT_ID, redirect_uri: `${origin}/li/callback`, state, scope: "openid profile w_member_social" });
}

async function liCallback(env, url) {
  const code = url.searchParams.get("code"), state = url.searchParams.get("state");
  if (!code || state !== await env.KV.get("li_state")) return new Response("Login failed or link expired. Send /renew again.", { status: 400 });
  const tr = await fetch("https://www.linkedin.com/oauth/v2/accessToken", { method: "POST",
    headers: { "content-type": "application/x-www-form-urlencoded" },
    body: new URLSearchParams({ grant_type: "authorization_code", code, redirect_uri: `${url.origin}/li/callback`,
      client_id: env.LI_CLIENT_ID, client_secret: env.LI_CLIENT_SECRET }) });
  const tok = await tr.json();
  if (!tok.access_token) return new Response("LinkedIn error: " + JSON.stringify(tok).slice(0, 300), { status: 400 });
  const me = await (await fetch("https://api.linkedin.com/v2/userinfo", { headers: { authorization: `Bearer ${tok.access_token}` } })).json();
  tok.expires_at = Math.floor(Date.now() / 1000) + (tok.expires_in || 0);
  tok.person_urn = `urn:li:person:${me.sub}`; tok.name = me.name;
  await env.KV.put("li_token", JSON.stringify(tok)); await env.KV.delete("li_state");
  await say(env, `✅ LinkedIn connected as ${me.name}. Valid ${Math.round((tok.expires_in || 0) / 86400)} days.`);
  return new Response("<h2>LinkedIn connected ✅ You can close this tab.</h2>", { headers: { "content-type": "text/html" } });
}

// returns true when the Worker handled the message itself (no GitHub job needed)
async function local(env, text, origin) {
  const [cmd0, ...rest] = text.trim().split(/\s+/); const arg = rest.join(" ").trim();
  const cmd = ({ "⚙️": "/settings", "❓": "/help" })[cmd0] || cmd0.split("@")[0].toLowerCase();
  const s = await getS(env);
  switch (cmd) {
    case "/start": case "/help": await say(env, HELP, { reply_markup: MENU }); return true;
    case "/settings": { const v = settingsView(s); await say(env, v.text, { reply_markup: v.reply_markup }); return true; }
    case "/pause": s.paused = true; await putS(env, s); await say(env, "⏸ Paused. No automatic posts or comment searches. /resume to restart."); return true;
    case "/resume": s.paused = false; await putS(env, s); await say(env, "▶️ Resumed."); return true;
    case "/mode":
      if (!["auto", "approve"].includes(arg)) { await say(env, "Use: /mode approve  or  /mode auto"); return true; }
      s.mode = arg; await putS(env, s); await say(env, arg === "auto" ? "🤖 Posts will publish automatically." : "👀 Posts will wait for your Publish tap."); return true;
    case "/images":
      s.ai_images = /^(on|1|yes)$/i.test(arg) ? "1" : "0"; await putS(env, s);
      await say(env, `🎨 AI picture ${s.ai_images === "1" ? "on" : "off"}.`); return true;
    case "/comments": {
      const n = parseInt(arg); if (!(n >= 1 && n <= 10)) { await say(env, "Use: /comments 6  (1-10 posts per search)"); return true; }
      s.comments = n; await putS(env, s); await say(env, `💬 ${n} posts per comment search.`); return true; }
    case "/time": {
      const [what, val = ""] = arg.split(/\s+/);
      if (what === "post" && hhmm(val)) { s.post = hhmm(val); await putS(env, s); await say(env, `📝 Daily post at ${s.post} IST.`); return true; }
      const ts = val.split(",").map(hhmm);
      if (what === "comments" && val && ts.every(Boolean)) { s.discover = ts; await putS(env, s); await say(env, `💬 Comment search at ${ts.join(", ")} IST.`); return true; }
      await say(env, "Use: /time post 10:30   or   /time comments 09:15,17:30"); return true; }
    case "/story":
      if (arg.length < 15) { await say(env, "Write the real story after /story — what happened, what you did, what you learned."); return true; }
      s.stories.push(arg.slice(0, 800)); await putS(env, s); await say(env, `📖 Saved story ${s.stories.length}. Posts can now use it.`); return true;
    case "/stories": { const v = storiesView(s); await say(env, v.text, v.reply_markup ? { reply_markup: v.reply_markup } : {}); return true; }
    case "/styles":
      await say(env, "Pick a post style:", { reply_markup: { inline_keyboard:
        TEMPLATES.map(t => [{ text: t.replace(/_/g, " "), callback_data: `tpl:${t}` }]) } }); return true;
    case "/renew":
      if (!env.LI_CLIENT_ID) { await say(env, "LinkedIn app keys missing in the Worker."); return true; }
      await say(env, "🔑 Open this, sign in to LinkedIn and tap Allow (link valid 30 min):\n\n" + await liAuthUrl(env, origin)); return true;
  }
  return false;
}

async function localCallback(env, cq) {
  const d = cq.data, s = await getS(env), msg = cq.message;
  const edit = v => tg(env, "editMessageText", { chat_id: msg.chat.id, message_id: msg.message_id, text: v.text,
    reply_markup: v.reply_markup || { inline_keyboard: [] } });
  if (d.startsWith("set:")) {
    const k = d.slice(4);
    if (k === "pause") s.paused = !s.paused;
    else if (k === "mode") s.mode = s.mode === "auto" ? "approve" : "auto";
    else if (k === "img") s.ai_images = s.ai_images === "1" ? "0" : "1";
    else if (/^c\d+$/.test(k)) s.comments = +k.slice(1);
    await putS(env, s); await tg(env, "answerCallbackQuery", { callback_query_id: cq.id, text: "✅ Saved" });
    await edit(settingsView(s)); return true;
  }
  if (d.startsWith("dst:")) {
    s.stories.splice(+d.slice(4), 1); await putS(env, s);
    await tg(env, "answerCallbackQuery", { callback_query_id: cq.id, text: "🗑 Deleted" }); await edit(storiesView(s)); return true;
  }
  return false;
}

export default {
  async fetch(req, env) {
    const url = new URL(req.url);
    if (url.pathname === "/li/callback") return liCallback(env, url);
    if (url.pathname === "/li/token") {
      if (req.headers.get("x-key") !== env.WORKER_KEY) return new Response("no", { status: 403 });
      return new Response(await env.KV.get("li_token") || "{}", { headers: { "content-type": "application/json" } });
    }
    if (req.method !== "POST" || req.headers.get("X-Telegram-Bot-Api-Secret-Token") !== env.TG_SECRET) return new Response("ok");
    const u = await req.json();
    const cq = u.callback_query, src = cq || u.message || {};
    const chat = String((src.message?.chat || src.chat || {}).id);
    if (chat !== String(env.TELEGRAM_CHAT_ID)) return new Response("ok");
    try {
      if (cq) {
        if (await localCallback(env, cq)) return new Response("ok");
        if (cq.message) cq.message = { message_id: cq.message.message_id, chat: { id: cq.message.chat.id }, reply_markup: cq.message.reply_markup };
        await tg(env, "answerCallbackQuery", { callback_query_id: cq.id, text: TOASTS[cq.data.split(":")[0]] || "⏳ Working…" });
      } else if (u.message?.text) {
        if (await local(env, u.message.text, url.origin)) return new Response("ok");
        u.message = { message_id: u.message.message_id, chat: { id: u.message.chat.id }, text: u.message.text };
        await say(env, "⏳ Got it. Working on it in the cloud (1–10 min).");
      } else return new Response("ok");
      await dispatch(env, "update", JSON.stringify(u));
    } catch (e) { await say(env, `❌ ${e.message}`); }
    return new Response("ok");
  },
  async scheduled(event, env) {
    const ist = new Date(Date.now() + 330 * 60000);
    const slot = `${String(ist.getUTCHours()).padStart(2, "0")}:${String(Math.floor(ist.getUTCMinutes() / 15) * 15).padStart(2, "0")}`;
    const day = ist.toISOString().slice(0, 10);
    // email outreach (outreach.yml): GitHub's own cron drops most runs, so the Worker starts it every 2 h, 08:45-20:45 IST
    if (OUTREACH_SLOTS.includes(slot)) {
      const key = `ran:outreach:${day}:${slot}`;
      if (!(await env.KV.get(key))) {
        await env.KV.put(key, "1", { expirationTtl: 172800 });
        const r = await fetch(`https://api.github.com/repos/${env.GH_REPO}/actions/workflows/outreach.yml/dispatches`, {
          method: "POST", headers: { authorization: `Bearer ${env.GH_TOKEN}`, accept: "application/vnd.github+json",
            "user-agent": "linkedin-worker", "content-type": "application/json" }, body: JSON.stringify({ ref: "main" }) });
        if (!r.ok) await say(env, `❌ outreach run did not start: GitHub ${r.status}`);
      }
    }
    const s = await getS(env);
    if (s.paused) return;
    const due = [];
    if (slot === s.post) due.push("post");
    if (s.discover.includes(slot)) due.push("discover");
    for (const task of due) {
      const key = `ran:${task}:${day}:${slot}`;
      if (await env.KV.get(key)) continue;
      await env.KV.put(key, "1", { expirationTtl: 172800 });
      try { await dispatch(env, task); }
      catch (e) { await say(env, `❌ ${task} job did not start: ${e.message}`); }
    }
  },
};
