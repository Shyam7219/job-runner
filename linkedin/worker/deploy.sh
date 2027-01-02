#!/bin/bash
# Deploy the Worker with the Cloudflare API (no wrangler), add crons + secrets, point Telegram's webhook at it.
# Needs in linkedin/.env: CF_ACCOUNT_ID, CF_API_TOKEN (Workers + KV edit), TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID,
# WORKER_GH_TOKEN (fine-grained, Actions r/w on this repo), LI_CLIENT_ID, LI_CLIENT_SECRET. WORKER_KEY is generated once.
set -euo pipefail
cd "$(dirname "$0")"
val() { { grep -E "^$1=" ../.env | head -1 | cut -d= -f2- | sed 's/[[:space:]]*#.*//;s/^"//;s/"$//'; } || true; }
ACC=$(val CF_ACCOUNT_ID); CF=$(val CF_API_TOKEN); TGT=$(val TELEGRAM_BOT_TOKEN); CHAT=$(val TELEGRAM_CHAT_ID)
GH=$(val WORKER_GH_TOKEN); [ -n "$GH" ] || { echo "Put WORKER_GH_TOKEN in linkedin/.env first"; exit 1; }; REPO=$(val WORKER_GH_REPO); [ -n "$REPO" ] || REPO=$(gh repo view --json nameWithOwner -q .nameWithOwner)
SECRET=$(openssl rand -hex 24); NAME=linkedin-bot; API="https://api.cloudflare.com/client/v4/accounts/$ACC/workers"
LIC=$(val LI_CLIENT_ID); LIS=$(val LI_CLIENT_SECRET); WK=$(val WORKER_KEY)
if [ -z "$WK" ]; then  # shared key so GitHub can fetch the phone-renewed LinkedIn token from the Worker
  WK=$(openssl rand -hex 24); printf '\nWORKER_KEY=%s\n' "$WK" >> ../.env
  printf %s "$WK" | gh secret set WORKER_KEY -R "$REPO" && echo "WORKER_KEY -> GitHub secret"
fi
KVID=$(curl -s "https://api.cloudflare.com/client/v4/accounts/$ACC/storage/kv/namespaces?per_page=100" -H "Authorization: Bearer $CF" | python3 -c 'import json,sys;print(next((n["id"] for n in json.load(sys.stdin)["result"] if n["title"]=="linkedin-bot"),""))')
[ -n "$KVID" ] || KVID=$(curl -s -X POST "https://api.cloudflare.com/client/v4/accounts/$ACC/storage/kv/namespaces" -H "Authorization: Bearer $CF" -H "content-type: application/json" \
  -d '{"title":"linkedin-bot"}' | python3 -c 'import json,sys;print(json.load(sys.stdin)["result"]["id"])')
echo "kv: $KVID"
META=$(python3 -c 'import json,sys;a=sys.argv;print(json.dumps({"main_module":"worker.js","compatibility_date":"2026-01-01","bindings":[{"type":"kv_namespace","name":"KV","namespace_id":a[1]}]+[{"type":"secret_text","name":k,"text":v} for k,v in zip(a[2::2],a[3::2])]}))' \
  "$KVID" TG_TOKEN "$TGT" TG_SECRET "$SECRET" TELEGRAM_CHAT_ID "$CHAT" GH_TOKEN "$GH" GH_REPO "$REPO" \
  LI_CLIENT_ID "$LIC" LI_CLIENT_SECRET "$LIS" WORKER_KEY "$WK")
ok() { python3 -c 'import json,sys;d=json.load(sys.stdin);print("ok" if d.get("success") else d.get("errors"))'; }
echo -n "upload: "; curl -s -X PUT "$API/scripts/$NAME" -H "Authorization: Bearer $CF" \
  -F "metadata=$META;type=application/json" -F "worker.js=@worker.js;type=application/javascript+module" | ok
echo -n "crons: "; curl -s -X PUT "$API/scripts/$NAME/schedules" -H "Authorization: Bearer $CF" -H "content-type: application/json" \
  -d '[{"cron":"*/15 * * * *"}]' | ok
echo -n "public url: "; curl -s -X POST "$API/scripts/$NAME/subdomain" -H "Authorization: Bearer $CF" -H "content-type: application/json" -d '{"enabled":true}' | ok
SUB=$(curl -s "$API/subdomain" -H "Authorization: Bearer $CF" | python3 -c 'import json,sys;print(json.load(sys.stdin)["result"]["subdomain"])')
URL="https://$NAME.$SUB.workers.dev"
echo -n "telegram webhook -> $URL: "
curl -s "https://api.telegram.org/bot$TGT/setWebhook" --data-urlencode "url=$URL" --data-urlencode "secret_token=$SECRET" \
  --data-urlencode 'allowed_updates=["message","callback_query"]'; echo
curl -s "https://api.telegram.org/bot$TGT/setMyCommands" -H "content-type: application/json" -d '{"commands":[
 {"command":"post","description":"New post now (or /post <topic>)"},{"command":"styles","description":"Pick a post style"},{"command":"reel","description":"Viral reel → post (or /reel <link>)"},
 {"command":"pending","description":"Show the waiting draft"},{"command":"rewrite","description":"/rewrite <how> the waiting draft"},
 {"command":"edit","description":"/edit <your full text>"},{"command":"newimage","description":"New picture for the draft"},
 {"command":"discover","description":"Find viral posts + ready comments"},{"command":"story","description":"/story <real story> for posts"},
 {"command":"stories","description":"List / delete stories"},{"command":"settings","description":"Pause, auto/approve, images, comments"},
 {"command":"time","description":"/time post 10:30 · /time comments 09:15,17:30"},{"command":"renew","description":"Renew LinkedIn login"},
 {"command":"status","description":"Login, last posts, comments today"},{"command":"help","description":"Everything I can do"}]}' >/dev/null && echo "commands menu set"
