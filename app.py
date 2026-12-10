from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
import io
import os
from pathlib import Path
import shutil
import tempfile
import time
from typing import Optional


def _ensure_ascii_ca_bundle() -> None:
    """한글 폴더 경로에서 curl_cffi(yfinance)가 SSL 인증서(cacert.pem)를 못 읽는 오류(curl 77)를 방지합니다."""
    try:
        import certifi

        src = Path(certifi.where())
        if str(src).isascii():
            return
        dst = Path(tempfile.gettempdir()) / "stock_dashboard_cacert.pem"
        if not dst.exists() or dst.stat().st_size != src.stat().st_size:
            shutil.copy2(src, dst)
        if str(dst).isascii():
            os.environ["SSL_CERT_FILE"] = str(dst)
            os.environ["CURL_CA_BUNDLE"] = str(dst)
            os.environ["REQUESTS_CA_BUNDLE"] = str(dst)
    except Exception:  # noqa: BLE001
        pass


_ensure_ascii_ca_bundle()

import altair as alt
import numpy as np
import pandas as pd
import requests
import streamlit as st
import yfinance as yf

try:
    from zoneinfo import ZoneInfo

    US_EASTERN = ZoneInfo("America/New_York")
except Exception:  # noqa: BLE001
    US_EASTERN = timezone(timedelta(hours=-5))

KST = timezone(timedelta(hours=9))
ENV_FILE_PATH = Path(__file__).resolve().parent / ".env"
TOSS_BASE_URL = "https://openapi.tossinvest.com"
TOSS_PRICE_SYMBOLS = ["QQQ", "SOXX", "HYG", "IEF", "SPY", "CIBR"]
FRED_CSV_BASE = "https://fred.stlouisfed.org/graph/fredgraph.csv?id="
_TOSS_TOKEN_CACHE: dict[str, object] = {"client_id": "", "access_token": "", "expires_at": 0.0}

# 핵심 전략 파라미터
TNX_KILL_SWITCH = 5.25
REAL10Y_KILL_SWITCH = 3.0
SOXX_BOX_LOW = 123.40
SOXX_BOX_HIGH = 146.00
SOXX_TRACK_B_LOW = 123.0
SOXX_TRACK_B_HIGH = 125.0
QQQ_TRACK_B_LOW = 608.0
QQQ_TRACK_B_HIGH = 615.0
VOLUME_BREAKOUT_MULT = 1.20
BRENT_WARN_LEVEL = 95.0
BRENT_ALERT_LEVEL = 100.0


# -----------------------------------------------------------------------------
# 페이지 기본 설정
# -----------------------------------------------------------------------------
st.set_page_config(
    page_title="미국 증시 4단계 Waterfall 신호등 대시보드",
    page_icon="🚦",
    layout="wide",
)

# -----------------------------------------------------------------------------
# 스타일 정의 (다크 슬레이트 카드 · 4단계 Waterfall 레이아웃)
# -----------------------------------------------------------------------------
st.markdown(
    """<style>
.section-label {
    font-size: 0.94rem;
    font-weight: 800;
    color: #E2E8F0;
    margin: 0.2rem 0 0.55rem 0;
    letter-spacing: -0.01em;
}
.section-sub {
    font-size: 0.78rem;
    font-weight: 500;
    color: #94A3B8;
    margin-left: 0.45rem;
}
.summary-bar {
    display: flex;
    flex-wrap: wrap;
    gap: 0.6rem;
    align-items: center;
    padding: 0.78rem 1.05rem;
    border-radius: 12px;
    background-color: #1E293B;
    color: #F8FAFC;
    border: 1px solid #334155;
    margin-bottom: 0.85rem;
    font-size: 0.9rem;
}
.summary-pill {
    display: inline-flex;
    align-items: center;
    gap: 0.35rem;
    padding: 0.2rem 0.68rem;
    border-radius: 999px;
    font-weight: 700;
    font-size: 0.83rem;
}
.kill-banner {
    display: flex;
    align-items: center;
    justify-content: space-between;
    flex-wrap: wrap;
    gap: 0.5rem;
    padding: 0.78rem 1.05rem;
    border-radius: 12px;
    background: var(--kb-bg);
    border: 1.5px solid var(--kb-accent);
    color: #F8FAFC;
    margin-bottom: 0.9rem;
}
.kill-banner-title {
    font-size: 0.95rem;
    font-weight: 800;
    color: var(--kb-accent);
}
.kill-banner-desc {
    font-size: 0.8rem;
    color: #E2E8F0;
}
.guide-banner {
    padding: 0.62rem 0.95rem;
    border-radius: 10px;
    background-color: #0F172A;
    border: 1px solid #334155;
    border-left: 4px solid var(--gb-accent, #38BDF8);
    color: #E2E8F0;
    font-size: 0.82rem;
    margin-top: 0.65rem;
    line-height: 1.45;
}
.source-time-grid {
    display: grid;
    grid-template-columns: repeat(3, minmax(0, 1fr));
    gap: 0.65rem;
    width: 100%;
    margin-bottom: 0.95rem;
}
.source-time-card {
    background-color: #0F172A;
    color: #E2E8F0;
    border: 1px solid #334155;
    border-left: 4px solid var(--src-accent, #38BDF8);
    border-radius: 10px;
    padding: 0.56rem 0.85rem;
    box-sizing: border-box;
    display: flex;
    flex-direction: column;
    gap: 0.14rem;
    min-width: 0;
}
.source-time-label {
    font-size: 0.73rem;
    font-weight: 700;
    color: #94A3B8;
}
.source-time-val {
    font-size: 0.85rem;
    font-weight: 800;
    color: #F8FAFC;
    word-break: keep-all;
}
.source-time-sub {
    font-size: 0.69rem;
    color: #CBD5E1;
    word-break: keep-all;
}
.src-badge {
    display: inline-block;
    margin-left: 0.28rem;
    padding: 0.05rem 0.36rem;
    border-radius: 999px;
    font-size: 0.62rem;
    font-weight: 700;
    vertical-align: middle;
}
.src-badge-toss {
    background: rgba(56, 189, 248, 0.16);
    color: #38BDF8;
    border: 1px solid rgba(56, 189, 248, 0.45);
}
.src-badge-yf {
    background: rgba(148, 163, 184, 0.14);
    color: #94A3B8;
    border: 1px solid rgba(148, 163, 184, 0.35);
}
.src-badge-fred {
    background: rgba(167, 139, 250, 0.16);
    color: #C4B5FD;
    border: 1px solid rgba(167, 139, 250, 0.45);
}
.signal-grid-4 {
    display: grid;
    grid-template-columns: repeat(4, minmax(0, 1fr));
    gap: 0.65rem;
    width: 100%;
}
.signal-grid-3 {
    display: grid;
    grid-template-columns: repeat(3, minmax(0, 1fr));
    gap: 0.65rem;
    width: 100%;
}
.signal-grid-2 {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 0.65rem;
    width: 100%;
}
.oil-grid {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 0.7rem;
    width: 100%;
    margin-top: 0.35rem;
}
.oil-card {
    background-color: #1E293B;
    color: #F8FAFC;
    border: 1px solid #334155;
    border-left: 4px solid #38BDF8;
    border-radius: 12px;
    padding: 0.72rem 1rem;
    box-sizing: border-box;
    box-shadow: 0 4px 12px rgba(0, 0, 0, 0.18);
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 0.75rem;
}
.oil-left {
    display: flex;
    flex-direction: column;
    gap: 0.12rem;
    min-width: 0;
}
.oil-name {
    font-size: 0.88rem;
    font-weight: 700;
    color: #F8FAFC;
}
.oil-meta {
    font-size: 0.72rem;
    color: #94A3B8;
}
.oil-right {
    text-align: right;
    flex-shrink: 0;
}
.oil-price {
    font-size: 1.2rem;
    font-weight: 800;
    color: #FFFFFF;
    line-height: 1.2;
}
.oil-delta {
    font-size: 0.75rem;
    font-weight: 600;
    margin-top: 0.1rem;
}
.signal-card {
    background-color: #1E293B;
    color: #F8FAFC;
    border: 1px solid #334155;
    border-top: 4px solid var(--accent-color);
    border-radius: 12px;
    padding: 0.78rem 0.72rem 0.74rem 0.72rem;
    text-align: center;
    box-sizing: border-box;
    box-shadow: 0 4px 12px rgba(0, 0, 0, 0.2);
    display: flex;
    flex-direction: column;
    justify-content: space-between;
    gap: 0.34rem;
    min-width: 0;
}
.card-title {
    font-size: 0.85rem;
    font-weight: 700;
    color: #F8FAFC;
    line-height: 1.28;
    word-break: keep-all;
}
.card-ticker {
    font-size: 0.69rem;
    color: #94A3B8;
    font-family: monospace;
    margin-top: 0.08rem;
}
.traffic-light-wrap {
    display: flex;
    flex-direction: column;
    align-items: center;
    justify-content: center;
    margin: 0.18rem 0;
    gap: 0.28rem;
}
.traffic-bulb {
    width: 34px;
    height: 34px;
    border-radius: 50%;
    background: var(--accent-color);
    box-shadow: 0 0 12px var(--glow-color), inset 0 -3px 6px rgba(0, 0, 0, 0.3), inset 0 3px 6px rgba(255, 255, 255, 0.35);
    border: 2.5px solid rgba(255, 255, 255, 0.2);
    flex-shrink: 0;
}
.status-badge {
    font-size: 0.9rem;
    font-weight: 800;
    color: var(--accent-color);
    letter-spacing: -0.02em;
    line-height: 1.25;
    white-space: nowrap;
}
.metric-value {
    font-size: clamp(1.02rem, 1.35vw, 1.24rem);
    font-weight: 800;
    color: #FFFFFF;
    letter-spacing: -0.02em;
    line-height: 1.2;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
}
.metric-delta {
    font-size: 0.73rem;
    font-weight: 600;
    margin-top: 0.1rem;
    line-height: 1.25;
    word-break: keep-all;
}
.metric-sub {
    font-size: 0.7rem;
    color: #CBD5E1;
    border-top: 1px solid #334155;
    padding-top: 0.42rem;
    margin-top: 0.24rem;
    line-height: 1.4;
    word-break: keep-all;
}
.metric-sub b {
    color: #F8FAFC;
}
.rsi-tag {
    display: inline-block;
    margin-top: 0.22rem;
    padding: 0.08rem 0.42rem;
    border-radius: 999px;
    background-color: rgba(148, 163, 184, 0.14);
    border: 1px solid #475569;
    font-size: 0.66rem;
    font-weight: 700;
    color: #E2E8F0;
}
.stage-grid {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 1rem;
    width: 100%;
    margin-top: 0.4rem;
}
.stage-card {
    background-color: #1E293B;
    color: #F8FAFC;
    border: 1px solid #334155;
    border-left: 6px solid var(--stage-accent);
    border-radius: 14px;
    padding: 1.05rem 1.15rem;
    box-sizing: border-box;
    box-shadow: 0 4px 14px rgba(0, 0, 0, 0.22);
}
.stage-header {
    display: flex;
    align-items: center;
    justify-content: space-between;
    flex-wrap: wrap;
    gap: 0.5rem;
    margin-bottom: 0.8rem;
    padding-bottom: 0.6rem;
    border-bottom: 1px solid #334155;
}
.stage-title {
    font-size: 1.04rem;
    font-weight: 800;
    color: #FFFFFF;
}
.stage-subtitle {
    font-size: 0.78rem;
    color: #94A3B8;
    margin-top: 0.1rem;
}
.stage-badge {
    display: inline-flex;
    align-items: center;
    padding: 0.26rem 0.72rem;
    border-radius: 999px;
    font-size: 0.82rem;
    font-weight: 800;
    background: var(--stage-bg);
    color: var(--stage-accent);
    border: 1px solid var(--stage-accent);
}
.step-list {
    display: flex;
    flex-direction: column;
    gap: 0.55rem;
}
.step-row {
    display: flex;
    align-items: flex-start;
    gap: 0.65rem;
    padding: 0.62rem 0.75rem;
    border-radius: 10px;
    background-color: #0F172A;
    border: 1px solid var(--row-border);
}
.step-icon {
    font-size: 1.05rem;
    line-height: 1.3;
    flex-shrink: 0;
}
.step-body {
    flex: 1;
    min-width: 0;
}
.step-head {
    display: flex;
    align-items: center;
    justify-content: space-between;
    flex-wrap: wrap;
    gap: 0.35rem;
}
.step-name {
    font-size: 0.89rem;
    font-weight: 800;
    color: var(--row-title);
}
.step-alloc {
    font-size: 0.71rem;
    font-weight: 700;
    padding: 0.08rem 0.48rem;
    border-radius: 999px;
    background: rgba(148, 163, 184, 0.14);
    color: #E2E8F0;
    border: 1px solid #475569;
}
.step-target {
    font-size: 0.75rem;
    font-weight: 700;
    color: #38BDF8;
    margin-top: 0.18rem;
}
.step-cond {
    font-size: 0.76rem;
    color: #CBD5E1;
    margin-top: 0.28rem;
    line-height: 1.45;
    word-break: keep-all;
}
.cond-list {
    display: flex;
    flex-direction: column;
    gap: 0.22rem;
    margin-top: 0.22rem;
}
.cond-item {
    display: flex;
    align-items: flex-start;
    gap: 0.36rem;
    font-size: 0.76rem;
    color: #CBD5E1;
    line-height: 1.38;
}
.cond-track-title {
    font-size: 0.74rem;
    font-weight: 800;
    color: #93C5FD;
    margin-top: 0.34rem;
    margin-bottom: 0.08rem;
}
.cond-track-title:first-child {
    margin-top: 0.1rem;
}
.chk-ok {
    color: #4ADE80;
    font-weight: 900;
    flex-shrink: 0;
}
.chk-no {
    color: #F87171;
    font-weight: 900;
    flex-shrink: 0;
}
.action-hero {
    display: flex;
    align-items: center;
    justify-content: space-between;
    flex-wrap: wrap;
    gap: 0.75rem;
    padding: 0.92rem 1.15rem;
    border-radius: 14px;
    background: var(--ah-bg);
    border: 1.5px solid var(--ah-accent);
    box-shadow: 0 4px 14px rgba(0, 0, 0, 0.22);
    margin-bottom: 0.85rem;
}
.action-hero-left {
    display: flex;
    flex-direction: column;
    gap: 0.22rem;
    min-width: 0;
}
.action-hero-label {
    font-size: 0.74rem;
    font-weight: 700;
    color: #94A3B8;
    letter-spacing: 0.01em;
}
.action-hero-verdict {
    font-size: 1.12rem;
    font-weight: 900;
    color: var(--ah-accent);
    line-height: 1.25;
}
.action-hero-sub {
    font-size: 0.79rem;
    color: #E2E8F0;
    word-break: keep-all;
}
.session-pill {
    display: inline-flex;
    align-items: center;
    gap: 0.35rem;
    padding: 0.34rem 0.82rem;
    border-radius: 999px;
    font-size: 0.8rem;
    font-weight: 800;
    white-space: nowrap;
    border: 1.5px solid var(--sp-accent);
    background: var(--sp-bg);
    color: var(--sp-accent);
}
@media (max-width: 1150px) {
    .signal-grid-4 {
        grid-template-columns: repeat(2, minmax(0, 1fr));
    }
}
@media (max-width: 768px) {
    .signal-grid-4,
    .signal-grid-3,
    .signal-grid-2,
    .oil-grid,
    .source-time-grid,
    .stage-grid {
        grid-template-columns: 1fr;
    }
    .signal-card {
        border-top: 1px solid #334155;
        border-left: 6px solid var(--accent-color);
        text-align: left;
    }
    .traffic-light-wrap {
        flex-direction: row;
        justify-content: flex-start;
        gap: 0.7rem;
    }
}
</style>""",
    unsafe_allow_html=True,
)


# -----------------------------------------------------------------------------
# 신호등 색상 팔레트 및 데이터 모델
# -----------------------------------------------------------------------------
SIGNAL_STYLES = {
    "green": {
        "emoji": "🟢",
        "label": "초록불",
        "accent": "#4ADE80",
        "glow": "rgba(74, 222, 128, 0.55)",
        "pill_bg": "rgba(74, 222, 128, 0.18)",
    },
    "yellow": {
        "emoji": "🟡",
        "label": "노란불",
        "accent": "#FACC15",
        "glow": "rgba(250, 204, 21, 0.55)",
        "pill_bg": "rgba(250, 204, 21, 0.2)",
    },
    "red": {
        "emoji": "🔴",
        "label": "빨간불",
        "accent": "#F87171",
        "glow": "rgba(248, 113, 113, 0.55)",
        "pill_bg": "rgba(248, 113, 113, 0.18)",
    },
    "neutral": {
        "emoji": "⚪",
        "label": "대기",
        "accent": "#64748B",
        "glow": "rgba(100, 116, 139, 0.35)",
        "pill_bg": "rgba(100, 116, 139, 0.18)",
    },
    "error": {
        "emoji": "⚪",
        "label": "오류",
        "accent": "#94A3B8",
        "glow": "rgba(148, 163, 184, 0.4)",
        "pill_bg": "rgba(148, 163, 184, 0.18)",
    },
}


@dataclass
class IndicatorResult:
    key: str
    group: str  # "step0" | "step1" | "step2" | "step3"
    title: str
    ticker_used: str
    signal: str  # "green" | "yellow" | "red" | "error"
    status_text: str
    value_str: str
    delta_str: str
    delta_color: str
    detail_html: str
    as_of_date: str
    source: str = "yfinance"  # "toss" | "yfinance" | "fred"
    latest_close: Optional[float] = None
    ma20: Optional[float] = None
    ma50: Optional[float] = None
    ma200: Optional[float] = None
    rsi14: Optional[float] = None
    above_20_2days: bool = False
    low_hold: bool = False
    df: Optional[pd.DataFrame] = None
    error_message: Optional[str] = None


@dataclass
class DataSyncMeta:
    reset_kst: str
    toss_status: str  # "connected" | "unconfigured" | "error"
    toss_data_kst: str
    toss_detail: str
    yf_data_kst: str
    yf_detail: str


# -----------------------------------------------------------------------------
# 한국 시간(KST) · 토스증권 Open API REST · FRED 유틸리티
# -----------------------------------------------------------------------------
def _parse_iso_to_kst(ts_str: Optional[str]) -> Optional[datetime]:
    if not ts_str:
        return None
    try:
        normalized = ts_str.strip().replace("Z", "+00:00")
        dt = datetime.fromisoformat(normalized)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=KST)
        return dt.astimezone(KST)
    except Exception:  # noqa: BLE001
        return None


def _format_kst(dt: Optional[datetime], default: str = "-") -> str:
    if dt is None:
        return default
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=KST)
    return dt.astimezone(KST).strftime("%Y-%m-%d %H:%M:%S KST")


def _format_kst_short(dt: Optional[datetime], default: str = "-") -> str:
    if dt is None:
        return default
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=KST)
    return dt.astimezone(KST).strftime("%m-%d %H:%M KST")


def _to_us_trading_date(dt_kst: Optional[datetime]) -> date:
    """KST 시각을 미국 거래일(데이장 20:00 ET 개시 포함) 날짜로 변환합니다."""
    base = dt_kst if dt_kst is not None else datetime.now(KST)
    ny_dt = base.astimezone(US_EASTERN)
    if ny_dt.hour >= 20:
        return (ny_dt + timedelta(days=1)).date()
    return ny_dt.date()


def _format_kr_volume(volume: float) -> str:
    if abs(volume) >= 10_000:
        return f"{volume / 10_000:,.0f}만 주"
    return f"{volume:,.0f}주"


def _read_dotenv_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.exists():
        return values
    try:
        for raw_line in path.read_text(encoding="utf-8").splitlines():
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


def _load_toss_credentials() -> tuple[str, str]:
    dotenv_vals = _read_dotenv_file(ENV_FILE_PATH)
    client_id = dotenv_vals.get("TOSS_CLIENT_ID") or os.environ.get("TOSS_CLIENT_ID", "")
    client_secret = dotenv_vals.get("TOSS_CLIENT_SECRET") or os.environ.get("TOSS_CLIENT_SECRET", "")
    if not client_id or not client_secret:
        try:
            client_id = client_id or str(st.secrets.get("TOSS_CLIENT_ID", ""))
            client_secret = client_secret or str(st.secrets.get("TOSS_CLIENT_SECRET", ""))
        except Exception:  # noqa: BLE001
            pass
    return client_id.strip(), client_secret.strip()


def _get_toss_access_token(client_id: str, client_secret: str, force_refresh: bool = False) -> str:
    now = time.time()
    cached_id = str(_TOSS_TOKEN_CACHE.get("client_id", ""))
    cached_token = str(_TOSS_TOKEN_CACHE.get("access_token", ""))
    expires_at = float(_TOSS_TOKEN_CACHE.get("expires_at", 0.0))

    if not force_refresh and cached_token and cached_id == client_id and now < expires_at - 120:
        return cached_token

    resp = requests.post(
        f"{TOSS_BASE_URL}/oauth2/token",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        data={
            "grant_type": "client_credentials",
            "client_id": client_id,
            "client_secret": client_secret,
        },
        timeout=10,
    )
    if resp.status_code == 403:
        raise PermissionError("허용 IP 미등록 (토스 WTS [설정 > Open API > 허용 IP 관리] 확인)")
    if resp.status_code in (400, 401):
        raise PermissionError("토스 API 인증 실패 (.env의 CLIENT_ID / CLIENT_SECRET 확인)")
    resp.raise_for_status()

    payload = resp.json()
    token = payload.get("access_token")
    expires_in = int(payload.get("expires_in", 3600))
    if not token:
        raise ValueError("토스 API 토큰 응답에 access_token이 없습니다.")

    _TOSS_TOKEN_CACHE["client_id"] = client_id
    _TOSS_TOKEN_CACHE["access_token"] = token
    _TOSS_TOKEN_CACHE["expires_at"] = now + expires_in
    return str(token)


def _toss_get_json(path: str, params: dict, client_id: str, client_secret: str) -> dict:
    token = _get_toss_access_token(client_id, client_secret, force_refresh=False)
    headers = {"Authorization": f"Bearer {token}"}
    resp = requests.get(f"{TOSS_BASE_URL}{path}", headers=headers, params=params, timeout=10)

    if resp.status_code == 401:
        token = _get_toss_access_token(client_id, client_secret, force_refresh=True)
        headers = {"Authorization": f"Bearer {token}"}
        resp = requests.get(f"{TOSS_BASE_URL}{path}", headers=headers, params=params, timeout=10)

    if resp.status_code == 403:
        raise PermissionError("허용 IP 미등록 (토스 WTS [설정 > Open API > 허용 IP 관리] 확인)")
    if resp.status_code == 429:
        raise RuntimeError("토스 API 요청 한도 초과 (잠시 후 다시 리셋해 주세요)")
    resp.raise_for_status()
    return resp.json()


def _fetch_toss_live_bundle() -> dict:
    """토스증권 Open API로 핵심 미국 ETF 6종 실시간 현재가와 SOXX/QQQ 일봉 거래량을 조회합니다."""
    client_id, client_secret = _load_toss_credentials()
    if not client_id or not client_secret:
        return {
            "status": "unconfigured",
            "status_message": ".env 파일에 TOSS_CLIENT_ID / TOSS_CLIENT_SECRET 입력 시 자동 연동",
            "quotes": {},
            "candles": {},
            "latest_data_kst": None,
        }

    try:
        prices_payload = _toss_get_json(
            "/api/v1/prices",
            {"symbols": ",".join(TOSS_PRICE_SYMBOLS)},
            client_id,
            client_secret,
        )
        quotes: dict[str, dict] = {}
        timestamps: list[datetime] = []

        for row in prices_payload.get("result", []) or []:
            sym = str(row.get("symbol", "")).upper()
            raw_price = row.get("lastPrice")
            if not sym or raw_price is None:
                continue
            ts_kst = _parse_iso_to_kst(row.get("timestamp"))
            if ts_kst is not None:
                timestamps.append(ts_kst)
            quotes[sym] = {
                "price": float(raw_price),
                "timestamp_kst": ts_kst,
                "currency": str(row.get("currency", "USD")),
            }

        candle_map: dict[str, list[dict]] = {}
        for vol_sym in ("SOXX", "QQQ"):
            try:
                candle_payload = _toss_get_json(
                    "/api/v1/candles",
                    {"symbol": vol_sym, "interval": "1d", "count": 2},
                    client_id,
                    client_secret,
                )
                candles = (candle_payload.get("result") or {}).get("candles") or []
                if candles:
                    candle_map[vol_sym] = [
                        {
                            "volume": float(c.get("volume", 0)),
                            "timestamp_kst": _parse_iso_to_kst(c.get("timestamp")),
                        }
                        for c in candles[:2]
                    ]
            except Exception:  # noqa: BLE001
                continue

        latest_data_kst = max(timestamps) if timestamps else None
        return {
            "status": "connected",
            "status_message": f"미국 ETF {len(quotes)}종 실시간 연동 (데이장·프리·정규·애프터)",
            "quotes": quotes,
            "candles": candle_map,
            "latest_data_kst": latest_data_kst,
        }
    except Exception as exc:  # noqa: BLE001
        return {
            "status": "error",
            "status_message": f"연동 오류 → yfinance 대체 ({exc})",
            "quotes": {},
            "candles": {},
            "latest_data_kst": None,
        }


def _overlay_toss_price(df: pd.DataFrame, quote: dict) -> pd.DataFrame:
    """yfinance 3년 일봉 데이터에 토스 API 실시간 현재가를 마지막 거래일로 반영합니다."""
    out = df.copy()
    live_price = float(quote["price"])
    trade_date = _to_us_trading_date(quote.get("timestamp_kst"))
    target_ts = pd.Timestamp(trade_date)
    last_ts = pd.Timestamp(out.index[-1]).normalize()

    if target_ts > last_ts:
        new_row = {col: float("nan") for col in out.columns}
        new_row["Close"] = live_price
        out.loc[target_ts] = new_row
    else:
        out.iloc[-1, out.columns.get_loc("Close")] = live_price

    out.index.name = "Date"
    return out


def _download_fred_series(series_id: str) -> pd.DataFrame:
    """세인트루이스 연준(FRED) 공개 CSV에서 API 키 없이 시계열 데이터를 가져옵니다."""
    resp = requests.get(f"{FRED_CSV_BASE}{series_id}", timeout=10)
    resp.raise_for_status()
    raw = pd.read_csv(io.StringIO(resp.text))
    if raw.shape[1] < 2:
        raise ValueError(f"FRED({series_id}) CSV 형식이 올바르지 않습니다.")
    date_col, val_col = raw.columns[0], raw.columns[1]
    raw[date_col] = pd.to_datetime(raw[date_col], errors="coerce")
    raw[val_col] = pd.to_numeric(raw[val_col], errors="coerce")
    cleaned = raw.dropna(subset=[date_col, val_col]).copy()
    if cleaned.empty:
        raise ValueError(f"FRED({series_id}) 유효 데이터가 없습니다.")
    df = pd.DataFrame({"Close": cleaned[val_col].values}, index=cleaned[date_col]).sort_index()
    df.index.name = "Date"
    return df


def _get_yfinance_latest_kst(tickers: list[str]) -> Optional[datetime]:
    """yfinance 5분봉 최신 틱 시각을 한국 시간(KST)으로 조회합니다."""
    latest_dt: Optional[datetime] = None
    for symbol in tickers:
        try:
            intraday = yf.Ticker(symbol).history(period="5d", interval="5m", auto_adjust=False)
            if intraday is not None and not intraday.empty:
                ts = intraday.index[-1]
                dt = ts.to_pydatetime() if hasattr(ts, "to_pydatetime") else ts
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=US_EASTERN)
                dt_kst = dt.astimezone(KST)
                if latest_dt is None or dt_kst > latest_dt:
                    latest_dt = dt_kst
                break
        except Exception:  # noqa: BLE001
            continue
    return latest_dt


# -----------------------------------------------------------------------------
# 데이터 수집 및 보조 지표 계산 함수
# -----------------------------------------------------------------------------
def _download_history(tickers: list[str], period: str = "3y") -> tuple[str, pd.DataFrame]:
    last_error: Optional[Exception] = None
    for symbol in tickers:
        try:
            df = yf.Ticker(symbol).history(period=period, interval="1d", auto_adjust=False)
            if df is not None and not df.empty and "Close" in df.columns:
                if isinstance(df.columns, pd.MultiIndex):
                    df.columns = df.columns.get_level_values(0)
                keep_cols = ["Close"]
                if "Volume" in df.columns:
                    keep_cols.append("Volume")
                df = df[keep_cols].dropna(subset=["Close"]).copy()
                if not df.empty:
                    if getattr(df.index, "tz", None) is not None:
                        df.index = df.index.tz_localize(None)
                    df.index.name = "Date"
                    return symbol, df
        except Exception as exc:  # noqa: BLE001
            last_error = exc

    joined = ", ".join(tickers)
    raise ValueError(f"데이터를 불러오지 못했습니다 ({joined}). {last_error or ''}".strip())


def _calculate_rsi(close: pd.Series, period: int = 14) -> pd.Series:
    delta = close.diff()
    gain = delta.clip(lower=0.0)
    loss = -delta.clip(upper=0.0)
    avg_gain = gain.ewm(alpha=1.0 / period, min_periods=period, adjust=False).mean()
    avg_loss = loss.ewm(alpha=1.0 / period, min_periods=period, adjust=False).mean()
    rs = avg_gain / avg_loss.replace(0.0, float("nan"))
    rsi = 100.0 - (100.0 / (1.0 + rs))
    rsi = rsi.where(~((avg_loss == 0.0) & (avg_gain > 0.0)), 100.0)
    rsi = rsi.where(~((avg_loss == 0.0) & (avg_gain == 0.0)), 50.0)
    return rsi


def _build_ratio_df(num_df: pd.DataFrame, den_df: pd.DataFrame) -> pd.DataFrame:
    merged = pd.concat(
        [num_df["Close"].rename("Num"), den_df["Close"].rename("Den")],
        axis=1,
        join="inner",
    ).dropna()
    merged = merged[merged["Den"] != 0]
    if merged.empty:
        raise ValueError("비율 계산을 위한 공통 거래일 데이터가 없습니다.")
    ratio_df = pd.DataFrame({"Close": merged["Num"] / merged["Den"]}, index=merged.index)

    latest_num_date = num_df.index[-1]
    latest_den_date = den_df.index[-1]
    max_live_date = max(latest_num_date, latest_den_date)
    latest_den_val = float(den_df["Close"].iloc[-1])
    if max_live_date > ratio_df.index[-1] and latest_den_val != 0:
        ratio_df.loc[max_live_date] = float(num_df["Close"].iloc[-1]) / latest_den_val

    ratio_df.index.name = "Date"
    return ratio_df


def _make_error_record(key: str, group: str, title: str, ticker: str, exc: Exception) -> dict:
    return {
        "key": key,
        "group": group,
        "title": title,
        "ticker_used": ticker,
        "signal": "error",
        "status_text": "수신 실패",
        "value_str": "-",
        "delta_str": "-",
        "delta_color": "#94A3B8",
        "detail_html": f"오류: {exc}",
        "as_of_date": "-",
        "source": "yfinance",
        "latest_close": None,
        "ma20": None,
        "ma50": None,
        "ma200": None,
        "rsi14": None,
        "above_20_2days": False,
        "low_hold": False,
        "df": None,
        "error_message": str(exc),
    }


def _daily_change(df: pd.DataFrame) -> tuple[float, float, float, str, str, str]:
    latest = float(df["Close"].iloc[-1])
    prev = float(df["Close"].iloc[-2]) if len(df) >= 2 else latest
    diff = latest - prev
    pct = (diff / prev * 100.0) if prev != 0 else 0.0
    delta_color = "#4ADE80" if diff > 0 else ("#F87171" if diff < 0 else "#CBD5E1")
    sign = "+" if diff > 0 else ""
    as_of = df.index[-1].strftime("%Y-%m-%d")
    return latest, diff, pct, delta_color, sign, as_of


def _compute_us_session_state(now_kst: Optional[datetime] = None) -> dict:
    """미국 증시 현재 세션(정규장 진행 중 / 프리·데이장 미확정 / 정규장 종가 확정)과 정규장 경과 비율을 계산합니다."""
    ref_kst = now_kst if now_kst is not None else datetime.now(KST)
    ny = ref_kst.astimezone(US_EASTERN)
    wd = ny.weekday()  # 0=Mon .. 4=Fri, 5=Sat, 6=Sun
    mins = ny.hour * 60 + ny.minute

    # 평일 정규장: 09:30 (570) ~ 16:00 (960) ET
    if wd <= 4 and 570 <= mins < 960:
        elapsed_min = max(15.0, float(mins - 570))
        progress = min(1.0, elapsed_min / 390.0)
        return {
            "mode": "regular_live",
            "is_confirmed": False,
            "badge_text": "🟡 [장중 미확정 — 매매 보류]",
            "badge_desc": f"미국 정규장 진행 중 ({progress * 100:.0f}% 경과 · 종가 확정 전 휩소 주의)",
            "accent": "#FACC15",
            "bg": "rgba(250, 204, 21, 0.16)",
            "progress": progress,
            "us_date": ny.date(),
        }

    # 평일 프리마켓: 04:00 (240) ~ 09:30 (570) ET
    if wd <= 4 and 240 <= mins < 570:
        return {
            "mode": "premarket",
            "is_confirmed": False,
            "badge_text": "🟡 [장중 미확정 — 매매 보류]",
            "badge_desc": "프리마켓 호가 반영 중 · 정규장 종가 확정 전 판정 대기",
            "accent": "#FACC15",
            "bg": "rgba(250, 204, 21, 0.16)",
            "progress": None,
            "us_date": ny.date(),
        }

    # 야간 데이장: 일 20:00~24:00, 월~목 20:00~24:00, 월~금 00:00~04:00 ET
    is_daymarket = (wd == 6 and mins >= 1200) or (wd <= 3 and mins >= 1200) or (wd <= 4 and mins < 240)
    if is_daymarket:
        return {
            "mode": "daymarket",
            "is_confirmed": False,
            "badge_text": "🟡 [데이장 미확정 — 매매 보류]",
            "badge_desc": "야간 데이장 시세 반영 중 · 미국 정규장 종가 확정 아님",
            "accent": "#FACC15",
            "bg": "rgba(250, 204, 21, 0.16)",
            "progress": None,
            "us_date": _to_us_trading_date(ref_kst),
        }

    # 정규장 마감 후(애프터·주말): 종가 확정 상태
    return {
        "mode": "confirmed_close",
        "is_confirmed": True,
        "badge_text": "🟢 [정규장 종가 확정]",
        "badge_desc": "미국 정규장 마감 확정 데이터 기준 · 최종 매매 판정 가능",
        "accent": "#4ADE80",
        "bg": "rgba(74, 222, 128, 0.16)",
        "progress": 1.0,
        "us_date": ny.date(),
    }


def _compute_volume_ratio(
    df: pd.DataFrame,
    toss_candles_list: Optional[list[dict]],
    session_state: dict,
) -> dict:
    """장중 경과 시간 보정(예상 거래량 배수) 또는 직전 마감 확정 거래량 배수를 계산합니다."""
    if "Volume" not in df.columns:
        raise ValueError("거래량 데이터를 불러오지 못했습니다.")
    valid_vols = df["Volume"].dropna()
    valid_vols = valid_vols[valid_vols > 0]
    if len(valid_vols) < 21:
        raise ValueError("20일 평균 거래량 계산에 필요한 데이터가 부족합니다.")

    mode = session_state["mode"]
    progress = session_state.get("progress")
    us_today_str = session_state["us_date"].strftime("%Y-%m-%d")

    latest_vol: Optional[float] = None
    as_of = valid_vols.index[-1].strftime("%Y-%m-%d")
    src = "yfinance"
    is_projected = False
    raw_intraday_vol: Optional[float] = None

    if toss_candles_list:
        c0 = toss_candles_list[0]
        c0_vol = float(c0.get("volume", 0))
        c0_ts: Optional[datetime] = c0.get("timestamp_kst")
        c0_day = c0_ts.strftime("%Y-%m-%d") if c0_ts is not None else as_of

        if mode == "regular_live" and progress is not None and c0_vol > 0 and c0_day >= us_today_str:
            # 미국 정규장 진행 중: 누적 거래량을 장 경과 비율로 환산해 종가 예상 거래량 계산
            raw_intraday_vol = c0_vol
            latest_vol = c0_vol / progress
            as_of = c0_day
            src = "toss"
            is_projected = True
        elif mode in ("premarket", "daymarket") and c0_day >= us_today_str and len(toss_candles_list) >= 2:
            # 프리·데이장에 새 날짜 소량 봉이 생성된 경우 직전 정규장 마감 확정 거래량 사용
            c1 = toss_candles_list[1]
            c1_vol = float(c1.get("volume", 0))
            if c1_vol > 0:
                latest_vol = c1_vol
                c1_ts: Optional[datetime] = c1.get("timestamp_kst")
                as_of = c1_ts.strftime("%Y-%m-%d") if c1_ts is not None else as_of
                src = "toss"
        elif c0_vol > 0:
            latest_vol = c0_vol
            as_of = c0_day
            src = "toss"

    if latest_vol is None:
        latest_vol = float(valid_vols.iloc[-1])
        as_of = valid_vols.index[-1].strftime("%Y-%m-%d")
        src = "yfinance"

    last_yf_day = valid_vols.index[-1].strftime("%Y-%m-%d")
    if as_of == last_yf_day:
        vol_ma20 = float(valid_vols.iloc[-21:-1].mean())
    else:
        vol_ma20 = float(valid_vols.iloc[-20:].mean())

    if vol_ma20 <= 0:
        raise ValueError("20일 평균 거래량이 0입니다.")

    ratio = latest_vol / vol_ma20
    return {
        "effective_vol": latest_vol,
        "raw_intraday_vol": raw_intraday_vol,
        "vol_ma20": vol_ma20,
        "ratio": ratio,
        "as_of": as_of,
        "source": src,
        "is_projected": is_projected,
        "progress_pct": (progress * 100.0) if (is_projected and progress is not None) else None,
    }


@st.cache_data(ttl=1800, show_spinner=False)
def _fetch_raw_indicators() -> tuple[list[dict], dict[str, dict], dict]:
    """4단계 Waterfall 핵심 지표 + 참고용(WTI·브렌트유 알람·비트코인) 데이터를 수집합니다."""
    toss_bundle = _fetch_toss_live_bundle()
    toss_quotes: dict[str, dict] = toss_bundle.get("quotes", {})
    toss_candles: dict[str, list[dict]] = toss_bundle.get("candles", {})
    session_state = _compute_us_session_state(toss_bundle.get("latest_data_kst") or datetime.now(KST))

    downloaded: dict[str, tuple[str, pd.DataFrame, str, Optional[datetime]]] = {}
    download_errors: dict[str, Exception] = {}

    def get_series(
        cache_key: str,
        tickers: list[str],
        allow_toss: bool = False,
    ) -> tuple[str, pd.DataFrame, str, Optional[datetime]]:
        if cache_key in downloaded:
            return downloaded[cache_key]
        if cache_key in download_errors:
            raise download_errors[cache_key]
        try:
            symbol, df = _download_history(tickers, period="3y")
            source = "yfinance"
            live_ts_kst: Optional[datetime] = None
            if allow_toss and symbol.upper() in toss_quotes:
                quote = toss_quotes[symbol.upper()]
                df = _overlay_toss_price(df, quote)
                source = "toss"
                live_ts_kst = quote.get("timestamp_kst")
            res = (symbol, df, source, live_ts_kst)
            downloaded[cache_key] = res
            return res
        except Exception as exc:  # noqa: BLE001
            download_errors[cache_key] = exc
            raise

    records: list[dict] = []
    reference_quotes: dict[str, dict] = {}
    fred_latest_dates: list[str] = []

    # =========================================================================
    # STEP 0 [비상 차단기 — Kill Switch] (3개)
    # =========================================================================
    # 1) 미 10년 명목금리 (^TNX) — Kill Switch: ≥ 5.25%
    try:
        symbol, df, src, _ = get_series("tnx", ["^TNX"])
        latest, diff, pct, delta_color, sign, as_of = _daily_change(df)
        if latest >= TNX_KILL_SWITCH:
            signal, status_text = "red", "차단기 발동 (≥5.25%)"
        elif latest > 5.0:
            signal, status_text = "yellow", "경계 (5.0~5.25%)"
        elif latest > 4.7:
            signal, status_text = "yellow", "안정 (4.7~5.0%)"
        else:
            signal, status_text = "green", "통과 (≤4.7%)"
        records.append(
            {
                "key": "tnx",
                "group": "step0",
                "title": "미 10년 명목금리",
                "ticker_used": symbol,
                "signal": signal,
                "status_text": status_text,
                "value_str": f"{latest:.2f}%",
                "delta_str": f"{sign}{diff:.2f}%p ({sign}{pct:.2f}%)",
                "delta_color": delta_color,
                "detail_html": f"차단선: <b>&lt; 5.25%</b> 통과 · ≥ 5.25% 즉시 중단<br>기준일: {as_of}",
                "as_of_date": as_of,
                "source": src,
                "latest_close": latest,
                "ma20": None,
                "ma50": None,
                "ma200": None,
                "rsi14": None,
                "above_20_2days": False,
                "low_hold": False,
                "df": df,
                "error_message": None,
            }
        )
    except Exception as exc:  # noqa: BLE001
        records.append(_make_error_record("tnx", "step0", "미 10년 명목금리", "^TNX", exc))

    # 2) 미 10년 실질금리 (FRED DFII10) — Kill Switch: ≥ 3.0% (주간·배경 확인용)
    try:
        df = _download_fred_series("DFII10")
        latest, diff, pct, _, sign, as_of = _daily_change(df)
        fred_latest_dates.append(as_of)
        dir_txt = "하락(꺾임)" if diff < 0 else ("상승" if diff > 0 else "보합")
        if latest >= REAL10Y_KILL_SWITCH:
            signal, status_text = "red", "차단기 발동 (≥3.0%)"
        elif latest >= 2.9:
            signal, status_text = "yellow", "경계 (2.9~3.0%)"
        else:
            signal, status_text = "green", "통과 (<2.9%)"
        records.append(
            {
                "key": "real10y",
                "group": "step0",
                "title": "미 10년 실질금리",
                "ticker_used": "FRED DFII10",
                "signal": signal,
                "status_text": status_text,
                "value_str": f"{latest:.2f}%",
                "delta_str": f"{sign}{diff:.2f}%p · {dir_txt}",
                "delta_color": "#4ADE80" if diff < 0 else ("#F87171" if diff > 0 else "#CBD5E1"),
                "detail_html": f"차단선: <b>&lt; 3.0%</b> (1~2일 시차 · 주간/배경용)<br>FRED 기준일: {as_of}",
                "as_of_date": as_of,
                "source": "fred",
                "latest_close": latest,
                "ma20": None,
                "ma50": None,
                "ma200": None,
                "rsi14": None,
                "above_20_2days": False,
                "low_hold": False,
                "df": df,
                "error_message": None,
            }
        )
    except Exception as exc:  # noqa: BLE001
        records.append(_make_error_record("real10y", "step0", "미 10년 실질금리", "FRED DFII10", exc))

    # 3) 엔/달러 환율 (USD/JPY · JPY=X) — 12/18 BOJ까지 한시 유지
    try:
        symbol, raw_df, src, _ = get_series("usdjpy", ["JPY=X"])
        df = raw_df.copy()
        df["MA20"] = df["Close"].rolling(window=20).mean()
        latest, diff, pct, delta_color, sign, as_of = _daily_change(df)
        ma20 = float(df["MA20"].iloc[-1])
        if pd.isna(ma20):
            raise ValueError("20일 이동평균선 계산에 필요한 데이터가 부족합니다.")
        gap_pct = (latest - ma20) / ma20 * 100.0
        gap_sign = "+" if gap_pct >= 0 else ""
        if pct <= -1.0 or gap_pct <= -1.5:
            signal, status_text = "red", "엔화 급강세 경보"
        elif latest < ma20:
            signal, status_text = "yellow", "엔화 강세 관찰"
        else:
            signal, status_text = "green", "엔캐리 안정"
        records.append(
            {
                "key": "usdjpy",
                "group": "step0",
                "title": "엔/달러 (12/18 한시)",
                "ticker_used": "USD/JPY (JPY=X)",
                "signal": signal,
                "status_text": status_text,
                "value_str": f"¥{latest:,.2f}",
                "delta_str": f"{sign}{diff:,.2f} ({sign}{pct:.2f}%)",
                "delta_color": delta_color,
                "detail_html": (
                    f"20일선: <b>¥{ma20:,.2f}</b> ({gap_sign}{gap_pct:.2f}%)<br>"
                    f"12/18 BOJ까지 한시 · 급락(-1%↓) 경보 | {as_of}"
                ),
                "as_of_date": as_of,
                "source": src,
                "latest_close": latest,
                "ma20": ma20,
                "ma50": None,
                "ma200": None,
                "rsi14": None,
                "above_20_2days": False,
                "low_hold": False,
                "df": df,
                "error_message": None,
            }
        )
    except Exception as exc:  # noqa: BLE001
        records.append(_make_error_record("usdjpy", "step0", "엔/달러 (12/18 한시)", "USD/JPY (JPY=X)", exc))

    # =========================================================================
    # STEP 1 [진입 허가 — 살 것인가, 말 것인가] (4개)
    # =========================================================================
    # 4) VIX 지수 (^VIX)
    try:
        symbol, df, src, _ = get_series("vix", ["^VIX"])
        latest, diff, pct, delta_color, sign, as_of = _daily_change(df)
        if latest <= 25.0:
            signal, status_text = "green", "안전 (≤25)"
        else:
            signal, status_text = "red", "공포 경고 (>25)"
        records.append(
            {
                "key": "vix",
                "group": "step1",
                "title": "VIX 지수",
                "ticker_used": symbol,
                "signal": signal,
                "status_text": status_text,
                "value_str": f"{latest:,.2f}",
                "delta_str": f"{sign}{diff:,.2f} ({sign}{pct:.2f}%)",
                "delta_color": delta_color,
                "detail_html": f"기준: ≤ 25 진입 허용 / &gt; 25 경계<br>기준일: {as_of}",
                "as_of_date": as_of,
                "source": src,
                "latest_close": latest,
                "ma20": None,
                "ma50": None,
                "ma200": None,
                "rsi14": None,
                "above_20_2days": False,
                "low_hold": False,
                "df": df,
                "error_message": None,
            }
        )
    except Exception as exc:  # noqa: BLE001
        records.append(_make_error_record("vix", "step1", "VIX 지수", "^VIX", exc))

    # 5) 신용 위험 필터 (HYG / IEF — 20일선 + 직전 20일 저점 유지)
    try:
        _, hyg_df, hyg_src, hyg_ts = get_series("hyg", ["HYG"], allow_toss=True)
        _, ief_df, ief_src, ief_ts = get_series("ief", ["IEF"], allow_toss=True)
        df = _build_ratio_df(hyg_df, ief_df)
        df["MA20"] = df["Close"].rolling(window=20).mean()
        latest, diff, pct, delta_color, sign, as_of = _daily_change(df)
        ma20 = float(df["MA20"].iloc[-1])
        if pd.isna(ma20):
            raise ValueError("20일 이동평균선 계산에 필요한 데이터가 부족합니다.")
        prev_20_low = float(df["Close"].iloc[-21:-1].min()) if len(df) >= 21 else float(df["Close"].min())
        low_hold = latest >= prev_20_low
        gap_pct = (latest - ma20) / ma20 * 100.0
        gap_sign = "+" if gap_pct >= 0 else ""

        if latest >= ma20 and low_hold:
            signal, status_text = "green", "신용 안전"
        elif low_hold:
            signal, status_text = "yellow", "저점 지지 (탐색)"
        else:
            signal, status_text = "red", "신용 경계 (이탈)"

        ratio_src = "toss" if (hyg_src == "toss" or ief_src == "toss") else "yfinance"
        ts_candidates = [t for t in (hyg_ts, ief_ts) if t is not None]
        time_tag = _format_kst_short(max(ts_candidates)) if ratio_src == "toss" and ts_candidates else as_of
        low_txt = "직전 20일 저점 유지 ✓" if low_hold else "직전 20일 저점 이탈 ✗"
        records.append(
            {
                "key": "hyg_ief",
                "group": "step1",
                "title": "신용 위험 필터",
                "ticker_used": "HYG / IEF",
                "signal": signal,
                "status_text": status_text,
                "value_str": f"{latest:.4f}",
                "delta_str": f"{sign}{diff:.4f} ({sign}{pct:.2f}%)",
                "delta_color": delta_color,
                "detail_html": (
                    f"20일선: <b>{ma20:.4f}</b> ({gap_sign}{gap_pct:.2f}%)<br>"
                    f"{low_txt} | {time_tag}"
                ),
                "as_of_date": as_of,
                "source": ratio_src,
                "latest_close": latest,
                "ma20": ma20,
                "ma50": None,
                "ma200": None,
                "rsi14": None,
                "above_20_2days": False,
                "low_hold": low_hold,
                "df": df,
                "error_message": None,
            }
        )
    except Exception as exc:  # noqa: BLE001
        records.append(_make_error_record("hyg_ief", "step1", "신용 위험 필터", "HYG / IEF", exc))

    # 6) 나스닥100 (QQQ) & 7) 반도체 (SOXX) — 토스 실시간 기준 2개로 통일 (20·50·200일선)
    core_etf_specs = [
        ("qqq", "나스닥100 (QQQ)", ["QQQ"]),
        ("soxx", "반도체 (SOXX)", ["SOXX"]),
    ]
    for key, title, tickers in core_etf_specs:
        try:
            symbol, raw_df, src, live_ts_kst = get_series(key, tickers, allow_toss=True)
            df = raw_df.copy()
            df["MA20"] = df["Close"].rolling(window=20).mean()
            df["MA50"] = df["Close"].rolling(window=50).mean()
            df["MA200"] = df["Close"].rolling(window=200).mean()
            df["RSI14"] = _calculate_rsi(df["Close"], period=14)

            latest, diff, pct, delta_color, sign, as_of = _daily_change(df)
            ma20 = float(df["MA20"].iloc[-1])
            ma50 = float(df["MA50"].iloc[-1])
            ma200 = float(df["MA200"].iloc[-1])
            rsi14 = float(df["RSI14"].iloc[-1])

            if pd.isna(ma200):
                raise ValueError("200일 이동평균선 계산에 필요한 데이터가 부족합니다.")

            # 2일 연속 20일선 종가 안착 여부
            prev_close = float(df["Close"].iloc[-2]) if len(df) >= 2 else latest
            prev_ma20 = float(df["MA20"].iloc[-2]) if len(df) >= 2 and not pd.isna(df["MA20"].iloc[-2]) else ma20
            above_20_today = latest > ma20
            above_20_2days = above_20_today and (prev_close > prev_ma20)

            low_ma = min(ma50, ma200)
            high_ma = max(ma50, ma200)
            ok20 = latest > ma20
            ok50 = latest > ma50
            ok200 = latest > ma200

            gap20_pct = (latest - ma20) / ma20 * 100.0
            gap50_pct = (latest - ma50) / ma50 * 100.0
            gap200_pct = (latest - ma200) / ma200 * 100.0
            g20_s = "+" if gap20_pct >= 0 else ""
            g50_s = "+" if gap50_pct >= 0 else ""
            g200_s = "+" if gap200_pct >= 0 else ""

            if key == "soxx":
                if latest >= SOXX_BOX_HIGH and latest > high_ma:
                    signal, status_text = "green", "박스·추세 완성"
                elif latest >= SOXX_BOX_HIGH:
                    signal, status_text = "green", "박스 상단 돌파"
                elif latest > low_ma:
                    signal, status_text = "yellow", "1차 돌파 (min선↑)"
                elif SOXX_TRACK_B_LOW <= latest <= SOXX_TRACK_B_HIGH:
                    signal, status_text = "yellow", "트랙B 투매 저점"
                elif latest < SOXX_BOX_LOW:
                    signal, status_text = "red", "박스 하단 이탈"
                else:
                    signal, status_text = "red", "이평선 하회 (박스 내)"
                box_line = "<br>큰 박스권: <b>$123.40 ~ $146.00</b>"
            else:
                if latest > high_ma:
                    signal, status_text = "green", "추세 완성 (max선↑)"
                elif latest > low_ma:
                    signal, status_text = "yellow", "1차 돌파 (min선↑)"
                elif QQQ_TRACK_B_LOW <= latest <= QQQ_TRACK_B_HIGH:
                    signal, status_text = "yellow", "트랙B 투매 저점"
                else:
                    signal, status_text = "red", "이평선 하회"
                box_line = ""

            rsi_str = f"{rsi14:.1f}" if not pd.isna(rsi14) else "-"
            time_line = (
                f"토스: {_format_kst_short(live_ts_kst)}"
                if src == "toss" and live_ts_kst is not None
                else f"기준일: {as_of}"
            )
            c20 = '<span class="chk-ok">✔</span>' if ok20 else '<span class="chk-no">✘</span>'
            c2d = '<span class="chk-ok">✔</span>' if above_20_2days else '<span class="chk-no">✘</span>'
            c50 = '<span class="chk-ok">✔</span>' if ok50 else '<span class="chk-no">✘</span>'
            c200 = '<span class="chk-ok">✔</span>' if ok200 else '<span class="chk-no">✘</span>'
            detail_html = (
                f"20일: <b>${ma20:,.2f}</b> ({g20_s}{gap20_pct:.1f}%) {c20} · 2일{c2d}<br>"
                f"50일: <b>${ma50:,.2f}</b> ({g50_s}{gap50_pct:.1f}%) {c50}<br>"
                f"200일: <b>${ma200:,.2f}</b> ({g200_s}{gap200_pct:.1f}%) {c200}"
                f"{box_line}<br>"
                f"{time_line} <span class=\"rsi-tag\">RSI {rsi_str}</span>"
            )

            records.append(
                {
                    "key": key,
                    "group": "step1",
                    "title": title,
                    "ticker_used": f"{symbol} (20·50·200일)",
                    "signal": signal,
                    "status_text": status_text,
                    "value_str": f"${latest:,.2f}",
                    "delta_str": f"{sign}{diff:,.2f} ({sign}{pct:.2f}%)",
                    "delta_color": delta_color,
                    "detail_html": detail_html,
                    "as_of_date": as_of,
                    "source": src,
                    "latest_close": latest,
                    "ma20": ma20,
                    "ma50": ma50,
                    "ma200": ma200,
                    "rsi14": rsi14 if not pd.isna(rsi14) else None,
                    "above_20_2days": above_20_2days,
                    "low_hold": False,
                    "df": df,
                    "error_message": None,
                }
            )
        except Exception as exc:  # noqa: BLE001
            records.append(_make_error_record(key, "step1", title, tickers[0], exc))

    # =========================================================================
    # STEP 2 [종목 선택 — 무엇을 살 것인가] (3개: QQQ/SPY, SOXX/QQQ, CIBR/QQQ)
    # =========================================================================
    ratio_specs = [
        ("qqq_spy", "기술주 상대강도", "QQQ", "qqq", "SPY", "spy", "기술주 주도", "기술주 약세", "S&amp;P → 기술주 가속 여부"),
        ("soxx_qqq", "반도체 상대강도", "SOXX", "soxx", "QQQ", "qqq", "반도체 비중 확대", "빅테크·SW 우선", "위: 반도체 · 아래: 빅테크·SW·인프라"),
        ("cibr_qqq", "사이버보안 상대강도", "CIBR", "cibr", "QQQ", "qqq", "사이버보안 주도", "상대 약세", "가변 주도 섹터 슬롯 (CIBR)"),
    ]
    for r_key, r_title, num_sym, num_ck, den_sym, den_ck, green_lbl, red_lbl, desc_txt in ratio_specs:
        try:
            _, num_df, num_src, num_ts = get_series(num_ck, [num_sym], allow_toss=True)
            _, den_df, den_src, den_ts = get_series(den_ck, [den_sym], allow_toss=True)
            df = _build_ratio_df(num_df, den_df)
            df["MA20"] = df["Close"].rolling(window=20).mean()
            latest, diff, pct, delta_color, sign, as_of = _daily_change(df)
            ma20 = float(df["MA20"].iloc[-1])
            if pd.isna(ma20):
                raise ValueError("20일 이동평균선 계산에 필요한 데이터가 부족합니다.")
            gap_pct = (latest - ma20) / ma20 * 100.0
            gap_sign = "+" if gap_pct >= 0 else ""
            if latest >= ma20:
                signal, status_text = "green", green_lbl
            else:
                signal, status_text = "red", red_lbl
            ratio_src = "toss" if (num_src == "toss" or den_src == "toss") else "yfinance"
            ts_candidates = [t for t in (num_ts, den_ts) if t is not None]
            time_tag = _format_kst_short(max(ts_candidates)) if ratio_src == "toss" and ts_candidates else as_of
            records.append(
                {
                    "key": r_key,
                    "group": "step2",
                    "title": r_title,
                    "ticker_used": f"{num_sym} / {den_sym}",
                    "signal": signal,
                    "status_text": status_text,
                    "value_str": f"{latest:.4f}",
                    "delta_str": f"{sign}{diff:.4f} ({sign}{pct:.2f}%)",
                    "delta_color": delta_color,
                    "detail_html": (
                        f"20일선: <b>{ma20:.4f}</b> ({gap_sign}{gap_pct:.2f}%)<br>"
                        f"{desc_txt} | {time_tag}"
                    ),
                    "as_of_date": as_of,
                    "source": ratio_src,
                    "latest_close": latest,
                    "ma20": ma20,
                    "ma50": None,
                    "ma200": None,
                    "rsi14": None,
                    "above_20_2days": False,
                    "low_hold": False,
                    "df": df,
                    "error_message": None,
                }
            )
        except Exception as exc:  # noqa: BLE001
            records.append(_make_error_record(r_key, "step2", r_title, f"{num_sym} / {den_sym}", exc))

    # =========================================================================
    # STEP 3 [돌파 검증 — 진짜인가, 속임수인가] (2개: SOXX · QQQ 거래량 20일 평균 × 1.2배)
    # =========================================================================
    vol_specs = [
        ("soxx_vol", "SOXX 돌파 거래량 검증", "SOXX", "soxx", SOXX_BOX_HIGH),
        ("qqq_vol", "QQQ 돌파 거래량 검증", "QQQ", "qqq", None),
    ]
    for v_key, v_title, sym, ck, box_high in vol_specs:
        try:
            _, raw_df, _, _ = get_series(ck, [sym], allow_toss=True)
            ma20_series = raw_df["Close"].rolling(window=20).mean()
            latest_price = float(raw_df["Close"].iloc[-1])
            latest_ma20 = float(ma20_series.iloc[-1])
            vol_info = _compute_volume_ratio(
                raw_df,
                toss_candles.get(sym),
                session_state,
            )
            eff_vol = float(vol_info["effective_vol"])
            vol_ma20 = float(vol_info["vol_ma20"])
            vol_ratio = float(vol_info["ratio"])
            vol_as_of = str(vol_info["as_of"])
            vol_src = str(vol_info["source"])
            is_proj = bool(vol_info["is_projected"])
            raw_intra = vol_info["raw_intraday_vol"]
            prog_pct = vol_info["progress_pct"]

            vol_ok = vol_ratio >= VOLUME_BREAKOUT_MULT
            broke_ma20 = (not pd.isna(latest_ma20)) and (latest_price > latest_ma20)
            broke_box = (box_high is not None) and (latest_price >= box_high)
            is_breakout = broke_ma20 or broke_box

            if is_breakout and vol_ok:
                signal, status_text = "green", "진짜 돌파 (1.2x↑)"
            elif is_breakout and not vol_ok:
                signal, status_text = "red", "거래량 부족 (속임수 주의)"
            else:
                signal, status_text = "neutral", "대기 (돌파 당일 확인)"

            value_str = f"{vol_ratio:.2f}배 (예상)" if is_proj else f"{vol_ratio:.2f}배 (확정)"
            if is_proj and raw_intra is not None and prog_pct is not None:
                delta_str = (
                    f"장중 {prog_pct:.0f}% 경과 · 현재 {_format_kr_volume(raw_intra)} "
                    f"→ 예상 {_format_kr_volume(eff_vol)} / 20일평균 {_format_kr_volume(vol_ma20)}"
                )
            else:
                delta_str = f"확정 {_format_kr_volume(eff_vol)} / 20일평균 {_format_kr_volume(vol_ma20)}"

            c_m20 = '<span class="chk-ok">✔</span>' if broke_ma20 else '<span class="chk-no">✘</span>'
            c_box = (
                f' · $146 {"<span class=\"chk-ok\">✔</span>" if broke_box else "<span class=\"chk-no\">✘</span>"}'
                if box_high is not None
                else ""
            )
            mode_note = "장중 경과 환산 예상치" if is_proj else "직전 마감 확정 거래량"
            records.append(
                {
                    "key": v_key,
                    "group": "step3",
                    "title": v_title,
                    "ticker_used": f"{sym} Vol ÷ 20일평균",
                    "signal": signal,
                    "status_text": status_text,
                    "value_str": value_str,
                    "delta_str": delta_str,
                    "delta_color": "#4ADE80" if vol_ok else ("#F87171" if is_breakout else "#94A3B8"),
                    "detail_html": (
                        f"기준: <b>20일 평균 × 1.20배</b> ({_format_kr_volume(vol_ma20 * VOLUME_BREAKOUT_MULT)})<br>"
                        f"저항선 돌파 (20일선 {c_m20}{c_box})<br>"
                        f"{mode_note} | {vol_as_of}"
                    ),
                    "as_of_date": vol_as_of,
                    "source": vol_src,
                    "latest_close": vol_ratio,
                    "ma20": vol_ma20,
                    "ma50": None,
                    "ma200": None,
                    "rsi14": None,
                    "above_20_2days": False,
                    "low_hold": False,
                    "df": None,
                    "error_message": None,
                }
            )
        except Exception as exc:  # noqa: BLE001
            records.append(_make_error_record(v_key, "step3", v_title, f"{sym} Vol", exc))

    # =========================================================================
    # 참고용·알람용 배경 데이터 (WTI 원유 · 브렌트유 $95/$100 알람 · 비트코인 참고용 강등)
    # =========================================================================
    for ref_key, ref_title, ref_tickers in [
        ("wti", "🛢️ WTI 원유 선물", ["CL=F"]),
        ("brent", "🛢️ 브렌트유 선물", ["BZ=F"]),
        ("btc", "비트코인 (BTC-USD)", ["BTC-USD"]),
    ]:
        try:
            sym, df, _, _ = get_series(ref_key, ref_tickers)
            latest, diff, pct, delta_color, sign, as_of = _daily_change(df)
            reference_quotes[ref_key] = {
                "title": ref_title,
                "ticker": sym,
                "price": latest,
                "diff": diff,
                "pct": pct,
                "sign": sign,
                "delta_color": delta_color,
                "as_of": as_of,
            }
        except Exception as exc:  # noqa: BLE001
            reference_quotes[ref_key] = {"title": ref_title, "ticker": ref_tickers[0], "error": str(exc)}

    # =========================================================================
    # 한국 시간(KST) 기준 데이터 업로드 시각 집계 (토스 API vs yfinance 각각)
    # =========================================================================
    reset_kst = _format_kst(datetime.now(KST))

    toss_status = str(toss_bundle.get("status", "unconfigured"))
    toss_latest_dt: Optional[datetime] = toss_bundle.get("latest_data_kst")
    if toss_status == "connected":
        toss_data_kst = _format_kst(toss_latest_dt, default="체결 시각 미제공")
    elif toss_status == "unconfigured":
        toss_data_kst = "미연동 (.env 키 미설정)"
    else:
        toss_data_kst = "연동 오류 (yfinance 대체)"

    yf_index_dt = _get_yfinance_latest_kst(["^VIX", "^TNX"])
    yf_fx_dt = _get_yfinance_latest_kst(["JPY=X", "BZ=F"])
    yf_candidates = [dt for dt in (yf_index_dt, yf_fx_dt) if dt is not None]
    fred_tag = f" · FRED: {max(fred_latest_dates)}" if fred_latest_dates else ""
    if yf_candidates:
        yf_data_kst = _format_kst(max(yf_candidates))
        yf_parts = []
        if yf_index_dt is not None:
            yf_parts.append(f"VIX·금리: {_format_kst_short(yf_index_dt)}")
        if yf_fx_dt is not None:
            yf_parts.append(f"환율·유가: {_format_kst_short(yf_fx_dt)}")
        yf_detail = " · ".join(yf_parts) + fred_tag
    else:
        yf_dates = [r["as_of_date"] for r in records if r.get("source") == "yfinance" and r.get("as_of_date") != "-"]
        latest_yf_day = max(yf_dates) if yf_dates else "-"
        yf_data_kst = f"{latest_yf_day} (일봉 종가 기준)"
        yf_detail = f"VIX·금리·환율·3년 일봉 기준{fred_tag}"

    sync_meta = {
        "reset_kst": reset_kst,
        "toss_status": toss_status,
        "toss_data_kst": toss_data_kst,
        "toss_detail": str(toss_bundle.get("status_message", "")),
        "yf_data_kst": yf_data_kst,
        "yf_detail": yf_detail,
    }

    return records, reference_quotes, sync_meta


def load_all_indicators() -> tuple[list[IndicatorResult], dict[str, dict], DataSyncMeta]:
    records, reference_quotes, sync_meta = _fetch_raw_indicators()
    indicators = [IndicatorResult(**record) for record in records]
    return indicators, reference_quotes, DataSyncMeta(**sync_meta)


# -----------------------------------------------------------------------------
# UI 렌더링 함수
# -----------------------------------------------------------------------------
def _build_signal_card_html(item: IndicatorResult) -> str:
    style = SIGNAL_STYLES[item.signal]
    if item.source == "toss":
        src_badge = '<span class="src-badge src-badge-toss">⚡토스</span>'
    elif item.source == "fred":
        src_badge = '<span class="src-badge src-badge-fred">FRED</span>'
    else:
        src_badge = '<span class="src-badge src-badge-yf">YF</span>'
    return (
        f'<div class="signal-card" style="--accent-color: {style["accent"]}; --glow-color: {style["glow"]};">'
        f"<div>"
        f'<div class="card-title">{item.title}</div>'
        f'<div class="card-ticker">{item.ticker_used}{src_badge}</div>'
        f"</div>"
        f'<div class="traffic-light-wrap">'
        f'<div class="traffic-bulb" title="{style["label"]} ({item.status_text})"></div>'
        f'<div class="status-badge">{style["emoji"]} {item.status_text}</div>'
        f"</div>"
        f"<div>"
        f'<div class="metric-value">{item.value_str}</div>'
        f'<div class="metric-delta" style="color: {item.delta_color};">{item.delta_str}</div>'
        f'<div class="metric-sub">{item.detail_html}</div>'
        f"</div>"
        f"</div>"
    )


def render_signal_grid(items: list[IndicatorResult], grid_class: str) -> None:
    cards_html = "".join(_build_signal_card_html(item) for item in items).replace("$", "&#36;")
    st.markdown(f'<div class="{grid_class}">{cards_html}</div>', unsafe_allow_html=True)


def render_oil_footer(reference_quotes: dict[str, dict]) -> None:
    """대시보드 최하단에 WTI 원유 및 브렌트유 현재가 카드를 렌더링합니다."""
    cards_html = ""
    for key, fallback_title, fallback_ticker in [
        ("wti", "🛢️ WTI 원유 선물", "CL=F"),
        ("brent", "🛢️ 브렌트유 선물", "BZ=F"),
    ]:
        item = reference_quotes.get(key, {})
        title = item.get("title", fallback_title)
        ticker = item.get("ticker", fallback_ticker)
        if "price" in item:
            price_str = f"${float(item['price']):,.2f}"
            delta_str = f"{item['sign']}{float(item['diff']):,.2f} ({item['sign']}{float(item['pct']):.2f}%)"
            delta_color = item.get("delta_color", "#CBD5E1")
            meta_txt = f"{ticker} · 기준일: {item.get('as_of', '-')} (USD / 배럴)"
        else:
            price_str = "-"
            delta_str = "수신 실패"
            delta_color = "#94A3B8"
            meta_txt = f"{ticker} · 오류: {item.get('error', '데이터 없음')}"

        cards_html += (
            '<div class="oil-card">'
            '<div class="oil-left">'
            f'<div class="oil-name">{title}</div>'
            f'<div class="oil-meta">{meta_txt}</div>'
            "</div>"
            '<div class="oil-right">'
            f'<div class="oil-price">{price_str}</div>'
            f'<div class="oil-delta" style="color: {delta_color};">{delta_str}</div>'
            "</div>"
            "</div>"
        )
    cards_html = cards_html.replace("$", "&#36;")
    st.markdown(f'<div class="oil-grid">{cards_html}</div>', unsafe_allow_html=True)


def render_sync_time_bar(sync_meta: DataSyncMeta) -> None:
    if sync_meta.toss_status == "connected":
        toss_accent = "#4ADE80"
    elif sync_meta.toss_status == "unconfigured":
        toss_accent = "#FACC15"
    else:
        toss_accent = "#F87171"

    html = (
        '<div class="source-time-grid">'
        f'<div class="source-time-card" style="--src-accent: {toss_accent};">'
        '<div class="source-time-label">⚡ 토스 API 데이터 기준 시각 (한국 시간)</div>'
        f'<div class="source-time-val">{sync_meta.toss_data_kst}</div>'
        f'<div class="source-time-sub">{sync_meta.toss_detail}</div>'
        "</div>"
        '<div class="source-time-card" style="--src-accent: #38BDF8;">'
        '<div class="source-time-label">📡 yfinance 데이터 기준 시각 (한국 시간)</div>'
        f'<div class="source-time-val">{sync_meta.yf_data_kst}</div>'
        f'<div class="source-time-sub">{sync_meta.yf_detail}</div>'
        "</div>"
        '<div class="source-time-card" style="--src-accent: #A78BFA;">'
        '<div class="source-time-label">🔄 마지막 리셋(새로고침) 시각 (한국 시간)</div>'
        f'<div class="source-time-val">{sync_meta.reset_kst}</div>'
        '<div class="source-time-sub">리셋 버튼 클릭 시 토스 API + yfinance + FRED 동시 갱신</div>'
        "</div>"
        "</div>"
    )
    st.markdown(html, unsafe_allow_html=True)


def _evaluate_step0(indicator_map: dict[str, IndicatorResult]) -> tuple[bool, list[str]]:
    """STEP 0 비상 차단기(명목 <5.25%, 실질 <3.0%, USD/JPY 급락 미발동) 통과 여부를 판정합니다."""
    reasons: list[str] = []
    tnx = indicator_map["tnx"]
    real10 = indicator_map["real10y"]
    usdjpy = indicator_map["usdjpy"]

    if tnx.latest_close is not None and tnx.latest_close >= TNX_KILL_SWITCH:
        reasons.append(f"미 10년 명목금리 {tnx.latest_close:.2f}% (≥5.25%)")
    if real10.latest_close is not None and real10.latest_close >= REAL10Y_KILL_SWITCH:
        reasons.append(f"미 10년 실질금리 {real10.latest_close:.2f}% (≥3.0%)")
    if usdjpy.signal == "red":
        reasons.append(f"엔/달러 급락 경보 ({usdjpy.value_str})")

    return len(reasons) == 0, reasons


def _cond_line(passed: bool, text: str) -> str:
    """개별 조건을 색상 체크 표시(✔/✘)와 함께 한 줄 항목 HTML로 생성합니다."""
    mark = '<span class="chk-ok">✔</span>' if passed else '<span class="chk-no">✘</span>'
    return f'<div class="cond-item">{mark}<span>{text}</span></div>'


def _evaluate_target_split_buy(
    card_title: str,
    lev_name: str,
    target: IndicatorResult,
    vix: IndicatorResult,
    hyg_ief: IndicatorResult,
    soxx_qqq: IndicatorResult,
    step0_ok: bool,
    step0_reasons: list[str],
    event_1210_passed: bool,
    track_b_low: float,
    track_b_high: float,
    require_soxx_qqq_for_lev: bool = False,
) -> dict:
    """이원화 1·2·3단계 분할 매수 판정 결과와 카드 HTML을 함께 반환합니다."""
    vix_ok = vix.latest_close is not None and vix.latest_close <= 25.0
    hyg_green = hyg_ief.signal == "green"
    hyg_step1_ok = hyg_green or hyg_ief.low_hold
    soxx_qqq_green = soxx_qqq.signal == "green"

    has_target = (
        target.latest_close is not None
        and target.ma20 is not None
        and target.ma50 is not None
        and target.ma200 is not None
    )

    vix_txt = f"{vix.latest_close:.2f}" if vix.latest_close is not None else "오류"

    if has_target:
        price = target.latest_close
        ma20 = target.ma20
        ma50 = target.ma50
        ma200 = target.ma200
        min_ma = min(ma50, ma200)
        max_ma = max(ma50, ma200)
        ma_gap_pct = (max_ma - min_ma) / min_ma * 100.0 if min_ma > 0 else 99.0
        narrow_ma_gap = ma_gap_pct < 3.0

        above_20_2d = target.above_20_2days
        above_min = price > min_ma
        above_max = price > max_ma

        # 1차 매수 (선발대 · 15~20%): 1배 현물 전용 (레버리지 금지)
        step1_ok = step0_ok and vix_ok and hyg_step1_ok and event_1210_passed

        # 2차 매수 (본대 · 35~40%): 트랙 A (20일선 2일 종가 안착) OR 트랙 B (투매 저점)
        track_a_ok = step0_ok and vix_ok and hyg_green and above_20_2d
        track_b_ok = step0_ok and (price <= track_b_high)
        step2_ok = track_a_ok or track_b_ok

        # 3차 매수 (추세 완성 · 30~35%, 버퍼 10~15%): max(50일, 200일) 돌파
        # (50·200일선 간격이 3% 미만이면 min에서 절반, max에서 절반 분할 진입 허용)
        step3_full_ok = step0_ok and vix_ok and hyg_green and above_max
        step3_half_ok = step0_ok and vix_ok and hyg_green and narrow_ma_gap and above_min and (not above_max)
        step3_ok = step3_full_ok

        step1_detail = (
            '<div class="cond-list">'
            + _cond_line(step0_ok, "STEP 0 비상 차단기 통과")
            + _cond_line(vix_ok, f"VIX ≤ 25 (현재 {vix_txt})")
            + _cond_line(hyg_step1_ok, "HYG/IEF 저점 지지 · 초록불")
            + _cond_line(event_1210_passed, "12/10 이벤트 통과 (12/14 전후 소량 선진입)")
            + "</div>"
        )

        track_a_lines = [
            _cond_line(step0_ok and vix_ok and hyg_green, f"STEP 0 통과 · VIX ≤ 25 ({vix_txt}) · HYG/IEF 초록불"),
            _cond_line(above_20_2d, f"현재가 &gt; 20일선 ${ma20:,.2f} (2일 연속 종가 안착 · 현재 ${price:,.2f})"),
        ]
        if require_soxx_qqq_for_lev:
            track_a_lines.append(
                _cond_line(
                    soxx_qqq_green,
                    f"SOXX/QQQ 초록불 ({'SOXL 1차 편입 가능' if soxx_qqq_green else 'SOXL 대기 · 현물만'})",
                )
            )
        step2_detail = (
            '<div class="cond-track-title">[트랙 A · 추세 전환 — 1배 현물 + QLD/SOXL 1차]</div>'
            + '<div class="cond-list">'
            + "".join(track_a_lines)
            + "</div>"
            + '<div class="cond-track-title">[트랙 B · 투매 저점 — 1배 현물 전용 (레버리지 금지)]</div>'
            + '<div class="cond-list">'
            + _cond_line(step0_ok, "STEP 0 비상 차단기 통과")
            + _cond_line(
                price <= track_b_high,
                f"저점 도달 ${track_b_low:,.0f}~${track_b_high:,.0f} (현재 ${price:,.2f})",
            )
            + "</div>"
        )

        gap_rule_line = (
            _cond_line(
                above_min,
                f"50·200일선 간격 {ma_gap_pct:.2f}% (&lt;3% 협소) → min ${min_ma:,.2f} 절반 / max ${max_ma:,.2f} 절반 분할 가능",
            )
            if narrow_ma_gap
            else f'<div class="cond-item" style="color:#94A3B8;"><span>•</span><span>50·200일선 간격 {ma_gap_pct:.2f}% (≥3% → max 단일 돌파 기준)</span></div>'
        )
        step3_detail = (
            '<div class="cond-list">'
            + _cond_line(step0_ok, "STEP 0 비상 차단기 유지")
            + _cond_line(vix_ok and hyg_green, f"VIX ≤ 25 ({vix_txt}) &amp; HYG/IEF 초록불")
            + _cond_line(above_max, f"현재가 &gt; max(50일, 200일) ${max_ma:,.2f} (현재 ${price:,.2f})")
            + gap_rule_line
            + "</div>"
        )
    else:
        step1_ok = step2_ok = step3_ok = step3_half_ok = track_a_ok = track_b_ok = False
        step1_detail = step2_detail = step3_detail = '<div class="cond-item">기준 ETF 데이터를 불러오지 못했습니다.</div>'

    if not step0_ok:
        rank = -1
        stage_label = "🛑 매수 금지 (STEP 0 차단)"
        stage_accent = "#F87171"
        stage_bg = "rgba(248, 113, 113, 0.18)"
    elif step3_ok:
        rank = 5
        stage_label = f"3차 추세 완성 ({lev_name} 2차)"
        stage_accent = "#4ADE80"
        stage_bg = "rgba(74, 222, 128, 0.16)"
    elif step3_half_ok:
        rank = 4
        stage_label = f"3차 전반부 (min선 절반 · {lev_name} 2차 분할)"
        stage_accent = "#4ADE80"
        stage_bg = "rgba(74, 222, 128, 0.14)"
    elif track_a_ok:
        rank = 3
        if require_soxx_qqq_for_lev and not soxx_qqq_green:
            stage_label = "2차 트랙 A (현물 본대 · SOXL 대기)"
        else:
            stage_label = f"2차 트랙 A (추세 전환 · {lev_name} 1차)"
        stage_accent = "#4ADE80"
        stage_bg = "rgba(74, 222, 128, 0.14)"
    elif track_b_ok:
        rank = 2
        stage_label = "2차 트랙 B (투매 저점 · 1배 현물)"
        stage_accent = "#FACC15"
        stage_bg = "rgba(250, 204, 21, 0.18)"
    elif step1_ok:
        rank = 1
        stage_label = "1차 선발대 진입 (1배 현물)"
        stage_accent = "#FACC15"
        stage_bg = "rgba(250, 204, 21, 0.16)"
    else:
        rank = 0
        stage_label = "관망 구간 (조건 대기)"
        stage_accent = "#94A3B8"
        stage_bg = "rgba(148, 163, 184, 0.16)"

    steps = [
        (
            "1차 매수 (선발대 · 탐색)",
            "합산 15~20%",
            "매수 대상: 1배 핵심 현물 전용 (QLD·SOXL 금지)",
            "pass" if step1_ok else "fail",
            step1_detail,
        ),
        (
            "2차 매수 (본대 · 확신)",
            "합산 35~40%",
            f"트랙 A: 1배 현물 + {lev_name} 1차  |  트랙 B: 1배 현물 전용 (레버리지 금지)",
            "pass" if step2_ok else "fail",
            step2_detail,
        ),
        (
            "3차 매수 (추세 완성)",
            "합산 30~35% (버퍼 10~15%)",
            f"매수 대상: 주도 본주 + {lev_name} 2차",
            "pass" if step3_ok else ("half" if step3_half_ok else "fail"),
            step3_detail,
        ),
    ]

    step_rows_html = ""
    for s_name, alloc_txt, target_txt, state, cond_text in steps:
        if state == "pass":
            icon = "✅"
            row_border = "rgba(74, 222, 128, 0.45)"
            row_title = "#4ADE80"
        elif state == "half":
            icon = "🟡"
            row_border = "rgba(250, 204, 21, 0.45)"
            row_title = "#FACC15"
        else:
            icon = "🛑" if not step0_ok else "❌"
            row_border = "rgba(148, 163, 184, 0.24)"
            row_title = "#CBD5E1"
        step_rows_html += (
            f'<div class="step-row" style="--row-border: {row_border}; --row-title: {row_title};">'
            f'<div class="step-icon">{icon}</div>'
            f'<div class="step-body">'
            f'<div class="step-head">'
            f'<span class="step-name">{s_name}</span>'
            f'<span class="step-alloc">{alloc_txt}</span>'
            f"</div>"
            f'<div class="step-target">{target_txt}</div>'
            f'<div class="step-cond">{cond_text}</div>'
            f"</div>"
            f"</div>"
        )

    rsi_badge = f" · RSI(14): {target.rsi14:.1f}" if target.rsi14 is not None else ""
    kill_sub = f" · 차단 사유: {', '.join(step0_reasons)}" if not step0_ok else ""
    card_html = (
        f'<div class="stage-card" style="--stage-accent: {stage_accent}; --stage-bg: {stage_bg};">'
        f'<div class="stage-header">'
        f"<div>"
        f'<div class="stage-title">{card_title}</div>'
        f'<div class="stage-subtitle">기준 ETF: {target.ticker_used}{rsi_badge}{kill_sub}</div>'
        f"</div>"
        f'<div class="stage-badge">{stage_label}</div>'
        f"</div>"
        f'<div class="step-list">{step_rows_html}</div>'
        f"</div>"
    )
    return {
        "rank": rank,
        "stage_label": stage_label,
        "stage_accent": stage_accent,
        "stage_bg": stage_bg,
        "card_html": card_html,
    }


def render_top_action_banner(
    qqq_eval: dict,
    soxx_eval: dict,
    step0_ok: bool,
    step0_reasons: list[str],
    session_state: dict,
) -> None:
    """앱 최상단에 스크롤 없이 1초 만에 확인할 수 있는 최종 행동 판정 + 장 확정 상태 배지를 렌더링합니다."""
    best = qqq_eval if qqq_eval["rank"] >= soxx_eval["rank"] else soxx_eval

    if not step0_ok:
        verdict = "🛑 매수 즉시 중단 — 전면 관망 (STEP 0 비상 차단기 발동)"
        sub = f"차단 사유: {' · '.join(step0_reasons)}"
        accent = "#F87171"
        bg = "rgba(248, 113, 113, 0.15)"
    elif best["rank"] == 0:
        verdict = "⏸️ 최종 행동 판정: 관망 구간 (신규 매수 대기)"
        sub = f"QQQ: {qqq_eval['stage_label']} · SOXX: {soxx_eval['stage_label']} (조건 충족 시 자동 전환)"
        accent = "#94A3B8"
        bg = "rgba(30, 41, 59, 0.92)"
    else:
        hold_suffix = " — 단, 장중 미확정이므로 정규장 종가 확정 후 집행 권장" if not session_state["is_confirmed"] else " — 정규장 종가 확정 기준 집행 가능"
        verdict = f"🎯 최종 행동 판정: {best['stage_label']}"
        sub = f"QQQ: {qqq_eval['stage_label']} · SOXX: {soxx_eval['stage_label']}{hold_suffix}"
        accent = best["stage_accent"]
        bg = best["stage_bg"]

    html = (
        f'<div class="action-hero" style="--ah-accent:{accent}; --ah-bg:{bg};">'
        '<div class="action-hero-left">'
        '<div class="action-hero-label">⚡ 오늘의 최종 행동 판정 (4단계 Waterfall 종합 결론)</div>'
        f'<div class="action-hero-verdict">{verdict}</div>'
        f'<div class="action-hero-sub">{sub}</div>'
        "</div>"
        f'<div class="session-pill" style="--sp-accent:{session_state["accent"]}; --sp-bg:{session_state["bg"]};" '
        f'title="{session_state["badge_desc"]}">{session_state["badge_text"]}</div>'
        "</div>"
    ).replace("$", "&#36;")
    st.markdown(html, unsafe_allow_html=True)


TREND_LOOKBACK_OPTIONS: dict[str, tuple[int, str]] = {
    "40일 (2M)": (40, "2M"),
    "60일 (3M)": (60, "3M"),
    "120일 (6M)": (120, "6M"),
}
TREND_MIN_GAP = 5  # 기준점(P1/L1) 이후 최소 경과 거래일


def _compute_envelope_trendlines(
    full_df: Optional[pd.DataFrame],
    lookback: int = 60,
    tag: str = "3M",
    min_gap: int = TREND_MIN_GAP,
) -> Optional[dict]:
    """최근 N거래일 일봉 종가 기준 추세선을 계산합니다.

    - 상단 저항선 (Upper Envelope): 구간 최고 종가 P1 → P1+5거래일 이후 중 기울기가 가장 큰 점 P2.
      P1이 최근 5거래일 이내(신고가 구간)면 P1 가격 수평선만 표시.
    - 하단 수평 바닥선 (항상): 구간 최저 종가 L1 가격.
    - 하단 우상향 지지선 (조건부, Lower Envelope): L1 → L1+5거래일 이후 중 기울기가 가장 작은 점 L2,
      기울기 ≥ 0 일 때만 표시. (최저점 이전 저점과 연결하는 우하향 연장은 하지 않음)
    """
    if full_df is None or "Close" not in full_df.columns:
        return None
    src = full_df[["Close"]].dropna().reset_index()
    src = src.rename(columns={src.columns[0]: "Date"})
    w = src.tail(int(lookback)).reset_index(drop=True)
    n = len(w)
    if n < min_gap * 2 + 1:
        return None

    dates = w["Date"]
    c = w["Close"].astype(float).values
    last = n - 1
    cur = float(c[last])

    def pct(v: float) -> float:
        return (v / cur - 1.0) * 100.0 if cur else 0.0

    def line_df(i0: int, y0: float, y1: float, label: str) -> pd.DataFrame:
        return pd.DataFrame({"Date": [dates.iloc[i0], dates.iloc[last]], "가격": [y0, y1], "라벨": [label, label]})

    out: dict = {"tag": tag, "lookback": n, "current": cur, "upper": None, "floor": None, "support": None, "fill_df": None}

    # 1) 상단 저항선 (Upper Envelope)
    p1 = int(np.argmax(c))
    if last - p1 < min_gap:
        val = float(c[p1])
        out["upper"] = {
            "kind": "horizontal",
            "start": p1,
            "slope": 0.0,
            "y0": val,
            "end_val": val,
            "df": line_df(p1, val, val, f"{tag} 저항(신고가) ${val:,.2f} ({pct(val):+.1f}%)"),
        }
    else:
        js = np.arange(p1 + min_gap, n)
        slopes = (c[js] - c[p1]) / (js - p1)
        k = int(np.argmax(slopes))
        s = float(slopes[k])
        end_val = float(c[p1] + s * (last - p1))
        out["upper"] = {
            "kind": "diagonal",
            "start": p1,
            "p2": int(js[k]),
            "slope": s,
            "y0": float(c[p1]),
            "end_val": end_val,
            "df": line_df(p1, float(c[p1]), end_val, f"{tag} 저항 ${end_val:,.2f} ({pct(end_val):+.1f}%)"),
        }

    # 2) 하단 수평 바닥선 (항상 표시)
    l1 = int(np.argmin(c))
    floor_val = float(c[l1])
    out["floor"] = {
        "start": 0,
        "val": floor_val,
        "l1_date": dates.iloc[l1],
        "df": line_df(0, floor_val, floor_val, f"{tag} 바닥 ${floor_val:,.2f} (현재가 대비 {pct(floor_val):+.1f}%)"),
    }

    # 3) 하단 우상향 지지선 (조건부 · Lower Envelope)
    if last - l1 >= min_gap:
        js = np.arange(l1 + min_gap, n)
        slopes = (c[js] - c[l1]) / (js - l1)
        k = int(np.argmin(slopes))
        s = float(slopes[k])
        if s >= 0:
            end_val = float(c[l1] + s * (last - l1))
            out["support"] = {
                "start": l1,
                "l2": int(js[k]),
                "slope": s,
                "y0": floor_val,
                "end_val": end_val,
                "df": line_df(l1, floor_val, end_val, f"{tag} 지지 ${end_val:,.2f} ({pct(end_val):+.1f}%)"),
            }

    # 4) 저항선 + 우상향 지지선이 동시에 있을 때만 수렴 음영
    up, sp = out["upper"], out["support"]
    if up is not None and sp is not None:
        start = max(up["start"], sp["start"])
        xs = np.arange(start, n, dtype=float)
        u = up["y0"] + up["slope"] * (xs - up["start"])
        lo = sp["y0"] + sp["slope"] * (xs - sp["start"])
        mask = u >= lo
        if int(mask.sum()) >= 2:
            out["fill_df"] = pd.DataFrame(
                {"Date": dates.iloc[start:n].values[mask], "upper": u[mask], "lower": lo[mask]}
            )

    return out


def _compute_regression_channel(plot_df: pd.DataFrame) -> Optional[pd.DataFrame]:
    """표시 구간 종가의 선형 회귀 중심선 및 ±1.5σ 채널을 계산합니다."""
    n = len(plot_df)
    if n < 10:
        return None
    x = np.arange(n, dtype=float)
    y = plot_df["Close"].astype(float).values
    slope, intercept = np.polyfit(x, y, 1)
    mid = slope * x + intercept
    std = float(np.std(y - mid))
    dir_txt = "상승" if slope >= 0 else "하락"
    return pd.DataFrame(
        {
            "Date": plot_df["Date"].values,
            "mid": mid,
            "upper": mid + 1.5 * std,
            "lower": mid - 1.5 * std,
            "desc": f"회귀 추세 ({dir_txt})",
        }
    )


def render_ma_chart(
    item: IndicatorResult,
    months: Optional[int],
    close_color: str,
    ref_lines: Optional[list[tuple[float, str, str]]] = None,
    ref_bands: Optional[list[tuple[float, float, str, str]]] = None,
    show_swing_trendlines: bool = True,
    show_regression_channel: bool = True,
    trend_lookback: int = 60,
    trend_tag: str = "3M",
) -> None:
    """종가·20/50/200일선 + 종가 기준 저항·바닥·지지 추세선 + 회귀 채널 + 돌파선/투매음영을 렌더링합니다."""
    st.markdown(f"#### {item.title}")

    required_cols = {"Close", "MA20", "MA50", "MA200"}
    if item.df is None or not required_cols.issubset(item.df.columns):
        st.error(item.error_message or "차트를 그릴 데이터가 없습니다.")
        return

    raw_plot_df = item.df[["Close", "MA20", "MA50", "MA200"]].copy().reset_index()
    raw_plot_df = raw_plot_df.rename(columns={raw_plot_df.columns[0]: "Date"})
    if months is not None:
        cutoff = raw_plot_df["Date"].max() - pd.DateOffset(months=months)
        raw_plot_df = raw_plot_df[raw_plot_df["Date"] >= cutoff].reset_index(drop=True)

    plot_df = raw_plot_df.rename(columns={"Close": "종가", "MA20": "20일선", "MA50": "50일선", "MA200": "200일선"})
    long_df = plot_df.melt(
        id_vars=["Date"],
        value_vars=["종가", "20일선", "50일선", "200일선"],
        var_name="구분",
        value_name="가격",
    ).dropna(subset=["가격"])
    if long_df.empty:
        st.error("차트를 그릴 데이터가 없습니다.")
        return

    # Y축: 표시 구간의 종가 + 20·50·200일선 최소·최대 기준(상하 5% 여백)으로만 고정
    y_min, y_max = float(long_df["가격"].min()), float(long_df["가격"].max())
    pad = max((y_max - y_min) * 0.05, y_max * 0.005)
    shared_y_scale = alt.Scale(domain=[y_min - pad, y_max + pad], zero=False, nice=False)

    # X축: 선택 기간의 실제 데이터 시작–끝으로 고정
    d0, d1 = pd.Timestamp(plot_df["Date"].min()), pd.Timestamp(plot_df["Date"].max())
    shared_x_scale = alt.Scale(
        domain=[
            alt.DateTime(year=d0.year, month=d0.month, date=d0.day),
            alt.DateTime(year=d1.year, month=d1.month, date=d1.day),
        ]
    )

    domain = ["종가", "20일선", "50일선", "200일선"]
    colors = [close_color, "#22C55E", "#F59E0B", "#EF4444"]
    dashes = [[1, 0], [1, 0], [1, 0], [6, 4]]
    layers: list[alt.Chart] = []

    # 1) 연한 선형 회귀 채널 (±1.5σ)
    if show_regression_channel:
        reg_df = _compute_regression_channel(raw_plot_df)
        if reg_df is not None:
            layers.append(
                alt.Chart(reg_df)
                .mark_area(color="#93C5FD", opacity=0.08, clip=True)
                .encode(x=alt.X("Date:T"), y=alt.Y("lower:Q", scale=shared_y_scale), y2="upper:Q")
            )
            for col in ("upper", "lower"):
                layers.append(
                    alt.Chart(reg_df)
                    .mark_line(color="#93C5FD", opacity=0.30, strokeDash=[2, 4], strokeWidth=1.0, clip=True)
                    .encode(x="Date:T", y=alt.Y(f"{col}:Q", scale=shared_y_scale))
                )
            layers.append(
                alt.Chart(reg_df)
                .mark_line(color="#BAE6FD", opacity=0.52, strokeDash=[3, 3], strokeWidth=1.4, clip=True)
                .encode(
                    x="Date:T",
                    y=alt.Y("mid:Q", scale=shared_y_scale),
                    tooltip=[
                        alt.Tooltip("Date:T", title="날짜", format="%Y-%m-%d"),
                        alt.Tooltip("desc:N", title="구분"),
                        alt.Tooltip("mid:Q", title="회귀 중심", format=",.2f"),
                        alt.Tooltip("upper:Q", title="상단 채널", format=",.2f"),
                        alt.Tooltip("lower:Q", title="하단 채널", format=",.2f"),
                    ],
                )
            )

    # 2) 하단 투매 음영 (축 범위 밖이면 잘려서 표시되지 않음)
    if ref_bands:
        for low_v, high_v, band_label, band_color in ref_bands:
            band_df = pd.DataFrame({"y1": [low_v], "y2": [high_v], "label": [band_label]})
            layers.append(
                alt.Chart(band_df)
                .mark_rect(color=band_color, opacity=0.16, clip=True)
                .encode(y=alt.Y("y1:Q", scale=shared_y_scale), y2="y2:Q", tooltip=[alt.Tooltip("label:N", title="구간")])
            )
            if y_min - pad <= high_v <= y_max + pad:
                layers.append(
                    alt.Chart(band_df)
                    .mark_text(align="left", dx=4, dy=-4, color=band_color, fontSize=11, fontWeight="bold", clip=True)
                    .encode(x=alt.value(6), y=alt.Y("y2:Q", scale=shared_y_scale), text="label:N")
                )

    # 3) 추세선 수렴 음영 (저항선 + 우상향 지지선 동시 존재 시에만)
    trend = _compute_envelope_trendlines(item.df, lookback=trend_lookback, tag=trend_tag) if show_swing_trendlines else None
    if trend is not None and trend.get("fill_df") is not None:
        layers.append(
            alt.Chart(trend["fill_df"])
            .mark_area(color="#C4B5FD", opacity=0.13, clip=True)
            .encode(x="Date:T", y=alt.Y("lower:Q", scale=shared_y_scale), y2="upper:Q")
        )

    # 4) 종가 및 20·50·200일 이동평균선
    layers.append(
        alt.Chart(long_df)
        .mark_line(strokeWidth=2.0, clip=True)
        .encode(
            x=alt.X("Date:T", title="날짜", axis=alt.Axis(format="%Y-%m"), scale=shared_x_scale),
            y=alt.Y("가격:Q", title="가격 ($)", scale=shared_y_scale),
            color=alt.Color("구분:N", scale=alt.Scale(domain=domain, range=colors), legend=alt.Legend(orient="top", title=None)),
            strokeDash=alt.StrokeDash("구분:N", scale=alt.Scale(domain=domain, range=dashes), legend=None),
            tooltip=[
                alt.Tooltip("Date:T", title="날짜", format="%Y-%m-%d"),
                alt.Tooltip("구분:N", title="구분"),
                alt.Tooltip("가격:Q", title="수치", format=",.2f"),
            ],
        )
    )

    # 5) 저항선 · 바닥선 · 지지선 (오늘까지만 작도, 라벨은 선 우측 끝단)
    trend_caption: Optional[str] = None
    if trend is not None:
        specs: list[tuple[dict, str, list[int], float, int]] = []
        if trend["upper"] is not None:
            up_dash = [2, 3] if trend["upper"]["kind"] == "horizontal" else [7, 3]
            specs.append((trend["upper"], "#F472B6", up_dash, 1.6, -8))
        if trend["support"] is not None:
            specs.append((trend["support"], "#4ADE80", [7, 3], 1.6, -8))
        if trend["floor"] is not None:
            specs.append((trend["floor"], "#FB923C", [3, 3], 1.4, 13))

        for info, color, dash, width, dy in specs:
            tl_df = info["df"]
            layers.append(
                alt.Chart(tl_df)
                .mark_line(color=color, opacity=0.85, strokeDash=dash, strokeWidth=width, clip=True)
                .encode(
                    x="Date:T",
                    y=alt.Y("가격:Q", scale=shared_y_scale),
                    tooltip=[
                        alt.Tooltip("라벨:N", title="추세선"),
                        alt.Tooltip("Date:T", title="날짜", format="%Y-%m-%d"),
                        alt.Tooltip("가격:Q", title="수치", format=",.2f"),
                    ],
                )
            )
            label_df = tl_df.iloc[[-1]].assign(라벨=lambda d: "[" + d["라벨"] + "]")
            layers.append(
                alt.Chart(label_df)
                .mark_text(align="right", dx=-4, dy=dy, color=color, fontSize=11, fontWeight="bold", clip=True)
                .encode(x="Date:T", y=alt.Y("가격:Q", scale=shared_y_scale), text="라벨:N")
            )

        up, sp, fl = trend["upper"], trend["support"], trend["floor"]
        if up is not None and sp is not None and up["slope"] < 0:
            shape = "저항 하락 + 지지 우상향 → 삼각 수렴 (돌파 방향 대기)"
        elif up is not None and sp is not None:
            shape = "저항·지지 동반 상승 → 반등 채널"
        elif up is not None and up["kind"] == "horizontal":
            shape = "구간 신고가 부근 (저항 수평선만 표시)"
        else:
            shape = "저점 미확인 (바닥 수평선만 유지, 우상향 지지선 없음)"
        trend_caption = (
            f"📐 **{trend_tag} 추세선 ({trend['lookback']}거래일 · 종가 기준)** · {shape}"
            f" · 바닥 \\${fl['val']:,.2f}"
        )

    # 6) 수평 돌파선 / 박스 기준선 (축 범위 밖이면 라벨 생략)
    if ref_lines:
        for level, label, line_color in ref_lines:
            ref_df = pd.DataFrame({"y": [level], "label": [label]})
            layers.append(
                alt.Chart(ref_df)
                .mark_rule(color=line_color, strokeDash=[5, 4], strokeWidth=1.5, opacity=0.88, clip=True)
                .encode(
                    y=alt.Y("y:Q", scale=shared_y_scale),
                    tooltip=[alt.Tooltip("label:N", title="기준선"), alt.Tooltip("y:Q", title="수치", format=",.2f")],
                )
            )
            if y_min - pad <= level <= y_max + pad:
                layers.append(
                    alt.Chart(ref_df)
                    .mark_text(align="left", dx=4, dy=-6, color=line_color, fontSize=11, fontWeight="bold", clip=True)
                    .encode(x=alt.value(6), y=alt.Y("y:Q", scale=shared_y_scale), text="label:N")
                )

    if trend_caption:
        st.caption(trend_caption)

    chart = alt.layer(*layers).properties(height=460).interactive()
    st.altair_chart(chart, width="stretch")


# -----------------------------------------------------------------------------
# 메인 화면 구성 (4단계 Waterfall · 3분 컷 대시보드)
# -----------------------------------------------------------------------------
def main() -> None:
    if "event_1210_passed" not in st.session_state:
        st.session_state["event_1210_passed"] = False

    header_col, btn_col = st.columns([5, 1.5], vertical_alignment="bottom")
    with header_col:
        st.title("🚦 미국 증시 4단계 Waterfall 신호등 대시보드")
        st.caption("토스증권 Open API (미국 ETF 6종 실시간) + Yahoo Finance (VIX·금리·환율·3년 일봉) + FRED (실질금리)")
    with btn_col:
        if st.button("🔄 데이터 리셋 (새로고침)", width="stretch", type="primary"):
            st.cache_data.clear()
            st.rerun()

    with st.spinner("토스증권 Open API · Yahoo Finance · FRED 최신 데이터를 불러오는 중입니다..."):
        indicators, reference_quotes, sync_meta = load_all_indicators()

    indicator_map = {item.key: item for item in indicators}
    step0_ok, step0_reasons = _evaluate_step0(indicator_map)
    session_state = _compute_us_session_state(datetime.now(KST))
    event_1210_passed = bool(st.session_state["event_1210_passed"])

    # 분할 매수 최종 판정 사전 계산 (최상단 1초 확인 바 & 하단 상세 엔진 공유)
    qqq_eval = _evaluate_target_split_buy(
        card_title="나스닥100 본주 & QLD (2배)",
        lev_name="QLD",
        target=indicator_map["qqq"],
        vix=indicator_map["vix"],
        hyg_ief=indicator_map["hyg_ief"],
        soxx_qqq=indicator_map["soxx_qqq"],
        step0_ok=step0_ok,
        step0_reasons=step0_reasons,
        event_1210_passed=event_1210_passed,
        track_b_low=QQQ_TRACK_B_LOW,
        track_b_high=QQQ_TRACK_B_HIGH,
        require_soxx_qqq_for_lev=False,
    )
    soxx_eval = _evaluate_target_split_buy(
        card_title="반도체 본주 & SOXL (3배)",
        lev_name="SOXL",
        target=indicator_map["soxx"],
        vix=indicator_map["vix"],
        hyg_ief=indicator_map["hyg_ief"],
        soxx_qqq=indicator_map["soxx_qqq"],
        step0_ok=step0_ok,
        step0_reasons=step0_reasons,
        event_1210_passed=event_1210_passed,
        track_b_low=SOXX_TRACK_B_LOW,
        track_b_high=SOXX_TRACK_B_HIGH,
        require_soxx_qqq_for_lev=True,
    )

    # 최상단: 오늘의 최종 행동 판정 + 장중 미확정/종가 확정 배지
    render_top_action_banner(
        qqq_eval=qqq_eval,
        soxx_eval=soxx_eval,
        step0_ok=step0_ok,
        step0_reasons=step0_reasons,
        session_state=session_state,
    )

    # 종합 신호 요약 바
    green_cnt = sum(1 for x in indicators if x.signal == "green")
    yellow_cnt = sum(1 for x in indicators if x.signal == "yellow")
    red_cnt = sum(1 for x in indicators if x.signal == "red")
    neutral_cnt = sum(1 for x in indicators if x.signal == "neutral")
    neutral_pill = (
        f'<span class="summary-pill" style="background:{SIGNAL_STYLES["neutral"]["pill_bg"]}; color:#CBD5E1;">'
        f"⚪ 대기 {neutral_cnt}개</span>"
        if neutral_cnt > 0
        else ""
    )

    summary_html = (
        '<div class="summary-bar">'
        f"<strong>📊 Waterfall 신호 요약 ({len(indicators)}개)</strong>"
        f'<span class="summary-pill" style="background:{SIGNAL_STYLES["green"]["pill_bg"]}; color:{SIGNAL_STYLES["green"]["accent"]};">'
        f"🟢 초록불 {green_cnt}개</span>"
        f'<span class="summary-pill" style="background:{SIGNAL_STYLES["yellow"]["pill_bg"]}; color:{SIGNAL_STYLES["yellow"]["accent"]};">'
        f"🟡 노란불 {yellow_cnt}개</span>"
        f'<span class="summary-pill" style="background:{SIGNAL_STYLES["red"]["pill_bg"]}; color:{SIGNAL_STYLES["red"]["accent"]};">'
        f"🔴 빨간불 {red_cnt}개</span>"
        f"{neutral_pill}"
        f'<span style="margin-left:auto; color:#CBD5E1; font-size:0.82rem;">{session_state["badge_desc"]}</span>'
        "</div>"
    )
    st.markdown(summary_html, unsafe_allow_html=True)

    # 데이터 소스별 업로드 기준 시각 (한국 시간 KST)
    render_sync_time_bar(sync_meta)

    # STEP 0 비상 차단기 종합 배너
    if not step0_ok:
        kb_html = (
            '<div class="kill-banner" style="--kb-accent:#F87171; --kb-bg:rgba(248,113,113,0.14);">'
            '<div class="kill-banner-title">🛑 STEP 0 비상 차단기 발동 — 즉시 매수 중단 (전면 관망)</div>'
            f'<div class="kill-banner-desc">발동 사유: {" · ".join(step0_reasons)}</div>'
            "</div>"
        )
    else:
        kb_html = (
            '<div class="kill-banner" style="--kb-accent:#4ADE80; --kb-bg:rgba(74,222,128,0.10);">'
            '<div class="kill-banner-title">✅ STEP 0 비상 차단기 통과 — 아래 STEP 1 → 2 → 3 순차 점검 가능</div>'
            '<div class="kill-banner-desc">미 10년 명목(&lt;5.25%) · 실질(&lt;3.0%) · 엔/달러 급락 경보 모두 정상 범위</div>'
            "</div>"
        )
    st.markdown(kb_html, unsafe_allow_html=True)

    # 브렌트유 조건부 알람 배너 ($95 도달 시에만 화면에 노출, 평소엔 숨김)
    brent_ref = reference_quotes.get("brent", {})
    if "price" in brent_ref and float(brent_ref["price"]) >= BRENT_WARN_LEVEL:
        bp = float(brent_ref["price"])
        is_100 = bp >= BRENT_ALERT_LEVEL
        b_accent = "#F87171" if is_100 else "#FACC15"
        b_bg = "rgba(248,113,113,0.14)" if is_100 else "rgba(250,204,21,0.14)"
        b_title = f"🛢️ 브렌트유 ${bp:,.2f} — $100 돌파 알람!" if is_100 else f"🛢️ 브렌트유 ${bp:,.2f} — $95 경계 도달 알람"
        brent_html = (
            f'<div class="kill-banner" style="--kb-accent:{b_accent}; --kb-bg:{b_bg};">'
            f'<div class="kill-banner-title">{b_title}</div>'
            f'<div class="kill-banner-desc">유가발 인플레 재점화(베어 스티프닝) 경계 필요 · 기준일 {brent_ref.get("as_of", "-")}</div>'
            "</div>"
        ).replace("$", "&#36;")
        st.markdown(brent_html, unsafe_allow_html=True)

    # -------------------------------------------------------------------------
    # STEP 0 [비상 차단기 — Kill Switch] (3개)
    # -------------------------------------------------------------------------
    step0_items = [x for x in indicators if x.group == "step0"]
    st.markdown(
        '<div class="section-label">🛑 STEP 0 · 비상 차단기 (Kill Switch)'
        '<span class="section-sub">하나라도 빨간불이면 아래 단계 볼 필요 없이 즉시 매수 중단</span></div>',
        unsafe_allow_html=True,
    )
    render_signal_grid(step0_items, "signal-grid-3")

    st.divider()

    # -------------------------------------------------------------------------
    # STEP 1 [진입 허가 — 살 것인가, 말 것인가] (4개)
    # -------------------------------------------------------------------------
    step1_items = [x for x in indicators if x.group == "step1"]
    st.markdown(
        (
            '<div class="section-label">🟢 STEP 1 · 진입 허가 (When — 살 것인가, 말 것인가)'
            '<span class="section-sub">VIX · HYG/IEF · QQQ &amp; SOXX 20·50·200일선 및 큰 박스권($123.40~$146.00)</span></div>'
        ).replace("$", "&#36;"),
        unsafe_allow_html=True,
    )
    render_signal_grid(step1_items, "signal-grid-4")

    st.divider()

    # -------------------------------------------------------------------------
    # STEP 2 [종목 선택 — 무엇을 살 것인가] (3개 + 배분 가이드)
    # -------------------------------------------------------------------------
    step2_items = [x for x in indicators if x.group == "step2"]
    st.markdown(
        '<div class="section-label">🎯 STEP 2 · 종목 선택 (What — 무엇을 살 것인가)'
        '<span class="section-sub">QQQ/SPY → SOXX/QQQ + 가변 슬롯 CIBR/QQQ (사이버보안)</span></div>',
        unsafe_allow_html=True,
    )
    render_signal_grid(step2_items, "signal-grid-3")

    soxx_qqq_item = indicator_map["soxx_qqq"]
    cibr_qqq_item = indicator_map["cibr_qqq"]
    if soxx_qqq_item.signal == "green":
        guide_accent = "#4ADE80"
        guide_msg = (
            "<b>💡 현재 섹터 배분 가이드:</b> <code>SOXX / QQQ ≥ 20일선</code> → "
            "<b>반도체 주도 구간</b>. 브로드컴·TSMC·SOXX(및 조건 충족 시 SOXL) 비중 확대 검토."
        )
    else:
        cibr_note = (
            " <b>(CIBR/QQQ 초록불 — 사이버보안 주도 확인!)</b>"
            if cibr_qqq_item.signal == "green"
            else ""
        )
        guide_accent = "#38BDF8"
        guide_msg = (
            "<b>💡 현재 섹터 배분 가이드:</b> <code>SOXX / QQQ &lt; 20일선</code> → "
            "<b>빅테크(알파벳·아마존) · 소프트웨어 · 사이버보안(CIBR) · 전력 인프라 우선 배분</b>, "
            f"반도체 비중은 최소화.{cibr_note}"
        )
    st.markdown(
        f'<div class="guide-banner" style="--gb-accent:{guide_accent};">{guide_msg}</div>',
        unsafe_allow_html=True,
    )

    st.divider()

    # -------------------------------------------------------------------------
    # STEP 3 [돌파 검증 — 진짜인가, 속임수인가] (2개)
    # -------------------------------------------------------------------------
    step3_items = [x for x in indicators if x.group == "step3"]
    st.markdown(
        '<div class="section-label">🔍 STEP 3 · 돌파 거래량 검증 (20일 평균 × 1.2배)'
        '<span class="section-sub">장중에는 경과 시간 환산 예상치 표시 · 저항선(20일선 또는 SOXX $146) 돌파 당일에만 확인</span></div>'.replace("$", "&#36;"),
        unsafe_allow_html=True,
    )
    render_signal_grid(step3_items, "signal-grid-2")

    st.divider()

    # -------------------------------------------------------------------------
    # 12/14 소량 진입 반영 이원화 1·2·3단계 분할 매수 로직
    # -------------------------------------------------------------------------
    sb_head_col, sb_chk_col = st.columns([3.3, 2.2], vertical_alignment="bottom")
    with sb_head_col:
        st.subheader("🎯 이원화 1·2·3단계 분할 매수 엔진 (가용 현금 100% 기준)")
        st.caption(
            "※ QQQ · SOXX 합산 투입 한도 기준 (중복 투입 금지) · 전 단계 STEP 0 통과 필수 · 1차/트랙B는 1배 현물 전용 · 잔여 10~15% 버퍼"
        )
    with sb_chk_col:
        lock_label = (
            "🔓 12/10 4연타 이벤트(FOMC·CPI·10-Q·브로드컴) 통과 완료"
            if st.session_state["event_1210_passed"]
            else "🔒 12/10 4연타 이벤트(FOMC·CPI·10-Q·브로드컴) 통과 확인"
        )
        st.checkbox(
            lock_label,
            key="event_1210_passed",
            help="12/10 4연타 이벤트가 악재 없이 통과된 뒤 체크하면 잠금 해제(🔓)되며 1차 매수 조건에 즉시 반영됩니다.",
        )

    split_html = f'<div class="stage-grid">{qqq_eval["card_html"]}{soxx_eval["card_html"]}</div>'.replace("$", "&#36;")
    st.markdown(split_html, unsafe_allow_html=True)

    st.divider()

    # -------------------------------------------------------------------------
    # 하단 차트: QQQ & SOXX 이동평균선 (20·50·200일) + 스윙 추세선 + 회귀 채널 + 돌파선/투매음영
    # -------------------------------------------------------------------------
    chart_header_col, range_col = st.columns([3.4, 2.0], vertical_alignment="center")
    with chart_header_col:
        st.header("📈 QQQ & SOXX 이동평균선 & 추세선 (20 / 50 / 200일)")
    with range_col:
        period_choice = st.radio(
            "차트 표시 기간",
            options=["전체 (3년)", "최근 1년", "최근 6개월"],
            horizontal=True,
            label_visibility="collapsed",
        )

    opt_col1, opt_col2, opt_col3, opt_col4 = st.columns([1.2, 1.5, 1.3, 2.2], vertical_alignment="center")
    with opt_col1:
        show_ref_lines = st.checkbox("돌파선·투매음영 표시", value=True)
    with opt_col2:
        show_swing_tl = st.checkbox("추세선 (저항·바닥·지지)", value=True)
    with opt_col3:
        show_reg_ch = st.checkbox("선형 회귀 채널 (±1.5σ)", value=True)
    with opt_col4:
        trend_choice = st.radio(
            "추세선 기간",
            options=list(TREND_LOOKBACK_OPTIONS.keys()),
            index=1,
            horizontal=True,
            help="최근 N거래일 일봉 종가 기준으로 저항선·바닥선·우상향 지지선을 계산합니다. (기본 60거래일)",
        )
    trend_lookback, trend_tag = TREND_LOOKBACK_OPTIONS[trend_choice]

    months_map = {"전체 (3년)": None, "최근 1년": 12, "최근 6개월": 6}
    selected_months = months_map[period_choice]

    qqq_item = indicator_map["qqq"]
    qqq_refs: Optional[list[tuple[float, str, str]]] = None
    qqq_bands: Optional[list[tuple[float, float, str, str]]] = None
    if show_ref_lines:
        qqq_refs = []
        if qqq_item.ma200 is not None:
            qqq_refs.append((qqq_item.ma200, f"상단 돌파 200일선 ${qqq_item.ma200:,.2f}", "#4ADE80"))
        if qqq_item.ma50 is not None:
            qqq_refs.append((qqq_item.ma50, f"상단 돌파 50일선 ${qqq_item.ma50:,.2f}", "#22C55E"))
        qqq_bands = [(QQQ_TRACK_B_LOW, QQQ_TRACK_B_HIGH, "하단 투매 (트랙B $608~$615)", "#F87171")]

    soxx_refs = (
        [
            (SOXX_BOX_HIGH, "상단 돌파 $146.00", "#4ADE80"),
            (SOXX_BOX_LOW, "큰 박스 하단 $123.40", "#FB923C"),
        ]
        if show_ref_lines
        else None
    )
    soxx_bands = (
        [(SOXX_TRACK_B_LOW, SOXX_TRACK_B_HIGH, "하단 투매 (트랙B $123~$125)", "#F87171")]
        if show_ref_lines
        else None
    )

    render_ma_chart(
        qqq_item,
        months=selected_months,
        close_color="#38BDF8",
        ref_lines=qqq_refs,
        ref_bands=qqq_bands,
        show_swing_trendlines=show_swing_tl,
        show_regression_channel=show_reg_ch,
        trend_lookback=trend_lookback,
        trend_tag=trend_tag,
    )
    st.divider()
    render_ma_chart(
        indicator_map["soxx"],
        months=selected_months,
        close_color="#2DD4BF",
        ref_lines=soxx_refs,
        ref_bands=soxx_bands,
        show_swing_trendlines=show_swing_tl,
        show_regression_channel=show_reg_ch,
        trend_lookback=trend_lookback,
        trend_tag=trend_tag,
    )

    # -------------------------------------------------------------------------
    # 하단 접이식 영역: 참고용(브렌트유·비트코인) + 4단계 Waterfall 가이드
    # -------------------------------------------------------------------------
    with st.expander("📌 참고용 지표 (브렌트유 알람 · 비트코인) & 4단계 Waterfall 기준 안내"):
        ref_lines_md = []
        brent = reference_quotes.get("brent", {})
        if "price" in brent:
            ref_lines_md.append(
                f"- **브렌트유 선물 (`BZ=F`):** **\\${brent['price']:,.2f}** "
                f"({brent['sign']}{brent['diff']:,.2f}, {brent['sign']}{brent['pct']:.2f}% | {brent['as_of']}) "
                f"— *평소 화면 비노출, \\$95 / \\$100 도달 시 상단 알람 자동 표시*"
            )
        btc = reference_quotes.get("btc", {})
        if "price" in btc:
            ref_lines_md.append(
                f"- **비트코인 (`BTC-USD`):** **\\${btc['price']:,.0f}** "
                f"({btc['sign']}{btc['diff']:,.0f}, {btc['sign']}{btc['pct']:.2f}% | {btc['as_of']}) "
                f"— *PQC 개별 악재 왜곡으로 참고용 강등*"
            )
        ref_section = "\n".join(ref_lines_md) if ref_lines_md else "- 참고 지표 수신 대기 중"

        st.markdown(
            f"""
            **참고용 지표 (메인 신호등 제외)**
            {ref_section}

            ---

            **4단계 Waterfall 체크 순서 (3분 컷)**
            1. **STEP 0 [비상 차단기 — Kill Switch]**: `미 10년 명목금리 < 5.25%` **AND** `미 10년 실질금리 < 3.0%` *(12/18까지 `USD/JPY` 급락 경보 병행)*. 하나라도 빨간불이면 즉시 매수 중단.
            2. **STEP 1 [진입 허가]**: `VIX ≤ 25` + `HYG/IEF` 초록불(또는 저점 지지) + `QQQ · SOXX` 20·50·200일선 및 `SOXX` 큰 박스권(`\\$123.40–\\$146.00`) 위치 확인.
            3. **STEP 2 [종목 선택]**: `QQQ/SPY` → `SOXX/QQQ` + 가변 슬롯 `CIBR/QQQ`. `SOXX/QQQ < 20일선`이면 빅테크·SW·사이버보안·인프라 우선, `≥ 20일선` 전환 시 반도체 확대.
            4. **STEP 3 [돌파 검증]**: 저항선(20일선 또는 `SOXX \\$146`) 돌파 당일에만 **20일 평균 거래량 × 1.2배 이상** 유입 여부 확인.

            **이원화 1·2·3단계 분할 매수 기준 (합산 기준 · 전 단계 `STEP 0` 통과 필수)**
            - **1차 매수 (선발대 · 15~20% · 1배 현물 전용 / 레버리지 금지)**: `STEP 0` + `VIX ≤ 25` + `HYG/IEF 저점지지·초록` + `12/10 이벤트 통과` *(12/14 전후 소량 선진입)*
            - **2차 매수 (본대 · 35~40%)**:
              - **트랙 A (추세 전환 · 1배 현물 + QLD/SOXL 1차)**: `STEP 0` + `VIX ≤ 25` + `HYG/IEF 초록` + **`현재가 > 20일선 (2일 종가 안착)`** *(SOXL은 `SOXX/QQQ` 초록 추가)*
              - **트랙 B (투매 저점 · 1배 현물 전용 / 레버리지 금지)**: `STEP 0` + 저점 도달 (`QQQ \\$608–\\$615` / `SOXX \\$123–\\$125`)
            - **3차 매수 (추세 완성 · 30~35%, 잔여 10~15% 버퍼 · 주도 본주 + QLD/SOXL 2차)**: `STEP 0` + `VIX ≤ 25` + `HYG/IEF 초록` + **`현재가 > max(50일, 200일)`** *(50·200일선 간격 3% 미만 시 `min`에서 절반 · `max`에서 절반 분할 진입 가능)*
            """
        )

    # -------------------------------------------------------------------------
    # 대시보드 최하단: 국제 유가 현황 (WTI 원유 · 브렌트유)
    # -------------------------------------------------------------------------
    st.divider()
    st.markdown('<div class="section-label">🛢️ 국제 유가 현황 (WTI 원유 · 브렌트유)</div>', unsafe_allow_html=True)
    render_oil_footer(reference_quotes)


if __name__ == "__main__":
    main()
