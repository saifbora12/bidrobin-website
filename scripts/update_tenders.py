#!/usr/bin/env python3
"""Refresh the live cleaning tender lists and rebuild the city tender pages.

Run weekly by .github/workflows/update-tenders.yml. Standard library only.

  python3 scripts/update_tenders.py            # fetch new notices, then build
  python3 scripts/update_tenders.py --no-fetch # rebuild pages from data/tenders.json

Data: Find a Tender (OCDS API) and Contracts Finder (search API), both
published under the Open Government Licence v3.0.
"""
import datetime as dt
import html
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "data", "tenders.json")
OUT_DIR = os.path.join(ROOT, "cleaning-tenders")
SITE = "https://bidrobin.co.uk"

# Set to False once three firms have taken the £595 launch offer.
LAUNCH_OFFER = True

FTS_API = "https://www.find-tender.service.gov.uk/api/1.0/ocdsReleasePackages"
CF_API = "https://www.contractsfinder.service.gov.uk/api/rest/2/search_notices/json"
UA = "BidRobin tender pages (+https://bidrobin.co.uk)"
LOOKBACK_DAYS = 75

CLEAN_WORDS = re.compile(r"\bcleaning\b|\bcleaners?\b|janitorial|window clean|washroom|hygiene services", re.I)
NOT_SERVICES = re.compile(r"^supply\b|\bsupply and delivery\b|\b(supply of|purchase of|provision of cleaning (materials|products|consumables|equipment)|cleaning (materials|products|consumables|chemicals|equipment|machines?))\b", re.I)
STANDING = re.compile(r"dynamic purchasing|\bDPS\b|framework agreement|approved list", re.I)
GROUNDS_WORDS = re.compile(r"grounds? maintenance|grounds? care|grass[- ]cutting|grass cut|landscape maintenance|landscaping services|grounds services|gardening services|horticultur", re.I)
EXCLUDE_WORDS = re.compile(r"legionella|water quality|drain|sewer|gully|gullies|street cleansing|road sweep|graffiti|asbestos|vehicle wash|duct|decontamination|sterile services", re.I)

# ---------------------------------------------------------------- areas
# nuts: delivery (or buyer) NUTS codes that count as the city.
# pc: buyer postcode areas that count as the city when the notice has no
#     specific delivery location of its own.
# region: the region shown underneath as "more nearby".
REGIONS = {
    "UKC": "North East", "UKD": "North West", "UKE": "Yorkshire and the Humber",
    "UKF": "East Midlands", "UKG": "West Midlands", "UKH": "East of England",
    "UKI": "London", "UKJ": "South East", "UKK": "South West", "UKL": "Wales",
    "UKM": "Scotland", "UKN": "Northern Ireland",
}
CF_REGION = {v.lower(): k for k, v in REGIONS.items()}
CF_REGION["yorkshire and the humber"] = "UKE"

AREAS = [
    dict(slug="london", name="London", area="Greater London", nuts=["UKI"],
         pc="E EC N NW SE SW W WC BR CR DA EN HA IG KT RM SM TW UB",
         region=["UKJ", "UKH"], region_name="the South East and East of England",
         buyers="the 32 London boroughs and the City of London, NHS trusts, universities, the Greater London Authority group, housing associations and central government departments",
         note="London has more public sector cleaning contracts than anywhere else in the UK, but many are large multi-site deals. Smaller firms do best on single-borough, single-building or school contracts, or as a named subcontractor."),
    dict(slug="manchester", name="Manchester", area="Greater Manchester", nuts=["UKD3"],
         pc="M BL OL SK WN", region=["UKD"], region_name="the North West",
         buyers="the ten Greater Manchester councils, NHS trusts, universities and colleges, academy trusts, Transport for Greater Manchester and housing associations",
         note="Greater Manchester buyers often split cleaning by borough or building type, which suits local firms with references in schools, offices or health premises."),
    dict(slug="birmingham", name="Birmingham", area="the West Midlands", nuts=["UKG3"],
         pc="B WS WV DY CV", region=["UKG"], region_name="the wider West Midlands",
         buyers="Birmingham City Council and the other West Midlands councils, NHS trusts, colleges and universities, academy trusts and housing associations",
         note="The West Midlands has a steady flow of school, college and housing cleaning contracts. Buyers here often ask for social value commitments tied to local jobs."),
    dict(slug="leeds", name="Leeds", area="West Yorkshire", nuts=["UKE4"],
         pc="LS BD HX HD WF", region=["UKE"], region_name="Yorkshire and the Humber",
         buyers="Leeds, Bradford, Calderdale, Kirklees and Wakefield councils, NHS trusts, universities, academy trusts and housing associations",
         note="West Yorkshire buyers often run cleaning through frameworks such as YPO, so it pays to watch for both direct tenders and framework call-offs."),
    dict(slug="liverpool", name="Liverpool", area="Merseyside", nuts=["UKD7"],
         pc="L CH", region=["UKD"], region_name="the North West",
         buyers="Liverpool City Council and the other Merseyside councils, NHS trusts, universities, academy trusts and housing associations",
         note="Merseyside contracts are often smaller and single-site, which suits local firms bidding for their first public sector work."),
    dict(slug="sheffield", name="Sheffield", area="South Yorkshire", nuts=["UKE3"],
         pc="S DN", region=["UKE"], region_name="Yorkshire and the Humber",
         buyers="Sheffield, Rotherham, Barnsley and Doncaster councils, NHS trusts, universities, academy trusts and housing providers",
         note="South Yorkshire buyers frequently tender school and leisure centre cleaning, where clear staffing plans and term-time cover win marks."),
    dict(slug="newcastle", name="Newcastle", area="Tyneside and the North East", nuts=["UKC2"],
         pc="NE SR", region=["UKC"], region_name="the wider North East",
         buyers="Newcastle, Gateshead, North and South Tyneside, Sunderland and Northumberland councils, NHS trusts, universities and housing associations",
         note="North East buyers often weight social value heavily, so local employment and apprenticeship commitments can make the difference."),
    dict(slug="nottingham", name="Nottingham", area="Nottinghamshire", nuts=["UKF14", "UKF15", "UKF16"],
         pc="NG", region=["UKF"], region_name="the East Midlands",
         buyers="Nottingham City Council, Nottinghamshire County Council and the district councils, NHS trusts, universities and academy trusts",
         note="Nottinghamshire district councils regularly tender office, public toilet and community building cleaning at values small firms can handle."),
    dict(slug="leicester", name="Leicester", area="Leicestershire", nuts=["UKF2"],
         pc="LE", region=["UKF"], region_name="the East Midlands",
         buyers="Leicester City Council, Leicestershire County Council and the district councils, NHS trusts, universities and academy trusts",
         note="Leicestershire buyers often use ESPO frameworks as well as direct tenders, so both are worth watching."),
    dict(slug="bristol", name="Bristol", area="Bristol and Bath", nuts=["UKK11", "UKK12"],
         pc="BS BA", region=["UKK"], region_name="the South West",
         buyers="Bristol City Council, Bath and North East Somerset, North Somerset and South Gloucestershire councils, NHS trusts, universities and housing associations",
         note="Bristol buyers put a strong emphasis on environmental standards, so greener products and low-emission travel between sites are worth showing."),
    dict(slug="cardiff", name="Cardiff", area="Cardiff and South East Wales", nuts=["UKL22", "UKL21", "UKL16"],
         pc="CF NP", region=["UKL"], region_name="the rest of Wales",
         buyers="Cardiff, Newport and the Vale of Glamorgan councils, NHS Wales health boards, universities, colleges and the Welsh Government",
         note="Welsh buyers often publish on Sell2Wales as well as Find a Tender, and many ask about Welsh language provision and the Well-being of Future Generations Act."),
    dict(slug="glasgow", name="Glasgow", area="Glasgow and the West of Scotland", nuts=["UKM8"],
         pc="G PA ML", region=["UKM"], region_name="the rest of Scotland",
         buyers="Glasgow City Council and the surrounding councils, NHS Greater Glasgow and Clyde, universities, colleges and housing associations",
         note="Scottish buyers publish on Public Contracts Scotland, and most ask for community benefits, the Scottish version of social value."),
    dict(slug="edinburgh", name="Edinburgh", area="Edinburgh and the Lothians", nuts=["UKM75", "UKM73", "UKM78"],
         pc="EH", region=["UKM"], region_name="the rest of Scotland",
         buyers="the City of Edinburgh Council, the Lothian councils, NHS Lothian, universities, colleges and Scottish Government bodies",
         note="Edinburgh has many government and university buildings, so security-cleared staff and out-of-hours cleaning are common requirements."),
    dict(slug="belfast", name="Belfast", area="Belfast and Northern Ireland", nuts=["UKN"],
         pc="BT", region=[], region_name="",
         buyers="Belfast City Council and the other Northern Ireland councils, health and social care trusts, the Education Authority, universities and housing bodies",
         note="Northern Ireland buyers mostly publish on eTendersNI, with larger contracts also on Find a Tender."),
]


PC_REGION = {}
for _a in AREAS:
    for _p in _a["pc"].split():
        PC_REGION.setdefault(_p, _a["nuts"][0][:3])
for _reg, _pcs in {
    "UKC": "DL TS DH", "UKD": "PR BB FY LA CW WA CA", "UKE": "YO HU HG",
    "UKF": "NN DE LN", "UKG": "ST TF WR HR SY", "UKH": "CB CO IP NR PE CM SS LU AL SG WD",
    "UKJ": "BN CT ME TN GU RG OX MK SO PO HP SL RH", "UKK": "PL TR EX TQ TA DT BH SP SN GL",
    "UKL": "SA LL LD", "UKM": "AB DD KY FK PH IV KW DG TD KA HS ZE",
}.items():
    for _p in _pcs.split():
        PC_REGION.setdefault(_p, _reg)


def now_utc():
    return dt.datetime.now(dt.timezone.utc)


def parse_dt(s):
    if not s:
        return None
    try:
        d = dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
        if d.tzinfo is None:
            d = d.replace(tzinfo=dt.timezone.utc)
        return d
    except ValueError:
        return None


# ---------------------------------------------------------------- fetching
def http_get_json(url, data=None, tries=8):
    for attempt in range(tries):
        req = urllib.request.Request(url, data=data, headers={
            "User-Agent": UA, "Accept": "application/json",
            **({"Content-Type": "application/json"} if data else {})})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code == 429 or e.code >= 500:
                wait = int(e.headers.get("Retry-After") or 30) + 2
                print(f"  HTTP {e.code}, waiting {wait}s", flush=True)
                time.sleep(wait)
                continue
            raise
        except (urllib.error.URLError, TimeoutError) as e:
            print(f"  network error {e}, retrying", flush=True)
            time.sleep(10 * (attempt + 1))
    raise RuntimeError(f"gave up on {url}")


def is_cleaning_cpv(c):
    # 9091 cleaning services, 90900000 cleaning and sanitation, 90921 disinfection.
    # Leaves out pest control, tank, chimney and street cleaning.
    if c.startswith(("90913", "90915")):
        return False
    return c.startswith("9091") or c == "90900000" or c.startswith("90921")


def is_cleaning(title, desc, cpvs):
    title = title or ""
    if EXCLUDE_WORDS.search(title) or STANDING.search(title):
        return False
    if any(is_cleaning_cpv(c) for c in cpvs):
        return not NOT_SERVICES.search(title)
    if cpvs and cpvs[0].startswith("3"):
        return False  # main classification is goods
    return bool(CLEAN_WORDS.search(title)) and not NOT_SERVICES.search(title)


def is_grounds(title, desc, cpvs):
    """Grounds maintenance and grass cutting services (77310000 to 77320000)."""
    title = title or ""
    if STANDING.search(title) or re.search(r"\b(supply|purchase|lease|hire) of\b|machinery|mowers?\b|equipment|vehicle", title, re.I):
        return False
    if any(c.startswith(("7731", "7732")) for c in cpvs):
        return True
    return bool(GROUNDS_WORDS.search(title))


def compact_fts(rel):
    """Reduce an OCDS release to the fields the pages use."""
    t = rel.get("tender") or {}
    cpvs = [t.get("classification", {}).get("id")]
    for it in t.get("items") or []:
        cpvs += [c.get("id") for c in it.get("additionalClassifications") or []]
    cpvs = [c for c in cpvs if c]
    buyer = next((p for p in rel.get("parties") or [] if "buyer" in (p.get("roles") or [])), {})
    deliv = []
    for it in t.get("items") or []:
        for a in it.get("deliveryAddresses") or []:
            if a.get("region"):
                deliv.append(a["region"])
    for a in t.get("deliveryAddresses") or []:
        if a.get("region"):
            deliv.append(a["region"])
    val = t.get("value") or {}
    return {
        "src": "fts", "ocid": rel.get("ocid"), "id": rel.get("id"), "date": rel.get("date"),
        "tags": rel.get("tag") or [], "title": t.get("title"),
        "desc": (t.get("description") or "")[:600], "status": t.get("status"),
        "end": (t.get("tenderPeriod") or {}).get("endDate"),
        "val": val.get("amount"), "valGross": val.get("amountGross"), "cur": val.get("currency"),
        "buyer": buyer.get("name"), "addr": buyer.get("address") or {},
        "deliv": deliv, "cpvs": cpvs, "lots": len(t.get("lots") or []),
    }


def merge(old, new):
    """Newer release wins, but keep earlier values for fields it leaves out."""
    if not old:
        return new
    a, b = (old, new) if (old.get("date") or "") <= (new.get("date") or "") else (new, old)
    out = dict(a)
    for k, v in b.items():
        if v not in (None, "", [], {}):
            out[k] = v
    out["first"] = min(filter(None, [old.get("first") or old.get("date"), new.get("first") or new.get("date")]))
    return out


def fetch_fts(state):
    since = parse_dt(state.get("fts_from"))
    floor = now_utc() - dt.timedelta(days=LOOKBACK_DAYS)
    start = max(since - dt.timedelta(days=2), floor) if since else floor
    if "grounds" not in (state.get("kinds") or []):
        start = floor  # first run that keeps grounds tenders: look back the full window
    run_started = now_utc()
    url = f"{FTS_API}?limit=100&updatedFrom={start.strftime('%Y-%m-%dT%H:%M:%S')}"
    tenders, dead = state["tenders"], set(state.get("dead") or [])
    pages = 0
    print(f"Find a Tender from {start:%Y-%m-%d %H:%M}", flush=True)
    while url:
        j = http_get_json(url)
        pages += 1
        for rel in j.get("releases") or []:
            tags = rel.get("tag") or []
            ocid = rel.get("ocid")
            if any(re.search(r"award|contract|Cancellation", x) for x in tags):
                dead.add(ocid)
                tenders.pop(ocid, None)
                continue
            if ocid in dead or not any(x in ("tender", "tenderUpdate") for x in tags):
                continue
            c = compact_fts(rel)
            if ocid in tenders or is_cleaning(c["title"], c["desc"], c["cpvs"]) or is_grounds(c["title"], c["desc"], c["cpvs"]):
                tenders[ocid] = merge(tenders.get(ocid), c)
        url = (j.get("links") or {}).get("next")
        if pages % 25 == 0:
            print(f"  {pages} pages, {len(tenders)} tenders kept", flush=True)
        time.sleep(1.0)
    state["fts_from"] = run_started.strftime("%Y-%m-%dT%H:%M:%SZ")
    state["kinds"] = ["cleaning", "grounds"]
    state["dead"] = sorted(d for d in dead if d)[-20000:]
    print(f"Find a Tender done: {pages} pages", flush=True)


CF_CPVS = ["90910000", "90911000", "90911100", "90911200", "90911300", "90919000",
           "90919100", "90919200", "90919300", "79993100"]
GROUNDS_CF_CPVS = ["77310000", "77311000", "77312000", "77313000", "77314000", "77314100", "77320000"]


def fetch_cf(state):
    found = {}
    for crit in ({"cpvCodes": CF_CPVS}, {"keyword": "cleaning"}, {"keyword": "cleaners"},
                 {"cpvCodes": GROUNDS_CF_CPVS}, {"keyword": "grounds maintenance"}, {"keyword": "grass cutting"}):
        body = {"searchCriteria": {"types": ["Contract"], "statuses": ["Open"], **crit}, "size": 1000}
        j = http_get_json(CF_API, data=json.dumps(body).encode())
        for n in j.get("noticeList") or []:
            found[n["item"]["id"]] = n["item"]
        time.sleep(2)
    state["cf"] = parse_cf(found.values())
    print(f"Contracts Finder: {len(state['cf'])} open cleaning and grounds notices", flush=True)


def parse_cf(items):
    out = {}
    for it in items:
        title = html.unescape(it.get("title") or "")
        desc = html.unescape(it.get("description") or "")
        cpvs = (it.get("cpvCodesExtended") or it.get("cpvCodes") or "").replace(",", " ").split()
        if not (is_cleaning(title, desc, cpvs) or is_grounds(title, desc, cpvs)):
            continue
        if STANDING.search(title) or STANDING.search(desc[:400]):
            continue  # standing supplier lists, not a contract to bid for this week
        regions = [CF_REGION.get(r.strip().lower()) for r in (it.get("regionText") or it.get("region") or "").split(",")]
        regions = [r for r in regions if r]
        if len(regions) > 3:
            regions = []
        key = "cf-" + it["id"]
        out[key] = {
            "src": "cf", "ocid": key, "id": it["id"], "date": it.get("publishedDate"),
            "title": title, "desc": desc[:600], "status": "active", "end": it.get("deadlineDate"),
            "val": it.get("valueHigh") or it.get("valueLow") or None, "valGross": None, "cur": "GBP",
            "buyer": html.unescape(it.get("organisationName") or ""),
            "addr": {"postalCode": it.get("postcode") or ""}, "deliv": regions, "cpvs": cpvs,
            "sme": it.get("isSuitableForSme"),
        }
    return out


# ---------------------------------------------------------------- shaping
def norm(s):
    s = re.sub(r"^\s*[A-Z]{1,5}[0-9][\w/.-]*\s*[-:~]\s*", "", s or "")  # leading reference, e.g. "CA18695 - "
    return re.sub(r"[^a-z0-9]", "", s.lower())[:60]


def live_tenders(state, kind="cleaning"):
    match = is_grounds if kind == "grounds" else is_cleaning
    now = now_utc()
    dead = set(state.get("dead") or [])
    rows, seen = [], set()
    pool = list(state["tenders"].values()) + list((state.get("cf") or {}).values())
    pool.sort(key=lambda r: 0 if r.get("src", "fts") == "fts" else 1)
    for r in pool:
        if r["ocid"] in dead:
            continue
        end = parse_dt(r.get("end"))
        if not end or end < now or end > now + dt.timedelta(days=365):
            continue  # closed, or a long-running standing list
        if STANDING.search(r.get("title") or ""):
            continue
        if r.get("status") not in (None, "active"):
            continue
        if any(d and not d.startswith("UK") for d in r.get("deliv") or []) and not any(
                (d or "").startswith("UK") for d in r.get("deliv") or []):
            continue  # delivered overseas
        if not match(r.get("title"), r.get("desc"), r.get("cpvs") or []):
            continue
        if kind == "grounds" and is_cleaning(r.get("title"), r.get("desc"), r.get("cpvs") or []) \
                and not GROUNDS_WORDS.search(r.get("title") or ""):
            continue  # a cleaning contract with a little gardening on the side
        k = norm(r.get("title")) + norm(r.get("buyer"))[:20]
        if k in seen:
            continue
        seen.add(k)
        rows.append(r)
    rows.sort(key=lambda r: r["end"])
    return rows


def pc_area(r):
    m = re.match(r"\s*([A-Za-z]{1,2})\d", (r.get("addr") or {}).get("postalCode") or "")
    return m.group(1).upper() if m else ""


def locs(r):
    out = [d.upper() for d in r.get("deliv") or [] if d and d.upper().startswith("UK") and len(d) > 2]
    if not out:
        reg = ((r.get("addr") or {}).get("region") or "").upper()
        if reg.startswith("UK") and len(reg) > 2:
            out = [reg]
        elif PC_REGION.get(pc_area(r)):
            out = [PC_REGION[pc_area(r)]]
    return out


def in_city(r, a):
    ls = locs(r)
    if any(l.startswith(n) for l in ls for n in a["nuts"]):
        return True
    pc_match = pc_area(r) in a["pc"].split()
    # A broader code that contains the city (e.g. UKK1 for Bristol) counts if the buyer is local.
    if pc_match and any(n.startswith(l) for l in ls if len(l) >= 4 for n in a["nuts"]):
        return True
    if any(len(l) >= 4 for l in ls):
        return False  # specific places elsewhere
    home = a["nuts"][0][:3]
    return pc_match and (not ls or home in ls)


def in_region(r, a):
    return any(l.startswith(p) for l in locs(r) for p in a["region"])


def region_of(r):
    ls = locs(r)
    regs = {l[:3] for l in ls if l[:3] in REGIONS}
    if len(regs) == 1:
        return regs.pop()
    return None if regs else "UK"


# ---------------------------------------------------------------- html
def esc(s):
    return html.escape(s or "", quote=True)


def money(r):
    v = r.get("val")
    try:
        v = float(v)
    except (TypeError, ValueError):
        return "Value not stated"
    if v <= 1:
        return "Value not stated"
    if v >= 1_000_000:
        s = f"£{v / 1_000_000:.2f}".rstrip("0").rstrip(".") + "m"
    elif v >= 10_000:
        s = f"£{v / 1000:,.0f}k"
    else:
        s = f"£{v:,.0f}"
    return s + (" exc VAT" if r.get("valGross") and float(r["valGross"]) > v else "")


def fmt_date(s, with_time=True):
    d = parse_dt(s)
    if not d:
        return ""
    d = d.astimezone(dt.timezone(dt.timedelta(0)))  # notices are UK time; close enough for listing
    out = f"{d.day} {d:%b %Y}"
    if with_time and (d.hour or d.minute) and not (d.hour == 23 and d.minute == 59):
        out += f", {d:%H:%M}"
    return out


def link(r):
    if r.get("src") == "cf":
        return f"https://www.contractsfinder.service.gov.uk/Notice/{r['id']}", "Contracts Finder"
    return f"https://www.find-tender.service.gov.uk/Notice/{r['id']}", "Find a Tender"


def where(r):
    loc = (r.get("addr") or {}).get("locality") or ""
    reg = region_of(r)
    regname = REGIONS.get(reg, "UK-wide" if reg == "UK" else "")
    if loc and regname and loc.lower() not in regname.lower():
        return f"{loc}, {regname}"
    return loc or regname or "See notice"


def summary(r):
    d = re.sub(r"\s+", " ", r.get("desc") or "").strip()
    if not d or norm(d)[:40] == norm(r.get("title"))[:40]:
        return ""
    if len(d) > 220:
        d = d[:220].rsplit(" ", 1)[0].rstrip(",.;:") + "…"
    return d


def tender_card(r):
    href, src = link(r)
    days = (parse_dt(r["end"]) - now_utc()).days
    soon = f'<span class="pill maybe">Closes in {days} day{"s" if days != 1 else ""}</span>' if days < 10 else \
        '<span class="pill go">Open</span>'
    s = summary(r)
    return f"""      <li class="item" id="t-{esc(r['id'])}">
        <h3>{esc(r['title'])}</h3>{soon}
        <div class="meta">{esc(r.get('buyer'))} &nbsp;|&nbsp; {esc(where(r))} &nbsp;|&nbsp; {esc(money(r))} &nbsp;|&nbsp; Closes {esc(fmt_date(r['end']))}</div>
        {f'<p class="why">{esc(s)}</p>' if s else ''}
        <a class="src" href="{href}" rel="nofollow noopener" target="_blank">Official notice on {src}<span class="vh"> (opens in a new tab)</span></a>
      </li>"""


def tender_list(rows):
    return '    <ul class="tlist mail-body">\n' + "\n".join(tender_card(r) for r in rows) + "\n    </ul>"


def page_shell(title, desc, path, body, jsonld=None):
    tpl = open(os.path.join(ROOT, "newsletter.html"), encoding="utf-8").read()
    head, rest = tpl.split("<title>", 1)
    rest = rest.split("\n", 2)[2]  # drop the template's title and description lines
    top, _ = rest.split('<main id="main">', 1)
    foot = tpl.split("</main>", 1)[1]
    url = SITE + path
    extra = (f'<link rel="canonical" href="{url}">\n'
             f'<meta property="og:type" content="website">\n'
             f'<meta property="og:title" content="{esc(title)}">\n'
             f'<meta property="og:description" content="{esc(desc)}">\n'
             f'<meta property="og:url" content="{url}">\n'
             f'<meta name="robots" content="index,follow,max-snippet:-1">\n')
    if jsonld:
        extra += '<script type="application/ld+json">' + json.dumps(jsonld, ensure_ascii=False) + "</script>\n"
    return (f"{head}<title>{esc(title)}</title>\n<meta name=\"description\" content=\"{esc(desc)}\">\n"
            f"{extra}{top}<main id=\"main\">\n{body}\n</main>{foot}")


def signup(tag, what="cleaning"):
    return f"""    <form class="cta-form" action="https://buttondown.com/api/emails/embed-subscribe/bidrobinuk" method="post" target="_blank">
      <input type="hidden" name="embed" value="1">
      <input type="hidden" name="tag" value="{tag}">
      <h2 class="qh">Get new {what} tenders every Monday, free</h2>
      <p class="small">Five open public sector cleaning and facilities tenders, each with the buyer, value, closing date, official link and a one-line verdict on who it suits.</p>
      <label for="bd-email">Work email</label>
      <input id="bd-email" name="email" type="email" required autocomplete="email">
      <label class="check"><input type="checkbox" name="consent" value="yes" required><span>Yes, send me the free weekly Cleaning Tenders This Week email. I can unsubscribe at any time. See the <a href="/privacy.html">privacy notice</a>.</span></label>
      <button class="btn" type="submit">Subscribe free</button>
    </form>"""


def offers(what="cleaning"):
    offer = ("<p><strong>Launch offer:</strong> our first 3 clients pay £595 for their first Bid Draft instead of £850. "
             "Same scope, first draft in 3 working days, one per firm.</p>") if LAUNCH_OFFER else \
        "<p>Bid Drafts are from £850 per tender, with a first draft in 3 working days.</p>"
    return f"""  <div class="offer-grid">
    <div class="offer-card">
      <h3>Lost a {what} tender?</h3>
      <p>Send us the bid and we'll email a free one-page note on where the marks went and the three changes that would lift your next score.</p>
      <a class="btn ghost" href="/bid-review.html">Get a free bid review</a>
    </div>
    <div class="offer-card hot">
      <h3>Want help bidding for one of these?</h3>
      <p>We read the tender pack and write your quality answers, method statement and social value response, ready for you to check and submit.</p>
      {offer}
      <a class="btn" href="/prices.html">See Bid Draft prices</a>
    </div>
  </div>"""


TIPS = """  <h2>How to win public sector cleaning contracts</h2>
  <ol class="tips">
    <li><strong>Read the scoring first.</strong> Most cleaning tenders are marked 40 to 60 per cent on quality. Find the questions with the most marks and plan your answers around the buyer's own words.</li>
    <li><strong>Show a method, not a promise.</strong> Evaluators score what you'll actually do: frequencies, staffing hours, supervision, how you check quality and what happens when a cleaner is off sick.</li>
    <li><strong>Get TUPE and mobilisation right.</strong> If staff transfer to you, explain how you'll consult them and keep the service running from day one.</li>
    <li><strong>Make social value local.</strong> Commit to measurable things in the buyer's area, such as local hires, apprenticeships and paying the Real Living Wage.</li>
  </ol>
  <p>See how this looks in practice in our <a href="/sample-bid.html">model cleaning bid</a>.</p>"""


def city_page(a, rows, updated):
    city = [r for r in rows if in_city(r, a)]
    near = [r for r in rows if r not in city and a["region"] and in_region(r, a)][:15]
    n = len(city)
    title = f"Cleaning Tenders in {a['name']} | Live Council & NHS Contracts | BidRobin"
    if n:
        desc = (f"{n} live public sector cleaning tender{'s' if n != 1 else ''} in {a['area']}, with buyer, value, "
                f"closing date and official link. Updated every Monday. Free weekly email.")
    else:
        desc = (f"Live public sector cleaning tenders in {a['area']} and {a['region_name'] or 'nearby'}, with official "
                f"links and closing dates. Updated every Monday. Free weekly email.")
    others = " ".join(f'<a href="/cleaning-tenders/{o["slug"]}/">{esc(o["name"])}</a>'
                      for o in AREAS if o is not a)
    if city:
        main_list = tender_list(city)
    else:
        main_list = (f'    <p class="empty">There are no open cleaning tenders in {esc(a["area"])} on Find a Tender or '
                     f'Contracts Finder this week. New ones are published most weeks, so get the free Monday email '
                     f'below to hear about the next one.</p>')
    near_html = ""
    if near:
        near_html = f"""
<section class="tint tsec">
  <div class="wrap">
    <h2 class="sub">More cleaning tenders across {esc(a['region_name'])}</h2>
    <p>Within reach for many {esc(a['name'])} firms, especially if you already cover more than one town.</p>
{tender_list(near)}
  </div>
</section>"""
    if n:
        count_line = (f"<strong>{n}</strong> open cleaning tender{'s' if n != 1 else ''} in {esc(a['area'])}"
                      + (f", plus {len(near)} more across {esc(a['region_name'])}." if near else "."))
    else:
        count_line = (f"No open cleaning tenders in {esc(a['area'])} right now"
                      + (f", but <strong>{len(near)}</strong> across {esc(a['region_name'])}." if near else "."))
    faq = [
        (f"Where are cleaning tenders in {a['name']} published?",
         f"Public sector buyers in {a['area']} publish contracts on Find a Tender (above the procurement thresholds) "
         f"and Contracts Finder (smaller contracts in England), and often on their own e-tendering portals too. "
         f"This page pulls the live cleaning notices from both government services every Monday."),
        (f"Who buys cleaning services in {a['name']}?",
         f"Buyers include {a['buyers']}."),
        ("Can a small cleaning company win these contracts?",
         "Yes. Many are single-site or split into lots, and buyers must consider small firms. You'll usually need "
         "public liability insurance, references from similar work and clear health and safety and COSHH policies."),
    ]
    jsonld = [{
        "@context": "https://schema.org", "@type": "FAQPage",
        "mainEntity": [{"@type": "Question", "name": q, "acceptedAnswer": {"@type": "Answer", "text": ans}} for q, ans in faq]},
        {"@context": "https://schema.org", "@type": "BreadcrumbList", "itemListElement": [
            {"@type": "ListItem", "position": 1, "name": "BidRobin", "item": SITE + "/"},
            {"@type": "ListItem", "position": 2, "name": "Cleaning tenders", "item": SITE + "/cleaning-tenders/"},
            {"@type": "ListItem", "position": 3, "name": a["name"], "item": f"{SITE}/cleaning-tenders/{a['slug']}/"}]}]
    faq_html = "\n".join(f"    <details><summary>{esc(q)}</summary><p>{esc(ans)}</p></details>" for q, ans in faq)
    body = f"""<section class="page-head tsec">
  <div class="wrap">
    <p class="crumbs"><a href="/cleaning-tenders/">Cleaning tenders</a> / {esc(a['name'])}</p>
    <h1>Cleaning tenders in {esc(a['name'])}</h1>
    <p>Live public sector cleaning contracts in {esc(a['area'])}, from Find a Tender and Contracts Finder. Each one links to the official notice. Updated every Monday, last on {esc(updated)}.</p>
    <p class="count">{count_line}</p>
{main_list}
  </div>
</section>{near_html}
<section class="tsec">
  <div class="wrap two">
    <div>
      <h2>Cleaning contracts in {esc(a['name'])}</h2>
      <p>{esc(a['note'])}</p>
      <p>Buyers in the area include {esc(a['buyers'])}.</p>
{TIPS}
    </div>
{signup('city-' + a['slug'])}
  </div>
</section>
<section class="tint tsec">
  <div class="wrap">
{offers()}
  </div>
</section>
<section class="tsec">
  <div class="wrap">
    <div class="faq">
    <h2>Questions</h2>
{faq_html}
    </div>
    <p class="other">Cleaning tenders in other cities: {others}. Or see <a href="/cleaning-tenders/">all live cleaning tenders in the UK</a>.</p>
    <p class="disclaim">Tender details are summarised from Find a Tender and Contracts Finder under the Open Government Licence v3.0. Always check the official notice and tender documents before you bid. BidRobin is not the buyer and isn't connected to any of the organisations listed.</p>
  </div>
</section>"""
    return page_shell(title, desc, f"/cleaning-tenders/{a['slug']}/", body, jsonld), n


def hub_page(rows, counts, updated):
    groups = {}
    for r in rows:
        groups.setdefault(region_of(r) or "UK", []).append(r)
    order = [k for k in REGIONS if k in groups] + (["UK"] if "UK" in groups else [])
    cities = "\n".join(
        f'      <li><a href="/cleaning-tenders/{a["slug"]}/"><b>{esc(a["name"])}</b><span>{counts[a["slug"]]} open</span></a></li>'
        for a in AREAS)
    jump = " ".join(f'<a href="#{k.lower()}">{esc(REGIONS.get(k, "Several regions"))} ({len(groups[k])})</a>' for k in order)
    sections = ""
    for k in order:
        name = REGIONS.get(k, "Across several regions")
        sections += f"""
    <h2 class="rhead" id="{k.lower()}">{esc(name)} <span>{len(groups[k])}</span></h2>
{tender_list(groups[k])}"""
    title = "Cleaning Tenders UK | Live Public Sector Cleaning Contracts | BidRobin"
    desc = (f"{len(rows)} live UK public sector cleaning tenders from councils, NHS trusts, schools and housing "
            f"associations, by city and region, with official links. Updated every Monday.")
    jsonld = {"@context": "https://schema.org", "@type": "BreadcrumbList", "itemListElement": [
        {"@type": "ListItem", "position": 1, "name": "BidRobin", "item": SITE + "/"},
        {"@type": "ListItem", "position": 2, "name": "Cleaning tenders", "item": SITE + "/cleaning-tenders/"}]}
    body = f"""<section class="page-head tsec">
  <div class="wrap">
    <h1>Live cleaning tenders in the UK</h1>
    <p>Every open public sector cleaning contract we can find on Find a Tender and Contracts Finder, from councils, NHS trusts, schools, universities and housing associations. Updated every Monday, last on {esc(updated)}.</p>
    <h2 class="qh">Cleaning tenders by city</h2>
    <ul class="cities">
{cities}
    </ul>
    <h2 class="qh">By type of contract</h2>
    <ul class="cities">
{services_html(rows)}
    </ul>
  </div>
</section>
<section class="tint tsec">
  <div class="wrap">
{offers()}
  </div>
</section>
<section class="tsec">
  <div class="wrap">
    <h2>All {len(rows)} open cleaning tenders, by region</h2>
    <p class="jump">{jump}</p>
{sections}
  </div>
</section>
<section class="tint tsec">
  <div class="wrap two">
    <div>
{TIPS}
    </div>
{signup('cleaning-tenders-hub')}
  </div>
</section>
<section class="tsec">
  <div class="wrap">
    <p class="disclaim">Tender details are summarised from Find a Tender and Contracts Finder under the Open Government Licence v3.0. Always check the official notice and tender documents before you bid. BidRobin is not the buyer and isn't connected to any of the organisations listed.</p>
  </div>
</section>"""
    return page_shell(title, desc, "/cleaning-tenders/", body, jsonld)


SERVICES = [
    dict(slug="window-cleaning", path="/cleaning-tenders/window-cleaning/", name="Window cleaning", tile="Windows",
         filt=re.compile(r"window|glazing|high[- ]level clean|cladding clean", re.I),
         h1="Window cleaning tenders in the UK",
         title="Window Cleaning Tenders UK | Live Council & Housing Contracts | BidRobin",
         intro="Live public sector window cleaning contracts from councils, housing associations, NHS trusts, schools and universities, from Find a Tender and Contracts Finder.",
         note="Window cleaning contracts are often let by housing associations and councils across many blocks or sites, and they're usually split into lots by area. That makes them a good first public sector contract for a local window cleaning firm. Buyers will look for working at height method statements, water-fed pole or access equipment, insurance, and how you'll report missed or extra cleans.",
         faq=[("Who buys window cleaning services?",
               "Housing associations and councils are the biggest buyers, for blocks of flats, sheltered housing and offices. NHS trusts, universities, colleges and schools also tender window and high-level cleaning."),
              ("What do window cleaning tenders ask for?",
               "Expect questions on working at height, risk assessments, equipment such as water-fed poles or access platforms, staff training, how you schedule and evidence each clean, and complaints. Most also ask for public liability insurance of at least £5m and references."),
              ("Can a small window cleaning firm win these?",
               "Yes. Many housing and council contracts are split into lots by area, and buyers must consider small firms. A clear method, good references and local cover score well.")]),
    dict(slug="school-cleaning", path="/cleaning-tenders/school-cleaning/", name="School and college cleaning", tile="Schools",
         filt=re.compile(r"school|academ|college|sixth form|primary|educat|learning|universit|\bMAT\b", re.I),
         h1="School and college cleaning tenders in the UK",
         title="School Cleaning Tenders UK | Live Academy & College Contracts | BidRobin",
         intro="Live cleaning contracts from academy trusts, schools, colleges and universities, from Find a Tender and Contracts Finder.",
         note="Schools, academy trusts and colleges re-tender cleaning every three to five years, often through frameworks such as CPC or ESPO with a mini competition. Most expect term-time and holiday deep-clean plans, DBS-checked staff, safeguarding training and a plan for keeping the current cleaners under TUPE.",
         faq=[("When do schools tender their cleaning?",
               "Most school and academy contracts start in April or September, so tenders tend to appear four to six months before. Many run for three years with an option to extend."),
              ("What do school cleaning tenders ask for?",
               "Expect questions on safeguarding and DBS checks, term-time and holiday cleaning, TUPE, supervision and quality checks, COSHH, and social value such as local jobs. Price is usually 40 to 60 per cent of the score."),
              ("Can a small cleaning company win a school contract?",
               "Yes. Single schools and small trusts often prefer a local firm that can show steady staffing and a named supervisor.")]),
]

GROUNDS_TIPS = """  <h2>How to win public sector grounds maintenance contracts</h2>
  <ol class="tips">
    <li><strong>Price the schedule, not the site.</strong> Most grounds tenders come with a schedule of rates or a cutting schedule. Price every line and show how many visits you've allowed for.</li>
    <li><strong>Show your seasonal plan.</strong> Evaluators want to see grass cutting frequencies, hedge and shrub work, leaf clearance and winter work set out month by month.</li>
    <li><strong>Cover safety and the environment.</strong> Explain your risk assessments, PA1/PA6 spraying certificates, machinery checks, and how you'll protect wildlife and cut chemical use.</li>
    <li><strong>Make social value local.</strong> Parish and town councils, schools and housing associations score local jobs, apprentices and community volunteering.</li>
  </ol>"""


def grouped(rows):
    groups = {}
    for r in rows:
        groups.setdefault(region_of(r) or "UK", []).append(r)
    order = [k for k in REGIONS if k in groups] + (["UK"] if "UK" in groups else [])
    out = ""
    for k in order:
        out += f"""
    <h2 class="rhead" id="{k.lower()}">{esc(REGIONS.get(k, "Across several regions"))} <span>{len(groups[k])}</span></h2>
{tender_list(groups[k])}"""
    return out


def services_html(rows):
    out = [f'      <li><a href="{s["path"]}"><b>{esc(s["tile"])}</b><span>{len([r for r in rows if s["filt"].search(r.get("title") or "")])} open</span></a></li>'
           for s in SERVICES]
    out.append('      <li><a href="/grounds-maintenance-tenders/"><b>Grounds</b><span>View</span></a></li>')
    return "\n".join(out)


def see_also(here):
    links = [("/cleaning-tenders/", "all live cleaning tenders by city")]
    links += [(s["path"], s["name"].lower() + " tenders") for s in SERVICES]
    links += [("/grounds-maintenance-tenders/", "grounds maintenance tenders")]
    links = [f'<a href="{p}">{esc(t)}</a>' for p, t in links if p != here]
    return ", ".join(links[:-1]) + " and " + links[-1]


def topic_page(path, crumb, h1, title, intro, note, faq, rows, updated, what, tag, tips, empty):
    n = len(rows)
    desc = (f"{n} live UK public sector {what} tender{'s' if n != 1 else ''}, with buyer, value, closing date and "
            f"official link. Updated every Monday. Free weekly email.") if n else \
        f"Live UK public sector {what} tenders with official links and closing dates. Updated every Monday. Free weekly email."
    faq_html = "\n".join(f"    <details><summary>{esc(q)}</summary><p>{esc(a)}</p></details>" for q, a in faq)
    jsonld = [{"@context": "https://schema.org", "@type": "FAQPage",
               "mainEntity": [{"@type": "Question", "name": q, "acceptedAnswer": {"@type": "Answer", "text": a}} for q, a in faq]},
              {"@context": "https://schema.org", "@type": "BreadcrumbList", "itemListElement": [
                  {"@type": "ListItem", "position": 1, "name": "BidRobin", "item": SITE + "/"}] + crumb[1]}]
    listing = grouped(rows) if rows else f'    <p class="empty">{esc(empty)}</p>'
    count = f'<p class="count"><strong>{n}</strong> open {esc(what)} tender{"s" if n != 1 else ""} this week.</p>' if n else ""
    body = f"""<section class="page-head tsec">
  <div class="wrap">
    <p class="crumbs">{crumb[0]}</p>
    <h1>{esc(h1)}</h1>
    <p>{esc(intro)} Each one links to the official notice. Updated every Monday, last on {esc(updated)}.</p>
    {count}
{listing}
  </div>
</section>
<section class="tsec">
  <div class="wrap two">
    <div>
      <h2>About these contracts</h2>
      <p>{esc(note)}</p>
{tips}
    </div>
{signup(tag, "cleaning and facilities" if what == "grounds maintenance" else "cleaning")}
  </div>
</section>
<section class="tint tsec">
  <div class="wrap">
{offers(what)}
  </div>
</section>
<section class="tsec">
  <div class="wrap">
    <div class="faq">
    <h2>Questions</h2>
{faq_html}
    </div>
    <p class="other">See also: {see_also(path)}.</p>
    <p class="disclaim">Tender details are summarised from Find a Tender and Contracts Finder under the Open Government Licence v3.0. Always check the official notice and tender documents before you bid. BidRobin is not the buyer and isn't connected to any of the organisations listed.</p>
  </div>
</section>"""
    return page_shell(title, desc, path, body, jsonld)


def service_page(s, rows, updated):
    sel = [r for r in rows if s["filt"].search(r.get("title") or "")]
    crumb = (f'<a href="/cleaning-tenders/">Cleaning tenders</a> / {esc(s["name"])}',
             [{"@type": "ListItem", "position": 2, "name": "Cleaning tenders", "item": SITE + "/cleaning-tenders/"},
              {"@type": "ListItem", "position": 3, "name": s["name"], "item": SITE + s["path"]}])
    return topic_page(s["path"], crumb, s["h1"], s["title"], s["intro"], s["note"], s["faq"], sel, updated,
                      s["name"].lower(), "service-" + s["slug"], TIPS,
                      f"There are no open {s['name'].lower()} tenders on Find a Tender or Contracts Finder this week. "
                      f"New ones are published most weeks, so get the free Monday email below to hear about the next one.")


def grounds_page(rows, updated):
    crumb = ('<a href="/">BidRobin</a> / Grounds maintenance tenders',
             [{"@type": "ListItem", "position": 2, "name": "Grounds maintenance tenders", "item": SITE + "/grounds-maintenance-tenders/"}])
    faq = [("Who buys grounds maintenance services?",
            "Parish, town and district councils, housing associations, academy trusts, colleges, NHS trusts and fire and police services all tender grounds maintenance, grass cutting and landscaping."),
           ("What do grounds maintenance tenders ask for?",
            "Expect a schedule of rates or cutting schedule to price, plus questions on seasonal work plans, staffing and machinery, health and safety, spraying certificates, environmental care and social value. Most ask for public liability insurance and references."),
           ("Can a small grounds maintenance firm win these?",
            "Yes. Parish and town council contracts are often small enough for a local firm, and larger buyers usually split work into lots by area.")]
    return topic_page("/grounds-maintenance-tenders/", crumb, "Grounds maintenance tenders in the UK",
                      "Grounds Maintenance Tenders UK | Live Council & Housing Contracts | BidRobin",
                      "Live public sector grounds maintenance, grass cutting and landscaping contracts from councils, housing associations, schools and NHS trusts, from Find a Tender and Contracts Finder.",
                      "Parish and town councils, housing associations and academy trusts re-tender grounds maintenance every three to five years, usually over the winter so a new contractor can start in spring. Many are small enough for a local firm, and they reward a clear seasonal plan, reliable crews and good local references.",
                      faq, rows, updated, "grounds maintenance", "grounds-maintenance", GROUNDS_TIPS,
                      "There are no open grounds maintenance tenders on Find a Tender or Contracts Finder this week. "
                      "Most are published between November and March, so check back next Monday.")


# ---------------------------------------------------------------- contract values page
VALUES_PATH = "/cleaning-contract-values/"
# Overseas and whole-estate deals would distort a guide for UK cleaning firms.
NOT_TYPICAL = re.compile(r"British Council|Foreign, Commonwealth", re.I)
BUYER_TYPES = [
    ("Schools, academy trusts and colleges", re.compile(r"school|academ|college|educat|learning|\bMAT\b", re.I)),
    ("Universities", re.compile(r"universit", re.I)),
    ("Housing associations", re.compile(r"housing|homes|abri\b|gentoo", re.I)),
    ("Councils", re.compile(r"council|city region", re.I)),
]


def buyer_type(r):
    return next((n for n, rx in BUYER_TYPES if rx.search(r.get("buyer") or "")), "NHS, police, government and other")


def pounds(v):
    if v >= 1_000_000:
        return f"£{v / 1_000_000:.1f}".rstrip("0").rstrip(".") + "m"
    return f"£{round(v, -3):,.0f}"


def median(xs):
    xs = sorted(xs)
    m = len(xs) // 2
    return xs[m] if len(xs) % 2 else (xs[m - 1] + xs[m]) / 2


def recent_notices(state):
    """Every UK cleaning notice in the cache, open or recently closed, once each."""
    out, seen = [], set()
    for r in list(state["tenders"].values()) + list((state.get("cf") or {}).values()):
        title, buyer = r.get("title") or "", r.get("buyer") or ""
        if not is_cleaning(title, r.get("desc"), r.get("cpvs") or []) or NOT_TYPICAL.search(buyer):
            continue
        k = norm(title) + norm(buyer)[:20]
        if k not in seen:
            seen.add(k)
            out.append(r)
    return out


def value_of(r):
    try:
        v = float(r.get("val") or 0)
    except (TypeError, ValueError):
        return None
    return v if 1 < v < 20_000_000 else None  # above this they are multi-service estate deals


def values_page(state, rows, updated):
    seen = recent_notices(state)
    vals = [v for v in map(value_of, seen) if v]
    if len(vals) < 20:
        return None  # too few to say anything useful; keep last week's page
    n, mid = len(vals), median(vals)
    pct = lambda k, of: f"{round(100 * k / of)}%"
    bands = [("Under £100,000", 0, 1e5), ("£100,000 to £249,999", 1e5, 2.5e5), ("£250,000 to £499,999", 2.5e5, 5e5),
             ("£500,000 to £999,999", 5e5, 1e6), ("£1m and over", 1e6, 1e12)]
    band_rows = "\n".join(
        f"      <tr><td>{b}</td><td>{sum(lo <= v < hi for v in vals)}</td><td>{pct(sum(lo <= v < hi for v in vals), n)}</td></tr>"
        for b, lo, hi in bands)
    types = {}
    for r in seen:
        if value_of(r):
            types.setdefault(buyer_type(r), []).append(value_of(r))
    type_rows = "\n".join(
        f"      <tr><td>{esc(t)}</td><td>{len(v)}</td><td>{pounds(median(v))}</td></tr>"
        for t, v in sorted(types.items(), key=lambda x: -len(x[1])) if len(v) >= 5)
    windows = []
    for r in seen:
        end, start = parse_dt(r.get("end")), parse_dt(r.get("first") or r.get("date"))
        if end and start and 0 < (end - start).days < 180:
            windows.append((end - start).days)
    window = round(median(windows)) if windows else 30
    ends = [parse_dt(r["end"]) for r in seen if parse_dt(r.get("end"))]
    noon = pct(sum(e.hour == 12 and e.minute == 0 for e in ends), len(ends)) if ends else ""
    small = sorted((r for r in rows if value_of(r) and value_of(r) < 500_000 and not NOT_TYPICAL.search(r.get("buyer") or "")),
                   key=value_of)[:6]
    under = pct(sum(v < 2.5e5 for v in vals), n)
    hidden = pct(sum(not r.get("val") or float(r["val"]) <= 1 for r in seen), len(seen))
    title = "How Much Are Public Sector Cleaning Contracts Worth? Live UK Figures | BidRobin"
    desc = (f"The middle UK public cleaning contract is worth about {pounds(mid)} in total, from {n} recent notices with a "
            f"published value. Bands, buyers and closing times, updated weekly.")
    faq = [("How much is a public sector cleaning contract worth?",
            f"The middle value is about {pounds(mid)} over the whole contract, based on {n} UK cleaning notices with a published value (updated {updated}). {under} were under £250,000."),
           ("Is that the value per year?",
            "Usually not. Buyers normally publish the total for the whole contract, often including possible extensions. Divide by the full length in the notice, extensions included, to get a yearly figure."),
           ("How long do you get to bid for a cleaning tender?",
            f"About {window} days is typical between the notice we first see and the closing date. {noon} of these tenders closed at exactly 12 noon, so plan to submit the day before.")]
    jsonld = [{"@context": "https://schema.org", "@type": "BreadcrumbList", "itemListElement": [
        {"@type": "ListItem", "position": 1, "name": "BidRobin", "item": SITE + "/"},
        {"@type": "ListItem", "position": 2, "name": "Cleaning contract values", "item": SITE + VALUES_PATH}]}]
    faq_html = "\n".join(f"    <details><summary>{esc(q)}</summary><p>{esc(a)}</p></details>" for q, a in faq)
    small_html = f"""
<section class="tint tsec">
  <div class="wrap">
    <h2 class="sub">Smaller cleaning contracts open now</h2>
    <p>The lowest-value open tenders with a published figure, all under £500,000 in total.</p>
{tender_list(small)}
    <p class="other"><a href="/cleaning-tenders/">See all {len(rows)} open cleaning tenders</a></p>
  </div>
</section>""" if small else ""
    body = f"""<section class="page-head tsec">
  <div class="wrap">
    <p class="crumbs"><a href="/">BidRobin</a> / Cleaning contract values</p>
    <h1>How much are public sector cleaning contracts worth?</h1>
    <p><strong>The middle UK public sector cleaning contract is worth about {pounds(mid)} in total.</strong> That covers the whole contract, not one year. {under} were under £250,000. We worked this out from {n} recent cleaning notices that published a value. Last updated {esc(updated)}.</p>
  </div>
</section>
<section class="tsec">
  <div class="wrap two">
    <div>
      <h2>Contracts by total value</h2>
      <table class="data">
      <thead><tr><th scope="col">Total value</th><th scope="col">Contracts</th><th scope="col">Share</th></tr></thead>
      <tbody>
{band_rows}
      </tbody></table>
      <h2>Middle value by type of buyer</h2>
      <table class="data">
      <thead><tr><th scope="col">Buyer</th><th scope="col">Contracts</th><th scope="col">Middle value</th></tr></thead>
      <tbody>
{type_rows}
      </tbody></table>
      <h2>What this means for a small firm</h2>
      <ul class="tips">
        <li><strong>Turn the total into a yearly figure.</strong> £600,000 over three years with a two-year extension is £120,000 a year, not £600,000.</li>
        <li><strong>Don't skip notices without a value.</strong> {hidden} of the cleaning notices we saw didn't give one. Ask the buyer through their portal.</li>
        <li><strong>Move quickly.</strong> You typically get about {window} days, and {noon} of these tenders closed at exactly 12 noon.</li>
      </ul>
      <h2>How we work this out</h2>
      <p>We read the cleaning notices on Find a Tender and Contracts Finder every week. These figures use the {len(seen)} we hold from roughly the last {LOOKBACK_DAYS} days, open or closed, apart from ones since awarded or cancelled. We use the value the buyer published, which may or may not include VAT and extensions. We leave out overseas work and deals of £20m or more. It's a snapshot of a small number of contracts, so treat it as a guide, not a price list.</p>
    </div>
{signup('contract-values')}
  </div>
</section>{small_html}
<section class="tsec">
  <div class="wrap">
    <div class="faq">
    <h2>Questions</h2>
{faq_html}
    </div>
    <p class="other">See also: <a href="/bid-writing-cost.html">what a bid writer costs for a cleaning tender</a> and <a href="/cleaning-tender-alerts.html">cleaning tender alert services compared</a>.</p>
    <p class="disclaim">Source: Find a Tender and Contracts Finder, under the Open Government Licence v3.0. Analysis by BidRobin. You're welcome to quote these figures with a link to this page.</p>
  </div>
</section>"""
    return page_shell(title, desc, VALUES_PATH, body, jsonld)


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


def sitemap(today):
    pages = ["/"]
    for fn in sorted(os.listdir(ROOT)):
        if fn.endswith(".html") and fn != "index.html" and not fn.startswith(("thanks", "google", "questionnaire", "bid-draft-brief")):
            pages.append("/" + fn)
    pages += ["/cleaning-tenders/"] + [f"/cleaning-tenders/{a['slug']}/" for a in AREAS]
    pages += [s["path"] for s in SERVICES] + ["/grounds-maintenance-tenders/", VALUES_PATH]
    items = []
    for p in pages:
        weekly = p.startswith(("/cleaning-tenders/", "/grounds-maintenance-tenders/", VALUES_PATH))
        lastmod = today if weekly else None
        items.append("  <url><loc>" + SITE + p + "</loc>" + (f"<lastmod>{lastmod}</lastmod>" if lastmod else "")
                     + f"<changefreq>{'weekly' if weekly else 'monthly'}</changefreq></url>")
    write(os.path.join(ROOT, "sitemap.xml"),
          '<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
          + "\n".join(items) + "\n</urlset>\n")


def build(state):
    rows = live_tenders(state)
    today = now_utc()
    updated = f"{today.day} {today:%B %Y}"
    counts = {}
    for a in AREAS:
        page, counts[a["slug"]] = city_page(a, rows, updated)
        write(os.path.join(OUT_DIR, a["slug"], "index.html"), page)
    write(os.path.join(OUT_DIR, "index.html"), hub_page(rows, counts, updated))
    for s in SERVICES:
        write(os.path.join(ROOT, s["path"].strip("/"), "index.html"), service_page(s, rows, updated))
    grounds = live_tenders(state, "grounds")
    write(os.path.join(ROOT, "grounds-maintenance-tenders", "index.html"), grounds_page(grounds, updated))
    values = values_page(state, rows, updated)
    if values:
        write(os.path.join(ROOT, "cleaning-contract-values", "index.html"), values)
    sitemap(today.strftime("%Y-%m-%d"))
    print(f"Built {len(AREAS) + 4} pages from {len(rows)} live cleaning and {len(grounds)} grounds tenders: " +
          ", ".join(f"{k} {v}" for k, v in counts.items()))


def main():
    state = {"tenders": {}}
    if os.path.exists(DATA):
        state = json.load(open(DATA, encoding="utf-8"))
    if "--no-fetch" not in sys.argv:
        fetch_fts(state)
        try:
            fetch_cf(state)
        except Exception as e:  # Contracts Finder is a bonus; keep last week's on failure
            print(f"Contracts Finder failed, keeping previous: {e}")
        # Drop tenders that closed more than a week ago so the cache stays small.
        cutoff = now_utc() - dt.timedelta(days=7)
        state["tenders"] = {k: v for k, v in state["tenders"].items()
                            if not v.get("end") or (parse_dt(v["end"]) or cutoff) >= cutoff
                            or parse_dt(v.get("date")) >= now_utc() - dt.timedelta(days=LOOKBACK_DAYS)}
        state["updated"] = now_utc().strftime("%Y-%m-%dT%H:%M:%SZ")
        os.makedirs(os.path.dirname(DATA), exist_ok=True)
        with open(DATA, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False, indent=0, sort_keys=True)
    build(state)


if __name__ == "__main__":
    main()
