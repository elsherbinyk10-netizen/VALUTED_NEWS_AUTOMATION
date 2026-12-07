import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import hashlib
import html
import json
import logging
import os
import re
from datetime import datetime, timezone, timedelta
from zoneinfo import ZoneInfo
from pathlib import Path
from urllib.parse import urlparse, urlunparse, parse_qsl, urlencode

import feedparser
import requests
from bs4 import BeautifulSoup
from article_quality import repair_mojibake, text_integrity_issues, seo_description, final_article_integrity_issues, normalize_article_summary
from image_quality import inspect_image_url
from publisher_video import fetch_publisher_video, _trusted_player_url
from official_channel_video import fetch_official_channel_video
from publisher_image_policy import verify_publisher_image
from dateutil import parser as dateparser

ROOT = Path(__file__).resolve().parent
FEEDS_FILE = ROOT / "feeds.json"
STATE_FILE = ROOT / "data" / "processed.json"
DAILY_NEWS_PUBLISH_LIMIT = 5
CAIRO = ZoneInfo("Africa/Cairo")
TRACKING_PARAMS = {"utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content", "fbclid", "gclid"}
HIGH_RISK = re.compile(
    r"\b(election|war|attack|killed|death|terror|outbreak|epidemic|pandemic|recall|lawsuit|fraud|bankrupt|crash|emergency|earthquake|hurricane|president|prime minister|minister|shooting|hostage|missing child)\b"
    r"|حرب|هجوم|هجمات|قتيل|قتلى|وفاة|وفيات|إرهاب|إرهابي|تفجير|انفجار|زلزال|إعصار|طوارئ|اختطاف|رهائن|اغتيال|رئيس|وزير|انتخابات|وباء|كارثة",
    re.I,
)
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")


def env(name, default=""):
    return os.getenv(name, default).strip()


def clean_text(value):
    text = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]*>", " ", value or ""))).strip()
    return repair_mojibake(text)


def canonical_url(url):
    try:
        parsed = urlparse(url.strip())
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            return ""
        query = [(k, v) for k, v in parse_qsl(parsed.query, keep_blank_values=True) if k.lower() not in TRACKING_PARAMS]
        return urlunparse((parsed.scheme.lower(), parsed.netloc.lower(), parsed.path.rstrip("/"), "", urlencode(query), ""))
    except Exception:
        return ""

TRUSTED_PUBLISHER_DOMAINS = (
    # International wire services and established global publishers.
    "bbc.co.uk", "bbc.com", "npr.org", "nasa.gov", "theguardian.com",
    "reuters.com", "apnews.com", "aljazeera.com", "aljazeera.net",
    "nytimes.com", "washingtonpost.com", "skynews.com", "dw.com",
    "france24.com", "cbc.ca", "euronews.com", "scmp.com",
    # Egyptian and Arabic-language reporting desks requested for regional coverage.
    "ahram.org.eg", "egypttoday.com", "dailynewsegypt.com", "madamasr.com",
    "egyptindependent.com", "youm7.com", "almasryalyoum.com",
    "alarabiya.net", "skynewsarabia.com", "arabnews.com",
    # Entertainment and specialist desks.
    "variety.com", "rollingstone.com", "billboard.com",
)

def is_trusted_publisher_url(url):
    """Only accept direct article URLs from the configured high-authority publisher set."""
    host = (urlparse(canonical_url(url)).hostname or "").lower().removeprefix("www.")
    return any(host == domain or host.endswith("." + domain) for domain in TRUSTED_PUBLISHER_DOMAINS)


def resolve_discovery_source_url(url):
    """Resolve Google News RSS tokens through Google's current article URL RPC.

    Plain HTTP redirects stop at Google's article shell; the shell exposes a
    signed id/timestamp pair used by the Fbv4je batchexecute endpoint. The
    resolved URL is still subject to the strict publisher allowlist.
    """
    try:
        parsed = urlparse(str(url or ""))
        if parsed.scheme != "https" or (parsed.hostname or "").lower() != "news.google.com":
            direct = canonical_url(url)
            return direct if is_trusted_publisher_url(direct) else ""

        article_id = parsed.path.rstrip("/").split("/")[-1]
        if not article_id or not re.fullmatch(r"[A-Za-z0-9_-]+", article_id):
            return ""

        headers = {
            "User-Agent": "Mozilla/5.0 (compatible; VALUTED-NewsBot/1.0)",
            "Accept": "text/html,application/xhtml+xml",
            "Cookie": "CONSENT=YES+cb; SOCS=CAI",
        }
        page = requests.get(
            f"https://news.google.com/rss/articles/{article_id}",
            headers=headers, timeout=(3, 5), allow_redirects=True,
        )
        if not page.ok:
            logging.debug("Google News article shell returned HTTP %s", page.status_code)
            return ""
        soup = BeautifulSoup(page.text or "", "html.parser")
        signed_node = soup.find(attrs={"data-n-a-id": True, "data-n-a-ts": True, "data-n-a-sg": True})
        if not signed_node:
            logging.debug("Google News article shell did not expose its signed URL parameters")
            return ""
        timestamp = str(signed_node.get("data-n-a-ts") or "").strip()
        signature = str(signed_node.get("data-n-a-sg") or "").strip()
        if not timestamp.isdigit() or not signature:
            return ""

        inner = (
            '["garturlreq",[["X","X",["X","X"],null,null,1,1,"US:en",null,1,'
            'null,null,null,null,null,0,1],"X","X",1,[1,1,1],1,1,null,0,0,null,0],'
            + json.dumps(article_id) + "," + timestamp + "," + json.dumps(signature) + "]"
        )
        request_payload = {
            "f.req": json.dumps([[["Fbv4je", inner, None, "generic"]]])
        }
        rpc = requests.post(
            "https://news.google.com/_/DotsSplashUi/data/batchexecute?rpcids=Fbv4je",
            data=request_payload,
            headers={
                **headers,
                "Content-Type": "application/x-www-form-urlencoded;charset=UTF-8",
                "Referer": f"https://news.google.com/rss/articles/{article_id}",
            },
            timeout=(3, 5),
        )
        if not rpc.ok:
            logging.debug("Google News URL RPC returned HTTP %s", rpc.status_code)
            return ""
        raw = (rpc.text or "").split("\n\n", 1)
        if len(raw) != 2:
            logging.debug("Google News URL RPC response had an unexpected format")
            return ""
        try:
            rows = json.loads(raw[1])
            row = rows[0][2]
            resolved = json.loads(row)[1] if row else ""
        except (ValueError, TypeError, IndexError, KeyError):
            logging.debug("Google News URL RPC response did not contain a publisher URL")
            return ""
        resolved = canonical_url(resolved)
        return resolved if resolved and is_trusted_publisher_url(resolved) else ""
    except requests.RequestException as error:
        logging.debug("Google News URL resolution request failed: %s", error)
        return ""


def story_key(url, title):
    return hashlib.sha256((canonical_url(url) or clean_text(title).lower()).encode("utf-8")).hexdigest()


def load_state():
    if not STATE_FILE.exists():
        return {"version": 1, "items": {}}
    raw = STATE_FILE.read_text(encoding="utf-8").rstrip()
    # Recover from the historical literal backslash-n suffix without losing records.
    while raw.endswith("\\n"):
        raw = raw[:-2].rstrip()
    data = json.loads(raw)
    if not isinstance(data.get("items"), dict):
        raise RuntimeError("Deduplication state is malformed; stopping to avoid duplicate publishing.")
    return data


def save_state(state):
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    temp = STATE_FILE.with_suffix(".tmp")
    temp.write_text(json.dumps(state, indent=2, ensure_ascii=False), encoding="utf-8")
    temp.replace(STATE_FILE)


def entry_datetime(entry):
    for key in ("published", "updated", "created"):
        raw = entry.get(key)
        if raw:
            try:
                parsed = dateparser.parse(raw)
                if parsed.tzinfo is None:
                    parsed = parsed.replace(tzinfo=timezone.utc)
                return parsed.astimezone(timezone.utc)
            except Exception:
                pass
    return None



def image_url_is_generic(url):
    """Reject generic feed/logo placeholders; only article-specific publisher media is eligible."""
    try:
        parsed = urlparse(str(url or "").strip())
        host = (parsed.hostname or "").lower()
        path = parsed.path.lower()
        query = parsed.query.lower()
        if not host or host in {"news.google.com", "google.com", "www.google.com", "googleusercontent.com"}:
            return True
        bad_terms = ("google-news", "google_news", "valuted-news", "valuted_news", "placeholder", "default-thumbnail", "favicon", "/logo")
        return any(term in path for term in bad_terms) or "news.google.com" in query
    except Exception:
        return True


def extract_entry_text(entry):
    """Prefer the longest substantive text supplied by the feed, without scraping or copying the publisher's full page."""
    candidates = []
    for item in entry.get("content", []) or []:
        if isinstance(item, dict):
            value = clean_text(item.get("value", ""))
            if value:
                candidates.append(value)
    for key in ("summary", "description"):
        value = clean_text(entry.get(key, ""))
        if value:
            candidates.append(value)
    # RSS sometimes provides a short summary and a much fuller content:encoded field.
    return max(candidates, key=len) if candidates else ""


def paragraphize_source_text(value, max_sentences=4):
    """Format source-provided text into readable paragraphs without adding unsupported claims."""
    text = clean_text(value)
    if not text:
        return []
    sentences = re.split(r"(?<=[.!?])\s+(?=[A-Z0-9“‘\"'])", text)
    paragraphs = []
    current = []
    for sentence in sentences:
        sentence = sentence.strip()
        if not sentence:
            continue
        current.append(sentence)
        if len(current) >= max_sentences:
            paragraphs.append(" ".join(current))
            current = []
    if current:
        paragraphs.append(" ".join(current))
    return paragraphs or [text]


def extract_image(entry):
    """Return publisher-supplied article artwork; reject generic feed/logo images."""
    candidates = []
    for field in ("media_content", "media_thumbnail"):
        values = entry.get(field, []) or []
        if isinstance(values, dict):
            values = [values]
        for item in values:
            if isinstance(item, dict) and item.get("url"):
                media_type = str(item.get("type", "")).lower()
                medium = str(item.get("medium", "")).lower()
                if medium == "image" or media_type.startswith("image/") or not media_type:
                    candidates.append(item["url"])
    for item in entry.get("enclosures", []) or []:
        if isinstance(item, dict) and item.get("href") and str(item.get("type", "")).lower().startswith("image/"):
            candidates.append(item["href"])
    html_fields = [entry.get("summary", ""), entry.get("description", "")]
    for content_item in entry.get("content", []) or []:
        if isinstance(content_item, dict):
            html_fields.append(content_item.get("value", ""))
    for markup in html_fields:
        match = re.search(r"""<img\b[^>]*?\b(?:src|data-src)=["']([^"']+)["']""", markup or "", re.I)
        if match:
            candidates.append(html.unescape(match.group(1)))
    for candidate in candidates:
        try:
            parsed = urlparse(str(candidate).strip())
            if parsed.scheme in ("http", "https") and parsed.netloc and not image_url_is_generic(parsed.geturl()):
                return parsed.geturl()
        except Exception:
            continue
    return ""


def extract_video_embed(entry):
    """Use only video URLs supplied by the publisher's RSS metadata."""
    candidates = []
    for field in ("media_content", "media_player"):
        values = entry.get(field, []) or []
        if isinstance(values, dict):
            values = [values]
        for item in values:
            if not isinstance(item, dict):
                continue
            url = item.get("url") or item.get("content") or item.get("href")
            media_type = str(item.get("type", "")).lower()
            if url and ("video" in media_type or field == "media_player"):
                candidates.append(str(url))
    for item in entry.get("enclosures", []) or []:
        if isinstance(item, dict):
            url = item.get("href")
            media_type = str(item.get("type", "")).lower()
            if url and (media_type.startswith("video/") or url.lower().split("?")[0].endswith((".mp4", ".webm", ".ogg"))):
                candidates.append(str(url))
    for markup in [entry.get("summary", ""), entry.get("description", "")] + [
        item.get("value", "") for item in (entry.get("content", []) or []) if isinstance(item, dict)
    ]:
        for match in re.findall(r"""https?://[^\s\"'<>]+""", markup or "", re.I):
            candidates.append(html.unescape(match).rstrip("),.;"))
    for candidate in candidates:
        try:
            parsed = urlparse(candidate)
            host = (parsed.hostname or "").lower()
            path = parsed.path
            path_lower = path.lower()
            if parsed.scheme not in ("http", "https"):
                continue
            if host in ("youtube.com", "www.youtube.com", "m.youtube.com", "youtu.be"):
                video_id = ""
                if host == "youtu.be":
                    video_id = path.strip("/").split("/")[0]
                elif path_lower == "/watch":
                    video_id = dict(parse_qsl(parsed.query)).get("v", "")
                elif path_lower.startswith(("/embed/", "/shorts/")):
                    video_id = path.split("/")[2] if len(path.split("/")) > 2 else ""
                if re.fullmatch(r"[A-Za-z0-9_-]{11}", video_id):
                    return f'<div class="valuted-news-video" style="position:relative;width:100%;aspect-ratio:16/9;margin:24px 0"><iframe src="https://www.youtube-nocookie.com/embed/{video_id}" title="Related news video" loading="lazy" referrerpolicy="strict-origin-when-cross-origin" allow="accelerometer; autoplay; clipboard-write; encrypted-media; gyroscope; picture-in-picture; web-share" allowfullscreen style="position:absolute;inset:0;width:100%;height:100%;border:0"></iframe></div>'
            if host in ("vimeo.com", "www.vimeo.com", "player.vimeo.com"):
                video_id = path.strip("/").split("/")[-1]
                if video_id.isdigit():
                    return f'<div class="valuted-news-video" style="position:relative;width:100%;aspect-ratio:16/9;margin:24px 0"><iframe src="https://player.vimeo.com/video/{video_id}" title="Related news video" loading="lazy" allow="autoplay; fullscreen; picture-in-picture" allowfullscreen style="position:absolute;inset:0;width:100%;height:100%;border:0"></iframe></div>'
            if path.endswith((".mp4", ".webm", ".ogg")):
                safe_url = html.escape(candidate, quote=True)
                return f'<video controls preload="metadata" playsinline style="display:block;width:100%;height:auto;max-width:100%;margin:24px 0"><source src="{safe_url}"></video>'
        except Exception:
            continue
    return ""



def youtube_embed_is_available(video_id):
    """Verify metadata and the actual YouTube embed response, rejecting blocked/private videos."""
    if not re.fullmatch(r"[A-Za-z0-9_-]{11}", str(video_id or "")):
        return False
    try:
        metadata = requests.get(
            "https://www.youtube.com/oembed",
            params={"url": f"https://www.youtube.com/watch?v={video_id}", "format": "json"},
            headers={"User-Agent": "VALUTED-NEWS-Media-Check/1.0"},
            timeout=(3, 7),
        )
        payload = metadata.json() if metadata.ok else {}
        if not (metadata.ok and isinstance(payload, dict) and payload.get("title")):
            return False
        # oEmbed alone returns metadata even when embedding is disabled. Probe the
        # actual iframe endpoint and reject known player-side unavailable messages.
        player = requests.get(
            f"https://www.youtube.com/embed/{video_id}",
            headers={
                "User-Agent": "Mozilla/5.0 (compatible; ValutedNewsMedia/1.0)",
                "Accept": "text/html,application/xhtml+xml",
                "Referer": "https://valutednews.com/",
            },
            timeout=(4, 9),
            allow_redirects=True,
        )
        if not player.ok:
            return False
        markup = str(getattr(player, "text", "") or "").lower()
        blocked_markers = (
            "video unavailable", "this video is unavailable", "private video",
            "embedding this video is disabled", "embedding disabled",
            "playback on other websites has been disabled",
            "uploader has not made this video available",
            "video is not available in your country",
        )
        return not any(marker in markup for marker in blocked_markers)
    except (requests.RequestException, ValueError):
        return False


def video_embed_is_available(video_html):
    """Check that a supported publisher video endpoint still exposes playable metadata."""
    soup = BeautifulSoup(str(video_html or ""), "html.parser")
    iframe = soup.find("iframe", src=True)
    if iframe:
        parsed = urlparse(str(iframe.get("src") or ""))
        host = (parsed.hostname or "").lower()
        parts = [part for part in parsed.path.split("/") if part]
        if host in {"youtube-nocookie.com", "www.youtube-nocookie.com", "youtube.com", "www.youtube.com"} and len(parts) >= 2 and parts[0] == "embed":
            return youtube_embed_is_available(parts[1])
        if host in {"player.vimeo.com"} and len(parts) >= 2 and parts[0] == "video" and parts[1].isdigit():
            try:
                response = requests.get(
                    "https://vimeo.com/api/oembed.json",
                    params={"url": f"https://vimeo.com/{parts[1]}"},
                    headers={"User-Agent": "VALUTED-NEWS-Media-Check/1.0"},
                    timeout=(3, 7),
                )
                payload = response.json() if response.ok else {}
                return bool(response.ok and isinstance(payload, dict) and payload.get("title"))
            except (requests.RequestException, ValueError):
                return False
        # Publisher-specific players (Brightcove, JW Player, Dailymotion, Wistia,
        # Kaltura, etc.) are accepted only when their HTTPS URL is on the strict
        # allowlist and the player endpoint itself responds with playable HTML/JS.
        if _trusted_player_url(str(iframe.get("src") or "")):
            try:
                response = requests.get(
                    str(iframe.get("src") or ""),
                    headers={"User-Agent": "VALUTED-NEWS-Media-Check/1.0", "Accept": "text/html,*/*"},
                    timeout=(3, 7), allow_redirects=True, stream=True,
                )
                try:
                    content_type = response.headers.get("Content-Type", "").lower()
                    return bool(response.ok and (
                        "html" in content_type or "javascript" in content_type
                        or "json" in content_type
                    ))
                finally:
                    response.close()
            except requests.RequestException:
                return False
        return False

    video = soup.find("video")
    source = video.find("source", src=True) if video else None
    if source:
        url = str(source.get("src") or "")
        parsed = urlparse(url)
        if parsed.scheme not in {"http", "https"}:
            return False
        try:
            response = requests.get(
                url,
                headers={"Range": "bytes=0-0", "User-Agent": "VALUTED-NEWS-Media-Check/1.0"},
                stream=True,
                timeout=(3, 7),
            )
            try:
                content_type = response.headers.get("Content-Type", "").lower()
                return bool(response.ok and content_type.startswith("video/"))
            finally:
                response.close()
        except requests.RequestException:
            return False
    return False


def fetch_related_youtube_embed(story_title, category=""):
    """Find a relevant public YouTube video via RSS, with category-specific relevance checks."""
    try:
        title = clean_text(story_title)
        category_text = clean_text(category).lower()
        words = re.findall(r"[a-zA-Z0-9]{3,}", title.lower())
        stop = {"about", "after", "before", "latest", "what", "when", "where", "will", "from", "with", "into", "over", "news", "update", "explained", "official", "video", "trailer", "music", "movie", "movies", "film", "films", "cinema", "guide", "review", "release", "new", "the"}
        terms = list(dict.fromkeys(w for w in words if w not in stop))[:8]
        if len(terms) < 2:
            return ""

        is_movie = any(x in category_text for x in ("movie", "film", "cinema", "tv", "television", "streaming")) or bool(re.search(r"\\b(trailer|teaser|movie|film)\\b", title, re.I))
        is_music = any(x in category_text for x in ("music", "song", "album", "artist", "concert")) or bool(re.search(r"\\b(song|album|singer|music|concert|tour)\\b", title, re.I))
        if is_movie:
            query_text = " ".join(terms[:5]) + " official trailer"
            required_hints = {"trailer", "teaser", "official"}
        elif is_music:
            query_text = " ".join(terms[:5]) + " official song music video live performance"
            required_hints = {"song", "music", "video", "official", "live", "performance", "audio", "tribute", "concert", "lyrics"}
        else:
            query_text = " ".join(terms[:6]) + " official news video interview"
            required_hints = {"video", "interview", "statement", "speech", "press", "official", "report", "explains", "explainer"}
        query = requests.utils.quote(query_text)
        feed_url = "https://www.youtube.com/feeds/videos.xml?search_query=" + query
        video_entries = []
        try:
            response = requests.get(
                feed_url,
                headers={"User-Agent": "VALUTED-NEWS-RSS-Bot/1.0"},
                timeout=(3, 7),
            )
            response.raise_for_status()
            parsed = feedparser.parse(response.content)
            video_entries = [
                (str(entry.get("link", "")), clean_text(entry.get("title", "")), clean_text(entry.get("author", "")))
                for entry in parsed.entries[:15]
            ]
        except requests.RequestException as rss_error:
            # YouTube blocks search RSS in some environments. Try its public page, then Bing's
            # public index for direct YouTube watch links; only title-matched clips are accepted.
            logging.info("YouTube search RSS unavailable; trying public search fallbacks: %s", rss_error)
            search_targets = [
                ("youtube", "https://www.youtube.com/results?search_query=" + query),
                ("bing", "https://www.bing.com/search?q=" + requests.utils.quote("site:youtube.com/watch " + query_text, safe="")),
            ]
            for provider, search_url in search_targets:
                try:
                    page = requests.get(
                        search_url,
                        headers={"User-Agent": "Mozilla/5.0 (compatible; ValutedNewsMedia/1.0)", "Accept": "text/html"},
                        timeout=(4, 8),
                    )
                    page.raise_for_status()
                    soup = BeautifulSoup(page.text, "html.parser")
                    # Search-result markup changes frequently. Inspect every anchor that
                    # directly links to a YouTube watch page instead of relying on one CSS class.
                    nodes = soup.select("a[href*='watch?v='], a[href*='youtu.be/'], a#video-title, a.yt-simple-endpoint#video-title")
                    seen_video_ids = {dict(parse_qsl(urlparse(v[0]).query)).get("v", "") for v in video_entries}
                    for node in nodes:
                        href = html.unescape(str(node.get("href", "")))
                        parsed_href = urlparse(href)
                        # Bing may wrap a target in its u= parameter; unwrap only when it
                        # resolves to a direct, recognizable YouTube watch URL.
                        if parsed_href.hostname and parsed_href.hostname.endswith("bing.com"):
                            wrapped = dict(parse_qsl(parsed_href.query)).get("u", "")
                            if wrapped.startswith(("https://", "http://")):
                                href = wrapped
                                parsed_href = urlparse(href)
                        if href.startswith("/watch?v="):
                            href = "https://www.youtube.com" + href
                            parsed_href = urlparse(href)
                        video_id = ""
                        host = (parsed_href.hostname or "").lower()
                        if host in ("www.youtube.com", "youtube.com", "m.youtube.com") and parsed_href.path == "/watch":
                            video_id = dict(parse_qsl(parsed_href.query)).get("v", "")
                        elif host in ("youtu.be", "www.youtu.be"):
                            video_id = parsed_href.path.strip("/").split("/")[0]
                        if not re.fullmatch(r"[A-Za-z0-9_-]{11}", video_id) or video_id in seen_video_ids:
                            continue
                        title_text = clean_text(node.get("title", "") or node.get("aria-label", "") or node.get_text(" ", strip=True))
                        if not title_text:
                            parent = node.find_parent(["li", "div"])
                            title_text = clean_text(parent.get_text(" ", strip=True) if parent else "")
                        if title_text:
                            video_entries.append(("https://www.youtube.com/watch?v=" + video_id, title_text, "YouTube"))
                            seen_video_ids.add(video_id)
                    # YouTube's client-rendered result payload often contains IDs/titles even
                    # when anchors are absent; extract those pairs without accepting bare IDs.
                    if provider == "youtube":
                        pattern = r'"videoId"\s*:\s*"([A-Za-z0-9_-]{11})".{0,1200}?"title"\s*:\s*\{.{0,300}?"text"\s*:\s*"([^"]{4,240})"'
                        for match in re.finditer(pattern, page.text, re.S):
                            video_id, raw_title = match.groups()
                            if video_id not in seen_video_ids:
                                video_entries.append(("https://www.youtube.com/watch?v=" + video_id, clean_text(raw_title), "YouTube"))
                                seen_video_ids.add(video_id)
                    if video_entries:
                        break
                except requests.RequestException as fallback_error:
                    logging.info("%s video search fallback unavailable: %s", provider, fallback_error)
                    continue

        # Keep mocked/provider RSS candidates authoritative when present. This also
        # prevents a second live search from overriding a valid, deterministic result.
        if not video_entries:
            # Last-resort public search fallback: yt-dlp extracts search metadata only
            # (no video is downloaded), avoiding YouTube's blocked search RSS endpoint.
            try:
                from yt_dlp import YoutubeDL
                ydl_opts = {
                    "quiet": True, "no_warnings": True, "skip_download": True,
                    "extract_flat": "in_playlist", "ignoreerrors": True,
                    "socket_timeout": 8, "playlistend": 10,
                }
                with YoutubeDL(ydl_opts) as ydl:
                    search_result = ydl.extract_info("ytsearch10:" + query_text, download=False) or {}
                known = {dict(parse_qsl(urlparse(v[0]).query)).get("v", "") for v in video_entries}
                for entry in search_result.get("entries") or []:
                    if not entry:
                        continue
                    video_id = str(entry.get("id") or "")
                    video_title = clean_text(entry.get("title") or "")
                    if not re.fullmatch(r"[A-Za-z0-9_-]{11}", video_id) or not video_title or video_id in known:
                        continue
                    video_entries.append(("https://www.youtube.com/watch?v=" + video_id, video_title, clean_text(entry.get("channel") or entry.get("uploader") or "YouTube")))
                    known.add(video_id)
                if search_result.get("entries"):
                    logging.info("yt-dlp metadata search returned %d candidate video(s)", len(video_entries))
            except Exception as search_error:
                logging.info("yt-dlp video search fallback unavailable: %s", search_error)
    
        title_terms = set(terms)
        best = None
        best_score = 0
        # Prefer precise title overlap, but don't reject a genuinely story-related
        # report merely because its title lacks words like "interview" or "official".
        # Search already uses distinctive headline words; permit one matching
        # term for general news so more archive stories can obtain a relevant clip.
        min_overlap = 2
        for video_url, video_title, channel in video_entries:
            parsed_url = urlparse(video_url)
            video_id = dict(parse_qsl(parsed_url.query)).get("v", "")
            if parsed_url.hostname not in ("www.youtube.com", "youtube.com") or parsed_url.path != "/watch":
                continue
            if not re.fullmatch(r"[A-Za-z0-9_-]{11}", video_id):
                continue
            video_words = set(re.findall(r"[a-zA-Z0-9]{3,}", video_title.lower()))
            overlap = len(title_terms & video_words)
            hint_match = bool(video_words & required_hints)
            # General-news candidates must match a non-stopword from the headline.
            # Movies and music additionally require category-specific trailer/song hints.
            relevant = (hint_match if (is_movie or is_music) else overlap >= min_overlap)
            score = overlap + (2 if hint_match else 0)
            if overlap >= min_overlap and relevant and score > best_score:
                best, best_score = (video_id, video_title, channel), score
        # Never attach a generic trending clip or a movie clip that is not actually a trailer.
        if not best:
            return ""
        video_id, video_title, channel = best
        safe_title = html.escape(video_title or "Related video", quote=True)
        safe_channel = html.escape(clean_text(channel) or "YouTube publisher", quote=True)
        return (
            '<div class="valuted-news-video" style="position:relative;width:100%;aspect-ratio:16/9;margin:24px 0">'
            '<iframe src="https://www.youtube-nocookie.com/embed/' + video_id +
            '" title="' + safe_title + '" loading="lazy" referrerpolicy="strict-origin-when-cross-origin" '
            'allow="accelerometer; clipboard-write; encrypted-media; gyroscope; picture-in-picture; web-share" '
            'allowfullscreen style="position:absolute;inset:0;width:100%;height:100%;border:0"></iframe></div>'
            '<p class="vn-video-credit">Related video: <a href="https://www.youtube.com/watch?v=' + video_id +
            '" target="_blank" rel="noopener noreferrer">' + safe_title + '</a> · ' + safe_channel + '</p>'
        )
    except Exception as exc:
        logging.info("No category-matched YouTube video found for %s: %s", story_title, exc)
        return ""


def fetch_article_media(source_url, story_title=""):
    """Read only public Open Graph/Twitter media metadata from the publisher page."""
    try:
        parsed = urlparse(source_url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            return {"image_url": "", "video_html": "", "source_page_ok": False}
        response = requests.get(
            source_url,
            headers={"User-Agent": "VALUTED-NEWS-RSS-Bot/1.0 (+publisher metadata; contact site owner)", "Accept": "text/html,application/xhtml+xml"},
            timeout=(3, 7),
            allow_redirects=True,
            stream=True,
        )
        try:
            if not response.ok or "html" not in response.headers.get("Content-Type", "").lower():
                return {"image_url": "", "video_html": "", "source_page_ok": False}
            chunks = []
            total = 0
            for chunk in response.iter_content(chunk_size=16384):
                if not chunk:
                    continue
                chunks.append(chunk)
                total += len(chunk)
                if total >= 1_500_000:
                    break
            markup = b"".join(chunks).decode(response.encoding or "utf-8", errors="replace")
        finally:
            response.close()

        image_url = ""
        # Parse metadata by attributes (not attribute order), then try common structured-data
        # formats used by publishers. Resolve relative image paths against the final page URL.
        soup = BeautifulSoup(markup, "html.parser")
        for tag in soup.find_all("meta"):
            key = str(tag.get("property") or tag.get("name") or tag.get("itemprop") or "").lower()
            if key not in {"og:image", "og:image:secure_url", "twitter:image", "twitter:image:src", "image"}:
                continue
            candidate = str(tag.get("content") or "").strip()
            if not candidate:
                continue
            candidate = requests.compat.urljoin(response.url, html.unescape(candidate))
            parsed_image = urlparse(candidate)
            if parsed_image.scheme in ("http", "https") and parsed_image.netloc and not image_url_is_generic(candidate):
                image_url = candidate
                break
        if not image_url:
            for tag in soup.find_all("link", href=True):
                rel = " ".join(tag.get("rel") or []).lower()
                if "image_src" in rel:
                    candidate = requests.compat.urljoin(response.url, str(tag.get("href")))
                    if not image_url_is_generic(candidate):
                        image_url = candidate
                        break
        if not image_url:
            for script in soup.find_all("script", type=re.compile(r"ld\+json", re.I)):
                raw = script.string or script.get_text(" ", strip=True)
                try:
                    structured = json.loads(raw)
                except (ValueError, TypeError):
                    continue
                stack = structured if isinstance(structured, list) else [structured]
                while stack:
                    node = stack.pop()
                    if isinstance(node, dict):
                        image = node.get("image") or node.get("thumbnailUrl")
                        if isinstance(image, dict):
                            image = image.get("url") or image.get("contentUrl")
                        if isinstance(image, list):
                            image = next((v for v in image if isinstance(v, str)), "")
                        if isinstance(image, str) and image:
                            candidate = requests.compat.urljoin(response.url, image)
                            parsed_image = urlparse(candidate)
                            if parsed_image.scheme in ("http", "https") and parsed_image.netloc and not image_url_is_generic(candidate):
                                image_url = candidate
                                break
                        stack.extend(v for v in node.values() if isinstance(v, (dict, list)))
                    elif isinstance(node, list):
                        stack.extend(node)
                if image_url:
                    break

        # A current-news featured image must be declared by the exact cited publisher page.
        # RSS thumbnails are discovery metadata, not sufficient image provenance.
        if image_url and story_title:
            provenance = verify_publisher_image(response.url, markup, story_title, image_url)
            if not provenance.get("ok"):
                logging.info("Publisher image provenance rejected for %s: %s", story_title, provenance.get("reason"))
                image_url = ""
            else:
                image_url = provenance["image_url"]

        # Enforce real source dimensions; reject tiny thumbnails rather than enlarging them.
        if image_url:
            quality = inspect_image_url(image_url)
            if not quality.get("ok"):
                logging.info("Rejected publisher image for %s: %s (%sx%s)", source_url, quality.get("reason"), quality.get("width", "?"), quality.get("height", "?"))
                image_url = ""

        # Restrict video discovery to explicit publisher metadata or embeds inside
        # the source article/main content. Never scrape site-wide ad/sidebar iframes.
        article_root = soup.find("article") or soup.find("main") or soup
        video_markup = []
        for tag in soup.find_all("meta"):
            key = str(tag.get("property") or tag.get("name") or "").lower()
            if key not in {"og:video", "og:video:url", "og:video:secure_url", "twitter:player"}:
                continue
            candidate = str(tag.get("content") or "").strip()
            if candidate:
                candidate = requests.compat.urljoin(response.url, html.unescape(candidate))
                video_markup.append('<iframe src="' + html.escape(candidate, quote=True) + '"></iframe>')
        for iframe in article_root.find_all("iframe", src=True):
            candidate = requests.compat.urljoin(response.url, str(iframe.get("src") or "").strip())
            if candidate:
                video_markup.append('<iframe src="' + html.escape(candidate, quote=True) + '"></iframe>')
        video_html = ""
        for candidate_markup in video_markup[:10]:
            video_html = extract_video_embed({"content": [{"value": candidate_markup}]})
            if video_html:
                break
        # Restore a missing video only from the original cited publisher's article body.
        # Never substitute a title-similar or trending third-party search result.
        if not video_html:
            video_html = fetch_publisher_video(source_url)
        # If the original article has no embedded clip, search only the cited
        # publisher's fixed official channel (BBC News or NASA). The helper
        # requires headline relevance and successful oEmbed + iframe playback checks.
        if not video_html:
            video_html = fetch_official_channel_video(story_title, source_url)
        # Extract readable reporting from the publisher page when an RSS feed
        # provides only a short teaser. Keep this source text for quality checks;
        # the published brief remains attributed and links to the original.
        article_root = soup.find("article") or soup.find("main") or soup
        for node in article_root.select("script, style, nav, footer, header, aside, form, noscript, figure, .advertisement, .ad, .related, .social-share"):
            node.decompose()
        paragraphs = []
        seen_paragraphs = set()
        for node in article_root.find_all(["p", "h2", "h3"]):
            text_value = clean_text(node.get_text(" ", strip=True))
            # Publisher article pages often append related-story modules inside
            # the article container. Keep the actual story text, not headline lists.
            if re.search(r"\bRelated Stories\b", text_value, re.I):
                text_value = re.split(r"\bRelated Stories\b", text_value, maxsplit=1, flags=re.I)[0].strip()
            if text_value.lower().startswith(("related stories", "more from", "read more")):
                continue
            if len(text_value) < 35 or text_value in seen_paragraphs:
                continue
            seen_paragraphs.add(text_value)
            paragraphs.append(text_value)
        article_text = " ".join(paragraphs)
        return {"image_url": image_url, "video_html": video_html, "article_text": article_text, "source_page_ok": True}
    except Exception as exc:
        logging.debug("Publisher media metadata unavailable for %s: %s", source_url, exc)
        return {"image_url": "", "video_html": "", "source_page_ok": False}


def shopify_access_token():
    shop = env("SHOPIFY_STORE_DOMAIN")
    direct_token = env("SHOPIFY_ADMIN_ACCESS_TOKEN")
    if direct_token:
        logging.info("Using configured Shopify Admin API token.")
        return direct_token
    client_id = env("SHOPIFY_CLIENT_ID")
    client_secret = env("SHOPIFY_CLIENT_SECRET")

    if not shop:
        raise RuntimeError("Missing SHOPIFY_STORE_DOMAIN repository secret.")
    if not client_id or not client_secret:
        raise RuntimeError(
            "Missing SHOPIFY_CLIENT_ID or SHOPIFY_CLIENT_SECRET repository secret."
        )

    endpoint = f"https://{shop}/admin/oauth/access_token"
    try:
        response = requests.post(
            endpoint,
            json={
                "client_id": client_id,
                "client_secret": client_secret,
                "grant_type": "client_credentials",
            },
            headers={"Content-Type": "application/json"},
            timeout=30,
        )
        if not response.ok:
            raise RuntimeError(
                f"Shopify token request failed with HTTP {response.status_code}: "
                f"{response.text[:500]}"
            )
        payload = response.json()
        token = payload.get("access_token")
        if not token:
            raise RuntimeError("Shopify token response did not include an access_token.")
        logging.info("Obtained a temporary Shopify Admin API token.")
        return token
    except requests.RequestException as exc:
        raise RuntimeError(f"Could not obtain Shopify Admin API token: {exc}") from exc


def shopify_graphql(query, variables):
    shop = env("SHOPIFY_STORE_DOMAIN")
    api_version = env("SHOPIFY_API_VERSION", "2026-10")

    if not shop:
        raise RuntimeError("Missing SHOPIFY_STORE_DOMAIN.")

    token = shopify_access_token()
    endpoint = f"https://{shop}/admin/api/{api_version}/graphql.json"

    response = requests.post(
        endpoint,
        headers={
            "X-Shopify-Access-Token": token,
            "Content-Type": "application/json",
        },
        json={"query": query, "variables": variables},
        timeout=30,
    )
    if response.status_code in (401, 403):
        raise RuntimeError(
            "Shopify authentication/permission failure (HTTP "
            + str(response.status_code)
            + "). Check the GitHub Actions secrets "
              "SHOPIFY_ADMIN_ACCESS_TOKEN and SHOPIFY_STORE_DOMAIN. "
              "They must match VALUTED NEWS; verify the token is current "
              "and the app has the required write_content access. "
              "Never print or commit the token."
        )
    response.raise_for_status()
    payload = response.json()

    if payload.get("errors"):
        raise RuntimeError(f"Shopify GraphQL error: {payload['errors']}")

    return payload.get("data", {})


def normalized_story_title(title):
    """Normalize headlines for duplicate checks across published articles and drafts."""
    return " ".join(re.findall(r"[a-z0-9]+", clean_text(title).lower()))


def load_existing_shopify_story_index(blog_id):
    """Read every page of existing blog headlines and source links to prevent duplicates."""
    query = """
    query ExistingNewsStories($id: ID!, $after: String) {
      blog(id: $id) {
        handle
        articles(first: 250, after: $after, reverse: true) {
          nodes { title handle body isPublished publishedAt }
          pageInfo { hasNextPage endCursor }
        }
      }
    }
    """
    titles = set()
    sources = set()
    related_articles = []
    cursor = None
    blog_handle = "news"
    public_store_domain = env("PUBLIC_STORE_DOMAIN", "valutednews.com")
    public_store_domain = public_store_domain.removeprefix("https://").removeprefix("http://").strip("/")
    if not public_store_domain or "/" in public_store_domain:
        raise RuntimeError("PUBLIC_STORE_DOMAIN must be a hostname such as valutednews.com.")
    while True:
        data = shopify_graphql(query, {"id": blog_id, "after": cursor})
        blog = data.get("blog")
        if blog is None:
            raise RuntimeError(f"Shopify News blog {blog_id} was not found; refusing to publish.")
        blog_handle = blog.get("handle", blog_handle)
        connection = blog.get("articles") or {}
        for article in connection.get("nodes", []):
            title = clean_text(article.get("title", ""))
            title_key = normalized_story_title(title)
            if title_key:
                titles.add(title_key)
            body = article.get("body") or ""
            for raw_url in re.findall(r"""href=["'](https?://[^"'<> ]+)["']""", body, re.I):
                source_key = canonical_url(html.unescape(raw_url))
                if source_key:
                    sources.add(source_key)
            handle = clean_text(article.get("handle", ""))
            if article.get("isPublished", True) and title and handle:
                related_articles.append({
                    "title": title, "body": body, "publishedAt": article.get("publishedAt"),
                    "url": f"https://{public_store_domain}/blogs/{blog_handle}/{handle}",
                })
        page_info = connection.get("pageInfo") or {}
        if not page_info.get("hasNextPage"):
            break
        cursor = page_info.get("endCursor")
        if not cursor:
            raise RuntimeError("Shopify article pagination returned hasNextPage without an endCursor.")
    logging.info(
        "Loaded complete Shopify duplicate index: %d titles, %d source URLs, %d internal-link targets",
        len(titles), len(sources), len(related_articles),
    )
    return titles, sources, related_articles


def count_published_news_today(articles, now=None):
    """Count Shopify-confirmed published News articles for the Africa/Cairo day."""
    now = now or datetime.now(timezone.utc)
    cairo_date = now.astimezone(CAIRO).date()
    count = 0
    for article in articles or []:
        if not article.get("publishedAt"):
            continue
        try:
            published = datetime.fromisoformat(str(article["publishedAt"]).replace("Z", "+00:00"))
            if published.tzinfo is None:
                published = published.replace(tzinfo=timezone.utc)
            if published.astimezone(CAIRO).date() == cairo_date:
                count += 1
        except (TypeError, ValueError, OverflowError):
            continue
    return count

def make_editorial(title, publisher, category, description, video_html=""):
    """Create a professionally structured, source-attributed review draft."""
    safe_title = clean_text(title)[:120] or "Valuted News update"
    excerpt = clean_text(description)
    publisher_text = clean_text(publisher) or "Original source"
    category_text = clean_text(category) or "World"

    # Escape untrusted feed content before inserting it into HTML.
    safe_description = html.escape(excerpt[:2500])
    safe_publisher = html.escape(publisher_text)
    safe_category = html.escape(category_text)

    summary = (
        excerpt[:280].rstrip()
        if excerpt
        else f"{safe_title}. Read the original report from {publisher_text}."
    )

    body = (
        '<div class="valuted-news-article">'
        '<p><strong>EDITORIAL REVIEW REQUIRED — NOT FOR PUBLICATION</strong></p>'
        '<p>This article draft was assembled from RSS metadata. '
        'The information has not been independently verified by Valuted News. '
        'Review the original source, confirm names, dates and claims, '
        'and add independently verified context before publishing.</p>'
        '<hr>'
        '<h2>At a glance</h2>'
        f'<p>{safe_description}</p>'
        if safe_description else
        '<div class="valuted-news-article">'
        '<p><strong>EDITORIAL REVIEW REQUIRED — NOT FOR PUBLICATION</strong></p>'
        '<p>The RSS feed did not provide a usable summary. '
        'Review the original source and write a verified report before publishing.</p>'
        '<hr>'
        '<h2>Story details</h2>'
        '<p>No source summary was available for this draft.</p>'
    )

    if video_html:
        body += '<h2>Related video</h2>' + video_html

    body += (
        '<h2>Editorial checklist</h2>'
        '<ul>'
        '<li>Verify the claims against the original report and, where appropriate, additional reliable sources.</li>'
        '<li>Add verified context and original reporting; do not infer missing facts.</li>'
        '<li>Check names, dates, locations, figures and quotations.</li>'
        '<li>Confirm image ownership and usage rights before adding a featured image.</li>'
        '</ul>'
        '<p><strong>Section:</strong> ' + safe_category + '</p>'
        '<p><strong>Original publisher:</strong> ' + safe_publisher + '</p>'
        '<p><em>Valuted News Desk — editorial draft</em></p>'
        '</div>'
    )

    return {
        "title": safe_title,
        "summary": summary[:155],
        "body": body,
        "quality_ok": False,
    }



def build_related_internal_links(title, category, related_articles, max_links=3):
    """Select relevant existing Valuted News articles; never fabricate internal URLs."""
    title_tokens = _trend_tokens(title)
    category_key = clean_text(category).casefold()
    ranked = []
    current_key = normalized_story_title(title)
    for article in related_articles or []:
        article_title = clean_text(article.get("title", ""))
        url = canonical_url(article.get("url", ""))
        if not article_title or not url or normalized_story_title(article_title) == current_key:
            continue
        overlap = len(title_tokens & _trend_tokens(article_title))
        body = str(article.get("body", ""))
        category_match = bool(category_key and re.search(r"<strong>\s*" + re.escape(category_key) + r"\s*</strong>", body, re.I))
        if overlap < 2 and not (category_match and overlap >= 1):
            continue
        ranked.append((overlap * 3 + (2 if category_match else 0), article_title.casefold(), article_title, url))
    ranked.sort(key=lambda row: (-row[0], row[1]))
    selected = ranked[:max(0, min(int(max_links), 5))]
    if not selected:
        return ""
    links = "".join('<li><a href="' + html.escape(url, quote=True) + '">' + html.escape(label) + '</a></li>' for _, _, label, url in selected)
    return '<section class="valuted-news-related-coverage"><h2>Related coverage</h2><ul>' + links + '</ul></section>'


def build_news_jsonld(title, summary, category, image_url="", published_at=None):
    """Build factual NewsArticle JSON-LD from known article and publisher metadata."""
    keyword_tokens = []
    for token in re.findall(r"[A-Za-z0-9][A-Za-z0-9'-]{1,}", clean_text(title) + " " + clean_text(category)):
        if token.casefold() not in {value.casefold() for value in keyword_tokens}:
            keyword_tokens.append(token)
    schema = {
        "@context": "https://schema.org", "@type": "NewsArticle",
        "headline": clean_text(title)[:110], "description": clean_text(summary)[:300],
        "dateModified": datetime.now(timezone.utc).isoformat(),
        "author": {"@type": "Organization", "name": "Valuted News Desk", "url": "https://valutednews.com/"},
        "publisher": {"@type": "Organization", "name": "VALUTED NEWS", "url": "https://valutednews.com/"},
        "articleSection": clean_text(category) or "World",
        "keywords": ", ".join(keyword_tokens[:12]),
        "inLanguage": "en", "isAccessibleForFree": True,
    }
    if published_at:
        try:
            parsed = published_at if isinstance(published_at, datetime) else dateparser.parse(str(published_at))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            schema["datePublished"] = parsed.astimezone(timezone.utc).isoformat()
        except (TypeError, ValueError, OverflowError):
            pass
    if canonical_url(image_url):
        schema["image"] = [canonical_url(image_url)]
    encoded = json.dumps(schema, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    return '<script type="application/ld+json">' + encoded + '</script>'


def make_public_news_brief(title, publisher, category, description, source_url, image_url="", video_html="", related_articles=None, published_at=None):
    """Create a clearly attributed news brief with relevant internal links and NewsArticle JSON-LD."""
    safe_publisher = html.escape(clean_text(publisher) or "Original publisher")
    safe_category = html.escape(clean_text(category) or "World")
    source_paragraphs = paragraphize_source_text(description)
    safe_paragraphs = [html.escape(paragraph) for paragraph in source_paragraphs]
    safe_description = html.escape(clean_text(description)[:12000])
    safe_source = html.escape(canonical_url(source_url), quote=True)
    summary = normalize_article_summary(description, title) or clean_text(title)[:200]
    # Render the complete feed-supplied story text as readable paragraphs; do not invent filler.
    paragraphs_html = ""
    if safe_paragraphs:
        paragraphs_html = f'<p class="vn-article-lead">{safe_paragraphs[0]}</p>'
        paragraphs_html += "".join(f"<p>{paragraph}</p>" for paragraph in safe_paragraphs[1:])
    body = (
        '<article class="valuted-news-article">'
        '<header class="vn-article-header">'
        f'<p class="vn-news-category"><strong>{safe_category}</strong></p>'
        '</header>'
        '<section class="vn-article-content" aria-label="Article text">'
        f'<h2>What the report says</h2>{paragraphs_html}</section>'
    )
    if video_html:
        body += '<h2>Related video</h2>' + video_html
    body += build_related_internal_links(title, category, related_articles)
    body += build_news_jsonld(title, summary, category, image_url, published_at)
    body += (
        '<p><strong>Source:</strong> ' + safe_publisher + '. '
        '<a href="' + safe_source + '" rel="nofollow noopener noreferrer">Read the original report</a></p>'
        '<p><em>Valuted News presents this source-attributed report using information available from the cited publisher. '
        'Check the source for subsequent developments and corrections.</em></p>'
        '</article>'
    )
    return {"title": clean_text(title)[:120], "summary": summary, "body": body, "quality_ok": True}


def auto_publish_block_reasons(item, auto_publish):
    """Return explicit reasons a feed item must remain a draft."""
    reasons = []
    description = clean_text(item.get("description", ""))
    text_issues = text_integrity_issues(item.get("title", ""), "", description)
    if text_issues:
        reasons.extend(text_issues)
    image_url = item.get("image_url", "")
    if not auto_publish:
        reasons.append("AUTO_PUBLISH disabled")
    # A fresh timestamp and a high rank are not enough: require an actual
    # Google Trends topic match plus independent publisher corroboration.
    if int(item.get("google_trends_matches", 0) or 0) < 1:
        reasons.append("no direct match to a current Google Trends topic")
    if int(item.get("corroborating_sources", 0) or 0) < 1:
        reasons.append("no independent publisher corroboration for this trending story")
    if item.get("risk"):
        reasons.append("high-risk topic requires editorial review")
    # A source-attributed brief may be shorter than a full article, but must contain
    # meaningful source-provided reporting rather than a headline or teaser.
    if len(description.split()) < 120 or len(description) < 800:
        reasons.append(f"source text too short ({len(description.split())} words, {len(description)} characters; need 120 words/800 characters)")
    if not canonical_url(item.get("url", "")):
        reasons.append("missing/invalid canonical source URL")
    if not clean_text(item.get("title", "")):
        reasons.append("missing title")
    # Every automatically published story must contain a relevant, verified, playable embed.
    # If no suitable player can be confirmed, keep the story out of the public archive.
    video_html = str(item.get("video_html", "") or "").strip()
    if not video_html:
        reasons.append("missing verified embedded video")
    elif not video_embed_is_available(video_html):
        reasons.append("embedded video failed playback availability check")
    if not canonical_url(image_url) or image_url_is_generic(image_url):
        reasons.append("missing or generic featured image")
    elif not inspect_image_url(image_url).get("ok"):
        reasons.append("featured image failed high-resolution image validation")
    parsed_image = urlparse(image_url) if image_url else None
    image_host = (parsed_image.hostname or "").lower() if parsed_image else ""
    if image_host in {"valutednews.com", "www.valutednews.com", "skyvalutsweather.space", "solepick.site", "valutedmovies.online", "pdfdownloader.online", "news.google.com", "google.com", "www.google.com"}:
        reasons.append("featured image is not verified publisher artwork")
    return reasons


def should_auto_publish(item, auto_publish):
    """Publish concise, source-attributed briefs only when all safety/quality checks pass."""
    return not auto_publish_block_reasons(item, auto_publish)


def create_shopify_article(blog_id, title, summary, body, source_url, publisher, category, publish, image_url='', publish_date=None, geo_tags=None):
    mutation = """
    mutation CreateNewsArticle($article: ArticleCreateInput!) {
      articleCreate(article: $article) {
        article { id title handle isPublished }
        userErrors { field message }
      }
    }
    """
    source = html.escape(source_url, quote=True)
    publisher_safe = html.escape(publisher)
    # Public briefs already include this exact source link in the article body.
    # Add the fallback footer only when the source link is not already present.
    source_link_pattern = (
        r"href=[\"']" + re.escape(source)
        + r"[\"'][^>]*>\s*Read the original report\s*</a>"
    )
    body_with_credit = body if re.search(source_link_pattern, body, re.I) else (
        body
        + f'<hr><p><strong>Source:</strong> {publisher_safe}. '
          f'<a href="{source}" rel="nofollow noopener">Read the original report</a></p>'
    )
    seo_description = re.sub(r"\s+", " ", clean_text(summary or title))
    if len(seo_description) > 155:
        seo_description = seo_description[:152].rsplit(" ", 1)[0].rstrip(" ,;:") + "..."
    seo_title, seo_description = build_news_seo(title, summary, category)
    article = {
        "blogId": blog_id,
        "title": title[:120],
        "body": body_with_credit,
        "summary": summary[:300],
        "metafields": [
            {"namespace": "global", "key": "title_tag", "type": "single_line_text_field", "value": seo_title},
            {"namespace": "global", "key": "description_tag", "type": "single_line_text_field", "value": seo_description},
        ],
        "tags": build_news_tags(title, category, publisher, geo_tags=geo_tags),
        "author": {"name": "Valuted News Desk"},
        "isPublished": bool(publish),
        "image": {"url": image_url, "altText": title[:250]} if image_url else None
    }
    if publish_date:
        article["publishDate"] = str(publish_date)
    data = shopify_graphql(mutation, {"article": article})
    result = data.get("articleCreate") or {}
    errors = result.get("userErrors") or []
    if errors:
        raise RuntimeError(f"Shopify articleCreate rejected article: {errors}")
    return result.get("article")


TREND_STOP_WORDS = {
    "the", "and", "with", "for", "from", "that", "this", "after", "over",
    "under", "into", "about", "says", "said", "report", "reports", "live",
    "latest", "update", "updates", "world", "news", "today",
    "في", "من", "على", "إلى", "عن", "هذا", "هذه", "ذلك", "التي", "الذي",
    "مع", "بعد", "قبل", "بين", "أكثر", "جديد", "جديدة", "اليوم", "عاجل",
    "أخبار", "خبر", "تقرير", "قال", "وقالت", "حول", "كيف", "لماذا"
}

def _trend_tokens(value):
    return {
        token for token in re.findall(r"[^\W_]+", clean_text(value).lower(), flags=re.UNICODE)
        if len(token) > 2 and token not in TREND_STOP_WORDS
    }

POPULAR_NEWS_TAGS = {
    "technology": ["Technology", "Tech News", "Innovation"],
    "ai": ["Artificial Intelligence", "AI News"],
    "business": ["Business News", "Markets", "Economy"],
    "finance": ["Finance", "Markets", "Economy"],
    "sports": ["Sports News", "Sports"],
    "health": ["Health News", "Health"],
    "science": ["Science News", "Research"],
    "entertainment": ["Entertainment News", "Celebrity News"],
    "music": ["Music News", "Entertainment"],
    "politics": ["Politics", "World Politics"],
    "climate": ["Climate", "Environment"],
    "space": ["Space", "NASA"],
}

CATEGORY_KEYWORDS = {
    "Politics": (
        r"\b(election|vote|voting|parliament|congress|senate|government|president|prime minister|minister|"
        r"politician|political|senator|senators|policy|legislation|bill|campaign|white house|diplomat|diplomacy|"
        r"sanction|geopolitic|opposition party|cabinet)\b",
    ),
    "Business": (
        r"\b(business|company|companies|corporate|market|markets|stock|stocks|share price|"
        r"earnings|revenue|profit|losses|bank|banking|economy|economic|inflation|trade deal|"
        r"tariff|investment|investor|ceo|startup|merger|acquisition|retail|jobs|employment|"
        r"oil price|interest rate|cryptocurrency|bitcoin)\b",
    ),
    "Technology": (
        r"\b(technology|tech|artificial intelligence|\bai\b|robot|robotics|software|"
        r"cyber|hack|data breach|smartphone|iphone|android|google|microsoft|apple|"
        r"computer|chipmaker|semiconductor|app update|social media platform|"
        r"gadget|device|cloud computing|machine learning)\b",
    ),
    "Sports": (
        r"\b(sport|football|soccer|premier league|champions league|nba|nfl|tennis|"
        r"cricket|rugby|formula one|formula 1|f1|grand prix|olympic|world cup|"
        r"tournament|athlete|championship|playoff|basketball|baseball|golf|boxing|"
        r"mma|wimbledon|uefa|fifa|goalkeeper|striker)\b",
    ),
    "Entertainment": (
        r"\b(movie|movies|film|films|cinema|actor|actress|celebrity|netflix|"
        r"television|tv series|series premiere|streaming|music|singer|song|album|"
        r"concert|box office|hollywood|broadway|festival|director|trailer|"
        r"reality show|award show|grammy|oscar|emmy)\b",
    ),
    "Health": (
        r"\b(health|medical|medicine|hospital|doctor|patient|disease|illness|"
        r"vaccine|vaccination|clinical trial|mental health|public health|"
        r"cancer|virus|infection|treatment|drug approval|pharmaceutical|"
        r"outbreak|epidemic|pandemic)\b",
    ),
    "Science": (
        r"\b(science|scientist|research|study|discovery|space|nasa|astronomy|"
        r"planet|moon|mars|satellite|climate|environment|wildlife|animal|"
        r"species|ocean|earthquake|hurricane|storm|weather|fossil|archaeology|"
        r"experiment|physics|biology|chemistry)\b",
    ),
    "Travel": (
        r"\b(travel|tourism|tourist|holiday|vacation|hotel|airline|airport|"
        r"flight|cruise|destination|travel guide|visitor|museum visit|"
        r"tour operator|travel warning|passport|visa rules)\b",
    ),
}


def classify_story_category(title, description="", feed_category="World"):
    """Classify from strong headline evidence; use the feed's section when the headline is ambiguous.

    Descriptions often mention unrelated subjects in context. They may support a
    headline classification, but must never override a clear feed category by
    themselves. This prevents unrelated stories being routed into Sports,
    Health, Travel, or Technology hubs because of one incidental word.
    """
    title_text = clean_text(title).lower()
    description_text = clean_text(description).lower()
    fallback_map = {
        "world": "World", "business": "Business", "technology": "Technology",
        "tech": "Technology", "sports": "Sports", "sport": "Sports",
        "entertainment": "Entertainment", "arts": "Entertainment",
        "music": "Entertainment", "politics": "Politics", "health": "Health",
        "science": "Science", "climate": "Science", "environment": "Science",
        "travel": "Travel",
    }
    feed_value = fallback_map.get(clean_text(feed_category).casefold(), "World")
    # Entertainment headlines frequently mention Apple/Google platforms and can
    # otherwise be misrouted to Technology. Explicit film/TV/music formats are
    # stronger evidence than a platform brand mentioned in the same headline.
    entertainment_format = re.search(
        r"\b(documentary|docuseries|trailer|film|films|movie|movies|tv series|television|" 
        r"streaming|box office|actor|actress|singer|album|song|concert|music video)\b",
        title_text, re.I,
    )
    if entertainment_format:
        return "Entertainment"
    scores = {}
    for category, patterns in CATEGORY_KEYWORDS.items():
        title_hits = sum(1 for pattern in patterns if re.search(pattern, title_text, re.I))
        description_hits = sum(1 for pattern in patterns if re.search(pattern, description_text, re.I))
        scores[category] = (title_hits * 5) + min(description_hits, 2)

    best_score = max(scores.values(), default=0)
    if best_score < 5:
        return feed_value

    leaders = [category for category, score in scores.items() if score == best_score]
    # When the headline genuinely supports multiple sections, keep the trusted
    # source feed's section rather than relying on dictionary order.
    if feed_value in leaders:
        return feed_value
    return leaders[0]


def build_news_tags(title, category, publisher, max_tags=10, geo_tags=None):
    """Build a small, consistent topic taxonomy; do not turn arbitrary headline words into tags."""
    title_text = clean_text(title)
    category_text = clean_text(category)
    publisher_text = clean_text(publisher)
    combined = (title_text + " " + publisher_text).casefold()
    category_key = category_text.casefold()

    tags = ["Valuted News"]
    if category_text:
        tags.append(category_text)
    # Feed context is trusted only after a Google News result resolves to an
    # approved direct publisher URL. It supplies city/country tags when the
    # headline itself omits the place name.
    for geo_tag in geo_tags or []:
        if clean_text(geo_tag):
            tags.append(clean_text(geo_tag))

    # Geographic taxonomy: only add a country/city when the headline explicitly names it.
    GEO_TAGS = [
        (r"\b(egypt|cairo|alexandria|giza|hurghada|luxor)\b", "Egypt", ["Egypt News", "Africa News"]),
        (r"\b(united states|u\.s\.|america|washington|new york|los angeles|chicago|miami|san francisco)\b", "United States", ["USA News", "North America News"]),
        (r"\b(united kingdom|britain|uk|london|manchester|birmingham|edinburgh|glasgow)\b", "United Kingdom", ["UK News", "Europe News"]),
        (r"\b(canada|toronto|ottawa|montreal|vancouver)\b", "Canada", ["Canada News", "North America News"]),
        (r"\b(australia|sydney|melbourne|brisbane|perth|canberra)\b", "Australia", ["Australia News", "Oceania News"]),
        (r"\b(saudi arabia|riyadh|jeddah|mecca|medina)\b", "Saudi Arabia", ["Saudi News", "Middle East News"]),
        (r"\b(united arab emirates|uae|dubai|abu dhabi|sharjah)\b", "UAE", ["UAE News", "Middle East News"]),
        (r"\b(india|new delhi|mumbai|delhi|bengaluru|chennai|kolkata|gurugram)\b", "India", ["India News", "Asia News"]),
        (r"\b(japan|tokyo|osaka|kyoto|yokohama)\b", "Japan", ["Japan News", "Asia News"]),
        (r"\b(south korea|seoul|busan|incheon)\b", "South Korea", ["South Korea News", "Asia News"]),
        (r"\b(china|beijing|shanghai|hong kong|shenzhen)\b", "China", ["China News", "Asia News"]),
        (r"\b(pakistan|islamabad|karachi|lahore|peshawar)\b", "Pakistan", ["Pakistan News", "Asia News"]),
        (r"\b(turkiye|turkey|istanbul|ankara|izmir)\b", "Türkiye", ["Türkiye News", "Middle East News"]),
        (r"\b(france|paris|marseille|lyon|nice)\b", "France", ["France News", "Europe News"]),
        (r"\b(germany|berlin|munich|hamburg|frankfurt)\b", "Germany", ["Germany News", "Europe News"]),
        (r"\b(spain|madrid|barcelona|valencia|seville)\b", "Spain", ["Spain News", "Europe News"]),
        (r"\b(italy|rome|milan|naples|turin)\b", "Italy", ["Italy News", "Europe News"]),
        (r"\b(brazil|brasilia|sao paulo|rio de janeiro)\b", "Brazil", ["Brazil News", "South America News"]),
        (r"\b(mexico|mexico city|guadalajara|monterrey)\b", "Mexico", ["Mexico News", "North America News"]),
        (r"\b(nairobi|kenya)\b", "Kenya", ["Kenya News", "Africa News"]),
        (r"\b(lagos|abuja|nigeria)\b", "Nigeria", ["Nigeria News", "Africa News"]),
        (r"\b(cape town|johannesburg|south africa)\b", "South Africa", ["South Africa News", "Africa News"]),
        (r"\b(brussels|belgium)\b", "Belgium", ["Belgium News", "Europe News"]),
        (r"\b(taipei|taiwan)\b", "Taiwan", ["Taiwan News", "Asia News"]),
        (r"\b(bethlehem|gaza city|gaza|palestine)\b", "Palestine", ["Palestine News", "Middle East News"]),
    ]
    for pattern, country, extra_tags in GEO_TAGS:
        if re.search(pattern, title_text, re.I):
            tags.extend([country, *extra_tags])
            city_match = re.search(r"\b(cairo|alexandria|giza|hurghada|luxor|washington|new york|los angeles|chicago|miami|san francisco|london|manchester|birmingham|edinburgh|glasgow|toronto|ottawa|montreal|vancouver|sydney|melbourne|brisbane|perth|canberra|riyadh|jeddah|mecca|medina|dubai|abu dhabi|sharjah|new delhi|mumbai|delhi|bengaluru|chennai|kolkata|gurugram|tokyo|osaka|kyoto|yokohama|seoul|busan|incheon|beijing|shanghai|hong kong|shenzhen|islamabad|karachi|lahore|peshawar|istanbul|ankara|izmir|paris|marseille|lyon|nice|berlin|munich|hamburg|frankfurt|madrid|barcelona|valencia|seville|rome|milan|naples|turin|brasilia|sao paulo|rio de janeiro|mexico city|guadalajara|monterrey|nairobi|lagos|abuja|cape town|johannesburg|brussels|taipei|bethlehem|gaza city)\b", title_text, re.I)
            if city_match:
                city = city_match.group(1).title()
                tags.extend([city, f"{city} News", "City News"])
            break

    if category_key == "entertainment":
        # Music feeds are explicitly scoped by their publisher. Do not infer music
        # from incidental words in a celebrity headline.
        if re.search(r"\b(rolling stone music news|variety music|billboard pro music business)\b", publisher_text, re.I) or re.search(
            r"\b(album|song|singer|musician|music video|concert|tour|guitarist|band|record label)\b",
            title_text, re.I
        ):
            tags.extend(["Music", "Music News"])
        elif re.search(
            r"\b(movie|movies|film|films|trailer|cinema|box office|james bond|007|actor|actress|director|cast)\b",
            title_text, re.I
        ):
            tags.append("Movies & Trailers")
        elif re.search(
            r"\b(netflix|streaming|television|tv series|series premiere|episode|reality show)\b",
            title_text, re.I
        ):
            tags.append("Streaming & TV")
        else:
            tags.append("Entertainment News")
    else:
        tags.extend(POPULAR_NEWS_TAGS.get(category_key, []))
        if category_key == "science":
            # Keep high-signal science topics that readers may search for,
            # without promoting arbitrary headline words into taxonomy tags.
            if re.search(r"\bglobal\b", title_text, re.I):
                tags.append("Global")
            if re.search(r"\bartemis\b", title_text, re.I):
                tags.append("Artemis")
        if category_key == "technology" and re.search(
            r"\b(ai|artificial intelligence|machine learning|generative ai|chatgpt|openai|large language model)\b",
            title_text, re.I
        ):
            tags.extend(["AI News", "Artificial Intelligence"])

    if publisher_text:
        tags.append(publisher_text)

    result = []
    seen = set()
    for tag in tags:
        tag = clean_text(tag)[:40]
        key = tag.casefold()
        if tag and key not in seen:
            seen.add(key)
            result.append(tag)
        if len(result) >= max(1, min(int(max_tags), 10)):
            break
    return result

def build_news_seo(title, summary, category):
    """Build concise, factual SEO fields without adding claims or unsupported popularity terms."""
    clean_title = clean_text(title)
    section = clean_text(category)
    seo_title = clean_title
    if section and section.casefold() not in seo_title.casefold():
        seo_title = f"{seo_title} | {section}"
    seo_title = seo_title[:70].rstrip(" |:-")
    description = seo_description(summary, clean_title, 155)
    if section and section.casefold() not in description.casefold():
        description = f"{section}: {description}"
    if len(description) > 155:
        description = description[:152].rsplit(" ", 1)[0].rstrip(" ,;:") + "..."
    return seo_title, description

def fetch_google_trends_signals():
    """Collect public Google Trends RSS topics concurrently with bounded network timeouts."""
    geos = ("US", "GB", "IN", "CA", "AU", "EG", "SA", "AE", "FR", "DE", "ES", "IT", "JP", "KR", "CN", "PK", "TR", "BR", "MX", "ZA", "NG", "KE", "NZ", "SG", "IE", "NL", "SE", "UA", "BE", "TW")

    def fetch_geo(geo):
        url = f"https://trends.google.com/trending/rss?geo={geo}"
        try:
            response = requests.get(url, headers={"User-Agent": "VALUTED-NEWS-RSS-Bot/1.0"}, timeout=(3, 6))
            response.raise_for_status()
            parsed = feedparser.parse(response.content)
            return geo, [clean_text(entry.get("title", "")) for entry in parsed.entries[:30]]
        except Exception as error:
            logging.info("Google Trends RSS unavailable for %s: %s", geo, error)
            return geo, []

    signals = []
    with ThreadPoolExecutor(max_workers=15) as executor:
        futures = [executor.submit(fetch_geo, geo) for geo in geos]
        for future in as_completed(futures):
            geo, queries = future.result()
            signals.extend({"text": query, "geo": geo, "source": "google_trends"} for query in queries if query)
    logging.info("Loaded %d public Google Trends search signals across %d markets", len(signals), len(geos))
    return signals

def rank_trending_news(items, now=None, trend_signals=None):
    """Rank fresh news by independent-source corroboration and recency."""
    now = now or datetime.now(timezone.utc)
    prepared = []
    for index, item in enumerate(items):
        # Headlines are often abbreviated; include source-provided story text
        # while retaining the two-token direct-match threshold.
        title_tokens = _trend_tokens(" ".join([
            str(item.get("title", "") or ""),
            str(item.get("description", "") or "")
        ]))
        corroborating = set()
        for other_index, other in enumerate(items):
            if other_index == index:
                continue
            overlap = title_tokens & _trend_tokens(other.get("title", ""))
            publisher = clean_text(other.get("publisher", ""))
            if len(overlap) >= 2 and publisher and publisher != clean_text(item.get("publisher", "")):
                corroborating.add(publisher)
        published = item.get("published")
        if published and published.tzinfo is None:
            published = published.replace(tzinfo=timezone.utc)
        age = max(0.0, (now - published).total_seconds() / 3600) if published else 72.0
        recency = max(0.0, 24.0 - min(age, 72.0) / 3.0)
        trend_matches = 0
        for signal in trend_signals or []:
            signal_tokens = _trend_tokens(signal.get("text", ""))
            if len(title_tokens & signal_tokens) >= 2:
                trend_matches += 1
        # Search-interest corroboration boosts relevant topics, but recency and
        # independent publisher coverage remain the primary ranking signals.
        trend_boost = min(trend_matches, 5) * 3.0
        score = recency + min(len(corroborating), 5) * 8.0 + trend_boost
        item["google_trends_matches"] = trend_matches
        prepared.append((score, index, item, len(corroborating)))
    prepared.sort(key=lambda row: (-row[0], row[1]))
    for score, _, item, count in prepared:
        item["trend_score"] = round(score, 2)
        item["corroborating_sources"] = count
        logging.info("Trend rank %.2f | corroborating_sources=%d | %s", score, count, item.get("title", ""))
    return [item for _, _, item, _ in prepared]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true", help="Fetch feeds without writing to Shopify or state.")
    args = parser.parse_args()

    blog_id = env("SHOPIFY_BLOG_ID")
    if not args.dry_run and not blog_id:
        raise RuntimeError("Missing SHOPIFY_BLOG_ID GitHub variable.")
    feeds = json.loads(FEEDS_FILE.read_text(encoding="utf-8"))
    state = load_state()
    seen = state["items"]
    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(hours=int(env("MAX_AGE_HOURS", "36")))
    max_items = max(1, min(10, int(env("MAX_ARTICLES_PER_RUN", "3"))))
    auto_publish = env("AUTO_PUBLISH", "false").lower() in {
        "1", "true", "yes", "on"
    }
    existing_titles, existing_sources, existing_articles = load_existing_shopify_story_index(blog_id) if not args.dry_run else (set(), set(), [])
    published_today = count_published_news_today(existing_articles, now)
    daily_remaining = max(0, DAILY_NEWS_PUBLISH_LIMIT - published_today)
    if daily_remaining == 0:
        logging.info("Daily hard cap reached: %d/%d verified published News articles for Cairo %s; no further publishing today.", published_today, DAILY_NEWS_PUBLISH_LIMIT, now.astimezone(CAIRO).date())
        return
    max_items = min(max_items, daily_remaining)
    logging.info("Daily News publishing cap: %d/%d already published for Cairo %s; this run may publish at most %d more.", published_today, DAILY_NEWS_PUBLISH_LIMIT, now.astimezone(CAIRO).date(), max_items)
    candidates = []
    candidate_keys = set()
    trend_signals = fetch_google_trends_signals()

    # Fetch the large feed set concurrently. Sequential 12-second network timeouts
    # across 189 discovery feeds could exceed the collector's 12-minute step limit
    # before a single article was evaluated. Per-feed failures remain non-fatal.
    def fetch_feed(config):
        feed_url = config["url"]
        try:
            response = requests.get(
                feed_url,
                headers={"User-Agent": "VALUTED-NEWS-RSS-Bot/1.0", "Accept": "application/rss+xml, application/atom+xml, application/xml, text/xml"},
                timeout=(3, 8),
            )
            response.raise_for_status()
            return feed_url, response.content, None
        except Exception as error:
            return feed_url, None, str(error)

    feed_payloads = {}
    with ThreadPoolExecutor(max_workers=20) as executor:
        futures = [executor.submit(fetch_feed, config) for config in feeds]
        for future in as_completed(futures):
            feed_url, payload, error = future.result()
            feed_payloads[feed_url] = (payload, error)
    logging.info("RSS feed fetch complete: %d/%d feeds returned data", sum(1 for payload, _ in feed_payloads.values() if payload), len(feeds))

    # Resolve a small, fresh sample from each discovery feed concurrently.
    # Resolving every item serially caused the collector to hit its 12-minute
    # ceiling before editorial checks could publish anything.
    discovery_urls = {}
    for config in feeds:
        name, feed_url = config["name"], config["url"]
        if not (("google news" in name.lower()) or config.get("discovery_only")):
            continue
        payload, _ = feed_payloads.get(feed_url, (None, None))
        if not payload:
            continue
        # Sample five fresh headlines per Google News discovery feed (rather than
        # only the first two) so the resolver sees more of each market's current
        # coverage while retaining a hard global request budget.
        for entry in feedparser.parse(payload).entries[:5]:
            title = clean_text(entry.get("title", ""))
            source_url = canonical_url(entry.get("link", ""))
            published = entry_datetime(entry)
            if not title or not source_url or not published or published < cutoff:
                continue
            if normalized_story_title(title) in existing_titles:
                continue
            # Bound resolver work so a very large set of city feeds cannot
            # consume the entire publishing window before editorial checks.
            if source_url not in discovery_urls and len(discovery_urls) >= 600:
                continue
            discovery_urls[source_url] = source_url

    resolved_discovery_urls = {}
    if discovery_urls:
        with ThreadPoolExecutor(max_workers=20) as executor:
            futures = {
                executor.submit(resolve_discovery_source_url, source_url): source_url
                for source_url in discovery_urls
            }
            for future in as_completed(futures):
                source_url = futures[future]
                try:
                    resolved = future.result()
                except Exception:
                    logging.exception("Google News URL resolution failed")
                    resolved = ""
                if resolved:
                    resolved_discovery_urls[source_url] = resolved
        logging.info(
            "Google News URL resolution complete: %d/%d approved direct publisher URLs",
            len(resolved_discovery_urls), len(discovery_urls),
        )

    for config in feeds:
        name, url, category = config["name"], config["url"], config["category"]
        # Google News feeds are discovery-only. Each result must redirect to a direct,
        # approved publisher article before it can enter the editorial pipeline.
        try:
            payload, feed_error = feed_payloads.get(url, (None, "Feed fetch result missing"))
            if payload is None:
                logging.warning("Feed unavailable: %s (%s)", name, feed_error)
                continue
            parsed = feedparser.parse(payload)
            if parsed.bozo and not parsed.entries:
                logging.warning("Feed unavailable: %s (%s)", name, parsed.bozo_exception)
                continue
            # There are 189 Google News discovery feeds, including 150 city desks.
            # Inspect the newest 12 entries per discovery feed to avoid spending the
            # entire scheduled run resolving thousands of stale aggregator redirects.
            # Direct allowlisted publisher feeds retain the wider 40-entry window.
            is_discovery_feed = ("google news" in name.lower()) or bool(config.get("discovery_only"))
            entry_limit = 12 if is_discovery_feed else 40
            for entry in parsed.entries[:entry_limit]:
                # Google News aggregator feeds are discovery signals only, never the
                # attributed source for a published story. Publish only direct URLs from
                # the explicitly approved publisher set below.
                title = clean_text(entry.get("title", ""))
                source_url = canonical_url(entry.get("link", ""))
                if not title or not source_url:
                    continue
                is_discovery = is_discovery_feed
                if is_discovery:
                    resolved_url = resolved_discovery_urls.get(source_url, "")
                    if not resolved_url:
                        logging.info("Discovery result did not resolve to an approved direct publisher; skipping: %s", source_url)
                        continue
                    source_url = resolved_url
                if not is_trusted_publisher_url(source_url):
                    logging.info("Skipping non-approved publisher URL from %s: %s", name, source_url)
                    continue
                source_host = (urlparse(source_url).hostname or "").lower().removeprefix("www.")
                publisher_name = source_host or name
                geo_tags = []
                if config.get("country"):
                    geo_tags.extend([clean_text(config["country"]), clean_text(config["country"]) + " News"])
                if config.get("city"):
                    city_name = clean_text(config["city"])
                    geo_tags.extend([city_name, city_name + " News", "City News"])
                # The state file is the first guard; Shopify itself is the source of truth
                # after manual runs, old failed commits, or previously created draft duplicates.
                if normalized_story_title(title) in existing_titles or source_url in existing_sources:
                    logging.info("Skipping already-existing Shopify story: %s", title)
                    continue
                key = story_key(source_url, title)
                if key in seen or key in candidate_keys:
                    continue
                candidate_keys.add(key)
                published = entry_datetime(entry)
                if not published:
                    logging.info("Skipping story without a verifiable publisher publication timestamp: %s", title)
                    continue
                if published < cutoff:
                    if not args.dry_run:
                        seen[key] = {"status": "skipped_stale", "source": name, "seen_at": now.isoformat()}
                    continue
                description = extract_entry_text(entry)
                category = classify_story_category(title, description, category)
                risk = bool(HIGH_RISK.search(title + " " + description))
                candidates.append({
                    "key": key, "title": title, "url": source_url, "publisher": publisher_name,
                    "category": category, "description": description, "geo_tags": geo_tags,
                    # Aggregator RSS thumbnails often repeat one generic image across unrelated stories.
                    # Resolve publisher metadata in the backfill workflow instead of trusting these thumbnails.
                    "image_url": "" if "google news" in name.lower() else extract_image(entry),
                    "video_html": "", "risk": risk,
                })
        except Exception:
            logging.exception("Feed processing failed: %s", name)

    # Prioritize fresh stories corroborated by independent publishers.
    candidates = rank_trending_news(candidates, now, trend_signals)
    # Keep a wider ranked reserve so strict publisher-source, full-text, risk, image,
    # and playable-video gates do not exhaust a run on the first batch of candidates.
    # The publisher still stops immediately after max_items verified stories; the
    # larger pool only supplies more fallback choices and never relaxes quality gates.
    candidates = candidates[:max_items * 20]
    logging.info("Found %d candidates to quality-check; publication cap=%d; dry_run=%s; auto_publish=%s", len(candidates), max_items, args.dry_run, auto_publish)

    failures = 0
    published_count = 0

    for item in candidates:
        if published_count >= max_items:
            break
        logging.info("Candidate [%s] %s — %s", item["category"], item["title"], item["url"])
        if args.dry_run:
            continue
        try:
            # Resolve all media from the exact cited publisher page. Publisher-page
            # video embeds may be used; search-result videos are never attached.
            media = fetch_article_media(item["url"], item["title"])
            # Only use a featured image verified against the exact cited publisher page.
            # RSS thumbnails are discovery metadata, not sufficient image provenance.
            rss_image = item.get("image_url", "")
            item["image_url"] = media.get("image_url", "")
            if rss_image and not item["image_url"]:
                logging.warning("RSS thumbnail rejected because no matching publisher-declared hero image was verified: %s", item["title"])
            elif item["image_url"]:
                logging.info("Verified publisher-declared featured image: %s", item["title"])
            if len(clean_text(item.get("description", "")).split()) < 120 and len(clean_text(media.get("article_text", "")).split()) >= 120:
                item["description"] = media["article_text"]
                logging.info("Recovered full source-page text for candidate: %s", item["title"])
            item["video_html"] = media.get("video_html", "")
            if item["video_html"] and not video_embed_is_available(item["video_html"]):
                logging.warning("The cited publisher's own video player is unavailable; holding the story: %s", item["title"])
                item["video_html"] = ""
            if not item["video_html"]:
                logging.info("No playable video embedded by the cited publisher was verified; holding the story instead of attaching an unrelated clip: %s", item["title"])
            block_reasons = auto_publish_block_reasons(item, auto_publish)
            if block_reasons:
                # Never create an editorial-review placeholder. Leave blocked items out of
                # processed state so a later scheduled run retries after source/media recovery.
                logging.warning(
                    "Skipped without creating an editorial-review draft; will retry on a later run: %s — %s",
                    item["title"], "; ".join(block_reasons)
                )
                continue
            editorial = make_public_news_brief(
                item["title"], item["publisher"], item["category"],
                item["description"], item["url"], item.get("image_url", ""),
                item.get("video_html", ""), existing_articles, item.get("published")
            )
            seo_title, seo_description_text = build_news_seo(
                editorial["title"], editorial["summary"], item["category"]
            )
            final_text_issues = final_article_integrity_issues(
                editorial["title"], editorial["summary"], editorial["body"],
                seo_title, seo_description_text
            )
            if final_text_issues:
                logging.warning(
                    "Held article back; final article text-integrity check failed: %s — %s",
                    item["title"], "; ".join(final_text_issues)
                )
                # Do not mark blocked stories as processed; a later scheduled run can retry.
                continue
            article = create_shopify_article(
                blog_id, editorial["title"], editorial["summary"], editorial["body"],
                item["url"], item["publisher"], item["category"], True,
                item.get("image_url", ""), geo_tags=item.get("geo_tags", [])
            )
            if not article:
                raise RuntimeError("Shopify returned no article and no userErrors.")
            published_count += 1
            existing_titles.add(normalized_story_title(item["title"]))
            existing_sources.add(canonical_url(item["url"]))
            seen[item["key"]] = {
                "status": "published",
                "shopify_article_id": article.get("id"),
                "title": article.get("title"),
                "source_url": item["url"],
                "publisher": item["publisher"],
                "risk_flag": item["risk"],
                "has_publisher_artwork": bool(item.get("image_url")),
                "has_embedded_video": bool(item.get("video_html")),
                "created_at": now.isoformat(),
            }
            logging.info(
                "Created Shopify published article: %s (image=%s, video=%s)",
                editorial["title"],
                bool(item.get("image_url")),
                bool(item.get("video_html")),
            )
        except Exception:
            failures += 1
            logging.exception("Failed to process candidate: %s", item.get("title", "(untitled)"))

    if not args.dry_run:
        state["items"] = seen
        save_state(state)

    logging.info(
        "Run complete: candidates_checked=%d published=%d failures=%d dry_run=%s",
        len(candidates), published_count, failures, args.dry_run
    )
    if failures:
        raise SystemExit(1)


if __name__ == "__main__":
    main()