"""Official LinkedIn API (self-serve 'Share on LinkedIn' + 'Sign In with LinkedIn using OpenID Connect').
   python3 li_api.py auth     -> one-time browser login, saves token (valid 60 days)
   python3 li_api.py whoami   -> check token
Posting your own content through this API is allowed by LinkedIn; no scraping, no cookies."""
import http.server as hs, json, re, secrets, sys, time, urllib.parse, webbrowser
from pathlib import Path
from common import env, http, load, save

REDIRECT = env("LI_REDIRECT_URI", "http://localhost:8765/callback")
VERSION = env("LI_API_VERSION", "202606")  # YYYYMM; LinkedIn supports each version ~12 months
API = "https://api.linkedin.com"


def auth():
    state = secrets.token_hex(8)
    url = "https://www.linkedin.com/oauth/v2/authorization?" + urllib.parse.urlencode({
        "response_type": "code", "client_id": env("LI_CLIENT_ID"), "redirect_uri": REDIRECT,
        "state": state, "scope": "openid profile w_member_social"})
    got = {}

    class H(hs.BaseHTTPRequestHandler):
        def do_GET(self):
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            got.update({k: v[0] for k, v in q.items()})
            self.send_response(200); self.send_header("Content-Type", "text/html"); self.end_headers()
            self.wfile.write(b"<h2>LinkedIn connected. You can close this tab.</h2>")

        def log_message(self, *a):
            pass

    port = urllib.parse.urlparse(REDIRECT).port or 8765
    srv = hs.HTTPServer(("localhost", port), H)
    print("Opening browser for LinkedIn login...\n" + url)
    webbrowser.open(url)
    while "code" not in got and "error" not in got:
        srv.handle_request()
    if got.get("state") != state or "code" not in got:
        sys.exit(f"auth failed: {got}")
    body = urllib.parse.urlencode({"grant_type": "authorization_code", "code": got["code"], "redirect_uri": REDIRECT,
                                   "client_id": env("LI_CLIENT_ID"), "client_secret": env("LI_CLIENT_SECRET")}).encode()
    tok = http("https://www.linkedin.com/oauth/v2/accessToken", body,
               {"Content-Type": "application/x-www-form-urlencoded"})
    tok["expires_at"] = int(time.time()) + int(tok.get("expires_in", 0))
    me = http(f"{API}/v2/userinfo", headers={"Authorization": f"Bearer {tok['access_token']}"})
    tok["person_urn"] = f"urn:li:person:{me['sub']}"
    tok["name"] = me.get("name")
    save("li_token.json", tok)
    print(f"OK: {tok['name']} {tok['person_urn']}, expires {time.ctime(tok['expires_at'])}")
    import shutil, subprocess
    if shutil.which("gh"):  # cloud runs read the token from this GitHub secret
        r = subprocess.run(["gh", "secret", "set", "LI_TOKEN_JSON", "-R", env("GH_REPO", "Shyam7219/job-runner")],
                           input=json.dumps(tok), text=True, capture_output=True)
        print("GitHub secret LI_TOKEN_JSON updated" if r.returncode == 0 else f"gh secret set failed: {r.stderr}")


def _worker_token():
    """Token renewed from the phone with /renew lives in the Cloudflare Worker."""
    if not (env("LI_TOKEN_URL") and env("WORKER_KEY")):
        return None
    try:
        t = http(env("LI_TOKEN_URL"), headers={"x-key": env("WORKER_KEY")})
        return t if t.get("access_token") else None
    except Exception as e:
        print(f"[li] worker token: {e}")
        return None


def token():
    cands = [json.loads(env("LI_TOKEN_JSON")) if env("LI_TOKEN_JSON") else load("li_token.json", None), _worker_token()]
    cands = [c for c in cands if c]
    t = max(cands, key=lambda c: c.get("expires_at", 0)) if cands else None
    if not t:
        raise RuntimeError("No LinkedIn login. Send /renew in Telegram")
    days = (t["expires_at"] - time.time()) / 86400
    if days < 0:
        raise RuntimeError("LinkedIn login expired. Send /renew in Telegram")
    return t, days


def _h(t, extra=None):
    return {"Authorization": f"Bearer {t['access_token']}", "LinkedIn-Version": VERSION,
            "X-Restli-Protocol-Version": "2.0.0", **(extra or {})}


def little(text):
    """Posts API 'little text' format: reserved chars must be backslash-escaped or the post is cut/rejected.
    Hashtags (#word) are kept as-is so they render as hashtags."""
    return re.sub(r"([\\|{}@\[\]()<>*_~])", r"\\\1", text)


def upload(t, path, kind="images"):
    """kind: images | documents. Returns the urn:li:image / urn:li:document."""
    r = http(f"{API}/rest/{kind}?action=initializeUpload",
             {"initializeUploadRequest": {"owner": t["person_urn"]}}, _h(t))
    up, urn = r["value"]["uploadUrl"], r["value"]["image" if kind == "images" else "document"]
    http(up, Path(path).read_bytes(), {"Authorization": f"Bearer {t['access_token']}",
                                       "Content-Type": "application/octet-stream"}, method="PUT", raw=True)
    if kind == "documents":  # documents are processed async; wait until AVAILABLE (max ~60s)
        for _ in range(20):
            st = http(f"{API}/rest/documents/{urllib.parse.quote(urn)}", headers=_h(t)).get("status")
            if st == "AVAILABLE":
                break
            if st == "PROCESSING_FAILED":
                raise RuntimeError("LinkedIn could not process the PDF")
            time.sleep(3)
    return urn


def upload_video(t, path, thumb=None):
    """Multi-part video upload (+ optional custom thumbnail, same aspect ratio). Returns urn:li:video once AVAILABLE."""
    data = Path(path).read_bytes()
    r = http(f"{API}/rest/videos?action=initializeUpload",
             {"initializeUploadRequest": {"owner": t["person_urn"], "fileSizeBytes": len(data),
                                          "uploadCaptions": False, "uploadThumbnail": bool(thumb)}}, _h(t))["value"]
    urn, etags = r["video"], []
    for ins in r["uploadInstructions"]:
        resp, _ = http(ins["uploadUrl"], data[ins["firstByte"]:ins["lastByte"] + 1],
                       {"Content-Type": "application/octet-stream"}, method="PUT", raw=True)
        etags.append(resp.headers.get("ETag"))
    if thumb and r.get("thumbnailUploadUrl"):
        http(r["thumbnailUploadUrl"], Path(thumb).read_bytes(),
             {"Authorization": f"Bearer {t['access_token']}", "Content-Type": "application/octet-stream"}, method="PUT", raw=True)
    http(f"{API}/rest/videos?action=finalizeUpload",
         {"finalizeUploadRequest": {"video": urn, "uploadToken": r.get("uploadToken", ""), "uploadedPartIds": etags}}, _h(t), raw=True)
    for _ in range(60):                    # processing: wait until AVAILABLE (max ~5 min)
        st = http(f"{API}/rest/videos/{urllib.parse.quote(urn)}", headers=_h(t)).get("status")
        if st == "AVAILABLE":
            return urn
        if st == "PROCESSING_FAILED":
            raise RuntimeError("LinkedIn could not process the video")
        time.sleep(5)
    raise RuntimeError("video still processing after 5 min")


def post_video(text, video_path, thumb=None, title=""):
    t, _ = token()
    return _publish(t, text, {"media": {"title": title[:400], "id": upload_video(t, video_path, thumb)}})


def upload_image(t, png_path):
    return upload(t, png_path, "images")


def post(text, png_path=None, alt="", pdf_path=None, doc_title=""):
    """Image post (png_path) or document/carousel post (pdf_path). Falls back to the image if the PDF fails."""
    t, _ = token()
    if pdf_path:
        try:
            return _publish(t, text, {"media": {"title": (doc_title or "Swipe →")[:400], "id": upload(t, pdf_path, "documents")}})
        except Exception as e:
            print(f"[li] carousel failed, falling back to image: {e}")
            if not png_path:
                raise
    return _publish(t, text, {"media": {"id": upload(t, png_path, "images"), "altText": alt[:300]}} if png_path else None)


def _publish(t, text, content):
    body = {"author": t["person_urn"], "commentary": little(text), "visibility": "PUBLIC",
            "distribution": {"feedDistribution": "MAIN_FEED", "targetEntities": [], "thirdPartyDistributionChannels": []},
            "lifecycleState": "PUBLISHED", "isReshareDisabledByAuthor": False}
    if content:
        body["content"] = content
    resp, _ = http(f"{API}/rest/posts", body, _h(t), raw=True)
    urn = resp.headers.get("x-restli-id", "")
    return urn, f"https://www.linkedin.com/feed/update/{urn}/" if urn else ""


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "whoami"
    if cmd == "auth":
        auth()
    else:
        t, days = token()
        print(f"{t.get('name')} {t['person_urn']} — token valid {days:.0f} more days")
