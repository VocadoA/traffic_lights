#!/usr/bin/env python3
"""Local HTTP server for YouTube Investment Radar.

Serves static files under `youtube_radar/` on 0.0.0.0:8502 and exposes:
  - GET  /api/status  : server & API key presence flags (no secret values) + refresh state
  - POST /api/refresh : runs collector.py in a background thread
"""

from __future__ import annotations

import importlib
import json
import os
import sys
import threading
from datetime import datetime, timezone
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
REPO_ROOT = BASE_DIR.parent
load_dotenv(REPO_ROOT / ".env")

if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

import collector  # noqa: E402
import supabase_store  # noqa: E402

HOST = os.getenv("RADAR_HOST", "0.0.0.0")
PORT = int(os.getenv("RADAR_PORT", "8502"))

HIDDEN_PATH = collector.DATA_DIR / "hidden_videos.json"

_state_lock = threading.Lock()
_saved_lock = threading.Lock()
_hidden_lock = threading.Lock()
_config_lock = threading.Lock()
_refresh_state: dict[str, Any] = {
    "running": False,
    "started_at": None,
    "finished_at": None,
    "last_error": None,
    "last_result": None,
}


def _load_saved_items() -> list[dict[str, Any]]:
    if supabase_store.is_supabase_configured():
        return supabase_store.load_saved()
    items = collector.load_json(collector.SAVED_PATH, [])
    return items if isinstance(items, list) else []


def _save_saved_items(items: list[dict[str, Any]]) -> None:
    items.sort(key=lambda x: str(x.get("saved_at") or ""), reverse=True)
    collector.save_json_atomic(collector.SAVED_PATH, items)


def _load_hidden_items() -> list[dict[str, Any]]:
    return supabase_store.load_hidden()


def _save_hidden_items(items: list[dict[str, Any]]) -> None:
    items.sort(key=lambda x: str(x.get("hidden_at") or ""), reverse=True)
    collector.save_json_atomic(HIDDEN_PATH, items)


def utc_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _run_refresh_worker() -> None:
    try:
        importlib.reload(collector)
        feed = collector.run_collection()
        with _state_lock:
            _refresh_state["running"] = False
            _refresh_state["finished_at"] = utc_iso()
            _refresh_state["last_error"] = None
            _refresh_state["last_result"] = {
                "featured": len(feed.get("featured", [])),
                "collection": len(feed.get("collection", [])),
                "radar": len(feed.get("radar", [])),
                "radar_shorts": len(feed.get("radar_shorts", [])),
                "posts": len(feed.get("posts", [])),
                "updated_at": feed.get("updated_at"),
            }
    except Exception as exc:  # noqa: BLE001
        with _state_lock:
            _refresh_state["running"] = False
            _refresh_state["finished_at"] = utc_iso()
            _refresh_state["last_error"] = str(exc)


class RadarHandler(SimpleHTTPRequestHandler):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, directory=str(BASE_DIR), **kwargs)

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        # Keep console output crisp
        sys.stdout.write(f"[http] {self.address_string()} - {format % args}\n")

    def end_headers(self) -> None:
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def _send_json(self, code: int, payload: dict[str, Any]) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _read_json_body(self) -> dict[str, Any]:
        raw_len = self.headers.get("Content-Length", "0").strip()
        try:
            length = int(raw_len)
        except ValueError as exc:
            raise ValueError("Invalid Content-Length") from exc
        if length <= 0:
            return {}
        if length > 5 * 1024 * 1024:
            raise ValueError("Request body too large")
        body = self.rfile.read(length)
        data = json.loads(body.decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError("JSON body must be an object")
        return data

    def do_GET(self) -> None:
        path = self.path.split("?", 1)[0]
        if path == "/api/status":
            load_dotenv(REPO_ROOT / ".env", override=True)
            with _state_lock:
                refresh_copy = dict(_refresh_state)
            self._send_json(
                200,
                {
                    "ok": True,
                    "youtube_api_configured": bool(os.getenv("YOUTUBE_API_KEY", "").strip()),
                    "gemini_api_configured": bool(os.getenv("GEMINI_API_KEY", "").strip()),
                    "refresh": refresh_copy,
                },
            )
            return
        if path == "/api/feed":
            feed = supabase_store.load_feed()
            if not feed:
                self._send_json(404, {"ok": False, "error": "feed.json not found"})
                return
            self._send_json(200, feed)
            return
        if path == "/api/saved":
            with _saved_lock:
                items = _load_saved_items()
            self._send_json(
                200,
                {
                    "ok": True,
                    "items": items,
                    "refresh_interval_days": collector.SAVED_REFRESH_DAYS,
                },
            )
            return
        if path == "/api/hidden":
            with _hidden_lock:
                items = _load_hidden_items()
            self._send_json(200, {"ok": True, "items": items})
            return
        if path == "/api/config":
            with _config_lock:
                cfg = supabase_store.load_config()
            self._send_json(200, {"ok": True, "config": cfg})
            return
        if path == "/":
            self.path = "/index.html"
        super().do_GET()

    def do_POST(self) -> None:
        path = self.path.split("?", 1)[0]
        if path == "/api/refresh":
            load_dotenv(REPO_ROOT / ".env", override=True)
            with _state_lock:
                if _refresh_state["running"]:
                    self._send_json(202, {"started": False, "message": "이미 업데이트가 진행 중입니다.", "refresh": dict(_refresh_state)})
                    return
                _refresh_state["running"] = True
                _refresh_state["started_at"] = utc_iso()
                _refresh_state["last_error"] = None
            t = threading.Thread(target=_run_refresh_worker, daemon=True)
            t.start()
            with _state_lock:
                refresh_copy = dict(_refresh_state)
            self._send_json(202, {"started": True, "message": "업데이트를 시작했습니다.", "refresh": refresh_copy})
            return

        if path == "/api/feed":
            feed = supabase_store.load_feed()
            if not feed:
                self._send_json(404, {"ok": False, "error": "feed.json not found"})
                return
            self._send_json(200, feed)
            return
        if path == "/api/saved":
            try:
                payload = self._read_json_body()
            except ValueError as exc:
                self._send_json(400, {"ok": False, "error": str(exc)})
                return
            incoming: list[dict[str, Any]] = []
            if isinstance(payload.get("videos"), list):
                incoming.extend(x for x in payload["videos"] if isinstance(x, dict))
            elif isinstance(payload.get("video"), dict):
                incoming.append(payload["video"])
            if not incoming:
                self._send_json(400, {"ok": False, "error": "video or videos is required"})
                return

            now_iso = utc_iso()
            with _saved_lock:
                if supabase_store.is_supabase_configured():
                    merged = supabase_store.upsert_saved(incoming)
                else:
                    items = _load_saved_items()
                    by_id = {str(it.get("video_id")): it for it in items if it.get("video_id")}
                    for v in incoming:
                        vid = str(v.get("video_id") or "").strip()
                        if not vid:
                            continue
                        existing = by_id.get(vid)
                        record = dict(existing or {})
                        record.update(v)
                        record["video_id"] = vid
                        record["url"] = record.get("url") or f"https://www.youtube.com/watch?v={vid}"
                        if not record.get("saved_at"):
                            record["saved_at"] = now_iso
                        record["fetched_at"] = record.get("fetched_at") or now_iso
                        record["last_refreshed_at"] = record.get("last_refreshed_at") or now_iso
                        record["refresh_status"] = record.get("refresh_status") or "ok"
                        by_id[vid] = record
                    merged = list(by_id.values())
                    _save_saved_items(merged)
            self._send_json(
                200,
                {
                    "ok": True,
                    "items": merged,
                    "refresh_interval_days": collector.SAVED_REFRESH_DAYS,
                },
            )
            return

        if path == "/api/saved/remove":
            try:
                payload = self._read_json_body()
            except ValueError as exc:
                self._send_json(400, {"ok": False, "error": str(exc)})
                return
            raw_ids = payload.get("video_ids")
            if not isinstance(raw_ids, list):
                single = payload.get("video_id")
                raw_ids = [single] if single else []
            remove_set = {str(x).strip() for x in raw_ids if str(x).strip()}
            with _saved_lock:
                if supabase_store.is_supabase_configured():
                    items = supabase_store.remove_saved(list(remove_set))
                else:
                    items = [it for it in _load_saved_items() if str(it.get("video_id")) not in remove_set]
                    _save_saved_items(items)
            self._send_json(
                200,
                {
                    "ok": True,
                    "items": items,
                    "refresh_interval_days": collector.SAVED_REFRESH_DAYS,
                },
            )
            return

        if path == "/api/saved/refresh":
            load_dotenv(REPO_ROOT / ".env", override=True)
            with _saved_lock:
                stats = collector.refresh_saved_videos(
                    youtube_api_key=os.getenv("YOUTUBE_API_KEY", "").strip(),
                    force=True,
                )
                items = _load_saved_items()
                items.sort(key=lambda x: str(x.get("saved_at") or ""), reverse=True)
            self._send_json(
                200,
                {
                    "ok": True,
                    "items": items,
                    "stats": stats,
                    "refresh_interval_days": collector.SAVED_REFRESH_DAYS,
                },
            )
            return

        if path == "/api/hidden":
            try:
                payload = self._read_json_body()
            except ValueError as exc:
                self._send_json(400, {"ok": False, "error": str(exc)})
                return
            incoming: list[dict[str, Any]] = []
            if isinstance(payload.get("videos"), list):
                incoming.extend(x for x in payload["videos"] if isinstance(x, dict))
            elif isinstance(payload.get("video"), dict):
                incoming.append(payload["video"])
            if not incoming:
                self._send_json(400, {"ok": False, "error": "video or videos is required"})
                return
            now_iso = utc_iso()
            with _hidden_lock:
                if supabase_store.is_supabase_configured():
                    merged = supabase_store.upsert_hidden(incoming)
                else:
                    items = _load_hidden_items()
                    by_id = {str(it.get("video_id")): it for it in items if it.get("video_id")}
                    for v in incoming:
                        vid = str(v.get("video_id") or "").strip()
                        if not vid:
                            continue
                        existing = by_id.get(vid) or {}
                        by_id[vid] = {
                            "video_id": vid,
                            "title": str(v.get("title") or existing.get("title") or vid),
                            "channel_label": str(
                                v.get("channel_label") or v.get("channel_name") or existing.get("channel_label") or ""
                            ),
                            "url": str(v.get("url") or existing.get("url") or f"https://www.youtube.com/watch?v={vid}"),
                            "published_at": str(v.get("published_at") or existing.get("published_at") or ""),
                            "hidden_at": existing.get("hidden_at") or now_iso,
                        }
                    merged = list(by_id.values())
                    _save_hidden_items(merged)
            self._send_json(200, {"ok": True, "items": merged})
            return

        if path == "/api/hidden/restore":
            try:
                payload = self._read_json_body()
            except ValueError as exc:
                self._send_json(400, {"ok": False, "error": str(exc)})
                return
            if payload.get("all") is True:
                with _hidden_lock:
                    if supabase_store.is_supabase_configured():
                        items = supabase_store.restore_hidden(restore_all=True)
                    else:
                        _save_hidden_items([])
                        items = []
            else:
                raw_ids = payload.get("video_ids")
                if not isinstance(raw_ids, list):
                    single = payload.get("video_id")
                    raw_ids = [single] if single else []
                restore_set = {str(x).strip() for x in raw_ids if str(x).strip()}
                with _hidden_lock:
                    if supabase_store.is_supabase_configured():
                        items = supabase_store.restore_hidden(list(restore_set))
                    else:
                        items = [it for it in _load_hidden_items() if str(it.get("video_id")) not in restore_set]
                        _save_hidden_items(items)
            self._send_json(200, {"ok": True, "items": items})
            return

        if path == "/api/config":
            try:
                payload = self._read_json_body()
            except ValueError as exc:
                self._send_json(400, {"ok": False, "error": str(exc)})
                return
            incoming_cfg = payload.get("config")
            if not isinstance(incoming_cfg, dict):
                self._send_json(400, {"ok": False, "error": "config object is required"})
                return
            with _config_lock:
                existing_cfg = supabase_store.load_config() or {}
                next_cfg = dict(existing_cfg)
                for k in ("featured_channels", "collection_channels", "posts_channels"):
                    if isinstance(incoming_cfg.get(k), list):
                        next_cfg[k] = incoming_cfg[k]
                supabase_store.save_config(next_cfg)

            refresh_started = False
            refresh_message = "설정을 저장했습니다."
            if payload.get("trigger_refresh") is True:
                load_dotenv(REPO_ROOT / ".env", override=True)
                with _state_lock:
                    if not _refresh_state["running"]:
                        _refresh_state["running"] = True
                        _refresh_state["started_at"] = utc_iso()
                        _refresh_state["last_error"] = None
                        t = threading.Thread(target=_run_refresh_worker, daemon=True)
                        t.start()
                        refresh_started = True
                        refresh_message = "설정 저장 완료 — 새 영상 수집을 시작했습니다."
                    else:
                        refresh_message = "설정 저장 완료 — 이미 수집이 진행 중입니다."
            self._send_json(
                200,
                {
                    "ok": True,
                    "config": next_cfg,
                    "refresh_started": refresh_started,
                    "refresh_message": refresh_message,
                },
            )
            return

        self._send_json(404, {"ok": False, "error": "Not found"})


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass
    server = ThreadingHTTPServer((HOST, PORT), RadarHandler)
    print(f"YouTube Investment Radar running at http://localhost:{PORT}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down...")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
