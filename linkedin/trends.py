"""Fresh headlines from Google News RSS (free, no key) for timely post angles."""
import urllib.parse, xml.etree.ElementTree as ET
from common import http

QUERIES = {
    "ai": ["generative AI jobs India", "LLM agents enterprise", "AI engineer hiring", "OpenAI OR Anthropic OR Google Gemini launch"],
    "corp": ["layoffs India tech", "notice period India employees", "return to office India", "HR hiring trends India",
             "toxic workplace LinkedIn viral India", "salary hike appraisal India IT"],
}


def headlines(lane, limit=12):
    out, seen = [], set()
    for q in QUERIES[lane]:
        url = "https://news.google.com/rss/search?" + urllib.parse.urlencode(
            {"q": q + " when:7d", "hl": "en-IN", "gl": "IN", "ceid": "IN:en"})
        try:
            _, body = http(url, raw=True, timeout=20)
            for item in ET.fromstring(body).iter("item"):
                t = item.findtext("title", "").rsplit(" - ", 1)[0].strip()
                if t and t.lower() not in seen:
                    seen.add(t.lower())
                    out.append(t)
                if len([x for x in out]) >= limit:
                    return out
        except Exception as e:
            print(f"[trends] {q}: {e}")
    return out


TECH_NOW = ["new LLM model release", "open-weight model release Llama OR Qwen OR Mistral OR DeepSeek OR Gemma",
            "LLM fine-tuning new method", "AI agent framework release", "OpenAI OR Anthropic OR Google new model"]


def tech_now(limit=15):
    """Latest model / tooling headlines (last 30 days) so posts never cite outdated tech."""
    out = []
    for q in TECH_NOW:
        url = "https://news.google.com/rss/search?" + urllib.parse.urlencode(
            {"q": q + " when:30d", "hl": "en-IN", "gl": "IN", "ceid": "IN:en"})
        try:
            _, body = http(url, raw=True, timeout=20)
            for item in list(ET.fromstring(body).iter("item"))[:4]:
                t = item.findtext("title", "").rsplit(" - ", 1)[0].strip()
                if t and t not in out:
                    out.append(t)
        except Exception as e:
            print(f"[trends] {q}: {e}")
    return out[:limit]


if __name__ == "__main__":
    print("tech now", *tech_now(), sep="\n  ")
    for lane in QUERIES:
        print(lane, *headlines(lane), sep="\n  ")
