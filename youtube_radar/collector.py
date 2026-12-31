#!/usr/bin/env python3
"""YouTube Investment Radar collector.

Fetches latest uploads for configured featured/collection channels (via public
YouTube RSS + channel search HTML fallback, no OAuth login required), optional
YouTube Data API v3 enrichment & topic radar discovery, and optional Gemini AI
summarization / quality filtering. Enforces YouTube API Services 30-day policy
by purging cached video metadata older than `retention_days` (default: 28).
"""

from __future__ import annotations

import argparse
import html
import json
import os
import re
import sys
import threading
import time
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional
from urllib.parse import parse_qs, quote, urlparse

import requests
from requests.adapters import HTTPAdapter
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
REPO_ROOT = BASE_DIR.parent
DATA_DIR = BASE_DIR / "data"
CONFIG_PATH = BASE_DIR / "channels_config.json"
CHANNEL_CACHE_PATH = DATA_DIR / "channel_cache.json"
SHORTS_CACHE_PATH = DATA_DIR / "shorts_cache.json"
FEED_PATH = DATA_DIR / "feed.json"
SAVED_PATH = DATA_DIR / "saved_videos.json"
SAVED_REFRESH_DAYS = 25
SHORT_MAX_DURATION_SEC = 185
SHORTS_CACHE_VERSION = 2

load_dotenv(REPO_ROOT / ".env")

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)
DEFAULT_HEADERS = {
    "User-Agent": USER_AGENT,
    "Accept-Language": "ko-KR,ko;q=0.9,en-US;q=0.8,en;q=0.7",
    "Cookie": "CONSENT=YES+cb.20210328-17-p0.en+FX+417",
}

ATOM_NS = {
    "atom": "http://www.w3.org/2005/Atom",
    "yt": "http://www.youtube.com/xml/schemas/2015",
    "media": "http://search.yahoo.com/mrss/",
}

YOUTUBE_API_BASE = "https://www.googleapis.com/youtube/v3"
GEMINI_MODELS = ["gemini-2.5-flash", "gemini-2.0-flash"]

SESSION = requests.Session()
SESSION.headers.update(DEFAULT_HEADERS)
_HTTP_ADAPTER = HTTPAdapter(pool_connections=20, pool_maxsize=20)
SESSION.mount("https://", _HTTP_ADAPTER)
SESSION.mount("http://", _HTTP_ADAPTER)
_CACHE_LOCK = threading.Lock()

if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def iso_utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso_dt(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError:
        return None


def load_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        print(f"[warn] Failed to read {path.name}: {exc}")
        return default


def save_json_atomic(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    tmp_path.write_text(
        json.dumps(data, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    tmp_path.replace(path)


def extract_json_object_after(text: str, marker: str) -> Optional[dict[str, Any]]:
    idx = text.find(marker)
    if idx == -1:
        return None
    brace_start = text.find("{", idx + len(marker))
    if brace_start == -1:
        return None

    depth = 0
    in_string = False
    escaped = False
    for i in range(brace_start, len(text)):
        ch = text[i]
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
        else:
            if ch == '"':
                in_string = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    snippet = text[brace_start : i + 1]
                    try:
                        return json.loads(snippet)
                    except json.JSONDecodeError:
                        return None
    return None


def extract_yt_initial_data(page_html: str) -> Optional[dict[str, Any]]:
    for marker in (
        "var ytInitialData = ",
        "window[\"ytInitialData\"] = ",
        "ytInitialData = ",
    ):
        obj = extract_json_object_after(page_html, marker)
        if obj:
            return obj
    return None


def extract_yt_initial_player_response(page_html: str) -> Optional[dict[str, Any]]:
    for marker in (
        "var ytInitialPlayerResponse = ",
        "window[\"ytInitialPlayerResponse\"] = ",
        "ytInitialPlayerResponse = ",
    ):
        obj = extract_json_object_after(page_html, marker)
        if obj:
            return obj
    return None


def clean_channel_name(raw: Optional[str]) -> str:
    if not raw:
        return ""
    name = html.unescape(raw).strip()
    name = re.sub(r"\s*-\s*YouTube\s*$", "", name, flags=re.IGNORECASE).strip()
    return name


def parse_video_id_from_url(url: str) -> Optional[str]:
    parsed = urlparse(url)
    host = (parsed.netloc or "").lower()
    if "youtu.be" in host:
        vid = parsed.path.strip("/").split("/")[0]
        return vid or None
    if "/watch" in parsed.path:
        qs = parse_qs(parsed.query)
        vals = qs.get("v")
        if vals:
            return vals[0]
    m = re.search(r"/(?:shorts|live|embed)/([A-Za-z0-9_-]{11})", parsed.path)
    if m:
        return m.group(1)
    return None


def extract_avatar_from_initial_data(data: Optional[dict[str, Any]]) -> str:
    if not data:
        return ""
    # Try header metadata avatar paths
    candidates: list[str] = []

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            if "avatar" in node and isinstance(node["avatar"], dict):
                thumbs = node["avatar"].get("thumbnails")
                if isinstance(thumbs, list) and thumbs:
                    url = thumbs[-1].get("url", "")
                    if url:
                        candidates.append(url)
            if "decoratedAvatarViewModel" in node:
                dav = node["decoratedAvatarViewModel"]
                thumbs = (
                    dav.get("avatar", {})
                    .get("avatarViewModel", {})
                    .get("image", {})
                    .get("sources", [])
                )
                if isinstance(thumbs, list) and thumbs:
                    url = thumbs[-1].get("url", "")
                    if url:
                        candidates.append(url)
            for v in node.values():
                if isinstance(v, (dict, list)):
                    walk(v)
        elif isinstance(node, list):
            for item in node:
                if isinstance(item, (dict, list)):
                    walk(item)

    header = data.get("header")
    if header:
        walk(header)
    if not candidates:
        walk(data.get("metadata", {}))
    for url in candidates:
        if "yt3." in url or "ggpht.com" in url:
            return url
    return candidates[0] if candidates else ""


def resolve_channel(
    entry: dict[str, Any],
    cache: dict[str, dict[str, str]],
    youtube_api_key: str = "",
) -> dict[str, str]:
    """Resolve a YouTube channel or watch URL into {channel_id, channel_name, avatar_url}."""
    url = entry["url"]
    cached = cache.get(url)
    if cached and cached.get("channel_id", "").startswith("UC") and cached.get("channel_name"):
        # If avatar missing and we have no reason to block, keep cached
        return cached

    channel_id = ""
    channel_name = ""
    avatar_url = ""

    # Check direct /channel/UC... URL
    direct_match = re.search(r"/channel/(UC[A-Za-z0-9_-]{22})", url)
    if direct_match:
        channel_id = direct_match.group(1)

    source_video_id = entry.get("source_video_id") or parse_video_id_from_url(url)

    # Strategy 1: If we have a watch URL / source video ID, resolve strictly from videoDetails
    if source_video_id and not channel_id:
        watch_url = f"https://www.youtube.com/watch?v={source_video_id}"
        if youtube_api_key:
            try:
                r = SESSION.get(
                    f"{YOUTUBE_API_BASE}/videos",
                    params={
                        "part": "snippet",
                        "id": source_video_id,
                        "key": youtube_api_key,
                    },
                    timeout=15,
                )
                if r.ok:
                    items = r.json().get("items", [])
                    if items:
                        sn = items[0].get("snippet", {})
                        channel_id = sn.get("channelId", "")
                        channel_name = clean_channel_name(sn.get("channelTitle", ""))
            except Exception as exc:  # noqa: BLE001
                print(f"[warn] YouTube API video resolve failed ({source_video_id}): {exc}")

        if not channel_id:
            try:
                r = SESSION.get(watch_url, timeout=20)
                if r.ok:
                    page_html = r.text
                    # 1a. Parse ytInitialPlayerResponse.videoDetails strictly
                    player = extract_yt_initial_player_response(page_html)
                    if player and isinstance(player.get("videoDetails"), dict):
                        vd = player["videoDetails"]
                        cid = vd.get("channelId", "")
                        if cid.startswith("UC"):
                            channel_id = cid
                            channel_name = clean_channel_name(vd.get("author", ""))
                    # 1b. Strict meta tag itemprop="channelId"
                    if not channel_id:
                        m = re.search(
                            r'<meta[^>]+itemprop="channelId"[^>]+content="(UC[A-Za-z0-9_-]{22})"',
                            page_html,
                        )
                        if not m:
                            m = re.search(
                                r'<meta[^>]+content="(UC[A-Za-z0-9_-]{22})"[^>]+itemprop="channelId"',
                                page_html,
                            )
                        if m:
                            channel_id = m.group(1)
                    # 1c. Fallback regex scoped inside "videoDetails":{...}
                    if not channel_id:
                        vd_match = re.search(
                            r'"videoDetails"\s*:\s*\{[^{}]{0,4000}?"channelId"\s*:\s*"(UC[A-Za-z0-9_-]{22})"',
                            page_html,
                        )
                        if vd_match:
                            channel_id = vd_match.group(1)
                    if not channel_name:
                        m_author = re.search(
                            r'<link[^>]+itemprop="name"[^>]+content="([^"]+)"',
                            page_html,
                        )
                        if m_author:
                            channel_name = clean_channel_name(m_author.group(1))
                    # Extract channel avatar from watch page's videoOwnerRenderer
                    init_data = extract_yt_initial_data(page_html)
                    if init_data and not avatar_url:
                        m_av = re.search(
                            r'"videoOwnerRenderer"\s*:\s*\{.*?"thumbnails"\s*:\s*\[\s*\{[^}]*"url"\s*:\s*"(https://[^"]+)"',
                            page_html,
                            flags=re.DOTALL,
                        )
                        if m_av:
                            avatar_url = m_av.group(1).replace("\\u0026", "&")
            except Exception as exc:  # noqa: BLE001
                print(f"[warn] Watch page resolve failed ({watch_url}): {exc}")

        if not channel_name:
            try:
                oe = SESSION.get(
                    "https://www.youtube.com/oembed",
                    params={"url": watch_url, "format": "json"},
                    timeout=10,
                )
                if oe.ok:
                    channel_name = clean_channel_name(oe.json().get("author_name", ""))
            except Exception:  # noqa: BLE001
                pass

    # Strategy 2: Resolve channel page (@handle or /channel/UC...)
    fetch_url = f"https://www.youtube.com/channel/{channel_id}" if (channel_id and not avatar_url) else url
    if not channel_id or not channel_name or not avatar_url:
        try:
            r = SESSION.get(fetch_url, timeout=20)
            if r.ok:
                page_html = r.text
                if not channel_id:
                    for pat in (
                        r'<link[^>]+rel="canonical"[^>]+href="https://www\.youtube\.com/channel/(UC[A-Za-z0-9_-]{22})"',
                        r'"externalId"\s*:\s*"(UC[A-Za-z0-9_-]{22})"',
                        r'"channelId"\s*:\s*"(UC[A-Za-z0-9_-]{22})"',
                        r'<meta[^>]+itemprop="identifier"[^>]+content="(UC[A-Za-z0-9_-]{22})"',
                    ):
                        m = re.search(pat, page_html)
                        if m:
                            channel_id = m.group(1)
                            break
                if not channel_name:
                    m_title = re.search(
                        r'<meta[^>]+property="og:title"[^>]+content="([^"]+)"',
                        page_html,
                    )
                    if m_title:
                        channel_name = clean_channel_name(m_title.group(1))
                    if not channel_name:
                        m_name = re.search(r'"channelMetadataRenderer"\s*:\s*\{\s*"title"\s*:\s*"([^"]+)"', page_html)
                        if m_name:
                            channel_name = clean_channel_name(m_name.group(1))
                if not avatar_url:
                    m_img = re.search(
                        r'<meta[^>]+property="og:image"[^>]+content="(https://[^"]+)"',
                        page_html,
                    )
                    if m_img:
                        avatar_url = html.unescape(m_img.group(1))
                    if not avatar_url:
                        init_data = extract_yt_initial_data(page_html)
                        avatar_url = extract_avatar_from_initial_data(init_data)
        except Exception as exc:  # noqa: BLE001
            print(f"[warn] Channel page resolve failed ({fetch_url}): {exc}")

    # Strategy 3: YouTube API avatar/name polish if channel_id found
    if channel_id and youtube_api_key and (not channel_name or not avatar_url):
        try:
            r = SESSION.get(
                f"{YOUTUBE_API_BASE}/channels",
                params={"part": "snippet", "id": channel_id, "key": youtube_api_key},
                timeout=15,
            )
            if r.ok:
                items = r.json().get("items", [])
                if items:
                    sn = items[0].get("snippet", {})
                    if not channel_name:
                        channel_name = clean_channel_name(sn.get("title", ""))
                    if not avatar_url:
                        thumbs = sn.get("thumbnails", {})
                        for size in ("medium", "default", "high"):
                            if size in thumbs and thumbs[size].get("url"):
                                avatar_url = thumbs[size]["url"]
                                break
        except Exception:  # noqa: BLE001
            pass

    if not channel_name:
        channel_name = entry.get("label") or url

    info = {
        "channel_id": channel_id,
        "channel_name": channel_name,
        "avatar_url": avatar_url,
        "resolved_at": iso_utc(utc_now()),
    }
    if channel_id:
        cache[url] = info
    return info


def parse_relative_korean_time(text: str) -> Optional[datetime]:
    """Convert YouTube relative time strings like '2일 전', '5시간 전', '3 days ago' into approximate UTC datetime."""
    if not text:
        return None
    now = utc_now()
    t = re.sub(r"\s*\((수정됨|edited)\)\s*$", "", text.strip(), flags=re.IGNORECASE).strip()
    ko_match = re.search(r"(\d+)\s*(초|분|시간|일|주|개월|달|년)\s*전", t)
    if ko_match:
        num = int(ko_match.group(1))
        unit = ko_match.group(2)
        if unit == "초":
            return now - timedelta(seconds=num)
        if unit == "분":
            return now - timedelta(minutes=num)
        if unit == "시간":
            return now - timedelta(hours=num)
        if unit == "일":
            return now - timedelta(days=num)
        if unit == "주":
            return now - timedelta(weeks=num)
        if unit in ("개월", "달"):
            return now - timedelta(days=num * 30)
        if unit == "년":
            return now - timedelta(days=num * 365)

    en_match = re.search(r"(\d+)\s*(second|minute|hour|day|week|month|year)s?\s*ago", t, flags=re.IGNORECASE)
    if en_match:
        num = int(en_match.group(1))
        unit = en_match.group(2).lower()
        deltas = {
            "second": timedelta(seconds=num),
            "minute": timedelta(minutes=num),
            "hour": timedelta(hours=num),
            "day": timedelta(days=num),
            "week": timedelta(weeks=num),
            "month": timedelta(days=num * 30),
            "year": timedelta(days=num * 365),
        }
        return now - deltas[unit]
    return None


def parse_view_count_text(text: str) -> Optional[int]:
    if not text:
        return None
    t = text.replace(",", "").strip()
    m_man = re.search(r"([\d.]+)\s*만", t)
    if m_man:
        return int(float(m_man.group(1)) * 10000)
    m_chun = re.search(r"([\d.]+)\s*천", t)
    if m_chun:
        return int(float(m_chun.group(1)) * 1000)
    m_eok = re.search(r"([\d.]+)\s*억", t)
    if m_eok:
        return int(float(m_eok.group(1)) * 100000000)
    m_k = re.search(r"([\d.]+)\s*([KMB])", t, flags=re.IGNORECASE)
    if m_k:
        mult = {"k": 1000, "m": 1_000_000, "b": 1_000_000_000}[m_k.group(2).lower()]
        return int(float(m_k.group(1)) * mult)
    digits = re.search(r"(\d+)", t)
    if digits:
        return int(digits.group(1))
    return None


def parse_length_text_to_sec(text: str) -> Optional[int]:
    if not text:
        return None
    parts = text.strip().split(":")
    if not all(p.isdigit() for p in parts):
        return None
    nums = [int(p) for p in parts]
    if len(nums) == 2:
        return nums[0] * 60 + nums[1]
    if len(nums) == 3:
        return nums[0] * 3600 + nums[1] * 60 + nums[2]
    return None


def parse_iso_duration_sec(iso_dur: str) -> Optional[int]:
    if not iso_dur:
        return None
    m = re.match(r"^P(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?$", iso_dur)
    if not m:
        return None
    days = int(m.group(1) or 0)
    hours = int(m.group(2) or 0)
    minutes = int(m.group(3) or 0)
    seconds = int(m.group(4) or 0)
    return days * 86400 + hours * 3600 + minutes * 60 + seconds


def get_text_from_yt_obj(obj: Any) -> str:
    if not isinstance(obj, dict):
        return ""
    if "simpleText" in obj:
        return str(obj["simpleText"])
    if "runs" in obj and isinstance(obj["runs"], list):
        return "".join(str(r.get("text", "")) for r in obj["runs"])
    return ""


def fetch_rss_videos(channel_id: str, retries: int = 2) -> list[dict[str, Any]]:
    rss_url = f"https://www.youtube.com/feeds/videos.xml?channel_id={channel_id}"
    root = None
    for attempt in range(retries):
        try:
            r = SESSION.get(rss_url, timeout=15)
            if r.ok:
                root = ET.fromstring(r.content)
                break
            if r.status_code in (429, 500, 502, 503, 504) and attempt < retries - 1:
                time.sleep(1.2)
                continue
            print(f"[warn] RSS HTTP {r.status_code} for {channel_id}, falling back to HTML")
            return []
        except Exception as exc:  # noqa: BLE001
            if attempt < retries - 1:
                time.sleep(1.0)
                continue
            print(f"[warn] RSS parse failed for {channel_id}: {exc}")
            return []

    if root is None:
        return []

    videos: list[dict[str, Any]] = []
    for entry in root.findall("atom:entry", ATOM_NS):
        vid_el = entry.find("yt:videoId", ATOM_NS)
        title_el = entry.find("atom:title", ATOM_NS)
        pub_el = entry.find("atom:published", ATOM_NS)
        if vid_el is None or not vid_el.text:
            continue
        vid = vid_el.text.strip()
        title = (title_el.text or "").strip() if title_el is not None else ""
        published = (pub_el.text or "").strip() if pub_el is not None else ""

        media_group = entry.find("media:group", ATOM_NS)
        description = ""
        views: Optional[int] = None
        thumb_url = f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg"
        if media_group is not None:
            desc_el = media_group.find("media:description", ATOM_NS)
            if desc_el is not None and desc_el.text:
                description = desc_el.text.strip()
            thumb_el = media_group.find("media:thumbnail", ATOM_NS)
            if thumb_el is not None and thumb_el.attrib.get("url"):
                thumb_url = thumb_el.attrib["url"]
            comm_el = media_group.find("media:community", ATOM_NS)
            if comm_el is not None:
                stat_el = comm_el.find("media:statistics", ATOM_NS)
                if stat_el is not None and stat_el.attrib.get("views"):
                    try:
                        views = int(stat_el.attrib["views"])
                    except ValueError:
                        views = None

        videos.append(
            {
                "video_id": vid,
                "title": title,
                "description": description,
                "published_at": published,
                "views": views,
                "duration_sec": None,
                "thumbnail_url": thumb_url,
                "url": f"https://www.youtube.com/watch?v={vid}",
                "channel_id": channel_id,
                "is_members_only": False,
            }
        )
    return videos


def extract_video_renderers(node: Any, out: list[dict[str, Any]]) -> None:
    if isinstance(node, dict):
        vr = node.get("videoRenderer")
        if isinstance(vr, dict) and vr.get("videoId"):
            out.append(vr)
        for v in node.values():
            if isinstance(v, (dict, list)):
                extract_video_renderers(v, out)
    elif isinstance(node, list):
        for item in node:
            if isinstance(item, (dict, list)):
                extract_video_renderers(item, out)


def extract_lockup_view_models(node: Any, out: list[dict[str, Any]]) -> None:
    if isinstance(node, dict):
        lv = node.get("lockupViewModel")
        if isinstance(lv, dict) and lv.get("contentId"):
            out.append(lv)
        for v in node.values():
            if isinstance(v, (dict, list)):
                extract_lockup_view_models(v, out)
    elif isinstance(node, list):
        for item in node:
            if isinstance(item, (dict, list)):
                extract_lockup_view_models(item, out)


def parse_lockup_video(lv: dict[str, Any], channel_id: str) -> Optional[dict[str, Any]]:
    ctype = str(lv.get("contentType") or "")
    if ctype and ctype != "LOCKUP_CONTENT_TYPE_VIDEO":
        return None
    vid = str(lv.get("contentId") or "").strip()
    if not re.match(r"^[A-Za-z0-9_-]{11}$", vid):
        return None

    lm = lv.get("metadata", {}).get("lockupMetadataViewModel", {})
    title = str(lm.get("title", {}).get("content") or "").strip()
    if not title:
        return None

    views: Optional[int] = None
    pub_text = ""
    is_members_only = False
    rows = (
        lm.get("metadata", {})
        .get("contentMetadataViewModel", {})
        .get("metadataRows", [])
    )
    for row in rows:
        for b in row.get("badges", []):
            bvm = b.get("badgeViewModel", {}) if isinstance(b, dict) else {}
            bstyle = str(bvm.get("badgeStyle") or "")
            bicon = str(bvm.get("iconName") or "")
            btxt = str(bvm.get("badgeText") or "").lower()
            if bstyle == "BADGE_MEMBERS_ONLY" or bicon == "SPONSORSHIP_STAR" or "회원 전용" in btxt or "members only" in btxt:
                is_members_only = True
        for part in row.get("metadataParts", []):
            txt = str(part.get("text", {}).get("content") or "").strip()
            acc = str(part.get("accessibilityLabel") or "").strip()
            if "전" in txt or "ago" in txt.lower():
                pub_text = txt
            elif "조회수" in acc or "view" in acc.lower():
                views = parse_view_count_text(acc or txt)
            elif views is None and re.search(r"[\d.]+\s*[만천억KMB]", txt, flags=re.IGNORECASE):
                views = parse_view_count_text(txt)

    pub_dt = parse_relative_korean_time(pub_text)

    thumb_vm = lv.get("contentImage", {}).get("thumbnailViewModel", {})
    sources = thumb_vm.get("image", {}).get("sources", [])
    thumb_url = sources[-1].get("url", "") if sources else f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg"

    duration_sec: Optional[int] = None
    for ov in thumb_vm.get("overlays", []):
        badges = ov.get("thumbnailBottomOverlayViewModel", {}).get("badges", [])
        for b in badges:
            dur_txt = str(b.get("thumbnailBadgeViewModel", {}).get("text") or "").strip()
            parsed_dur = parse_length_text_to_sec(dur_txt)
            if parsed_dur is not None:
                duration_sec = parsed_dur
                break
        if duration_sec is not None:
            break

    return {
        "video_id": vid,
        "title": title,
        "description": "",
        "published_at": iso_utc(pub_dt) if pub_dt else "",
        "published_label": pub_text,
        "views": views,
        "duration_sec": duration_sec,
        "thumbnail_url": thumb_url,
        "url": f"https://www.youtube.com/watch?v={vid}",
        "channel_id": channel_id,
        "is_members_only": is_members_only,
    }


def fetch_channel_tab_videos_html(
    channel_id: str,
    tab: str = "videos",
    max_results: int = 12,
) -> list[dict[str, Any]]:
    """Fallback HTML scraper for a channel's /videos or /shorts tab when RSS returns 503."""
    tab_url = f"https://www.youtube.com/channel/{channel_id}/{tab}"
    results: list[dict[str, Any]] = []
    try:
        r = SESSION.get(tab_url, timeout=20)
        if not r.ok:
            print(f"[warn] Channel /{tab} HTML HTTP {r.status_code} for {channel_id}")
            return []
        init_data = extract_yt_initial_data(r.text)
        if not init_data:
            return []

        seen: set[str] = set()
        renderers: list[dict[str, Any]] = []
        extract_video_renderers(init_data, renderers)
        for vr in renderers:
            vid = vr.get("videoId", "")
            if not vid or vid in seen:
                continue
            seen.add(vid)
            title = get_text_from_yt_obj(vr.get("title")).strip()
            pub_text = get_text_from_yt_obj(vr.get("publishedTimeText"))
            pub_dt = parse_relative_korean_time(pub_text)
            desc = get_text_from_yt_obj(vr.get("descriptionSnippet"))
            view_text = get_text_from_yt_obj(vr.get("viewCountText")) or get_text_from_yt_obj(
                vr.get("shortViewCountText")
            )
            len_text = get_text_from_yt_obj(vr.get("lengthText"))
            thumbs = vr.get("thumbnail", {}).get("thumbnails", [])
            thumb_url = thumbs[-1].get("url") if thumbs else f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg"
            is_members_only = False
            for b in vr.get("badges") or []:
                mbr = b.get("metadataBadgeRenderer", {}) if isinstance(b, dict) else {}
                style = str(mbr.get("style") or "")
                lbl = str(mbr.get("label") or "").lower()
                if style == "BADGE_STYLE_TYPE_MEMBERS_ONLY" or "회원 전용" in lbl or "members only" in lbl:
                    is_members_only = True
                    break
            results.append(
                {
                    "video_id": vid,
                    "title": title,
                    "description": desc.strip(),
                    "published_at": iso_utc(pub_dt) if pub_dt else "",
                    "published_label": pub_text,
                    "views": parse_view_count_text(view_text),
                    "duration_sec": parse_length_text_to_sec(len_text),
                    "thumbnail_url": thumb_url,
                    "url": f"https://www.youtube.com/watch?v={vid}",
                    "channel_id": channel_id,
                    "is_members_only": is_members_only,
                }
            )
            if len(results) >= max_results:
                return results

        # Modern YouTube channel /videos tab uses lockupViewModel
        lockups: list[dict[str, Any]] = []
        extract_lockup_view_models(init_data, lockups)
        for lv in lockups:
            parsed = parse_lockup_video(lv, channel_id)
            if not parsed or parsed["video_id"] in seen:
                continue
            seen.add(parsed["video_id"])
            results.append(parsed)
            if len(results) >= max_results:
                break
    except Exception as exc:  # noqa: BLE001
        print(f"[warn] Channel /{tab} HTML failed ({channel_id}): {exc}")
    return results


def extract_post_renderers(node: Any, out: list[dict[str, Any]]) -> None:
    if isinstance(node, dict):
        pr = node.get("backstagePostRenderer")
        if isinstance(pr, dict) and pr.get("postId"):
            out.append(pr)
        for v in node.values():
            if isinstance(v, (dict, list)):
                extract_post_renderers(v, out)
    elif isinstance(node, list):
        for item in node:
            if isinstance(item, (dict, list)):
                extract_post_renderers(item, out)


def fetch_channel_posts_html(channel_id: str, max_results: int = 5) -> list[dict[str, Any]]:
    """Fetch public community posts from a channel's /posts tab (experimental, 0 API quota)."""
    if not channel_id:
        return []
    posts_url = f"https://www.youtube.com/channel/{channel_id}/posts"
    results: list[dict[str, Any]] = []
    try:
        r = SESSION.get(posts_url, timeout=20)
        if not r.ok:
            print(f"[warn] Channel /posts HTML HTTP {r.status_code} for {channel_id}")
            return []
        init_data = extract_yt_initial_data(r.text)
        if not init_data:
            return []

        renderers: list[dict[str, Any]] = []
        extract_post_renderers(init_data, renderers)
        seen: set[str] = set()
        now_iso = iso_utc(utc_now())

        for p in renderers:
            pid = str(p.get("postId") or "").strip()
            if not pid or pid in seen:
                continue
            seen.add(pid)
            content = get_text_from_yt_obj(p.get("contentText")).strip()
            pub_label = get_text_from_yt_obj(p.get("publishedTimeText")).strip()
            pub_dt = parse_relative_korean_time(pub_label)
            likes_label = get_text_from_yt_obj(p.get("voteCount")).strip()
            is_members = p.get("sponsorsOnlyBadge") is not None

            images: list[str] = []
            poll_choices: list[str] = []
            attached_video_id = ""
            attached_video_title = ""

            att = p.get("backstageAttachment") or {}
            if isinstance(att, dict):
                img_ren = att.get("backstageImageRenderer")
                if isinstance(img_ren, dict):
                    thumbs = img_ren.get("image", {}).get("thumbnails", [])
                    if thumbs and thumbs[-1].get("url"):
                        images.append(str(thumbs[-1]["url"]))
                multi_ren = att.get("postMultiImageRenderer")
                if isinstance(multi_ren, dict):
                    for im in (multi_ren.get("images") or [])[:4]:
                        bir = im.get("backstageImageRenderer", {}) if isinstance(im, dict) else {}
                        thumbs = bir.get("image", {}).get("thumbnails", [])
                        if thumbs and thumbs[-1].get("url"):
                            images.append(str(thumbs[-1]["url"]))
                poll_ren = att.get("pollRenderer")
                if isinstance(poll_ren, dict):
                    for ch in (poll_ren.get("choices") or [])[:6]:
                        txt = get_text_from_yt_obj(ch.get("text")).strip()
                        if txt:
                            poll_choices.append(txt)
                vid_ren = att.get("videoRenderer")
                if isinstance(vid_ren, dict) and vid_ren.get("videoId"):
                    attached_video_id = str(vid_ren["videoId"])
                    attached_video_title = get_text_from_yt_obj(vid_ren.get("title")).strip()

            results.append(
                {
                    "post_id": pid,
                    "content": content,
                    "published_label": pub_label,
                    "published_at": iso_utc(pub_dt) if pub_dt else "",
                    "likes_label": likes_label,
                    "is_members_only": is_members,
                    "url": f"https://www.youtube.com/post/{pid}" if pid else posts_url,
                    "images": images[:4],
                    "poll_choices": poll_choices,
                    "attached_video_id": attached_video_id,
                    "attached_video_title": attached_video_title,
                    "fetched_at": now_iso,
                }
            )
            if len(results) >= max_results:
                break
    except Exception as exc:  # noqa: BLE001
        print(f"[warn] Channel /posts HTML failed ({channel_id}): {exc}")
    return results


def fetch_channel_search_videos(
    channel_id: str,
    query: str,
    youtube_api_key: str = "",
    max_results: int = 12,
) -> list[dict[str, Any]]:
    """Search inside a specific channel (used for filtered shows like [홍장원의 불앤베어])."""
    results: list[dict[str, Any]] = []

    if youtube_api_key:
        try:
            r = SESSION.get(
                f"{YOUTUBE_API_BASE}/search",
                params={
                    "part": "snippet",
                    "channelId": channel_id,
                    "q": query,
                    "type": "video",
                    "order": "date",
                    "maxResults": min(max_results, 25),
                    "key": youtube_api_key,
                },
                timeout=15,
            )
            if r.ok:
                for item in r.json().get("items", []):
                    vid = item.get("id", {}).get("videoId")
                    if not vid:
                        continue
                    sn = item.get("snippet", {})
                    thumbs = sn.get("thumbnails", {})
                    thumb_url = (
                        thumbs.get("high", {}).get("url")
                        or thumbs.get("medium", {}).get("url")
                        or f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg"
                    )
                    results.append(
                        {
                            "video_id": vid,
                            "title": html.unescape(sn.get("title", "")).strip(),
                            "description": html.unescape(sn.get("description", "")).strip(),
                            "published_at": sn.get("publishedAt", ""),
                            "views": None,
                            "duration_sec": None,
                            "thumbnail_url": thumb_url,
                            "url": f"https://www.youtube.com/watch?v={vid}",
                            "channel_id": channel_id,
                        }
                    )
                if results:
                    return results
        except Exception as exc:  # noqa: BLE001
            print(f"[warn] YouTube API channel search failed ({channel_id}): {exc}")

    # Public HTML fallback: channel search page
    search_url = f"https://www.youtube.com/channel/{channel_id}/search?query={quote(query)}"
    try:
        r = SESSION.get(search_url, timeout=20)
        if not r.ok:
            print(f"[warn] Channel search HTML HTTP {r.status_code} for {channel_id}")
            return []
        init_data = extract_yt_initial_data(r.text)
        if not init_data:
            return []
        renderers: list[dict[str, Any]] = []
        extract_video_renderers(init_data, renderers)
        seen: set[str] = set()
        for vr in renderers:
            vid = vr.get("videoId", "")
            if not vid or vid in seen:
                continue
            seen.add(vid)
            title = get_text_from_yt_obj(vr.get("title")).strip()
            pub_text = get_text_from_yt_obj(vr.get("publishedTimeText"))
            pub_dt = parse_relative_korean_time(pub_text)
            desc = get_text_from_yt_obj(vr.get("descriptionSnippet"))
            if not desc:
                snippets = vr.get("detailedMetadataSnippets") or []
                if snippets and isinstance(snippets[0], dict):
                    desc = get_text_from_yt_obj(snippets[0].get("snippetText"))
            view_text = get_text_from_yt_obj(vr.get("viewCountText")) or get_text_from_yt_obj(
                vr.get("shortViewCountText")
            )
            len_text = get_text_from_yt_obj(vr.get("lengthText"))
            thumbs = vr.get("thumbnail", {}).get("thumbnails", [])
            thumb_url = thumbs[-1].get("url") if thumbs else f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg"
            is_members_only = False
            for b in vr.get("badges") or []:
                mbr = b.get("metadataBadgeRenderer", {}) if isinstance(b, dict) else {}
                style = str(mbr.get("style") or "")
                lbl = str(mbr.get("label") or "").lower()
                if style == "BADGE_STYLE_TYPE_MEMBERS_ONLY" or "회원 전용" in lbl or "members only" in lbl:
                    is_members_only = True
                    break
            results.append(
                {
                    "video_id": vid,
                    "title": title,
                    "description": desc.strip(),
                    "published_at": iso_utc(pub_dt) if pub_dt else "",
                    "published_label": pub_text,
                    "views": parse_view_count_text(view_text),
                    "duration_sec": parse_length_text_to_sec(len_text),
                    "thumbnail_url": thumb_url,
                    "url": f"https://www.youtube.com/watch?v={vid}",
                    "channel_id": channel_id,
                    "is_members_only": is_members_only,
                }
            )
            if len(results) >= max_results:
                break
    except Exception as exc:  # noqa: BLE001
        print(f"[warn] Channel search HTML failed ({channel_id}): {exc}")
    return results


def is_live_video(video: dict[str, Any]) -> bool:
    if video.get("is_live") is True:
        return True
    dur = video.get("duration_sec")
    if dur is not None and dur == 0:
        return True
    return False


def enrich_videos_with_youtube_api(videos: list[dict[str, Any]], youtube_api_key: str) -> None:
    if not youtube_api_key or not videos:
        return
    by_id: dict[str, list[dict[str, Any]]] = {}
    for v in videos:
        vid = v.get("video_id")
        if vid:
            by_id.setdefault(vid, []).append(v)

    all_ids = list(by_id.keys())
    for i in range(0, len(all_ids), 50):
        batch = all_ids[i : i + 50]
        try:
            r = SESSION.get(
                f"{YOUTUBE_API_BASE}/videos",
                params={
                    "part": "contentDetails,statistics,snippet,liveStreamingDetails",
                    "id": ",".join(batch),
                    "key": youtube_api_key,
                },
                timeout=20,
            )
            if not r.ok:
                print(f"[warn] videos.list HTTP {r.status_code}")
                continue
            for item in r.json().get("items", []):
                vid = item.get("id")
                if not vid or vid not in by_id:
                    continue
                cd = item.get("contentDetails", {})
                st = item.get("statistics", {})
                sn = item.get("snippet", {})
                dur = parse_iso_duration_sec(cd.get("duration", ""))
                lbc = str(sn.get("liveBroadcastContent") or "").lower()
                is_live = ("liveStreamingDetails" in item) or (lbc in ("live", "upcoming")) or (dur == 0)
                vc = int(st["viewCount"]) if "viewCount" in st and str(st["viewCount"]).isdigit() else None
                pub = sn.get("publishedAt")
                desc = sn.get("description")
                title = sn.get("title")
                thumbs = sn.get("thumbnails", {})
                hq_thumb = (
                    thumbs.get("maxres", {}).get("url")
                    or thumbs.get("standard", {}).get("url")
                    or thumbs.get("high", {}).get("url")
                    or thumbs.get("medium", {}).get("url")
                )
                for target in by_id[vid]:
                    if dur is not None:
                        target["duration_sec"] = dur
                    target["is_live"] = is_live
                    if vc is not None:
                        target["views"] = vc
                    if pub:
                        target["published_at"] = pub
                    if desc:
                        target["description"] = desc
                    if title:
                        target["title"] = title
                    if hq_thumb:
                        target["thumbnail_url"] = hq_thumb
                    if not target.get("channel_name") and sn.get("channelTitle"):
                        target["channel_name"] = clean_channel_name(sn.get("channelTitle"))
                    if not target.get("channel_id") and sn.get("channelId"):
                        target["channel_id"] = sn.get("channelId")
        except Exception as exc:  # noqa: BLE001
            print(f"[warn] videos.list batch failed: {exc}")


def load_shorts_cache() -> dict[str, bool]:
    raw = load_json(SHORTS_CACHE_PATH, {})
    if isinstance(raw, dict) and raw.get("_version") == SHORTS_CACHE_VERSION and isinstance(raw.get("items"), dict):
        return {str(k): bool(v) for k, v in raw["items"].items()}
    # Reset stale v1 cache (created when cutoff was 65s instead of 185s)
    print("[info] Shorts cache version upgraded; re-evaluating Shorts via /shorts HEAD.")
    return {}


def save_shorts_cache(cache: dict[str, bool]) -> None:
    save_json_atomic(SHORTS_CACHE_PATH, {"_version": SHORTS_CACHE_VERSION, "items": cache})


def detect_is_short(video: dict[str, Any], shorts_cache: dict[str, bool]) -> bool:
    vid = video.get("video_id", "")
    if not vid:
        return False
    if vid in shorts_cache:
        return bool(shorts_cache[vid])

    text = f"{video.get('title', '')} {video.get('description', '')}".lower()
    if "#shorts" in text or "#쇼츠" in text:
        shorts_cache[vid] = True
        return True

    dur = video.get("duration_sec")
    if dur is not None and dur > SHORT_MAX_DURATION_SEC:
        shorts_cache[vid] = False
        return False

    # Confirm via HEAD request to /shorts/{vid} (200 = Short, 303 redirect = regular video / live stream)
    is_short = False
    try:
        r = SESSION.head(
            f"https://www.youtube.com/shorts/{vid}",
            allow_redirects=False,
            timeout=8,
        )
        if r.status_code == 200:
            is_short = True
        elif r.status_code in (301, 302, 303, 307, 308):
            is_short = False
        elif dur is not None and 0 < dur <= 60:
            is_short = True
    except Exception:  # noqa: BLE001
        if dur is not None and 0 < dur <= 60:
            is_short = True

    shorts_cache[vid] = is_short
    return is_short


def clean_description_lines(text: str) -> list[str]:
    if not text:
        return []
    skip_patterns = (
        "구독",
        "좋아요",
        "알림",
        "멤버십",
        "후원",
        "비즈니스",
        "문의",
        "협업",
        "이메일",
        "텔레그램",
        "카카오",
        "인스타",
        "카페",
        "블로그",
        "네이버",
        "링크",
        "저작권",
        "무단",
        "책임은",
        "투자의 책임",
        "본 영상은",
        "출연",
        "진행",
        "앵커",
        "제작",
        "촬영",
        "편집",
        "타임스탬프",
    )
    lines: list[str] = []
    for raw_line in text.splitlines():
        line = html.unescape(raw_line).strip()
        if not line:
            continue
        # Strip URLs & hashtags
        line = re.sub(r"https?://\S+", "", line).strip()
        line = re.sub(r"#\S+", "", line).strip()
        # Strip leading timestamp markers like 00:00 or 12:34
        line = re.sub(r"^\d{1,2}:\d{2}(?::\d{2})?\s*[-–·]?\s*", "", line).strip()
        if len(line) < 10:
            continue
        if any(p in line for p in skip_patterns):
            continue
        # Remove bracket-only promo headers
        if re.match(r"^[\[\(【<].*[\]\)】>]$", line) and len(line) < 20:
            continue
        # Deduplicate
        if line not in lines:
            lines.append(line)
    return lines


def extract_tickers_heuristic(text: str) -> list[str]:
    known = [
        "NVDA", "TSLA", "AAPL", "MSFT", "AMZN", "GOOGL", "META", "AMD", "AVGO",
        "TSM", "ASML", "PLTR", "SMCI", "ARM", "INTC", "MU", "SOXL", "SOXX",
        "QQQ", "QQQM", "SPY", "VOO", "SCHD", "JEPQ", "JEPI", "TLT", "BTC",
    ]
    found: list[str] = []
    upper = text.upper()
    for sym in known:
        if re.search(rf"\b{sym}\b", upper) and sym not in found:
            found.append(sym)
    kr_map = {
        "엔비디아": "NVDA",
        "테슬라": "TSLA",
        "애플": "AAPL",
        "마이크로소프트": "MSFT",
        "아마존": "AMZN",
        "알파벳": "GOOGL",
        "구글": "GOOGL",
        "메타": "META",
        "브로드컴": "AVGO",
        "팔란티어": "PLTR",
        "삼성전자": "삼성전자",
        "하이닉스": "SK하이닉스",
        "나스닥": "NASDAQ",
        "에스앤피": "S&P500",
        "S&P500": "S&P500",
        "연준": "FED",
    }
    for kw, ticker in kr_map.items():
        if kw in text and ticker not in found:
            found.append(ticker)
    return found[:4]


def build_fallback_summary(video: dict[str, Any]) -> dict[str, Any]:
    title = (video.get("title") or "").strip()
    # Clean brackets/pipe clutter for the quote headline while keeping readable context
    clean_title = re.sub(r"\s*\|\s*[^|]+$", "", title).strip() or title
    desc_lines = clean_description_lines(video.get("description") or "")

    headline_quote = clean_title
    context_note = ""
    key_points: list[str] = []

    if desc_lines:
        context_note = desc_lines[0][:110]
        if len(desc_lines[0]) > 110:
            context_note = context_note.rstrip() + "…"
        key_points = [ln[:120] + ("…" if len(ln) > 120 else "") for ln in desc_lines[:3]]
    else:
        context_note = "AI API 키(GEMINI_API_KEY) 설정 시 자막·영상 기반 핵심 3줄 요약이 자동 생성됩니다."

    combined_text = f"{title} {video.get('description', '')}"
    tickers = extract_tickers_heuristic(combined_text)

    return {
        "headline_quote": headline_quote,
        "context_note": context_note,
        "key_points": key_points,
        "tickers": tickers,
        "sentiment": "neutral",
        "summary_source": "fallback",
    }


def strip_json_fence(raw: str) -> str:
    text = raw.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    return text.strip()


def call_gemini_json(
    api_key: str,
    parts: list[dict[str, Any]],
    temperature: float = 0.2,
    timeout: int = 45,
) -> Optional[Any]:
    payload = {
        "contents": [{"role": "user", "parts": parts}],
        "generationConfig": {
            "temperature": temperature,
            "responseMimeType": "application/json",
        },
    }
    for model in GEMINI_MODELS:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"
        try:
            r = requests.post(url, json=payload, timeout=timeout)
            if not r.ok:
                print(f"[warn] Gemini {model} HTTP {r.status_code}: {r.text[:180]}")
                continue
            data = r.json()
            candidates = data.get("candidates") or []
            if not candidates:
                continue
            out_parts = candidates[0].get("content", {}).get("parts") or []
            if not out_parts:
                continue
            text = out_parts[0].get("text", "")
            return json.loads(strip_json_fence(text))
        except Exception as exc:  # noqa: BLE001
            print(f"[warn] Gemini {model} error: {exc}")
            continue
    return None


def try_fetch_transcript_in_memory(video_id: str) -> Optional[str]:
    """Optional in-memory transcript fetch (never persisted to disk)."""
    try:
        from youtube_transcript_api import YouTubeTranscriptApi  # type: ignore

        api = YouTubeTranscriptApi()
        if hasattr(api, "fetch"):
            fetched = api.fetch(video_id, languages=["ko", "en"])
            chunks = [getattr(item, "text", "") for item in fetched]
        else:
            fetched = YouTubeTranscriptApi.get_transcript(video_id, languages=["ko", "en"])
            chunks = [item.get("text", "") for item in fetched]
        text = " ".join(c.strip() for c in chunks if c.strip())
        if len(text) > 120:
            return text[:18000]
    except Exception:  # noqa: BLE001
        return None
    return None


def summarize_video(
    video: dict[str, Any],
    gemini_api_key: str,
    allow_ai: bool = True,
) -> dict[str, Any]:
    if not allow_ai or not gemini_api_key:
        return build_fallback_summary(video)

    vid = video["video_id"]
    title = video.get("title", "")
    channel_name = video.get("channel_name", "")
    desc = (video.get("description") or "")[:3000]

    prompt = f"""당신은 냉철하고 객관적인 금융·투자 브리핑 에디터입니다.
아래 유튜브 영상의 핵심 발언과 투자 시사점을 한국어 JSON으로 간결히 요약하세요.
과장·아첨·광고성 멘트는 제거하고 팩트·수치·핵심 논리만 남기세요.

채널: {channel_name}
제목: {title}
설명: {desc}

반드시 아래 JSON 스키마로만 응답하세요:
{{
  "headline_quote": "영상의 핵심 결론이나 대표 발언 1문장 (40~85자, 따옴표 없이)",
  "context_note": "영상의 배경이나 다루는 핵심 맥락 1줄 (25~65자)",
  "key_points": ["핵심 포인트 1", "핵심 포인트 2", "핵심 포인트 3"],
  "tickers": ["NVDA", "NASDAQ"],
  "sentiment": "bullish | bearish | neutral | mixed"
}}"""

    # Priority (a): optional in-memory transcript
    transcript = try_fetch_transcript_in_memory(vid)
    result = None
    if transcript:
        result = call_gemini_json(
            gemini_api_key,
            [{"text": prompt + f"\n\n자막(일부):\n{transcript}"}],
        )

    # Priority (b): native YouTube URL analysis via file_data
    if not result:
        result = call_gemini_json(
            gemini_api_key,
            [
                {"file_data": {"file_uri": f"https://www.youtube.com/watch?v={vid}"}},
                {"text": prompt},
            ],
            timeout=60,
        )

    # Priority (c): title + description fallback
    if not result:
        result = call_gemini_json(gemini_api_key, [{"text": prompt}])

    if isinstance(result, dict) and result.get("headline_quote"):
        kp = result.get("key_points")
        if not isinstance(kp, list):
            kp = []
        tk = result.get("tickers")
        if not isinstance(tk, list):
            tk = []
        sentiment = str(result.get("sentiment") or "neutral").lower()
        if sentiment not in {"bullish", "bearish", "neutral", "mixed"}:
            sentiment = "neutral"
        return {
            "headline_quote": str(result["headline_quote"]).strip().strip('“”"'),
            "context_note": str(result.get("context_note") or "").strip(),
            "key_points": [str(x).strip() for x in kp[:3] if str(x).strip()],
            "tickers": [str(x).strip() for x in tk[:4] if str(x).strip()],
            "sentiment": sentiment,
            "summary_source": "gemini",
        }

    return build_fallback_summary(video)


def collect_radar_videos(
    config: dict[str, Any],
    excluded_channel_ids: set[str],
    youtube_api_key: str,
    gemini_api_key: str,
    allow_ai: bool,
    existing_by_id: dict[str, dict[str, Any]],
    shorts_cache: Optional[dict[str, bool]] = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
    radar_cfg = config.get("radar_config", {})
    stats: dict[str, Any] = {
        "status": "ok",
        "candidates_found": 0,
        "after_view_filter": 0,
        "ai_passed": 0,
        "ai_rejected": 0,
        "shorts_found": 0,
        "reject_reasons": [],
        "keywords": radar_cfg.get("keywords", []),
        "min_views": radar_cfg.get("min_views", 10000),
        "min_views_24h": radar_cfg.get("min_views_24h", 5000),
        "lookback_hours": radar_cfg.get("lookback_hours", 72),
        "ai_filter_active": bool(gemini_api_key and allow_ai),
    }

    if not youtube_api_key:
        stats["status"] = "missing_youtube_api"
        return [], [], stats

    lookback_hours = int(radar_cfg.get("lookback_hours", 72))
    published_after = iso_utc(utc_now() - timedelta(hours=lookback_hours))
    keywords: list[str] = radar_cfg.get("keywords", [])
    min_views = int(radar_cfg.get("min_views", 10000))
    min_views_24h = int(radar_cfg.get("min_views_24h", 5000))
    min_duration_sec = int(radar_cfg.get("min_duration_sec", 90))
    max_results = int(radar_cfg.get("max_results", 12))
    exclude_patterns = [p.lower() for p in radar_cfg.get("exclude_title_patterns", [])]

    candidates_by_id: dict[str, dict[str, Any]] = {}

    def _run_search(query: str, is_short_query: bool = False) -> tuple[str, list[dict[str, Any]]]:
        params: dict[str, Any] = {
            "part": "snippet",
            "q": query,
            "type": "video",
            "order": "viewCount",
            "publishedAfter": published_after,
            "relevanceLanguage": "ko",
            "regionCode": "KR",
            "maxResults": 30 if is_short_query else 15,
            "key": youtube_api_key,
        }
        if is_short_query:
            params["videoDuration"] = "short"
        try:
            r = SESSION.get(f"{YOUTUBE_API_BASE}/search", params=params, timeout=15)
            if not r.ok:
                tag = "Shorts search" if is_short_query else f"search '{query}'"
                print(f"[warn] Radar {tag} HTTP {r.status_code}")
                return ("쇼츠" if is_short_query else query, [])
            return ("쇼츠" if is_short_query else query, r.json().get("items", []))
        except Exception as exc:  # noqa: BLE001
            tag = "Shorts search" if is_short_query else f"search for '{query}'"
            print(f"[warn] Radar {tag} failed: {exc}")
            return ("쇼츠" if is_short_query else query, [])

    search_jobs: list[tuple[str, bool]] = [(kw, False) for kw in keywords] + [("미국 주식 증시", True)]
    with ThreadPoolExecutor(max_workers=min(7, max(1, len(search_jobs)))) as pool:
        search_results = list(pool.map(lambda job: _run_search(job[0], job[1]), search_jobs))

    for label, items in search_results:
        for item in items:
            vid = item.get("id", {}).get("videoId")
            sn = item.get("snippet", {})
            cid = sn.get("channelId", "")
            if not vid or cid in excluded_channel_ids:
                continue
            if vid in candidates_by_id:
                continue
            thumbs = sn.get("thumbnails", {})
            thumb_url = (
                thumbs.get("high", {}).get("url")
                or thumbs.get("medium", {}).get("url")
                or f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg"
            )
            candidates_by_id[vid] = {
                "video_id": vid,
                "title": html.unescape(sn.get("title", "")).strip(),
                "description": html.unescape(sn.get("description", "")).strip(),
                "published_at": sn.get("publishedAt", ""),
                "channel_id": cid,
                "channel_name": clean_channel_name(sn.get("channelTitle", "")),
                "thumbnail_url": thumb_url,
                "url": f"https://www.youtube.com/watch?v={vid}",
                "views": None,
                "duration_sec": None,
                "matched_keyword": label,
                "fetched_at": iso_utc(utc_now()),
            }

    candidates = list(candidates_by_id.values())
    stats["candidates_found"] = len(candidates)
    if not candidates:
        return [], [], stats

    enrich_videos_with_youtube_api(candidates, youtube_api_key)

    # Stage 1: View count, duration, Shorts, and spam-title pattern filter
    now = utc_now()
    stage1_survivors: list[dict[str, Any]] = []
    short_survivors: list[dict[str, Any]] = []
    stage1_rejected_reasons: list[str] = []
    radar_shorts_cache = shorts_cache if shorts_cache is not None else {}

    # Pre-resolve uncached /shorts HEAD checks in parallel
    to_check_shorts: list[dict[str, Any]] = []
    for v in candidates:
        title_lower = (v.get("title") or "").lower()
        if any(pat in title_lower for pat in exclude_patterns) or is_live_video(v):
            continue
        dur = v.get("duration_sec")
        if (dur is None or dur <= SHORT_MAX_DURATION_SEC) and v["video_id"] not in radar_shorts_cache:
            to_check_shorts.append(v)

    if to_check_shorts:
        def _probe_short(cand: dict[str, Any]) -> None:
            local_res = detect_is_short(cand, dict(radar_shorts_cache))
            with _CACHE_LOCK:
                radar_shorts_cache[cand["video_id"]] = local_res

        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(_probe_short, to_check_shorts))
    for v in candidates:
        title_lower = (v.get("title") or "").lower()
        if any(pat in title_lower for pat in exclude_patterns):
            stage1_rejected_reasons.append(f"스팸 키워드 차단: {v.get('title', '')[:28]}")
            continue
        if is_live_video(v):
            continue
        dur = v.get("duration_sec")
        views = v.get("views") or 0
        is_short = (dur is None or dur <= SHORT_MAX_DURATION_SEC) and detect_is_short(v, radar_shorts_cache)
        if is_short:
            if views >= min_views_24h:
                short_survivors.append(v)
            continue
        if dur is not None and dur < min_duration_sec:
            continue
        pub_dt = parse_iso_dt(v.get("published_at"))
        age_hours = (now - pub_dt).total_seconds() / 3600 if pub_dt else 48
        threshold = min_views_24h if age_hours <= 24 else min_views
        if views < threshold:
            continue
        stage1_survivors.append(v)

    short_survivors.sort(key=lambda x: x.get("views") or 0, reverse=True)
    passed_shorts: list[dict[str, Any]] = []
    for sv in short_survivors[:max_results]:
        sv.update(build_fallback_summary(sv))
        sv["channel_label"] = sv.get("channel_name", "")
        sv["badge"] = "쇼츠"
        sv["accent"] = "red"
        sv["ai_verified"] = False
        sv["is_short"] = True
        sv["is_live"] = False
        sv["section"] = "radar_shorts"
        passed_shorts.append(sv)
    stats["shorts_found"] = len(passed_shorts)

    stage1_survivors.sort(key=lambda x: x.get("views") or 0, reverse=True)
    stage1_pool = stage1_survivors[:24]
    stats["after_view_filter"] = len(stage1_survivors)

    # Stage 2: Batched Gemini AI quality filter
    passed_videos: list[dict[str, Any]] = []
    reject_reasons: list[str] = list(stage1_rejected_reasons)
    if not stage1_pool:
        stats["reject_reasons"] = stage1_rejected_reasons[:8]
        return [], passed_shorts[:max_results], stats
    if gemini_api_key and allow_ai:
        compact_items = [
            {
                "video_id": v["video_id"],
                "channel": v.get("channel_name", ""),
                "title": v.get("title", ""),
                "views": v.get("views", 0),
                "duration_sec": v.get("duration_sec", 0),
                "description": (v.get("description") or "")[:450],
            }
            for v in stage1_pool
        ]
        filter_prompt = f"""당신은 개인 투자자를 위한 엄격한 콘텐츠 품질 필터 AI입니다.
아래 유튜브 영상 후보를 평가하여 투자 인사이트 가치가 있는 영상만 통과(pass=true)시키세요.

[반드시 탈락(pass=false)시킬 유형]
1. 리딩방·무료방·VIP방·유료방 가입 유도
2. 자극적 어그로·클릭베이트 (예: "내일 무조건 폭등", "이것만 사면 부자", 공포 조장)
3. 단순 속보·뉴스 헤드라인 복붙 낭독 (독자적 분석·해석 없음)
4. 미국 증시·매크로·반도체·AI·ETF·투자 전략과 무관한 영상

후보 목록(JSON):
{json.dumps(compact_items, ensure_ascii=False)}

반드시 각 video_id에 대한 JSON 배열로만 응답하세요:
[
  {{
    "video_id": "...",
    "pass": true,
    "reject_reason": "탈락 시 사유 (통과 시 빈 문자열)",
    "quality_score": 85,
    "topic_tag": "미국증시 | 반도체·AI | 매크로·금리 | ETF·배당 | 글로벌경제",
    "headline_quote": "핵심 내용 1문장 (40~80자)",
    "context_note": "핵심 맥락 1줄 (25~60자)",
    "key_points": ["포인트 1", "포인트 2", "포인트 3"],
    "tickers": ["NVDA"],
    "sentiment": "bullish | bearish | neutral | mixed"
  }}
]"""
        ai_results = call_gemini_json(gemini_api_key, [{"text": filter_prompt}], timeout=60)
        if isinstance(ai_results, list):
            eval_map = {str(item.get("video_id")): item for item in ai_results if isinstance(item, dict)}
            for v in stage1_pool:
                ev = eval_map.get(v["video_id"])
                if not ev:
                    continue
                if ev.get("pass") is True:
                    v["quality_score"] = int(ev.get("quality_score") or 70)
                    v["badge"] = str(ev.get("topic_tag") or "투자레이더")
                    v["accent"] = "emerald"
                    v["headline_quote"] = str(ev.get("headline_quote") or v["title"]).strip().strip('“”"')
                    v["context_note"] = str(ev.get("context_note") or "").strip()
                    v["key_points"] = [str(x).strip() for x in (ev.get("key_points") or [])[:3] if str(x).strip()]
                    v["tickers"] = [str(x).strip() for x in (ev.get("tickers") or [])[:4] if str(x).strip()]
                    v["sentiment"] = str(ev.get("sentiment") or "neutral").lower()
                    v["summary_source"] = "gemini"
                    v["ai_verified"] = True
                    v["is_short"] = False
                    v["section"] = "radar"
                    passed_videos.append(v)
                else:
                    reason = str(ev.get("reject_reason") or "품질 기준 미달").strip()
                    reject_reasons.append(f"{v.get('title', '')[:24]}… — {reason}")
            passed_videos.sort(key=lambda x: (x.get("quality_score", 0), x.get("views", 0)), reverse=True)
            stats["ai_passed"] = len(passed_videos)
            stats["ai_rejected"] = max(0, len(stage1_pool) - len(passed_videos))
        else:
            # Gemini call failed; fall back to stage-1 results labeled as unverified
            stats["status"] = "partial_no_ai"
            for v in stage1_pool[:max_results]:
                prev = existing_by_id.get(v["video_id"], {})
                summary = (
                    {
                        "headline_quote": prev.get("headline_quote", ""),
                        "context_note": prev.get("context_note", ""),
                        "key_points": prev.get("key_points", []),
                        "tickers": prev.get("tickers", []),
                        "sentiment": prev.get("sentiment", "neutral"),
                        "summary_source": "gemini",
                    }
                    if prev.get("summary_source") == "gemini"
                    else build_fallback_summary(v)
                )
                v.update(summary)
                v["badge"] = v.get("matched_keyword", "투자레이더").split()[0]
                v["accent"] = "emerald"
                v["ai_verified"] = prev.get("summary_source") == "gemini"
                v["is_short"] = False
                v["section"] = "radar"
                passed_videos.append(v)
            stats["ai_passed"] = len(passed_videos)
    else:
        # No GEMINI_API_KEY configured — pass stage-1 keyword/view/spam survivors with clear flag
        stats["status"] = "missing_gemini_api"
        for v in stage1_pool[:max_results]:
            summary = build_fallback_summary(v)
            v.update(summary)
            v["badge"] = v.get("matched_keyword", "투자레이더").split()[0]
            v["accent"] = "slate"
            v["ai_verified"] = False
            v["is_short"] = False
            v["section"] = "radar"
            passed_videos.append(v)
        stats["ai_passed"] = len(passed_videos)

    stats["reject_reasons"] = reject_reasons[:10]
    return passed_videos[:max_results], passed_shorts[:max_results], stats


def filter_expired_videos(items: list[dict[str, Any]], retention_days: int) -> list[dict[str, Any]]:
    cutoff = utc_now() - timedelta(days=retention_days)
    kept: list[dict[str, Any]] = []
    for item in items:
        fetched = parse_iso_dt(item.get("fetched_at"))
        if fetched and fetched < cutoff:
            continue
        kept.append(item)
    return kept


def sort_by_published_desc(videos: list[dict[str, Any]]) -> list[dict[str, Any]]:
    def key_fn(v: dict[str, Any]) -> tuple[int, str]:
        dt = parse_iso_dt(v.get("published_at"))
        if dt:
            return (1, iso_utc(dt))
        return (0, "")

    return sorted(videos, key=key_fn, reverse=True)


def refresh_saved_videos(
    youtube_api_key: str = "",
    force: bool = False,
    fresh_by_id: Optional[dict[str, dict[str, Any]]] = None,
) -> dict[str, Any]:
    """Refresh metadata for saved videos on a 25-day cycle to comply with YouTube's 30-day rule.

    Saved videos are never auto-deleted for age; unavailable videos keep their link & summary
    and are marked `refresh_status: "unavailable"`.
    """
    saved_items: list[dict[str, Any]] = load_json(SAVED_PATH, [])
    if not isinstance(saved_items, list):
        saved_items = []

    stats: dict[str, Any] = {
        "total": len(saved_items),
        "refreshed": 0,
        "unavailable": 0,
        "refresh_interval_days": SAVED_REFRESH_DAYS,
    }
    if not saved_items:
        return stats

    now = utc_now()
    now_iso = iso_utc(now)
    cutoff = now - timedelta(days=SAVED_REFRESH_DAYS)
    fresh_map = fresh_by_id or {}

    due_items: list[dict[str, Any]] = []
    changed = False

    for item in saved_items:
        vid = str(item.get("video_id") or "").strip()
        if not vid:
            continue
        if vid in fresh_map:
            src = fresh_map[vid]
            for field in ("title", "views", "duration_sec", "thumbnail_url", "published_at", "channel_name", "channel_avatar"):
                if src.get(field) not in (None, ""):
                    item[field] = src[field]
            item["fetched_at"] = now_iso
            item["last_refreshed_at"] = now_iso
            item["refresh_status"] = "ok"
            stats["refreshed"] += 1
            changed = True
            continue

        last_dt = parse_iso_dt(item.get("last_refreshed_at")) or parse_iso_dt(item.get("fetched_at"))
        if force or last_dt is None or last_dt < cutoff:
            due_items.append(item)

    if due_items:
        if youtube_api_key:
            due_by_id: dict[str, list[dict[str, Any]]] = {}
            for it in due_items:
                due_by_id.setdefault(it["video_id"], []).append(it)
            all_ids = list(due_by_id.keys())
            found_ids: set[str] = set()
            api_failed_ids: set[str] = set()
            for i in range(0, len(all_ids), 50):
                batch = all_ids[i : i + 50]
                try:
                    r = SESSION.get(
                        f"{YOUTUBE_API_BASE}/videos",
                        params={
                            "part": "snippet,contentDetails,statistics",
                            "id": ",".join(batch),
                            "key": youtube_api_key,
                        },
                        timeout=20,
                    )
                    if not r.ok:
                        print(f"[warn] Saved refresh videos.list HTTP {r.status_code}")
                        api_failed_ids.update(batch)
                        continue
                    for entry in r.json().get("items", []):
                        vid = entry.get("id")
                        if not vid or vid not in due_by_id:
                            continue
                        found_ids.add(vid)
                        sn = entry.get("snippet", {})
                        cd = entry.get("contentDetails", {})
                        st = entry.get("statistics", {})
                        dur = parse_iso_duration_sec(cd.get("duration", ""))
                        vc = int(st["viewCount"]) if "viewCount" in st and str(st["viewCount"]).isdigit() else None
                        thumbs = sn.get("thumbnails", {})
                        hq_thumb = (
                            thumbs.get("maxres", {}).get("url")
                            or thumbs.get("standard", {}).get("url")
                            or thumbs.get("high", {}).get("url")
                            or thumbs.get("medium", {}).get("url")
                        )
                        for target in due_by_id[vid]:
                            if sn.get("title"):
                                target["title"] = sn["title"]
                            if sn.get("publishedAt"):
                                target["published_at"] = sn["publishedAt"]
                            if sn.get("channelTitle") and not target.get("channel_name"):
                                target["channel_name"] = clean_channel_name(sn["channelTitle"])
                            if hq_thumb:
                                target["thumbnail_url"] = hq_thumb
                            if dur is not None:
                                target["duration_sec"] = dur
                            if vc is not None:
                                target["views"] = vc
                            target["fetched_at"] = now_iso
                            target["last_refreshed_at"] = now_iso
                            target["refresh_status"] = "ok"
                            stats["refreshed"] += 1
                            changed = True
                except Exception as exc:  # noqa: BLE001
                    print(f"[warn] Saved refresh batch failed: {exc}")
                    api_failed_ids.update(batch)

            for vid, targets in due_by_id.items():
                if vid in found_ids or vid in api_failed_ids:
                    continue
                for target in targets:
                    target["last_refreshed_at"] = now_iso
                    target["refresh_status"] = "unavailable"
                    stats["unavailable"] += 1
                    changed = True
        else:
            for item in due_items:
                vid = item["video_id"]
                watch_url = f"https://www.youtube.com/watch?v={vid}"
                try:
                    r = SESSION.get(
                        "https://www.youtube.com/oembed",
                        params={"url": watch_url, "format": "json"},
                        timeout=10,
                    )
                    if r.status_code == 200:
                        data = r.json()
                        if data.get("title"):
                            item["title"] = html.unescape(str(data["title"])).strip()
                        if data.get("author_name") and not item.get("channel_name"):
                            item["channel_name"] = clean_channel_name(str(data["author_name"]))
                        if data.get("thumbnail_url"):
                            item["thumbnail_url"] = str(data["thumbnail_url"])
                        item["fetched_at"] = now_iso
                        item["last_refreshed_at"] = now_iso
                        item["refresh_status"] = "ok"
                        stats["refreshed"] += 1
                        changed = True
                    elif r.status_code in (401, 404):
                        item["last_refreshed_at"] = now_iso
                        item["refresh_status"] = "unavailable"
                        stats["unavailable"] += 1
                        changed = True
                except Exception as exc:  # noqa: BLE001
                    print(f"[warn] oEmbed refresh failed ({vid}): {exc}")

    if changed or SAVED_PATH.exists():
        save_json_atomic(SAVED_PATH, saved_items)

    return stats


def _load_supabase_store() -> Any:
    try:
        import supabase_store  # noqa: PLC0415

        return supabase_store
    except Exception:  # noqa: BLE001
        try:
            from youtube_radar import supabase_store as _sb_store  # noqa: PLC0415

            return _sb_store
        except Exception:  # noqa: BLE001
            return None


def run_collection(skip_ai: bool = False, max_summary: int = 40) -> dict[str, Any]:
    sb_store = _load_supabase_store()
    config = sb_store.load_config() if sb_store is not None else load_json(CONFIG_PATH, {})
    if not config:
        config = load_json(CONFIG_PATH, {})
    if not config:
        raise RuntimeError(f"Missing or empty config: {CONFIG_PATH}")

    youtube_api_key = os.getenv("YOUTUBE_API_KEY", "").strip()
    gemini_api_key = os.getenv("GEMINI_API_KEY", "").strip()
    allow_ai = not skip_ai

    retention_days = int(config.get("retention_days", 28))
    per_channel_limit = int(config.get("per_channel_limit", 5))

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    channel_cache: dict[str, dict[str, str]] = load_json(CHANNEL_CACHE_PATH, {})
    shorts_cache: dict[str, bool] = load_shorts_cache()
    prev_feed: dict[str, Any] = load_json(FEED_PATH, {})

    # Build lookup of prior cached videos (purging anything older than retention_days)
    existing_by_id: dict[str, dict[str, Any]] = {}
    for sec_key in ("featured", "collection", "radar", "radar_shorts"):
        for item in filter_expired_videos(prev_feed.get(sec_key, []), retention_days):
            vid = item.get("video_id")
            if vid:
                existing_by_id[vid] = item

    now_iso = iso_utc(utc_now())
    channel_meta: dict[str, list[dict[str, str]]] = {"featured": [], "collection": []}
    excluded_channel_ids: set[str] = set()

    def collect_group(group_key: str) -> list[dict[str, Any]]:
        entries = config.get(f"{group_key}_channels", [])

        def _collect_one(idx: int, entry: dict[str, Any]) -> tuple[int, dict[str, str], list[dict[str, Any]]]:
            print(f"[info] Resolving [{group_key}] {entry.get('label', entry['url'])} ...")
            with _CACHE_LOCK:
                cache_snapshot = dict(channel_cache)
            resolved = resolve_channel(entry, cache_snapshot, youtube_api_key)
            cid = resolved.get("channel_id", "")
            cname = resolved.get("channel_name") or entry.get("label", "")
            avatar = resolved.get("avatar_url", "")
            with _CACHE_LOCK:
                if cid:
                    channel_cache[entry["url"]] = resolved
                    excluded_channel_ids.add(cid)
                shorts_snapshot = dict(shorts_cache)
            meta_entry = {
                "id": entry["id"],
                "channel_id": cid,
                "channel_name": cname,
                "label": entry.get("label") or cname,
                "badge": entry.get("badge") or cname,
                "accent": entry.get("accent", "blue"),
                "avatar_url": avatar,
                "url": entry["url"],
                "filtered": bool(entry.get("title_include_keywords")),
            }
            if not cid:
                print(f"[warn] Could not resolve channel_id for {entry['url']}")
                return (idx, meta_entry, [])

            include_kws = [k.lower() for k in entry.get("title_include_keywords", [])]
            search_query = entry.get("search_query", "")
            ch_collected: list[dict[str, Any]] = []
            local_shorts_updates: dict[str, bool] = {}

            raw_videos = fetch_rss_videos(cid)
            if youtube_api_key and raw_videos:
                enrich_videos_with_youtube_api(raw_videos, youtube_api_key)
                raw_videos = [v for v in raw_videos if not is_live_video(v)]

            if not raw_videos:
                html_videos = fetch_channel_tab_videos_html(cid, tab="videos", max_results=max(15, per_channel_limit * 3))
                if youtube_api_key and html_videos:
                    enrich_videos_with_youtube_api(html_videos, youtube_api_key)
                    html_videos = [v for v in html_videos if not is_live_video(v)]
                for hv in html_videos:
                    hv["is_short"] = False
                raw_videos = html_videos
            else:
                for rv in raw_videos:
                    is_sh = detect_is_short(rv, shorts_snapshot)
                    rv["is_short"] = is_sh
                    local_shorts_updates[rv["video_id"]] = is_sh

            if include_kws:
                raw_videos = [
                    v for v in raw_videos if any(kw in (v.get("title") or "").lower() for kw in include_kws)
                ]
            else:
                # Merge members-only videos from /videos HTML because YouTube RSS omits them
                html_tab_videos = fetch_channel_tab_videos_html(
                    cid,
                    tab="videos",
                    max_results=max(12, per_channel_limit * 2),
                )
                members_ids = {hv["video_id"] for hv in html_tab_videos if hv.get("is_members_only")}
                if members_ids:
                    existing_raw_ids = {rv["video_id"] for rv in raw_videos}
                    for rv in raw_videos:
                        if rv["video_id"] in members_ids:
                            rv["is_members_only"] = True
                    missing_members = [
                        hv for hv in html_tab_videos if hv.get("is_members_only") and hv["video_id"] not in existing_raw_ids
                    ]
                    if missing_members:
                        if youtube_api_key:
                            enrich_videos_with_youtube_api(missing_members, youtube_api_key)
                        for mv in missing_members:
                            if is_live_video(mv):
                                continue
                            mv["is_short"] = False
                            mv["is_members_only"] = True
                            raw_videos.append(mv)

            if group_key == "featured":
                # Section 1 excludes all Shorts and live streams strictly
                regular_videos = [v for v in raw_videos if not v.get("is_short") and not is_live_video(v)]
                existing_vids = {v["video_id"] for v in regular_videos}

                if len(regular_videos) < per_channel_limit:
                    if include_kws and search_query:
                        extra = fetch_channel_search_videos(cid, search_query, youtube_api_key, max_results=max(15, per_channel_limit * 2))
                        if youtube_api_key and extra:
                            enrich_videos_with_youtube_api(extra, youtube_api_key)
                        for ev in extra:
                            if ev["video_id"] in existing_vids or is_live_video(ev):
                                continue
                            if not any(kw in (ev.get("title") or "").lower() for kw in include_kws):
                                continue
                            is_sh = detect_is_short(ev, shorts_snapshot)
                            ev["is_short"] = is_sh
                            local_shorts_updates[ev["video_id"]] = is_sh
                            if not is_sh:
                                regular_videos.append(ev)
                                existing_vids.add(ev["video_id"])
                    else:
                        extra_regular = fetch_channel_tab_videos_html(
                            cid,
                            tab="videos",
                            max_results=max(15, per_channel_limit * 3),
                        )
                        if youtube_api_key and extra_regular:
                            enrich_videos_with_youtube_api(extra_regular, youtube_api_key)
                        for ev in extra_regular:
                            if ev["video_id"] in existing_vids or is_live_video(ev):
                                continue
                            if include_kws and not any(kw in (ev.get("title") or "").lower() for kw in include_kws):
                                continue
                            ev["is_short"] = False
                            regular_videos.append(ev)
                            existing_vids.add(ev["video_id"])

                selected_videos = sort_by_published_desc(regular_videos)[:per_channel_limit]
                if not selected_videos:
                    cached_for_ch = [
                        dict(item)
                        for item in existing_by_id.values()
                        if item.get("channel_key") == entry["id"]
                        and item.get("section") == group_key
                        and not item.get("is_short")
                        and not is_live_video(item)
                    ]
                    if cached_for_ch:
                        print(f"[info] Reusing {len(cached_for_ch)} cached regular videos for {entry.get('label')}")
                        ch_collected.extend(sort_by_published_desc(cached_for_ch)[:per_channel_limit])
                        selected_videos = []
            else:
                # Section 2 keeps BOTH regular videos and Shorts (excluding live streams)
                regular_videos = [v for v in raw_videos if not v.get("is_short") and not is_live_video(v)]
                short_videos = [v for v in raw_videos if v.get("is_short") and not is_live_video(v)]
                existing_reg_vids = {v["video_id"] for v in regular_videos}

                if len(regular_videos) < per_channel_limit:
                    extra_regular = fetch_channel_tab_videos_html(
                        cid,
                        tab="videos",
                        max_results=max(12, per_channel_limit * 2),
                    )
                    if youtube_api_key and extra_regular:
                        enrich_videos_with_youtube_api(extra_regular, youtube_api_key)
                    for ev in extra_regular:
                        if ev["video_id"] in existing_reg_vids or is_live_video(ev):
                            continue
                        if include_kws and not any(kw in (ev.get("title") or "").lower() for kw in include_kws):
                            continue
                        ev["is_short"] = False
                        regular_videos.append(ev)
                        existing_reg_vids.add(ev["video_id"])

                selected_videos = (
                    sort_by_published_desc(regular_videos)[:per_channel_limit]
                    + sort_by_published_desc(short_videos)[:per_channel_limit]
                )
                if not selected_videos:
                    cached_for_ch = [
                        dict(item)
                        for item in existing_by_id.values()
                        if item.get("channel_key") == entry["id"]
                        and item.get("section") == group_key
                        and not is_live_video(item)
                    ]
                    if cached_for_ch:
                        print(f"[info] Reusing {len(cached_for_ch)} cached videos for {entry.get('label')}")
                        cached_reg = [x for x in cached_for_ch if not x.get("is_short")]
                        cached_short = [x for x in cached_for_ch if x.get("is_short")]
                        ch_collected.extend(
                            sort_by_published_desc(cached_reg)[:per_channel_limit]
                            + sort_by_published_desc(cached_short)[:per_channel_limit]
                        )
                        selected_videos = []

            for v in selected_videos:
                v["channel_key"] = entry["id"]
                v["channel_label"] = entry.get("label") or cname
                v["channel_name"] = cname
                v["channel_avatar"] = avatar
                v["badge"] = entry.get("badge") or cname
                v["accent"] = entry.get("accent", "blue")
                v["section"] = group_key
                v["is_members_only"] = bool(v.get("is_members_only", False))
                v["fetched_at"] = now_iso
                ch_collected.append(v)

            if local_shorts_updates:
                with _CACHE_LOCK:
                    shorts_cache.update(local_shorts_updates)
            return (idx, meta_entry, ch_collected)

        if not entries:
            return []
        with ThreadPoolExecutor(max_workers=min(6, len(entries))) as pool:
            results = list(pool.map(lambda pair: _collect_one(pair[0], pair[1]), enumerate(entries)))
        results.sort(key=lambda r: r[0])
        collected: list[dict[str, Any]] = []
        for _, meta_entry, ch_videos in results:
            channel_meta[group_key].append(meta_entry)
            collected.extend(ch_videos)
        return collected

    featured_videos = collect_group("featured")
    collection_videos = collect_group("collection")

    all_channel_videos = featured_videos + collection_videos
    if youtube_api_key:
        enrich_videos_with_youtube_api(all_channel_videos, youtube_api_key)

    # Detect Shorts only where not already determined
    for v in all_channel_videos:
        if v.get("is_short") is not None:
            continue
        if v["video_id"] in shorts_cache:
            v["is_short"] = bool(shorts_cache[v["video_id"]])
        else:
            v["is_short"] = detect_is_short(v, shorts_cache)

    # Final safety guard: never allow Shorts in featured section
    featured_videos = [v for v in featured_videos if not v.get("is_short")]

    # Summarize featured videos (and reuse cached Gemini summaries)
    ai_calls_used = 0
    for v in featured_videos:
        vid = v["video_id"]
        prev = existing_by_id.get(vid)
        if prev and prev.get("summary_source") == "gemini":
            v.update(
                {
                    "headline_quote": prev.get("headline_quote", ""),
                    "context_note": prev.get("context_note", ""),
                    "key_points": prev.get("key_points", []),
                    "tickers": prev.get("tickers", []),
                    "sentiment": prev.get("sentiment", "neutral"),
                    "summary_source": "gemini",
                }
            )
            continue
        if allow_ai and gemini_api_key and ai_calls_used < max_summary:
            print(f"[ai] Summarizing {vid} ({v.get('channel_label')}) ...")
            summary = summarize_video(v, gemini_api_key, allow_ai=True)
            ai_calls_used += 1
        else:
            summary = build_fallback_summary(v)
        v.update(summary)

    # Section 2 collection videos get light description preview without burning Gemini quota
    for v in collection_videos:
        prev = existing_by_id.get(v["video_id"])
        if prev and prev.get("summary_source") == "gemini":
            v.update(
                {
                    "headline_quote": prev.get("headline_quote", ""),
                    "context_note": prev.get("context_note", ""),
                    "key_points": prev.get("key_points", []),
                    "tickers": prev.get("tickers", []),
                    "sentiment": prev.get("sentiment", "neutral"),
                    "summary_source": "gemini",
                }
            )
        else:
            v.update(build_fallback_summary(v))

    # Section 3 radar discovery + 2-stage filter
    radar_videos, radar_shorts, radar_stats = collect_radar_videos(
        config=config,
        excluded_channel_ids=excluded_channel_ids,
        youtube_api_key=youtube_api_key,
        gemini_api_key=gemini_api_key,
        allow_ai=allow_ai,
        existing_by_id=existing_by_id,
        shorts_cache=shorts_cache,
    )

    # Enforce 28-day retention policy and exclude any live streams across all sections
    featured_videos = sort_by_published_desc(
        [v for v in filter_expired_videos(featured_videos, retention_days) if not is_live_video(v)]
    )
    collection_videos = sort_by_published_desc(
        [v for v in filter_expired_videos(collection_videos, retention_days) if not is_live_video(v)]
    )
    radar_videos = [v for v in filter_expired_videos(radar_videos, retention_days) if not is_live_video(v)]
    radar_shorts = [v for v in filter_expired_videos(radar_shorts, retention_days) if not is_live_video(v)]

    # Refresh saved/bookmarked videos on a 25-day cycle so links survive past 30 days
    fresh_by_id: dict[str, dict[str, Any]] = {}
    for item in featured_videos + collection_videos + radar_videos + radar_shorts:
        vid = item.get("video_id")
        if vid:
            fresh_by_id[vid] = item
    saved_refresh_stats = refresh_saved_videos(
        youtube_api_key=youtube_api_key,
        force=False,
        fresh_by_id=fresh_by_id,
    )

    hidden_purge_stats: dict[str, Any] = {
        "retention_days": retention_days,
        "local_purged": 0,
        "supabase_purged": 0,
    }
    if sb_store is not None:
        try:
            hidden_purge_stats = sb_store.purge_expired_hidden(retention_days)
        except Exception as exc:  # noqa: BLE001
            print(f"[warn] Expired hidden cleanup skipped: {exc}")

    # Experimental community posts (/posts HTML) for configured channels (string IDs or standalone dicts)
    raw_posts_entries = list(config.get("posts_channels", []))
    posts_limit = int(config.get("posts_per_channel_limit", 5))
    meta_by_id = {m["id"]: m for m in channel_meta["featured"] + channel_meta["collection"]}
    prev_posts_by_ch: dict[str, list[dict[str, Any]]] = {}
    for pp in filter_expired_videos(prev_feed.get("posts", []), retention_days):
        ck = str(pp.get("channel_key") or "")
        if ck:
            prev_posts_by_ch.setdefault(ck, []).append(pp)

    community_posts: list[dict[str, Any]] = []
    posts_channels_meta: list[dict[str, str]] = []
    valid_post_targets: list[tuple[int, str, dict[str, str]]] = []
    seen_post_ids: set[str] = set()

    for idx, entry in enumerate(raw_posts_entries):
        if isinstance(entry, str):
            ck = entry.strip()
            if ck and ck in meta_by_id and meta_by_id[ck].get("channel_id") and ck not in seen_post_ids:
                seen_post_ids.add(ck)
                valid_post_targets.append((idx, ck, meta_by_id[ck]))
        elif isinstance(entry, dict) and entry.get("url"):
            ck = str(entry.get("id") or "").strip()
            if ck and ck in meta_by_id and meta_by_id[ck].get("channel_id") and ck not in seen_post_ids:
                seen_post_ids.add(ck)
                valid_post_targets.append((idx, ck, meta_by_id[ck]))
                continue
            with _CACHE_LOCK:
                cache_snapshot = dict(channel_cache)
            resolved = resolve_channel(entry, cache_snapshot, youtube_api_key)
            cid = resolved.get("channel_id", "")
            if cid:
                with _CACHE_LOCK:
                    channel_cache[entry["url"]] = resolved
                cname = resolved.get("channel_name") or entry.get("label") or entry["url"]
                if not ck:
                    ck = f"post_{cid[-8:]}"
                if ck in seen_post_ids:
                    continue
                seen_post_ids.add(ck)
                meta_obj = {
                    "id": ck,
                    "channel_id": cid,
                    "channel_name": cname,
                    "label": entry.get("label") or cname,
                    "badge": entry.get("badge") or cname,
                    "accent": entry.get("accent", "blue"),
                    "avatar_url": resolved.get("avatar_url", ""),
                    "url": entry["url"],
                }
                valid_post_targets.append((idx, ck, meta_obj))

    def _fetch_one_posts(idx: int, ck: str, meta: dict[str, str]) -> tuple[int, dict[str, str], list[dict[str, Any]]]:
        pm = {
            "id": meta["id"],
            "channel_id": meta["channel_id"],
            "channel_name": meta.get("channel_name", ""),
            "label": meta.get("label", meta.get("channel_name", "")),
            "badge": meta.get("badge", ""),
            "accent": meta.get("accent", "blue"),
            "avatar_url": meta.get("avatar_url", ""),
            "url": f"https://www.youtube.com/channel/{meta['channel_id']}/posts",
        }
        print(f"[info] Fetching /posts for {meta.get('label')} ...")
        fetched_posts = fetch_channel_posts_html(meta["channel_id"], max_results=posts_limit)
        if not fetched_posts and ck in prev_posts_by_ch:
            print(f"[info] Reusing {len(prev_posts_by_ch[ck])} cached posts for {meta.get('label')}")
            return (idx, pm, prev_posts_by_ch[ck][:posts_limit])
        for post in fetched_posts:
            post["channel_key"] = meta["id"]
            post["channel_label"] = meta.get("label", meta.get("channel_name", ""))
            post["channel_name"] = meta.get("channel_name", "")
            post["channel_avatar"] = meta.get("avatar_url", "")
            post["badge"] = meta.get("badge", "")
            post["accent"] = meta.get("accent", "blue")
        return (idx, pm, fetched_posts)

    if valid_post_targets:
        with ThreadPoolExecutor(max_workers=min(4, len(valid_post_targets))) as pool:
            post_results = list(pool.map(lambda t: _fetch_one_posts(t[0], t[1], t[2]), valid_post_targets))
        post_results.sort(key=lambda r: r[0])
        for _, pm, items in post_results:
            posts_channels_meta.append(pm)
            community_posts.extend(items)

    community_posts = sort_by_published_desc(filter_expired_videos(community_posts, retention_days))

    feed = {
        "updated_at": now_iso,
        "retention_days": retention_days,
        "api_status": {
            "youtube_api_configured": bool(youtube_api_key),
            "gemini_api_configured": bool(gemini_api_key),
            "ai_calls_used": ai_calls_used,
        },
        "channels": channel_meta,
        "posts_channels": posts_channels_meta,
        "featured": featured_videos,
        "collection": collection_videos,
        "radar": radar_videos,
        "radar_shorts": radar_shorts,
        "posts": community_posts,
        "radar_stats": radar_stats,
        "saved_refresh": saved_refresh_stats,
        "hidden_purge": hidden_purge_stats,
    }

    save_json_atomic(CHANNEL_CACHE_PATH, channel_cache)
    save_shorts_cache(shorts_cache)
    save_json_atomic(FEED_PATH, feed)

    if sb_store is not None:
        try:
            if sb_store.is_supabase_configured():
                sb_store.save_feed(feed)
        except Exception as exc:  # noqa: BLE001
            print(f"[warn] Optional Supabase feed sync skipped: {exc}")

    hidden_purged_total = int(hidden_purge_stats.get("supabase_purged", 0)) + int(
        hidden_purge_stats.get("local_purged", 0)
    )
    print(
        f"[done] featured={len(featured_videos)} collection={len(collection_videos)} "
        f"radar={len(radar_videos)} radar_shorts={len(radar_shorts)} posts={len(community_posts)} "
        f"hidden_purged={hidden_purged_total} "
        f"radar_status={radar_stats['status']} "
        f"yt_api={bool(youtube_api_key)} gemini_api={bool(gemini_api_key)}"
    )
    return feed


def main() -> None:
    parser = argparse.ArgumentParser(description="Collect and summarize YouTube investment videos.")
    parser.add_argument("--skip-ai", action="store_true", help="Skip Gemini API summarization/filtering.")
    parser.add_argument("--max-summary", type=int, default=40, help="Max new Gemini summaries per run.")
    parser.add_argument("--refresh-saved", action="store_true", help="Force refresh metadata for saved videos.")
    args = parser.parse_args()
    if args.refresh_saved:
        stats = refresh_saved_videos(os.getenv("YOUTUBE_API_KEY", "").strip(), force=True)
        print(f"[saved] refreshed={stats['refreshed']} unavailable={stats['unavailable']} total={stats['total']}")
        return
    run_collection(skip_ai=args.skip_ai, max_summary=args.max_summary)


if __name__ == "__main__":
    main()
