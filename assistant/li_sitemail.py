"""Hiring post without an email -> find the company's website -> an email PUBLISHED on that site.

Only addresses that are printed on the company's own pages (same domain) are returned: never guessed patterns
like firstname@company.com (guessed ones bounce and hurt Gmail sender reputation).
"""
import json, re, urllib.parse, urllib.request

UA = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_0) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126 Safari/537.36"}
SOCIAL = re.compile(r"linkedin\.|lnkd\.in|facebook\.|instagram\.|twitter\.|x\.com|youtube\.|youtu\.be|wa\.me|whatsapp|t\.me|"
                    r"naukri\.|indeed\.|glassdoor\.|foundit\.|shine\.|instahyre\.|cutshort\.|wellfound\.|angel\.co|"
                    r"forms\.gle|docs\.google|bit\.ly|tinyurl|github\.com|medium\.com|wikipedia\.|crunchbase\.|ambitionbox\.|"
                    r"zoominfo\.|apollo\.io|justdial\.|tracxn\.|quora\.|reddit\.", re.I)
URL_RE = re.compile(r"https?://[^\s)\]>\"']+|(?<![@\w.])(?:www\.)?[a-z0-9-]{2,}\.(?:ai|io|com|in|co\.in|co|tech|dev|app|net|org|so|xyz)\b(?![@\w-])[^\s)\]>\"']*", re.I)
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
PAGES = ["", "careers", "career", "jobs", "join-us", "contact", "contact-us", "about", "about-us"]
GOOD = ["career", "job", "hr", "hiring", "recruit", "talent", "people", "resume", "cv", "apply", "join", "work"]
OK = ["contact", "info", "hello", "hi", "team", "connect", "admin", "office", "founder", "ceo", "business"]
BAD = re.compile(r"partner|accomod|accommod|press|media|investor|marketing|grievance|compliance|ethics|whistle|^ir@|pr@|"
                 r"noreply|no-reply|donotreply|privacy|legal|abuse|security|dpo|gdpr|unsubscribe|example|sentry|wixpress|"
                 r"\.(png|jpe?g|gif|svg|webp)$|support|billing|invoice|accounts?@|sales@", re.I)


def _get(url, limit=400_000, timeout=10):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        if "html" not in (r.headers.get("Content-Type") or "html"):
            return ""
        return r.read(limit).decode("utf-8", errors="replace")


def domain(url):
    h = urllib.parse.urlparse(url if "://" in url else "https://" + url).hostname or ""
    return h.lower().removeprefix("www.")


def _root(d):
    parts = d.split(".")
    return ".".join(parts[-3:]) if len(parts) >= 3 and parts[-2] in ("co", "com", "org", "net", "ac") else ".".join(parts[-2:])


# Big companies hire through ATS portals: a contact@ on their site never reaches a recruiter -> skip them.
BIG = re.compile(r"\b(twilio|infosys|eaton|tcs|tata|wipro|accenture|cognizant|capgemini|deloitte|ibm|microsoft|google|amazon|oracle|"
                 r"hcl|tech ?mahindra|mphasis|ltimindtree|lti|persistent|zensar|kpmg|ey|pwc|nagarro|thoughtworks|barclays|hsbc|jpmorgan|"
                 r"citi|ubs|bmc|siemens|bosch|honeywell|nvidia|intel|qualcomm|adobe|salesforce|sap|turing|virtusa|hexaware|coforge|"
                 r"mastek|birlasoft|cybage|synechron|globant|epam|emerson|john deere|bajaj|reliance|flipkart|meta|uber|walmart|"
                 r"interview kickstart|yoloshy|itc|itc infotech|l&t|larsen|genpact|fractal|tiger analytics|mu sigma|quantiphi|publicis|sapient)\b", re.I)
STOP = {"pvt", "ltd", "private", "limited", "inc", "llp", "llc", "technologies", "technology", "solutions", "india", "labs", "the",
        "software", "systems", "services", "consulting", "global", "group", "recruiting", "recruitment", "hiring", "company"}


def _words(company):
    return [w for w in re.findall(r"[a-z0-9]+", (company or "").lower()) if len(w) > 2 and w not in STOP]


def _matches(company, d):
    w = _words(company)
    return not w or any(x in d.replace("-", "") for x in w)


def site_from_text(text, company=""):
    for u in URL_RE.findall(text or ""):
        u = u.rstrip(".,;:!")
        d = domain(u)
        if not SOCIAL.search(u) and "." in d and _matches(company, d):
            return "https://" + d
    return ""


def site_from_search(company, serper_key, log=print):
    """Google (Serper, 1 credit): first result that is not a social / job-board page."""
    if not company or not serper_key:
        return ""
    try:
        req = urllib.request.Request("https://google.serper.dev/search",
                                     json.dumps({"q": f"{company} official website", "num": 8, "gl": "in"}).encode(),
                                     {"X-API-KEY": serper_key, "Content-Type": "application/json"})
        res = json.load(urllib.request.urlopen(req, timeout=25))
    except Exception as e:
        log(f"[sitemail] search failed: {str(e)[:100]}")
        return ""
    words = _words(company)
    for it in res.get("organic", []):
        link = it.get("link") or ""
        if SOCIAL.search(link):
            continue
        d = domain(link)
        if words and any(w in d.replace("-", "") for w in words):     # domain must look like the company name
            return "https://" + d
    return ""


def emails_on_site(site, log=print):
    """(best_email, all_emails) printed on the site's own pages, same domain only."""
    d = _root(domain(site))
    found = {}
    for p in PAGES:
        url = f"https://{domain(site)}/{p}"
        try:
            html = _get(url)
        except Exception:
            continue
        html = html.replace("&#64;", "@").replace("%40", "@").replace("[at]", "@").replace("(at)", "@")
        for e in EMAIL_RE.findall(html):
            e = e.lower().strip(".")
            if BAD.search(e) or not e.endswith("@" + d) and not e.split("@")[1].endswith("." + d):
                continue
            found.setdefault(e, p)
        if any(any(g in e.split("@")[0] for g in GOOD) for e in found):
            break                                       # a careers/HR address is good enough, stop crawling
    if not found:
        return "", []

    def rank(e):
        local = e.split("@")[0]
        if any(g in local for g in GOOD): return 0
        if any(o in local for o in OK): return 1
        return 2
    best = sorted(found, key=lambda e: (rank(e), len(e)))
    return best[0], best


def find_email(text, company, serper_key="", log=print):
    """-> (site, email, all_emails). Empty strings when nothing trustworthy is found."""
    if BIG.search(company or ""):
        return "", "", []
    site = site_from_text(text, company) or (site_from_search(company, serper_key, log) if _words(company) else "")
    if not site:
        return "", "", []
    email, allm = emails_on_site(site, log)
    return site, email, allm


if __name__ == "__main__":
    import sys
    print(find_email(" ".join(sys.argv[2:]), sys.argv[1]))
