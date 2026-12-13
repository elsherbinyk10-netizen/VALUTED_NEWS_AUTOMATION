from pathlib import Path
import os
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import feedparser, html, hashlib, json, re

ROOT = Path(__file__).parent
PUBLIC = ROOT / "public"
ASSETS = PUBLIC / "assets"
NEWS = PUBLIC / "news"
for folder in (PUBLIC, ASSETS, NEWS):
    folder.mkdir(parents=True, exist_ok=True)

DOMAIN = os.environ.get("SITE_URL", "https://valutednews.com").rstrip("/")
FEEDS = [
    ("BBC News", "https://feeds.bbci.co.uk/news/world/rss.xml", "World"),
    ("NPR", "https://feeds.npr.org/1004/rss.xml", "World"),
    ("The Guardian", "https://www.theguardian.com/world/rss", "World"),
    ("Al Jazeera", "https://www.aljazeera.com/xml/rss/all.xml", "World"),
    ("NASA", "https://www.nasa.gov/feed/", "Science"),
]
def clean(value):
    value = re.sub(r"<[^>]+>", " ", value or "")
    return re.sub(r"\s+", " ", html.unescape(value)).strip()
def esc(value):
    return html.escape(str(value or ""), quote=True)
def slugify(value):
    return (re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-") or "story")[:68]
def published(entry):
    for key in ("published", "updated"):
        try:
            dt = parsedate_to_datetime(entry.get(key, ""))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.astimezone(timezone.utc)
        except Exception:
            pass
    return datetime.now(timezone.utc)

stories, seen = [], set()
for publisher, feed_url, category in FEEDS:
    try:
        feed = feedparser.parse(feed_url)
        for entry in feed.entries[:35]:
            title = clean(entry.get("title"))
            url = entry.get("link", "")
            if not title or not url.startswith("https://"):
                continue
            identity = hashlib.sha256((title.lower() + url).encode()).hexdigest()
            if identity in seen:
                continue
            seen.add(identity)
            summary = clean(entry.get("summary") or entry.get("description") or "")[:320]
            stories.append({
                "title": title, "url": url, "publisher": publisher,
                "category": category, "summary": summary,
                "date": published(entry).isoformat(),
                "slug": slugify(title) + "-" + identity[:7]
            })
    except Exception as error:
        print("Feed unavailable:", publisher, str(error)[:180])

stories.sort(key=lambda item: item["date"], reverse=True)
stories = stories[:90]
updated = datetime.now(timezone.utc)
( PUBLIC / "news-data.json").write_text(
    json.dumps({"updated": updated.isoformat(), "stories": stories}, ensure_ascii=False, indent=2),
    encoding="utf-8"
)

css = r"""
:root{--navy:#101d33;--blue:#173d68;--red:#e33b45;--ink:#182235;--muted:#667085;--line:#e6eaf0;--paper:#f5f7fa}
*{box-sizing:border-box}body{margin:0;background:var(--paper);color:var(--ink);font:16px/1.6 Inter,system-ui,-apple-system,Segoe UI,sans-serif}a{color:inherit;text-decoration:none}.wrap{max-width:1160px;margin:auto;padding:0 22px}
.top{background:var(--navy);color:#dce5f1;font-size:12px;padding:7px 0}.mast{background:#fff;border-bottom:1px solid var(--line)}.mastin{display:flex;align-items:center;justify-content:space-between;gap:20px;padding:22px 0}.brand{display:flex;align-items:center;gap:12px}.brand img{width:48px;height:48px}.brand strong{display:block;font-size:27px;letter-spacing:-1px;line-height:1}.tag{font-size:11px;color:var(--muted);letter-spacing:2px;text-transform:uppercase}.nav{display:flex;gap:23px;flex-wrap:wrap;font-size:14px;font-weight:650}.nav a:hover,.read:hover{color:var(--red)}.breaking{background:var(--red);color:white}.breaking .wrap{display:flex;gap:14px;align-items:center;padding-top:9px;padding-bottom:9px;font-size:13px}.breaking b{font-size:11px;letter-spacing:1px}.hero{padding:34px 0 20px}.eyebrow{color:var(--red);font-size:11px;font-weight:800;letter-spacing:1.8px;text-transform:uppercase}.hero h1{font-size:clamp(34px,5vw,58px);line-height:1.04;letter-spacing:-2px;margin:8px 0 12px;max-width:780px}.hero p{color:var(--muted);max-width:680px;margin:0}.sectionhead{display:flex;justify-content:space-between;align-items:end;border-bottom:2px solid var(--navy);margin:28px 0 18px;padding-bottom:9px}.sectionhead h2{margin:0;font-size:22px}.grid{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:18px}.card{background:white;border:1px solid var(--line);border-radius:12px;padding:20px;min-height:210px;display:flex;flex-direction:column;box-shadow:0 4px 18px #172b4408}.meta{font-size:11px;color:var(--muted);text-transform:uppercase;letter-spacing:.8px;font-weight:750}.meta span{color:var(--red)}.card h3{font-size:19px;line-height:1.3;margin:11px 0}.card p{color:var(--muted);font-size:14px;margin:0 0 15px}.read{margin-top:auto;font-size:13px;font-weight:800;color:var(--blue)}.article{background:#fff;border:1px solid var(--line);border-radius:14px;padding:clamp(22px,5vw,54px);margin:35px auto;max-width:850px}.article h1{font-size:clamp(30px,5vw,48px);line-height:1.12;letter-spacing:-1.5px}.article .summary{font-size:19px;color:#475467}.notice{background:#f0f4f8;border-left:4px solid var(--blue);padding:15px 18px;color:#475467;font-size:14px;margin:24px 0}.footer{margin-top:55px;background:var(--navy);color:#dce5f1;padding:35px 0}.footer small{color:#aebbd0}.footerlinks{display:flex;gap:18px;flex-wrap:wrap;margin:12px 0}.empty{background:white;border-radius:12px;padding:25px;color:var(--muted)}@media(max-width:800px){.grid{grid-template-columns:repeat(2,minmax(0,1fr))}.mastin{align-items:flex-start;flex-direction:column}.nav{gap:14px}}@media(max-width:540px){.grid{grid-template-columns:1fr}.brand strong{font-size:24px}.wrap{padding:0 16px}.hero{padding-top:26px}}
"""
(ASSETS / "style.css").write_text(css + "\n" + ".card{transition:transform .18s ease,box-shadow .18s ease}.card:hover{transform:translateY(-3px);box-shadow:0 12px 28px #172b4414}.card:focus-within{outline:2px solid var(--blue);outline-offset:2px}.article .read{display:inline-block;padding:12px 18px;border-radius:8px;background:var(--navy);color:#fff}.article .read:hover{background:var(--red);color:#fff}.nav a:focus-visible,.read:focus-visible,a:focus-visible{outline:3px solid var(--red);outline-offset:3px}\n", encoding="utf-8")
icon = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64"><rect width="64" height="64" rx="14" fill="#101d33"/><path d="M12 15h40v9H22v8h26v9H22v8h30v9H12z" fill="#fff"/><path d="M42 15h10v10H42z" fill="#e33b45"/></svg>'
(ASSETS / "favicon.svg").write_text(icon, encoding="utf-8")
(ASSETS / "logo.svg").write_text(icon, encoding="utf-8")

def site_header():
    return '<div class="top"><div class="wrap">INDEPENDENT NEWS DISCOVERY · UPDATED DAILY</div></div><header class="mast"><div class="wrap mastin"><a class="brand" href="/"><img src="/assets/logo.svg" alt="VALUTED NEWS logo"><div><strong>VALUTED NEWS</strong><div class="tag">The world. The facts. The latest.</div></div></a><nav class="nav"><a href="/">Home</a><a href="/#world">World</a><a href="/#science">Science</a><a href="/about.html">About</a></nav></div></header>'
def site_footer():
    return '<footer class="footer"><div class="wrap"><strong>VALUTED NEWS</strong><p>Discover the stories shaping our world.</p><div class="footerlinks"><a href="/">Home</a><a href="/about.html">About</a><a href="/editorial-policy.html">Editorial policy</a><a href="/privacy.html">Privacy</a></div><small>Headlines and short descriptions are attributed to original publishers. Reporting remains with the original sources.</small></div></footer>'

for story in stories:
    canonical = DOMAIN + "/news/" + story["slug"] + ".html"
    page = f'''<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>{esc(story["title"])} | VALUTED NEWS</title><meta name="description" content="{esc(story["summary"][:155] or story["title"])}"><meta name="robots" content="index,follow"><link rel="canonical" href="{canonical}"><link rel="icon" href="/assets/favicon.svg" type="image/svg+xml"><link rel="stylesheet" href="/assets/style.css"><meta property="og:title" content="{esc(story["title"])}"><meta property="og:description" content="{esc(story["summary"][:180])}"><meta property="og:type" content="article"></head><body>{site_header()}<main class="wrap"><article class="article"><div class="eyebrow">{esc(story["category"])} · {esc(story["publisher"])}</div><h1>{esc(story["title"])}</h1><p class="summary">{esc(story["summary"])}</p><p class="meta">Published: {esc(story["date"][:10])} · Original publisher: {esc(story["publisher"])}</p><div class="notice">This is a news discovery page with an attributed headline and short feed excerpt. For the complete report, context, corrections and updates, visit the original publisher.</div><p><a class="read" href="{esc(story["url"])}" target="_blank" rel="noopener noreferrer">READ THE ORIGINAL REPORT →</a></p></article></main>{site_footer()}</body></html>'''
    (NEWS / (story["slug"] + ".html")).write_text(page, encoding="utf-8")

cards = "".join(
    f'<article class="card"><div class="meta"><span>{esc(s["category"])}</span> · {esc(s["publisher"])}</div><h3><a href="/news/{esc(s["slug"])}.html">{esc(s["title"])}</a></h3><p>{esc(s["summary"] or "Open the original report for full details.")}</p><a class="read" href="/news/{esc(s["slug"])}.html">READ STORY →</a></article>'
    for s in stories
) or '<div class="empty">News feeds are temporarily unavailable. Please check back soon.</div>'
stamp = updated.strftime("%d %B %Y, %H:%M UTC")
home = f'''<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>VALUTED NEWS | Latest World News & Global Headlines</title><meta name="description" content="Follow the latest world news, global headlines, science and international developments with VALUTED NEWS. Discover stories and read original reporting."><meta name="robots" content="index,follow"><link rel="canonical" href="{DOMAIN}/"><link rel="icon" href="/assets/favicon.svg" type="image/svg+xml"><link rel="stylesheet" href="/assets/style.css"><meta property="og:title" content="VALUTED NEWS | The World. The Facts. The Latest."><meta property="og:description" content="Discover global headlines and read original reporting."><meta property="og:type" content="website"></head><body>{site_header()}<div class="breaking"><div class="wrap"><b>NEWS DESK</b><span>Global headlines and developing stories, refreshed daily.</span></div></div><main class="wrap"><section class="hero"><div class="eyebrow">Independent news discovery</div><h1>The world is moving.<br>Stay informed.</h1><p>Explore international headlines, science and major developments from established publishers. Every story links back to its original source.</p><p class="meta" style="margin-top:14px">LAST UPDATED: {stamp}</p></section><div class="sectionhead" id="world"><h2>Latest headlines</h2><span class="meta">{len(stories)} STORIES</span></div><section class="grid">{cards}</section><section class="sectionhead" id="about"><h2>About VALUTED NEWS</h2></section><p style="color:#667085;max-width:780px">VALUTED NEWS helps readers discover important global stories from established news organizations. We provide attributed headlines, short feed excerpts and direct links to publishers. We do not claim ownership of third-party reporting.</p></main>{site_footer()}</body></html>'''
(PUBLIC / "index.html").write_text(home, encoding="utf-8")
(PUBLIC / "about.html").write_text(f'<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>About | VALUTED NEWS</title><link rel="canonical" href="{DOMAIN}/about.html"><link rel="icon" href="/assets/favicon.svg"><link rel="stylesheet" href="/assets/style.css"></head><body>{site_header()}<main class="wrap article"><h1>About VALUTED NEWS</h1><p>VALUTED NEWS is an English-language news discovery website covering global headlines and developments. We link readers to original publishers and attribute the source of every story.</p></main>{site_footer()}</body></html>', encoding="utf-8")
(PUBLIC / "editorial-policy.html").write_text(f'<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Editorial policy | VALUTED NEWS</title><link rel="canonical" href="{DOMAIN}/editorial-policy.html"><link rel="icon" href="/assets/favicon.svg"><link rel="stylesheet" href="/assets/style.css"></head><body>{site_header()}<main class="wrap article"><h1>Editorial policy</h1><p>Stories are collected from public RSS feeds. Headlines and short descriptions are attributed to the original publisher and link to its reporting. Automated aggregation can contain errors or delays; readers should consult the original source for context and corrections. VALUTED NEWS does not independently verify every third-party report. Feed terms and publisher reuse policies must be followed.</p><p>We do not republish full articles or third-party photographs.</p></main>{site_footer()}</body></html>', encoding="utf-8")
(PUBLIC / "privacy.html").write_text(f'<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Privacy | VALUTED NEWS</title><link rel="canonical" href="{DOMAIN}/privacy.html"><link rel="icon" href="/assets/favicon.svg"><link rel="stylesheet" href="/assets/style.css"></head><body>{site_header()}<main class="wrap article"><h1>Privacy</h1><p>This starter site does not include accounts, comments, newsletter forms or first-party analytics. Hosting providers and external sites may process technical data under their own policies. Update this notice before adding analytics, advertising, newsletter forms or other data collection.</p></main>{site_footer()}</body></html>', encoding="utf-8")

urls = [DOMAIN + "/", DOMAIN + "/about.html", DOMAIN + "/editorial-policy.html", DOMAIN + "/privacy.html"] + [DOMAIN + "/news/" + s["slug"] + ".html" for s in stories]
(PUBLIC / "sitemap.xml").write_text('<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n' + "".join(f"<url><loc>{esc(url)}</loc></url>\n" for url in urls) + "</urlset>", encoding="utf-8")
(PUBLIC / "robots.txt").write_text("User-agent: *\nAllow: /\nSitemap: " + DOMAIN + "/sitemap.xml\n", encoding="utf-8")
print("Generated", len(stories), "attributed news discovery pages.")
