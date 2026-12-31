"""Supabase persistence helper for YouTube Investment Radar with local JSON fallback.

Uses plain `requests` against Supabase PostgREST so no extra dependency is needed in
`requirements.txt`. When `SUPABASE_SERVICE_ROLE_KEY` (or `SUPABASE_SECRET_KEY`) is not
configured, all reads/writes transparently fall back to local JSON files under
`youtube_radar/data/`.
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import requests

BASE_DIR = Path(__file__).resolve().parent
REPO_ROOT = BASE_DIR.parent
DATA_DIR = BASE_DIR / "data"
ENV_PATH = REPO_ROOT / ".env"

FEED_PATH = DATA_DIR / "feed.json"
SAVED_PATH = DATA_DIR / "saved_videos.json"
HIDDEN_PATH = DATA_DIR / "hidden_videos.json"
CONFIG_PATH = BASE_DIR / "channels_config.json"

DEFAULT_SUPABASE_URL = "https://frbraqgcozrtirjxrdxm.supabase.co"
FEED_ROW_ID = "latest"
CONFIG_ROW_ID = "default"
HIDDEN_RETENTION_DAYS = 28


def _utc_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_iso_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    text = str(value).strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError:
        return None


def _cutoff_iso(retention_days: int = HIDDEN_RETENTION_DAYS) -> str:
    return (datetime.now(timezone.utc) - timedelta(days=retention_days)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _filter_active_hidden(items: list[dict[str, Any]], retention_days: int) -> list[dict[str, Any]]:
    cutoff = datetime.now(timezone.utc) - timedelta(days=retention_days)
    kept: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        hidden_dt = _parse_iso_dt(item.get("hidden_at"))
        if hidden_dt is not None and hidden_dt < cutoff:
            continue
        kept.append(item)
    return kept


def _read_dotenv(path: Path = ENV_PATH) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.exists():
        return values
    try:
        for raw_line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, val = line.split("=", 1)
            key = key.strip()
            val = val.strip().strip('"').strip("'")
            if key:
                values[key] = val
    except Exception:  # noqa: BLE001
        return {}
    return values


def get_secret(name: str, default: str = "") -> str:
    """Resolve secret from `.env` -> `os.environ` -> `st.secrets`."""
    dotenv_vals = _read_dotenv()
    val = dotenv_vals.get(name) or os.environ.get(name, "")
    if val:
        return str(val).strip()
    try:
        import streamlit as st  # noqa: PLC0415

        secret_val = st.secrets.get(name, "")
        if secret_val:
            return str(secret_val).strip()
    except Exception:  # noqa: BLE001
        pass
    return default


def sync_env_from_streamlit_secrets() -> None:
    """Copy API keys from Streamlit Secrets into `os.environ` before running collector."""
    for key in ("YOUTUBE_API_KEY", "GEMINI_API_KEY"):
        if not os.environ.get(key):
            val = get_secret(key)
            if val:
                os.environ[key] = val


def _supabase_credentials() -> tuple[str, str]:
    key = get_secret("SUPABASE_SERVICE_ROLE_KEY") or get_secret("SUPABASE_SECRET_KEY")
    url = get_secret("SUPABASE_URL") or (DEFAULT_SUPABASE_URL if key else "")
    return url.rstrip("/"), key


def is_supabase_configured() -> bool:
    url, key = _supabase_credentials()
    return bool(url and key)


def _headers(extra: dict[str, str] | None = None) -> dict[str, str]:
    _, key = _supabase_credentials()
    hdrs = {
        "apikey": key,
        "Authorization": f"Bearer {key}",
        "Content-Type": "application/json",
    }
    if extra:
        hdrs.update(extra)
    return hdrs


def _load_local_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return default


def _save_local_json(path: Path, data: Any) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def load_config() -> dict[str, Any]:
    if is_supabase_configured():
        url, _ = _supabase_credentials()
        try:
            r = requests.get(
                f"{url}/rest/v1/yt_radar_config",
                params={"select": "payload,updated_at", "id": f"eq.{CONFIG_ROW_ID}", "limit": "1"},
                headers=_headers(),
                timeout=12,
            )
            if r.ok:
                rows = r.json()
                if isinstance(rows, list) and rows:
                    payload = rows[0].get("payload")
                    if isinstance(payload, dict) and (
                        "featured_channels" in payload or "collection_channels" in payload
                    ):
                        return payload
        except Exception as exc:  # noqa: BLE001
            print(f"[warn] Supabase load_config failed: {exc}")
    data = _load_local_json(CONFIG_PATH, {})
    return data if isinstance(data, dict) else {}


def save_config(config: dict[str, Any]) -> bool:
    if not isinstance(config, dict):
        return False
    if not os.getenv("GITHUB_ACTIONS"):
        try:
            tmp = CONFIG_PATH.with_suffix(CONFIG_PATH.suffix + ".tmp")
            tmp.write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(CONFIG_PATH)
        except Exception as exc:  # noqa: BLE001
            print(f"[warn] Local save_config failed: {exc}")
    if not is_supabase_configured():
        return False
    url, _ = _supabase_credentials()
    try:
        body = {
            "id": CONFIG_ROW_ID,
            "payload": config,
            "updated_at": _utc_iso(),
        }
        r = requests.post(
            f"{url}/rest/v1/yt_radar_config",
            params={"on_conflict": "id"},
            headers=_headers({"Prefer": "resolution=merge-duplicates,return=minimal"}),
            json=body,
            timeout=15,
        )
        if not r.ok:
            print(f"[warn] Supabase save_config HTTP {r.status_code}: {r.text[:200]}")
            return False
        return True
    except Exception as exc:  # noqa: BLE001
        print(f"[warn] Supabase save_config failed: {exc}")
        return False


def load_feed() -> dict[str, Any]:
    if is_supabase_configured():
        url, _ = _supabase_credentials()
        try:
            r = requests.get(
                f"{url}/rest/v1/yt_radar_feed",
                params={"select": "payload,updated_at", "id": f"eq.{FEED_ROW_ID}", "limit": "1"},
                headers=_headers(),
                timeout=12,
            )
            if r.ok:
                rows = r.json()
                if isinstance(rows, list) and rows:
                    payload = rows[0].get("payload")
                    if isinstance(payload, dict) and payload:
                        return payload
        except Exception as exc:  # noqa: BLE001
            print(f"[warn] Supabase load_feed failed: {exc}")
    data = _load_local_json(FEED_PATH, {})
    return data if isinstance(data, dict) else {}


def save_feed(feed: dict[str, Any]) -> bool:
    if not isinstance(feed, dict):
        return False
    _save_local_json(FEED_PATH, feed)
    if not is_supabase_configured():
        return False
    url, _ = _supabase_credentials()
    try:
        body = {
            "id": FEED_ROW_ID,
            "payload": feed,
            "updated_at": feed.get("updated_at") or _utc_iso(),
        }
        r = requests.post(
            f"{url}/rest/v1/yt_radar_feed",
            params={"on_conflict": "id"},
            headers=_headers({"Prefer": "resolution=merge-duplicates,return=minimal"}),
            json=body,
            timeout=20,
        )
        if not r.ok:
            print(f"[warn] Supabase save_feed HTTP {r.status_code}: {r.text[:200]}")
            return False
        return True
    except Exception as exc:  # noqa: BLE001
        print(f"[warn] Supabase save_feed failed: {exc}")
        return False


def load_saved() -> list[dict[str, Any]]:
    if is_supabase_configured():
        url, _ = _supabase_credentials()
        try:
            r = requests.get(
                f"{url}/rest/v1/yt_radar_saved",
                params={
                    "select": "video_id,payload,saved_at,last_refreshed_at,refresh_status",
                    "order": "saved_at.desc",
                },
                headers=_headers(),
                timeout=12,
            )
            if r.ok:
                rows = r.json()
                if isinstance(rows, list):
                    out: list[dict[str, Any]] = []
                    for row in rows:
                        item = dict(row.get("payload") or {})
                        item["video_id"] = row.get("video_id") or item.get("video_id", "")
                        if row.get("saved_at"):
                            item["saved_at"] = row["saved_at"]
                        if row.get("last_refreshed_at"):
                            item["last_refreshed_at"] = row["last_refreshed_at"]
                        if row.get("refresh_status"):
                            item["refresh_status"] = row["refresh_status"]
                        if item.get("video_id"):
                            out.append(item)
                    return out
        except Exception as exc:  # noqa: BLE001
            print(f"[warn] Supabase load_saved failed: {exc}")
    data = _load_local_json(SAVED_PATH, [])
    return data if isinstance(data, list) else []


def upsert_saved(videos: list[dict[str, Any]]) -> list[dict[str, Any]]:
    clean = [v for v in videos if isinstance(v, dict) and v.get("video_id")]
    if not clean:
        return load_saved()

    now_iso = _utc_iso()
    if is_supabase_configured():
        url, _ = _supabase_credentials()
        existing_map = {it["video_id"]: it for it in load_saved() if it.get("video_id")}
        rows: list[dict[str, Any]] = []
        for v in clean:
            vid = str(v["video_id"]).strip()
            prev = existing_map.get(vid, {})
            merged = {
                **prev,
                **v,
                "video_id": vid,
                "url": v.get("url") or f"https://www.youtube.com/watch?v={vid}",
                "saved_at": prev.get("saved_at") or now_iso,
                "fetched_at": v.get("fetched_at") or now_iso,
                "last_refreshed_at": v.get("last_refreshed_at") or prev.get("last_refreshed_at") or now_iso,
                "refresh_status": v.get("refresh_status") or prev.get("refresh_status") or "ok",
            }
            rows.append(
                {
                    "video_id": vid,
                    "payload": merged,
                    "saved_at": merged["saved_at"],
                    "last_refreshed_at": merged["last_refreshed_at"],
                    "refresh_status": merged["refresh_status"],
                }
            )
        try:
            r = requests.post(
                f"{url}/rest/v1/yt_radar_saved",
                params={"on_conflict": "video_id"},
                headers=_headers({"Prefer": "resolution=merge-duplicates,return=minimal"}),
                json=rows,
                timeout=15,
            )
            if r.ok:
                return load_saved()
            print(f"[warn] Supabase upsert_saved HTTP {r.status_code}: {r.text[:200]}")
        except Exception as exc:  # noqa: BLE001
            print(f"[warn] Supabase upsert_saved failed: {exc}")

    # Local fallback
    local_items = _load_local_json(SAVED_PATH, [])
    if not isinstance(local_items, list):
        local_items = []
    by_id = {it["video_id"]: it for it in local_items if isinstance(it, dict) and it.get("video_id")}
    for v in clean:
        vid = str(v["video_id"]).strip()
        prev = by_id.get(vid, {})
        by_id[vid] = {
            **prev,
            **v,
            "video_id": vid,
            "url": v.get("url") or f"https://www.youtube.com/watch?v={vid}",
            "saved_at": prev.get("saved_at") or now_iso,
            "fetched_at": v.get("fetched_at") or now_iso,
            "last_refreshed_at": v.get("last_refreshed_at") or prev.get("last_refreshed_at") or now_iso,
            "refresh_status": v.get("refresh_status") or prev.get("refresh_status") or "ok",
        }
    merged_list = sorted(by_id.values(), key=lambda x: str(x.get("saved_at") or ""), reverse=True)
    _save_local_json(SAVED_PATH, merged_list)
    return merged_list


def remove_saved(video_ids: list[str]) -> list[dict[str, Any]]:
    ids = [str(v).strip() for v in video_ids if str(v).strip()]
    if not ids:
        return load_saved()

    if is_supabase_configured():
        url, _ = _supabase_credentials()
        try:
            quoted = ",".join(ids)
            r = requests.delete(
                f"{url}/rest/v1/yt_radar_saved",
                params={"video_id": f"in.({quoted})"},
                headers=_headers({"Prefer": "return=minimal"}),
                timeout=12,
            )
            if r.ok:
                return load_saved()
            print(f"[warn] Supabase remove_saved HTTP {r.status_code}: {r.text[:200]}")
        except Exception as exc:  # noqa: BLE001
            print(f"[warn] Supabase remove_saved failed: {exc}")

    rm_set = set(ids)
    local_items = _load_local_json(SAVED_PATH, [])
    if not isinstance(local_items, list):
        local_items = []
    filtered = [it for it in local_items if it.get("video_id") not in rm_set]
    _save_local_json(SAVED_PATH, filtered)
    return filtered


def load_hidden(retention_days: int = HIDDEN_RETENTION_DAYS) -> list[dict[str, Any]]:
    cutoff_iso = _cutoff_iso(retention_days)
    if is_supabase_configured():
        url, _ = _supabase_credentials()
        try:
            r = requests.get(
                f"{url}/rest/v1/yt_radar_hidden",
                params={
                    "select": "video_id,title,channel_label,url,published_at,hidden_at",
                    "hidden_at": f"gte.{cutoff_iso}",
                    "order": "hidden_at.desc",
                },
                headers=_headers(),
                timeout=12,
            )
            if r.ok:
                rows = r.json()
                if isinstance(rows, list):
                    return rows
        except Exception as exc:  # noqa: BLE001
            print(f"[warn] Supabase load_hidden failed: {exc}")
    data = _load_local_json(HIDDEN_PATH, [])
    return _filter_active_hidden(data, retention_days) if isinstance(data, list) else []


def purge_expired_hidden(retention_days: int = HIDDEN_RETENTION_DAYS) -> dict[str, Any]:
    """Delete hidden-video records older than `retention_days` locally and in Supabase."""
    cutoff_iso = _cutoff_iso(retention_days)
    local_purged = 0
    if HIDDEN_PATH.exists():
        local_items = _load_local_json(HIDDEN_PATH, [])
        if isinstance(local_items, list):
            kept = _filter_active_hidden(local_items, retention_days)
            local_purged = len(local_items) - len(kept)
            if local_purged > 0:
                _save_local_json(HIDDEN_PATH, kept)

    sb_purged = 0
    if is_supabase_configured():
        url, _ = _supabase_credentials()
        try:
            r = requests.delete(
                f"{url}/rest/v1/yt_radar_hidden",
                params={"hidden_at": f"lt.{cutoff_iso}"},
                headers=_headers({"Prefer": "return=representation"}),
                timeout=12,
            )
            if r.ok:
                try:
                    deleted = r.json()
                    if isinstance(deleted, list):
                        sb_purged = len(deleted)
                except Exception:  # noqa: BLE001
                    sb_purged = 0
            else:
                print(f"[warn] Supabase purge_expired_hidden HTTP {r.status_code}: {r.text[:200]}")
        except Exception as exc:  # noqa: BLE001
            print(f"[warn] Supabase purge_expired_hidden failed: {exc}")

    return {
        "retention_days": retention_days,
        "cutoff": cutoff_iso,
        "local_purged": local_purged,
        "supabase_purged": sb_purged,
    }


def upsert_hidden(videos: list[dict[str, Any]]) -> list[dict[str, Any]]:
    clean = [v for v in videos if isinstance(v, dict) and v.get("video_id")]
    if not clean:
        return load_hidden()

    now_iso = _utc_iso()
    rows = [
        {
            "video_id": str(v["video_id"]).strip(),
            "title": str(v.get("title") or v["video_id"]).strip(),
            "channel_label": str(v.get("channel_label") or v.get("channel_name") or "").strip(),
            "url": str(v.get("url") or f"https://www.youtube.com/watch?v={v['video_id']}").strip(),
            "published_at": str(v.get("published_at") or "").strip() or None,
            "hidden_at": now_iso,
        }
        for v in clean
    ]
    if is_supabase_configured():
        url, _ = _supabase_credentials()
        try:
            r = requests.post(
                f"{url}/rest/v1/yt_radar_hidden",
                params={"on_conflict": "video_id"},
                headers=_headers({"Prefer": "resolution=merge-duplicates,return=minimal"}),
                json=rows,
                timeout=12,
            )
            if r.ok:
                return load_hidden()
            print(f"[warn] Supabase upsert_hidden HTTP {r.status_code}: {r.text[:200]}")
        except Exception as exc:  # noqa: BLE001
            print(f"[warn] Supabase upsert_hidden failed: {exc}")

    local_items = _load_local_json(HIDDEN_PATH, [])
    if not isinstance(local_items, list):
        local_items = []
    by_id = {it["video_id"]: it for it in local_items if isinstance(it, dict) and it.get("video_id")}
    for row in rows:
        by_id[row["video_id"]] = row
    merged_list = sorted(by_id.values(), key=lambda x: str(x.get("hidden_at") or ""), reverse=True)
    _save_local_json(HIDDEN_PATH, merged_list)
    return merged_list


def restore_hidden(video_ids: list[str] | None = None, restore_all: bool = False) -> list[dict[str, Any]]:
    ids = [str(v).strip() for v in (video_ids or []) if str(v).strip()]
    if not restore_all and not ids:
        return load_hidden()

    if is_supabase_configured():
        url, _ = _supabase_credentials()
        try:
            if restore_all:
                r = requests.delete(
                    f"{url}/rest/v1/yt_radar_hidden",
                    params={"video_id": "neq.__none__"},
                    headers=_headers({"Prefer": "return=minimal"}),
                    timeout=12,
                )
            else:
                quoted = ",".join(ids)
                r = requests.delete(
                    f"{url}/rest/v1/yt_radar_hidden",
                    params={"video_id": f"in.({quoted})"},
                    headers=_headers({"Prefer": "return=minimal"}),
                    timeout=12,
                )
            if r.ok:
                return load_hidden()
            print(f"[warn] Supabase restore_hidden HTTP {r.status_code}: {r.text[:200]}")
        except Exception as exc:  # noqa: BLE001
            print(f"[warn] Supabase restore_hidden failed: {exc}")

    if restore_all:
        _save_local_json(HIDDEN_PATH, [])
        return []
    rm_set = set(ids)
    local_items = _load_local_json(HIDDEN_PATH, [])
    if not isinstance(local_items, list):
        local_items = []
    filtered = [it for it in local_items if it.get("video_id") not in rm_set]
    _save_local_json(HIDDEN_PATH, filtered)
    return filtered
