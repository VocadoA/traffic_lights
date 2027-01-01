from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
import html
import io
import json
import os
from pathlib import Path
import re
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
TOSS_PRICE_SYMBOLS = ["QQQ", "SOXX", "HYG", "IEF", "SPY", "RSP", "KBE", "SOXL", "QLD"]
FRED_CSV_BASE = "https://fred.stlouisfed.org/graph/fredgraph.csv?id="
TREASURY_CSV_BASE = "https://home.treasury.gov/resource-center/data-chart-center/interest-rates/daily-treasury-rates.csv"
_TOSS_TOKEN_CACHE: dict[str, object] = {"client_id": "", "access_token": "", "expires_at": 0.0}

# 핵심 전략 파라미터
TNX_KILL_SWITCH = 5.25
REAL10Y_KILL_SWITCH = 3.0
BOJ_TEMP_DEADLINE = date(2026, 12, 18)
VOLUME_BREAKOUT_MULT = 1.20
BRENT_WARN_LEVEL = 92.0
BRENT_ALERT_LEVEL = 95.0

# 신규 박스권 상수 (차트 표시선 및 분할 매수 엔진 · STEP 3 공용)
BOX_LEVELS: dict[str, dict[str, object]] = {
    "QQQ": {
        "track_b_band": (608.00, 615.00),
        "pivot_mid": 647.00,
        "short_box_high": 672.00,
    },
    "SOXX": {
        "track_b_band": (123.40, 125.00),
        "pivot_mid": 135.00,
        "box_high": 146.00,
    },
}
QQQ_TRACK_B_LOW, QQQ_TRACK_B_HIGH = BOX_LEVELS["QQQ"]["track_b_band"]
QQQ_BOX_HIGH = float(BOX_LEVELS["QQQ"]["short_box_high"])
SOXX_TRACK_B_LOW, SOXX_TRACK_B_HIGH = BOX_LEVELS["SOXX"]["track_b_band"]
SOXX_BOX_LOW = float(SOXX_TRACK_B_LOW)
SOXX_BOX_HIGH = float(BOX_LEVELS["SOXX"]["box_high"])

PRICE_CONFIG_PATH = Path(__file__).resolve().parent / "box_levels.json"
DEFAULT_PRICE_CONFIG: dict[str, float] = {
    "qqq_track_b_low": float(QQQ_TRACK_B_LOW),
    "qqq_track_b_high": float(QQQ_TRACK_B_HIGH),
    "qqq_pivot_mid": float(BOX_LEVELS["QQQ"]["pivot_mid"]),
    "qqq_box_high": float(QQQ_BOX_HIGH),
    "soxx_track_b_low": float(SOXX_TRACK_B_LOW),
    "soxx_track_b_high": float(SOXX_TRACK_B_HIGH),
    "soxx_pivot_mid": float(BOX_LEVELS["SOXX"]["pivot_mid"]),
    "soxx_box_high": float(SOXX_BOX_HIGH),
    "brent_warn": float(BRENT_WARN_LEVEL),
    "brent_alert": float(BRENT_ALERT_LEVEL),
}


def _load_price_config() -> dict[str, float]:
    """저장된 box_levels.json에서 고정 가격대 설정을 불러옵니다 (없으면 기본값)."""
    cfg = dict(DEFAULT_PRICE_CONFIG)
    if PRICE_CONFIG_PATH.exists():
        try:
            raw = json.loads(PRICE_CONFIG_PATH.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                for k in cfg:
                    if k in raw and raw[k] is not None:
                        cfg[k] = float(raw[k])
        except Exception:  # noqa: BLE001
            pass
    return cfg


def _save_price_config(cfg: dict[str, float]) -> None:
    """사용자가 수정한 고정 가격대 설정을 box_levels.json에 영구 저장합니다."""
    clean = {k: round(float(cfg.get(k, v)), 2) for k, v in DEFAULT_PRICE_CONFIG.items()}
    PRICE_CONFIG_PATH.write_text(json.dumps(clean, ensure_ascii=False, indent=2), encoding="utf-8")


def _fmt_price_compact(val: float) -> str:
    """정수면 $672, 소수점이 있으면 $123.4 또는 $123.45 형태로 깔끔하게 표기합니다."""
    if abs(val - round(val)) < 1e-6:
        return f"${val:,.0f}"
    if abs(val * 10 - round(val * 10)) < 1e-6:
        return f"${val:,.1f}"
    return f"${val:,.2f}"


# 섹터별 워치리스트 (13개 섹터 · 총 90종목 · US 74 / KR 16)
SECTOR_WATCHLIST: list[tuple[str, list[tuple[str, str, str]]]] = [
    (
        "빅테크 · 하이퍼스케일러",
        [
            ("알파벳 A", "GOOGL", "US"),
            ("아마존", "AMZN", "US"),
            ("메타", "META", "US"),
            ("마이크로소프트", "MSFT", "US"),
            ("스페이스X", "SPCX", "US"),
            ("앤트로픽", "ANT", "US"),
            ("애플", "AAPL", "US"),
        ],
    ),
    (
        "반도체 · AI 서버",
        [
            ("엔비디아", "NVDA", "US"),
            ("AMD", "AMD", "US"),
            ("브로드컴", "AVGO", "US"),
            ("퀄컴", "QCOM", "US"),
            ("ARM 홀딩스(ADR)", "ARM", "US"),
            ("슈퍼 마이크로 컴퓨터", "SMCI", "US"),
            ("델 테크놀로지스", "DELL", "US"),
        ],
    ),
    (
        "메모리",
        [
            ("마이크론 테크놀로지", "MU", "US"),
            ("SK하이닉스(ADR)", "SKHY", "US"),
            ("SK하이닉스", "000660.KS", "KR"),
            ("삼성전자", "005930.KS", "KR"),
            ("샌디스크", "SNDK", "US"),
            ("씨게이트", "STX", "US"),
        ],
    ),
    (
        "에너지 · 전력",
        [
            ("GE 버노바", "GEV", "US"),
            ("블룸 에너지", "BE", "US"),
            ("퍼스트 솔라", "FSLR", "US"),
            ("이턴 코퍼레이션", "ETN", "US"),
            ("넥스트에라 에너지", "NEE", "US"),
            ("비스트라 에너지", "VST", "US"),
            ("컨스텔레이션 에너지", "CEG", "US"),
            ("파월 인더스트리스", "POWL", "US"),
            ("셰브론", "CVX", "US"),
            ("LS ELECTRIC", "010120.KS", "KR"),
            ("HD현대일렉트릭", "267260.KS", "KR"),
            ("삼성SDI", "006400.KS", "KR"),
            ("두산에너빌리티", "034020.KS", "KR"),
            ("두산퓨얼셀", "336260.KS", "KR"),
        ],
    ),
    (
        "보안",
        [
            ("크라우드스트라이크", "CRWD", "US"),
            ("팔로알토 네트웍스", "PANW", "US"),
            ("시스코 시스템즈", "CSCO", "US"),
            ("포티넷", "FTNT", "US"),
            ("체크포인트", "CHKP", "US"),
        ],
    ),
    (
        "반도체 소부장",
        [
            ("TSMC(ADR)", "TSM", "US"),
            ("ASML 홀딩(ADR)", "ASML", "US"),
            ("어플라이드 머티리얼즈", "AMAT", "US"),
            ("램 리서치", "LRCX", "US"),
            ("삼성전기", "009150.KS", "KR"),
            ("한미반도체", "042700.KS", "KR"),
            ("주성엔지니어링", "036930.KQ", "KR"),
            ("원익IPS", "240810.KQ", "KR"),
        ],
    ),
    (
        "광통신 · 냉각 인프라",
        [
            ("루멘텀 홀딩스", "LITE", "US"),
            ("코히런트", "COHR", "US"),
            ("버티브 홀딩스", "VRT", "US"),
            ("모덱서스 솔루션스", "MOD", "US"),
        ],
    ),
    (
        "소프트웨어 · AI · IT서비스",
        [
            ("팔란티어", "PLTR", "US"),
            ("삼성SDS", "018260.KS", "KR"),
            ("서비스나우", "NOW", "US"),
            ("앱러빈", "APP", "US"),
            ("세일즈포스", "CRM", "US"),
            ("유니티 소프트웨어", "U", "US"),
            ("액센츄어", "ACN", "US"),
            ("레딧", "RDDT", "US"),
            ("쇼피파이", "SHOP", "US"),
            ("베리사인", "VRSN", "US"),
            ("IGV (소프트웨어 ETF)", "IGV", "US"),
            ("LG CNS", "064400.KS", "KR"),
        ],
    ),
    (
        "피지컬 AI",
        [
            ("테슬라", "TSLA", "US"),
            ("현대차", "005380.KS", "KR"),
            ("레인보우로보틱스", "277810.KQ", "KR"),
            ("두산로보틱스", "454910.KS", "KR"),
        ],
    ),
    (
        "네오클라우드",
        [
            ("코어위브", "CRWV", "US"),
            ("네비우스 그룹", "NBIS", "US"),
            ("아이렌", "IREN", "US"),
            ("샤론AI", "SHAZ", "US"),
        ],
    ),
    (
        "금융 · 핀테크",
        [
            ("골드만삭스", "GS", "US"),
            ("모건스탠리", "MS", "US"),
            ("제이피모건 체이스", "JPM", "US"),
            ("뱅크오브아메리카", "BAC", "US"),
            ("비자", "V", "US"),
            ("마스터카드", "MA", "US"),
            ("로빈후드", "HOOD", "US"),
        ],
    ),
    (
        "바이오 · 헬스케어",
        [
            ("IBB (바이오 ETF)", "IBB", "US"),
            ("XLV (헬스케어 ETF)", "XLV", "US"),
            ("일라이 릴리", "LLY", "US"),
            ("존슨 앤 존슨", "JNJ", "US"),
            ("유나이티드헬스 그룹", "UNH", "US"),
        ],
    ),
    (
        "가치 · 소비재",
        [
            ("버크셔 해서웨이 B", "BRK-B", "US"),
            ("코카콜라", "KO", "US"),
            ("월마트", "WMT", "US"),
            ("코스트코", "COST", "US"),
            ("맥도날드", "MCD", "US"),
            ("달러 트리", "DLTR", "US"),
            ("레나", "LEN", "US"),
        ],
    ),
]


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
    white-space: nowrap;
    flex-shrink: 0;
}
/* 삼성/모바일 커스텀 시스템 폰트에서 st.expander Material 아이콘(arrow_right) 텍스트 겹침 방지 */
[data-testid="stExpander"] summary [data-testid="stIconMaterial"] {
    font-size: 0 !important;
    line-height: 1 !important;
    width: 1.05rem !important;
    min-width: 1.05rem !important;
    height: 1.05rem !important;
    overflow: hidden !important;
    display: inline-flex !important;
    align-items: center !important;
    justify-content: center !important;
    flex-shrink: 0 !important;
}
[data-testid="stExpander"] summary [data-testid="stIconMaterial"]::before {
    content: "▸";
    font-size: 0.95rem !important;
    line-height: 1;
    color: #94A3B8;
    display: inline-block;
    transition: transform 0.15s ease;
}
[data-testid="stExpander"] details[open] > summary [data-testid="stIconMaterial"]::before {
    transform: rotate(90deg);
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
.live-tag {
    display: inline-block;
    margin-left: 0.22rem;
    padding: 0.04rem 0.34rem;
    border-radius: 999px;
    font-size: 0.6rem;
    font-weight: 700;
    color: #FACC15;
    background: rgba(250, 204, 21, 0.14);
    border: 1px solid rgba(250, 204, 21, 0.4);
    vertical-align: middle;
}
.kbe-subline {
    margin-top: 0.36rem;
    padding-top: 0.36rem;
    border-top: 1px dashed #475569;
    font-size: 0.67rem;
    color: #CBD5E1;
    line-height: 1.38;
    word-break: keep-all;
}
.boj-pill {
    display: inline-flex;
    align-items: center;
    gap: 0.3rem;
    padding: 0.22rem 0.66rem;
    border-radius: 999px;
    font-size: 0.74rem;
    font-weight: 700;
    white-space: nowrap;
    border: 1px solid var(--boj-accent, #64748B);
    background: var(--boj-bg, rgba(148, 163, 184, 0.14));
    color: var(--boj-accent, #E2E8F0);
}
.hero-warn-row {
    display: flex;
    flex-wrap: wrap;
    gap: 0.4rem;
    margin-top: 0.28rem;
}
.hero-warn-tag {
    display: inline-flex;
    align-items: center;
    gap: 0.25rem;
    padding: 0.15rem 0.56rem;
    border-radius: 999px;
    font-size: 0.73rem;
    font-weight: 800;
    background: rgba(248, 113, 113, 0.18);
    color: #FCA5A5;
    border: 1px solid rgba(248, 113, 113, 0.55);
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
.lev-stack {
    display: flex;
    flex-direction: column;
    gap: 0.72rem;
    width: 100%;
    margin-top: 0.35rem;
}
.lev-card {
    background-color: #1E293B;
    color: #F8FAFC;
    border: 1px solid #334155;
    border-left: 5px solid #38BDF8;
    border-radius: 12px;
    padding: 0.88rem 1.15rem;
    box-sizing: border-box;
    box-shadow: 0 4px 12px rgba(0, 0, 0, 0.18);
    display: flex;
    flex-direction: column;
    gap: 0.62rem;
}
.lev-top {
    display: flex;
    align-items: center;
    justify-content: space-between;
    flex-wrap: wrap;
    gap: 0.75rem;
}
.lev-title {
    font-size: 1.02rem;
    font-weight: 800;
    color: #F8FAFC;
    white-space: nowrap;
}
.lev-meta {
    font-size: 0.78rem;
    color: #94A3B8;
    margin-top: 0.12rem;
}
.lev-price-wrap {
    display: flex;
    align-items: baseline;
    gap: 0.65rem;
    flex-wrap: wrap;
}
.lev-price {
    font-size: 1.42rem;
    font-weight: 900;
    color: #FFFFFF;
    line-height: 1.15;
}
.lev-delta {
    font-size: 0.96rem;
    font-weight: 800;
}
.lev-hist-bar {
    display: flex;
    align-items: center;
    flex-wrap: wrap;
    gap: 0.48rem;
    padding-top: 0.56rem;
    border-top: 1px solid #334155;
}
.lev-hist-label {
    font-size: 0.82rem;
    font-weight: 700;
    color: #94A3B8;
    margin-right: 0.15rem;
}
.lev-hist-chip {
    display: inline-flex;
    align-items: center;
    gap: 0.34rem;
    padding: 0.22rem 0.62rem;
    border-radius: 8px;
    background: #0F172A;
    border: 1px solid #334155;
    font-size: 0.86rem;
    font-weight: 700;
    color: #CBD5E1;
    white-space: nowrap;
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
@media (max-width: 960px) {
    h1 {
        font-size: 1.45rem !important;
        line-height: 1.26 !important;
    }
    .signal-grid-4 {
        grid-template-columns: repeat(2, minmax(0, 1fr));
        gap: 0.6rem;
    }
    .signal-grid-3 {
        grid-template-columns: repeat(3, minmax(0, 1fr));
        gap: 0.6rem;
    }
    .signal-grid-2 {
        grid-template-columns: repeat(2, minmax(0, 1fr));
        gap: 0.6rem;
    }
    .stage-grid {
        grid-template-columns: 1fr;
    }
    .signal-card {
        padding: 0.6rem 0.54rem 0.56rem;
        gap: 0.24rem;
    }
    .traffic-bulb {
        width: 24px;
        height: 24px;
        border-width: 2px;
    }
    .card-title {
        font-size: 0.79rem;
    }
    .status-badge {
        font-size: 0.8rem;
    }
    .metric-value {
        font-size: 1.02rem;
    }
}
@media (max-width: 600px) {
    .signal-grid-4,
    .signal-grid-3,
    .signal-grid-2 {
        grid-template-columns: repeat(2, minmax(0, 1fr));
        gap: 0.46rem;
    }
    .signal-grid-3 > .signal-card:last-child:nth-child(odd) {
        grid-column: 1 / -1;
    }
    .oil-grid,
    .source-time-grid,
    .stage-grid {
        grid-template-columns: 1fr;
    }
    .signal-card {
        border-top: 3px solid var(--accent-color);
        border-left: 1px solid #334155;
        text-align: center;
        padding: 0.5rem 0.45rem 0.46rem;
        border-radius: 10px;
        gap: 0.18rem;
    }
    .traffic-light-wrap {
        flex-direction: row;
        justify-content: center;
        gap: 0.34rem;
        margin: 0.06rem 0;
    }
    .traffic-bulb {
        width: 18px;
        height: 18px;
        border-width: 1.5px;
        box-shadow: 0 0 8px var(--glow-color), inset 0 -2px 4px rgba(0, 0, 0, 0.3), inset 0 2px 4px rgba(255, 255, 255, 0.35);
    }
    .card-title {
        font-size: 0.75rem;
        line-height: 1.2;
    }
    .card-ticker {
        font-size: 0.62rem;
    }
    .status-badge {
        font-size: 0.74rem;
        white-space: normal;
        line-height: 1.18;
    }
    .metric-value {
        font-size: 0.94rem;
    }
    .metric-delta {
        font-size: 0.65rem;
    }
    .metric-sub {
        font-size: 0.62rem;
        padding-top: 0.28rem;
        margin-top: 0.14rem;
        line-height: 1.32;
    }
    .action-hero {
        padding: 0.68rem 0.8rem;
        gap: 0.45rem;
    }
    .action-hero-verdict {
        font-size: 0.96rem;
    }
    .kill-banner {
        padding: 0.58rem 0.72rem;
    }
    .section-label {
        font-size: 0.86rem;
    }
    .summary-bar {
        padding: 0.54rem 0.7rem;
        gap: 0.36rem;
        font-size: 0.78rem;
    }
    .summary-pill {
        padding: 0.14rem 0.5rem;
        font-size: 0.74rem;
    }
}
/* 맨 하단 실전 활용법(KBE 2단 신용 방어선) · 단계별 투입 메커니즘 · 집행 체크 */
.guide-panel {
    background: #111827;
    border: 1px solid #334155;
    border-radius: 14px;
    padding: 1.05rem 1.15rem;
    margin-bottom: 1.0rem;
    color: #E2E8F0;
}
.guide-heading {
    font-size: 0.98rem;
    font-weight: 800;
    color: #F8FAFC;
    margin-bottom: 0.25rem;
}
.guide-sub {
    font-size: 0.80rem;
    color: #94A3B8;
    line-height: 1.5;
    margin-bottom: 0.85rem;
}
.guide-kbe-grid {
    display: grid;
    grid-template-columns: repeat(4, minmax(0, 1fr));
    gap: 0.72rem;
}
@media (max-width: 1120px) {
    .guide-kbe-grid {
        grid-template-columns: repeat(2, minmax(0, 1fr));
    }
}
@media (max-width: 640px) {
    .guide-kbe-grid {
        grid-template-columns: 1fr;
    }
}
.guide-kbe-card {
    background: #1E293B;
    border: 1px solid #334155;
    border-top: 3.5px solid var(--kbe-accent);
    border-radius: 11px;
    padding: 0.78rem 0.85rem;
    display: flex;
    flex-direction: column;
    gap: 0.36rem;
}
.guide-kbe-title {
    font-size: 0.85rem;
    font-weight: 800;
    color: var(--kbe-accent);
}
.guide-kbe-cond {
    font-size: 0.75rem;
    font-weight: 700;
    color: #F1F5F9;
    background: rgba(15, 23, 42, 0.72);
    border: 1px solid rgba(148, 163, 184, 0.22);
    border-radius: 7px;
    padding: 0.28rem 0.48rem;
    line-height: 1.38;
}
.guide-kbe-desc {
    font-size: 0.76rem;
    color: #CBD5E1;
    line-height: 1.48;
}
.mech-table-wrap {
    overflow-x: auto;
    border: 1px solid #334155;
    border-radius: 11px;
    background: #1E293B;
}
.mech-table {
    width: 100%;
    border-collapse: collapse;
    table-layout: fixed;
    font-size: 0.80rem;
    color: #E2E8F0;
}
.mech-table th {
    background: #0F172A;
    color: #94A3B8;
    font-weight: 800;
    text-align: left;
    padding: 0.65rem 0.72rem;
    border-bottom: 1.5px solid #334155;
    white-space: nowrap;
}
.mech-table th.col-center,
.mech-table td.col-center {
    text-align: center;
}
.mech-table td {
    padding: 0.72rem 0.72rem;
    border-bottom: 1px solid rgba(51, 65, 85, 0.75);
    vertical-align: middle;
    line-height: 1.52;
    word-break: keep-all;
}
.mech-table tr:last-child td {
    border-bottom: none;
}
.mech-stage-main {
    font-weight: 800;
    color: #F8FAFC;
    font-size: 0.83rem;
}
.mech-stage-sub {
    font-size: 0.73rem;
    color: #94A3B8;
    margin-top: 0.1rem;
}
.mech-pct {
    font-size: 1.04rem;
    font-weight: 900;
    color: #38BDF8;
    white-space: nowrap;
}
.mech-pct-sub {
    font-size: 0.71rem;
    color: #94A3B8;
    margin-top: 0.12rem;
    line-height: 1.35;
}
.mech-badge {
    display: inline-block;
    padding: 0.08rem 0.42rem;
    border-radius: 6px;
    font-size: 0.73rem;
    font-weight: 800;
    vertical-align: baseline;
    margin: 0.04rem 0.08rem;
}
.mb-green { background: rgba(74, 222, 128, 0.16); color: #4ADE80; border: 1px solid rgba(74, 222, 128, 0.35); }
.mb-yellow { background: rgba(250, 204, 21, 0.16); color: #FACC15; border: 1px solid rgba(250, 204, 21, 0.35); }
.mb-orange { background: rgba(251, 146, 60, 0.16); color: #FB923C; border: 1px solid rgba(251, 146, 60, 0.35); }
.mb-red { background: rgba(248, 113, 113, 0.16); color: #F87171; border: 1px solid rgba(248, 113, 113, 0.35); }
.mb-blue { background: rgba(56, 189, 248, 0.15); color: #38BDF8; border: 1px solid rgba(56, 189, 248, 0.35); }
.ops-grid {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 0.72rem;
    margin-top: 0.85rem;
}
@media (max-width: 820px) {
    .ops-grid {
        grid-template-columns: 1fr;
    }
}
.ops-card {
    background: #1E293B;
    border: 1px solid #334155;
    border-left: 3.5px solid var(--ops-accent);
    border-radius: 10px;
    padding: 0.72rem 0.88rem;
}
.ops-title {
    font-size: 0.82rem;
    font-weight: 800;
    color: var(--ops-accent);
    margin-bottom: 0.24rem;
}
.ops-body {
    font-size: 0.77rem;
    color: #CBD5E1;
    line-height: 1.5;
}
/* 섹터별 워치리스트 (토스 스타일 미니 스파크라인 카드) */
.wl-summary-bar {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 0.55rem;
    padding: 0.68rem 1rem;
    border-radius: 12px;
    background: #111827;
    border: 1px solid #1F2937;
    margin-bottom: 0.9rem;
    font-size: 0.85rem;
    color: #E2E8F0;
}
.wl-summary-pill {
    display: inline-flex;
    align-items: center;
    gap: 0.25rem;
    padding: 0.18rem 0.62rem;
    border-radius: 999px;
    font-weight: 700;
    font-size: 0.8rem;
    white-space: nowrap;
    flex-shrink: 0;
}
.wl-grid {
    display: flex;
    align-items: flex-start;
    gap: 0.9rem;
    width: 100%;
}
.wl-col {
    flex: 1 1 0;
    min-width: 0;
    display: flex;
    flex-direction: column;
    gap: 0.9rem;
}
@media (max-width: 960px) {
    .wl-grid {
        flex-direction: row;
        gap: 0.55rem;
    }
    .wl-col {
        gap: 0.55rem;
    }
    .wl-sector-card {
        padding: 0.6rem 0.62rem 0.44rem;
    }
    .wl-sector-hdr {
        padding-bottom: 0.42rem;
    }
    .wl-sector-title {
        font-size: 0.84rem;
    }
    .wl-sector-avg {
        font-size: 0.69rem;
        padding: 0.1rem 0.42rem;
    }
    .wl-row {
        gap: 0.42rem;
        padding: 0.4rem 0.2rem;
    }
    .wl-spark,
    .wl-spark-empty {
        width: 50px;
        height: 24px;
        flex: 0 0 50px;
    }
    .wl-name {
        font-size: 0.8rem;
    }
    .wl-meta {
        font-size: 0.66rem;
    }
    .wl-price {
        font-size: 0.81rem;
    }
    .wl-pct {
        font-size: 0.72rem;
    }
    .wl-pct-sub {
        font-size: 0.62rem;
    }
}
@media (max-width: 560px) {
    .wl-cols-2,
    .wl-cols-3 {
        gap: 0.36rem;
    }
    .wl-cols-2 .wl-col,
    .wl-cols-3 .wl-col {
        gap: 0.45rem;
    }
    .wl-cols-2 .wl-sector-card,
    .wl-cols-3 .wl-sector-card {
        padding: 0.46rem 0.44rem 0.34rem;
        border-radius: 10px;
    }
    .wl-cols-2 .wl-sector-title,
    .wl-cols-3 .wl-sector-title {
        font-size: 0.76rem;
    }
    .wl-cols-2 .wl-sector-count,
    .wl-cols-3 .wl-sector-count {
        font-size: 0.64rem;
        margin-left: 0.2rem;
    }
    .wl-cols-2 .wl-sector-avg,
    .wl-cols-3 .wl-sector-avg {
        font-size: 0.63rem;
        padding: 0.08rem 0.32rem;
    }
    .wl-cols-2 .wl-row,
    .wl-cols-3 .wl-row {
        gap: 0.28rem;
        padding: 0.34rem 0.12rem;
    }
    .wl-cols-2 .wl-name,
    .wl-cols-3 .wl-name {
        font-size: 0.72rem;
    }
    .wl-cols-2 .wl-meta,
    .wl-cols-3 .wl-meta {
        font-size: 0.6rem;
        gap: 0.2rem;
    }
    .wl-cols-2 .wl-mkt-tag,
    .wl-cols-3 .wl-mkt-tag {
        font-size: 0.54rem;
        padding: 0.02rem 0.22rem;
    }
    .wl-cols-2 .wl-price,
    .wl-cols-3 .wl-price {
        font-size: 0.73rem;
    }
    .wl-cols-2 .wl-pct,
    .wl-cols-3 .wl-pct {
        font-size: 0.66rem;
    }
    .wl-cols-2 .wl-pct-sub,
    .wl-cols-3 .wl-pct-sub {
        font-size: 0.58rem;
    }
    .wl-cols-2 .wl-spark,
    .wl-cols-2 .wl-spark-empty {
        width: 32px;
        height: 18px;
        flex: 0 0 32px;
    }
    .wl-cols-3 .wl-spark,
    .wl-cols-3 .wl-spark-empty {
        display: none;
    }
}
.wl-sector-card {
    background: #111827;
    border: 1px solid #1F2937;
    border-radius: 14px;
    padding: 0.8rem 0.95rem 0.55rem;
    box-sizing: border-box;
    box-shadow: 0 4px 14px rgba(0, 0, 0, 0.24);
}
.wl-sector-hdr {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 0.5rem;
    padding-bottom: 0.58rem;
    margin-bottom: 0.22rem;
    border-bottom: 1px solid #1F2937;
}
.wl-sector-title {
    font-size: 0.95rem;
    font-weight: 800;
    color: #F8FAFC;
    letter-spacing: -0.01em;
}
.wl-sector-count {
    font-size: 0.74rem;
    font-weight: 600;
    color: #94A3B8;
    margin-left: 0.35rem;
}
.wl-sector-avg {
    display: inline-flex;
    align-items: center;
    padding: 0.14rem 0.52rem;
    border-radius: 999px;
    font-size: 0.75rem;
    font-weight: 700;
    background: rgba(148, 163, 184, 0.12);
    white-space: nowrap;
}
.wl-row {
    display: flex;
    align-items: center;
    gap: 0.72rem;
    padding: 0.52rem 0.35rem;
    border-bottom: 1px solid rgba(148, 163, 184, 0.10);
    border-radius: 8px;
    transition: background-color 0.14s ease;
}
.wl-row:last-child {
    border-bottom: none;
}
.wl-row:hover {
    background-color: rgba(148, 163, 184, 0.08);
}
.wl-spark {
    width: 78px;
    height: 32px;
    flex: 0 0 78px;
    display: flex;
    align-items: center;
    justify-content: center;
}
.wl-spark-empty {
    width: 78px;
    height: 32px;
    border-radius: 6px;
    background: rgba(148, 163, 184, 0.08);
    display: flex;
    align-items: center;
    justify-content: center;
    color: #64748B;
    font-size: 0.68rem;
}
.wl-info {
    flex: 1 1 auto;
    min-width: 0;
}
.wl-name {
    font-size: 0.89rem;
    font-weight: 700;
    color: #F1F5F9;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
    line-height: 1.28;
}
.wl-meta {
    display: flex;
    align-items: center;
    gap: 0.34rem;
    margin-top: 0.1rem;
    font-size: 0.71rem;
    color: #94A3B8;
    line-height: 1.2;
}
.wl-mkt-tag {
    display: inline-block;
    padding: 0.04rem 0.3rem;
    border-radius: 4px;
    font-size: 0.62rem;
    font-weight: 700;
    letter-spacing: 0.02em;
}
.wl-mkt-us {
    background: rgba(56, 189, 248, 0.14);
    color: #38BDF8;
}
.wl-mkt-kr {
    background: rgba(251, 191, 36, 0.14);
    color: #FBBF24;
}
.wl-price-col {
    flex: 0 0 auto;
    text-align: right;
    line-height: 1.24;
    white-space: nowrap;
}
.wl-price {
    font-size: 0.9rem;
    font-weight: 800;
    color: #F8FAFC;
    font-variant-numeric: tabular-nums;
}
.wl-pct {
    font-size: 0.78rem;
    font-weight: 700;
    font-variant-numeric: tabular-nums;
}
.wl-pct-sub {
    font-size: 0.67rem;
    font-weight: 600;
    color: #94A3B8;
    font-variant-numeric: tabular-nums;
}
/* 📸 AI 브리핑 요약 (한 화면 캡처용 초밀도 레이아웃) */
.snap-hero {
    display: flex;
    align-items: center;
    justify-content: space-between;
    flex-wrap: wrap;
    gap: 0.45rem 0.8rem;
    padding: 0.62rem 0.88rem;
    border-radius: 12px;
    border: 1px solid #334155;
    border-left: 4px solid var(--sh-accent);
    background: var(--sh-bg);
    margin-bottom: 0.45rem;
}
.snap-hero-left {
    min-width: 0;
    flex: 1 1 420px;
}
.snap-hero-title {
    font-size: 1.05rem;
    font-weight: 900;
    color: #F8FAFC;
    line-height: 1.25;
}
.snap-hero-sub {
    font-size: 0.74rem;
    color: #CBD5E1;
    margin-top: 0.12rem;
    line-height: 1.3;
}
.snap-hero-right {
    display: flex;
    align-items: center;
    flex-wrap: wrap;
    gap: 0.35rem;
    justify-content: flex-end;
}
.snap-pill {
    display: inline-flex;
    align-items: center;
    gap: 0.2rem;
    padding: 0.14rem 0.5rem;
    border-radius: 999px;
    font-size: 0.7rem;
    font-weight: 700;
    white-space: nowrap;
}
.snap-engine-strip {
    display: flex;
    align-items: center;
    flex-wrap: wrap;
    gap: 0.35rem 0.55rem;
    padding: 0.38rem 0.7rem;
    border-radius: 9px;
    background: #111827;
    border: 1px solid #1F2937;
    margin-bottom: 0.48rem;
    font-size: 0.72rem;
    color: #CBD5E1;
}
.snap-eng-group {
    display: inline-flex;
    align-items: center;
    flex-wrap: wrap;
    gap: 0.26rem;
}
.snap-eng-chip {
    display: inline-flex;
    align-items: center;
    padding: 0.08rem 0.38rem;
    border-radius: 5px;
    font-size: 0.67rem;
    font-weight: 700;
    border: 1px solid transparent;
    white-space: nowrap;
}
.snap-sec-hdr {
    display: flex;
    align-items: center;
    justify-content: space-between;
    font-size: 0.75rem;
    font-weight: 800;
    color: #CBD5E1;
    margin: 0.32rem 0 0.26rem;
    padding: 0 0.1rem;
}
.snap-sec-sub {
    font-size: 0.68rem;
    font-weight: 600;
    color: #94A3B8;
}
.snap-grid-5 {
    display: grid;
    grid-template-columns: repeat(5, minmax(0, 1fr));
    gap: 0.42rem;
    margin-bottom: 0.52rem;
}
@media (max-width: 1120px) {
    .snap-grid-5 {
        grid-template-columns: repeat(2, minmax(0, 1fr));
    }
}
.snap-card {
    background: #111827;
    border: 1px solid #1F2937;
    border-top: 3px solid var(--sc-accent);
    border-radius: 10px;
    padding: 0.44rem 0.58rem;
    min-width: 0;
}
.snap-card-top {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 0.25rem;
    margin-bottom: 0.14rem;
}
.snap-card-title {
    font-size: 0.71rem;
    font-weight: 800;
    color: #CBD5E1;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
}
.snap-card-badge {
    font-size: 0.63rem;
    font-weight: 700;
    color: var(--sc-accent);
    white-space: nowrap;
}
.snap-val {
    font-size: 1.02rem;
    font-weight: 800;
    color: #F8FAFC;
    font-variant-numeric: tabular-nums;
    line-height: 1.18;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
}
.snap-delta {
    font-size: 0.7rem;
    font-weight: 700;
    font-variant-numeric: tabular-nums;
    line-height: 1.2;
    margin-top: 0.06rem;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
}
.snap-meta {
    font-size: 0.66rem;
    color: #94A3B8;
    line-height: 1.28;
    margin-top: 0.16rem;
    font-variant-numeric: tabular-nums;
}
.snap-wl-grid {
    display: grid;
    grid-template-columns: 1.28fr 1fr;
    gap: 0.5rem;
    align-items: stretch;
}
@media (max-width: 1000px) {
    .snap-wl-grid {
        grid-template-columns: 1fr;
    }
}
.snap-panel {
    background: #111827;
    border: 1px solid #1F2937;
    border-radius: 11px;
    padding: 0.5rem 0.68rem;
    min-width: 0;
}
.snap-panel-hdr {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 0.4rem;
    flex-wrap: wrap;
    padding-bottom: 0.34rem;
    margin-bottom: 0.34rem;
    border-bottom: 1px solid #1F2937;
    font-size: 0.76rem;
    font-weight: 800;
    color: #F1F5F9;
}
.snap-sector-grid {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 0.22rem 0.6rem;
}
@media (max-width: 720px) {
    .snap-sector-grid {
        grid-template-columns: 1fr;
    }
}
.snap-sec-row {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 0.3rem;
    padding: 0.22rem 0.38rem;
    border-radius: 6px;
    background: rgba(30, 41, 59, 0.55);
    font-size: 0.71rem;
    font-variant-numeric: tabular-nums;
}
.snap-sec-name {
    color: #E2E8F0;
    font-weight: 700;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
}
.snap-sec-nums {
    display: inline-flex;
    align-items: center;
    gap: 0.36rem;
    white-space: nowrap;
    flex: 0 0 auto;
}
.snap-movers-grid {
    display: grid;
    grid-template-columns: 1fr 1fr;
    gap: 0.48rem;
}
@media (max-width: 680px) {
    .snap-movers-grid {
        grid-template-columns: 1fr;
    }
}
.snap-mover-title {
    font-size: 0.69rem;
    font-weight: 800;
    margin-bottom: 0.2rem;
}
.snap-mover-row {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 0.35rem;
    padding: 0.23rem 0.36rem;
    border-radius: 6px;
    background: rgba(30, 41, 59, 0.55);
    margin-bottom: 0.2rem;
    font-variant-numeric: tabular-nums;
}
.snap-mover-row:last-child {
    margin-bottom: 0;
}
.snap-mover-left {
    min-width: 0;
}
.snap-mover-name {
    font-size: 0.72rem;
    font-weight: 700;
    color: #F1F5F9;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
    line-height: 1.22;
}
.snap-mover-sub {
    font-size: 0.61rem;
    color: #94A3B8;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
    line-height: 1.15;
}
.snap-mover-right {
    text-align: right;
    white-space: nowrap;
    flex: 0 0 auto;
    line-height: 1.2;
}
.snap-mover-pct {
    font-size: 0.73rem;
    font-weight: 800;
}
.snap-mover-px {
    font-size: 0.61rem;
    color: #94A3B8;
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


def _download_fred_series(series_id: str, lookback_days: int = 400) -> pd.DataFrame:
    """세인트루이스 연준(FRED) 공개 CSV에서 최근 구간(cosd)만 빠르게 가져옵니다 (클라우드 차단 시 6초 빠른 실패)."""
    start_str = (datetime.now(KST).date() - timedelta(days=lookback_days)).strftime("%Y-%m-%d")
    url = f"{FRED_CSV_BASE}{series_id}&cosd={start_str}"
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
        )
    }

    resp = requests.get(url, headers=headers, timeout=6)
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


def _download_treasury_curve_raw(curve_type: str) -> pd.DataFrame:
    """미국 재무부 공식 일별 금리 CSV를 내려받습니다 (연초 데이터 부족 시 전년도 CSV 자동 병합)."""
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
        )
    }
    cur_year = datetime.now(US_EASTERN).year
    years = [cur_year]
    frames: list[pd.DataFrame] = []
    for yr in years:
        url = (
            f"{TREASURY_CSV_BASE}/{yr}/all"
            f"?type={curve_type}&field_tdr_date_value={yr}&page&_format=csv"
        )
        resp = requests.get(url, headers=headers, timeout=8)
        resp.raise_for_status()
        df_yr = pd.read_csv(io.StringIO(resp.text))
        if not df_yr.empty and "Date" in df_yr.columns:
            frames.append(df_yr)
        if yr == cur_year and (not frames or len(frames[0]) < 5):
            years.append(cur_year - 1)

    if not frames:
        raise ValueError(f"미 재무부({curve_type}) CSV가 비어 있습니다.")
    merged = pd.concat(frames, ignore_index=True)
    merged["Date"] = pd.to_datetime(merged["Date"], errors="coerce")
    merged = merged.dropna(subset=["Date"]).copy()
    merged = merged.drop_duplicates(subset=["Date"], keep="last").sort_values("Date").reset_index(drop=True)
    merged = merged.set_index("Date")
    merged.index.name = "Date"
    return merged


def _find_col_ci(df: pd.DataFrame, target_name: str) -> Optional[str]:
    target_l = target_name.strip().lower()
    for col in df.columns:
        if str(col).strip().lower() == target_l:
            return str(col)
    return None


def _download_real10y_series() -> tuple[pd.DataFrame, str, str]:
    """미 10년 실질금리: 미 재무부 공식 CSV 우선 조회 → 실패 시 FRED DFII10(6초) 폴백."""
    try:
        raw = _download_treasury_curve_raw("daily_treasury_real_yield_curve")
        col10 = _find_col_ci(raw, "10 yr")
        if not col10:
            raise ValueError("미 재무부 실질금리 CSV에 '10 YR' 컬럼이 없습니다.")
        s = pd.to_numeric(raw[col10], errors="coerce").dropna()
        if s.empty:
            raise ValueError("미 재무부 실질금리 10Y 값이 비어 있습니다.")
        df = pd.DataFrame({"Close": s.values}, index=s.index).sort_index()
        df.index.name = "Date"
        return df, "미 재무부 10Y 실질", "treasury"
    except Exception:  # noqa: BLE001
        df = _download_fred_series("DFII10")
        return df, "FRED DFII10", "fred"


def _download_t10y2y_series() -> tuple[pd.DataFrame, str, str]:
    """장단기 금리차(10Y-2Y): 미 재무부 공식 CSV 우선 조회 → 실패 시 FRED T10Y2Y(6초) 폴백."""
    try:
        raw = _download_treasury_curve_raw("daily_treasury_yield_curve")
        col10 = _find_col_ci(raw, "10 yr")
        col2 = _find_col_ci(raw, "2 yr")
        if not col10 or not col2:
            raise ValueError("미 재무부 국채금리 CSV에 '10 Yr'/'2 Yr' 컬럼이 없습니다.")
        y10 = pd.to_numeric(raw[col10], errors="coerce")
        y2 = pd.to_numeric(raw[col2], errors="coerce")
        spread = (y10 - y2).round(4).dropna()
        if spread.empty:
            raise ValueError("미 재무부 장단기 금리차(10Y-2Y) 값이 비어 있습니다.")
        df = pd.DataFrame({"Close": spread.values}, index=spread.index).sort_index()
        df.index.name = "Date"
        return df, "미 재무부 10Y-2Y", "treasury"
    except Exception:  # noqa: BLE001
        df = _download_fred_series("T10Y2Y")
        return df, "FRED T10Y2Y", "fred"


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
    """미국 정규장 진행 여부(서머타임 해제 기준 23:30–06:00 KST, 월–토 새벽)와 경과 비율을 계산합니다."""
    ref_kst = now_kst if now_kst is not None else datetime.now(KST)
    ny = ref_kst.astimezone(US_EASTERN)
    wd = ny.weekday()  # 0=Mon .. 4=Fri, 5=Sat, 6=Sun
    mins = ny.hour * 60 + ny.minute

    # 평일 미국 정규장: 09:30 (570) ~ 16:00 (960) ET (서머타임 해제 시 23:30~06:00 KST)
    if wd <= 4 and 570 <= mins < 960:
        elapsed_min = max(15.0, float(mins - 570))
        progress = min(1.0, elapsed_min / 390.0)
        return {
            "mode": "regular_live",
            "is_regular_live": True,
            "is_confirmed": False,
            "badge_text": "[🟡 장중 미확정 — 매매 보류 (종가 확정 후 판단)]",
            "badge_desc": f"미국 정규장 진행 중 ({progress * 100:.0f}% 경과 · 종가 확정 후 판단)",
            "accent": "#FACC15",
            "bg": "rgba(250, 204, 21, 0.16)",
            "progress": progress,
            "us_date": ny.date(),
        }

    # 프리마켓·야간 데이장 여부 (거래량 직전 확정봉 선택 보조용)
    is_premarket = wd <= 4 and 240 <= mins < 570
    is_daymarket = (wd == 6 and mins >= 1200) or (wd <= 3 and mins >= 1200) or (wd <= 4 and mins < 240)
    internal_mode = "premarket" if is_premarket else ("daymarket" if is_daymarket else "confirmed_close")

    return {
        "mode": internal_mode,
        "is_regular_live": False,
        "is_confirmed": True,
        "badge_text": "[🟢 정규장 종가 확정]",
        "badge_desc": "미국 정규장 종가 확정 기준 · 매매 판정 가능",
        "accent": "#4ADE80",
        "bg": "rgba(74, 222, 128, 0.16)",
        "progress": 1.0,
        "us_date": _to_us_trading_date(ref_kst) if is_daymarket else ny.date(),
    }


def _compute_above_20_2days(df: pd.DataFrame, session_state: dict) -> bool:
    """20일선 2거래일 연속 종가 안착 여부를 판정합니다.

    미국 정규장 진행 시간대(장중 미확정)에는 오늘 미완성 행을 제외하고
    직전 정규장 마감 확정 종가 2거래일 기준으로만 판정합니다.
    """
    if df is None or "Close" not in df.columns or "MA20" not in df.columns or len(df) < 2:
        return False

    confirmed_df = df
    if session_state.get("is_regular_live"):
        last_dt = pd.Timestamp(df.index[-1]).date()
        if last_dt >= session_state["us_date"]:
            confirmed_df = df.iloc[:-1]

    if len(confirmed_df) < 2:
        return False

    c1 = float(confirmed_df["Close"].iloc[-1])
    m1 = float(confirmed_df["MA20"].iloc[-1])
    c2 = float(confirmed_df["Close"].iloc[-2])
    m2 = float(confirmed_df["MA20"].iloc[-2])
    if pd.isna(m1) or pd.isna(m2):
        return False
    return (c1 > m1) and (c2 > m2)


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
            # 미국 정규장 진행 중: 누적 거래량을 장 경과 비율(390분 기준, 최소 15분)로 환산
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
        raw_yf_vol = float(valid_vols.iloc[-1])
        as_of = valid_vols.index[-1].strftime("%Y-%m-%d")
        src = "yfinance"
        if mode == "regular_live" and progress is not None and as_of >= us_today_str:
            raw_intraday_vol = raw_yf_vol
            latest_vol = raw_yf_vol / progress
            is_projected = True
        else:
            latest_vol = raw_yf_vol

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
def _fetch_waterfall_base_market_data() -> dict:
    """1번 탭 기본 데이터(yfinance 3년 일봉 14종+ · 미 재무부/FRED 실질금리·장단기금리차)를 병렬 일괄 수집합니다."""
    core_syms = ["^TNX", "^VIX", "KBE", "HYG", "IEF", "QQQ", "SOXX", "SPY", "RSP", "SOXL", "QLD", "CL=F", "BZ=F", "BTC-USD"]
    if datetime.now(KST).date() <= BOJ_TEMP_DEADLINE:
        core_syms.append("JPY=X")

    def _batch_yf() -> dict[str, pd.DataFrame]:
        out: dict[str, pd.DataFrame] = {}
        try:
            raw = yf.download(
                tickers=core_syms,
                period="3y",
                interval="1d",
                auto_adjust=False,
                progress=False,
                group_by="ticker",
                threads=True,
            )
        except Exception:  # noqa: BLE001
            raw = pd.DataFrame()

        if raw is not None and isinstance(raw, pd.DataFrame) and not raw.empty:
            for sym in core_syms:
                try:
                    if isinstance(raw.columns, pd.MultiIndex):
                        lvl0 = raw.columns.get_level_values(0)
                        lvl1 = raw.columns.get_level_values(-1)
                        if sym in lvl0:
                            sub = raw[sym]
                        elif sym in lvl1:
                            sub = raw.xs(sym, axis=1, level=-1)
                        else:
                            continue
                    else:
                        sub = raw
                    if "Close" not in sub.columns:
                        continue
                    keep_cols = ["Close"]
                    if "Volume" in sub.columns:
                        keep_cols.append("Volume")
                    df = sub[keep_cols].dropna(subset=["Close"]).copy()
                    if df.empty:
                        continue
                    idx = pd.DatetimeIndex(df.index)
                    if idx.tz is not None:
                        idx = idx.tz_localize(None)
                    df.index = idx.normalize()
                    df = df[~df.index.duplicated(keep="last")].sort_index()
                    df.index.name = "Date"
                    out[sym] = df
                except Exception:  # noqa: BLE001
                    continue

        # 일괄 다운로드에서 빠진 심볼만 단건 폴백
        for sym in core_syms:
            if sym not in out:
                try:
                    _, df_single = _download_history([sym], period="3y")
                    out[sym] = df_single
                except Exception:  # noqa: BLE001
                    continue
        return out

    def _safe_rate(fn) -> tuple[Optional[pd.DataFrame], str, str, Optional[Exception]]:
        try:
            df_r, lbl, src = fn()
            return df_r, lbl, src, None
        except Exception as exc:  # noqa: BLE001
            return None, "", "fred", exc

    with ThreadPoolExecutor(max_workers=3) as ex:
        f_yf = ex.submit(_batch_yf)
        f_real = ex.submit(_safe_rate, _download_real10y_series)
        f_t10 = ex.submit(_safe_rate, _download_t10y2y_series)
        return {
            "yf": f_yf.result(),
            "real10y": f_real.result(),
            "t10y2y": f_t10.result(),
        }


@st.cache_data(ttl=30, show_spinner=False)
def _fetch_toss_live_bundle_cached() -> dict:
    """토스증권 Open API 실시간 시세를 30초 단위로 캐싱합니다."""
    return _fetch_toss_live_bundle()


@st.cache_data(ttl=120, show_spinner=False)
def _fetch_yf_live_timestamps_cached() -> tuple[Optional[datetime], Optional[datetime]]:
    """실시간 모드 하단 시각 표시용 yfinance 5분봉 최신 시각을 병렬 조회합니다."""
    with ThreadPoolExecutor(max_workers=2) as ex:
        f1 = ex.submit(_get_yfinance_latest_kst, ["^VIX", "^TNX"])
        f2 = ex.submit(_get_yfinance_latest_kst, ["JPY=X", "BZ=F"])
        return f1.result(), f2.result()


def _fetch_raw_indicators(
    use_live_toss: bool = True,
    price_cfg_items: Optional[tuple[tuple[str, float], ...]] = None,
) -> tuple[list[dict], dict[str, dict], dict]:
    """4단계 Waterfall 핵심 지표 + 참고용(WTI·브렌트유 알람·비트코인) 데이터를 수집합니다."""
    pcfg = dict(DEFAULT_PRICE_CONFIG)
    if price_cfg_items:
        pcfg.update(dict(price_cfg_items))
    soxx_box_low = float(pcfg["soxx_track_b_low"])
    soxx_box_high = float(pcfg["soxx_box_high"])
    qqq_box_high = float(pcfg["qqq_box_high"])

    base_data = _fetch_waterfall_base_market_data()
    base_yf: dict[str, pd.DataFrame] = base_data.get("yf", {})

    if use_live_toss:
        toss_bundle = _fetch_toss_live_bundle_cached()
    else:
        toss_bundle = {
            "status": "disabled",
            "status_message": "미국 정규장 확정 종가 모드 선택 중 (yfinance 일봉 종가 기준)",
            "quotes": {},
            "candles": {},
            "latest_data_kst": None,
        }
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
            symbol: Optional[str] = None
            df: Optional[pd.DataFrame] = None
            for cand in tickers:
                if cand in base_yf:
                    symbol = cand
                    df = base_yf[cand].copy()
                    break
            if symbol is None or df is None:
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

    # 2) 미 10년 실질금리 (미 재무부 공식 CSV 우선 · 실패 시 FRED DFII10) — Kill Switch: ≥ 3.0%
    try:
        df, real_ticker, real_src, real_err = base_data["real10y"]
        if real_err is not None or df is None:
            raise real_err or ValueError("실질금리 데이터를 불러오지 못했습니다.")
        latest, diff, pct, _, sign, as_of = _daily_change(df)
        fred_latest_dates.append(as_of)
        dir_txt = "하락(꺾임)" if diff < 0 else ("상승" if diff > 0 else "보합")
        if latest >= REAL10Y_KILL_SWITCH:
            signal, status_text = "red", "차단기 발동 (≥3.0%)"
        elif latest >= 2.9:
            signal, status_text = "yellow", "경계 (2.9~3.0%)"
        else:
            signal, status_text = "green", "통과 (<2.9%)"
        real_src_lbl = "미 재무부" if real_src == "treasury" else "FRED"
        records.append(
            {
                "key": "real10y",
                "group": "step0",
                "title": "미 10년 실질금리",
                "ticker_used": real_ticker,
                "signal": signal,
                "status_text": status_text,
                "value_str": f"{latest:.2f}%",
                "delta_str": f"{sign}{diff:.2f}%p · {dir_txt}",
                "delta_color": "#4ADE80" if diff < 0 else ("#F87171" if diff > 0 else "#CBD5E1"),
                "detail_html": f"차단선: <b>&lt; 3.0%</b> (주간/배경용)<br>{real_src_lbl} 기준일: {as_of}",
                "as_of_date": as_of,
                "source": real_src,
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
        records.append(_make_error_record("real10y", "step0", "미 10년 실질금리", "미 재무부/FRED", exc))

    # 3) 장단기 금리차 (10Y - 2Y, 미 재무부 공식 CSV 우선 · 실패 시 FRED T10Y2Y)
    try:
        df, t10y2y_ticker, t10y2y_src, t10y2y_err = base_data["t10y2y"]
        if t10y2y_err is not None or df is None:
            raise t10y2y_err or ValueError("장단기 금리차 데이터를 불러오지 못했습니다.")

        latest, diff, pct, _, sign, as_of = _daily_change(df)
        fred_latest_dates.append(as_of)
        if latest > 0.20:
            signal, status_text = "green", "정상 (>+0.20%p)"
        elif latest >= 0.0:
            signal, status_text = "yellow", "역전 임박 (주의)"
        else:
            signal, status_text = "red", "역전 경보 (레버리지 금지)"
        records.append(
            {
                "key": "t10y2y",
                "group": "step0",
                "title": "장단기 금리차 (10Y-2Y)",
                "ticker_used": t10y2y_ticker,
                "signal": signal,
                "status_text": status_text,
                "value_str": f"{latest:+.2f}%p",
                "delta_str": f"{sign}{diff:.2f}%p (전일 대비)",
                "delta_color": "#4ADE80" if latest > 0.20 else ("#FACC15" if latest >= 0.0 else "#F87171"),
                "detail_html": (
                    "정상: <b>&gt;+0.20%p</b> · 주의: 0~+0.20%p<br>"
                    f"<b>&lt;0.00%p: QLD·SOXL 금지 (1배 전용)</b> | {as_of}"
                ),
                "as_of_date": as_of,
                "source": t10y2y_src,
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
        records.append(_make_error_record("t10y2y", "step0", "장단기 금리차 (10Y-2Y)", "미 재무부/FRED", exc))

    # 한시 경보: 엔/달러 (USD/JPY · 2026-12-18 BOJ 금리 결정까지 배너 우측 알약 표시)
    if datetime.now(KST).date() <= BOJ_TEMP_DEADLINE:
        try:
            _, fx_df, _, _ = get_series("usdjpy", ["JPY=X"])
            fx_latest, fx_diff, fx_pct, _, fx_sign, fx_as_of = _daily_change(fx_df)
            reference_quotes["usdjpy"] = {
                "price": fx_latest,
                "diff": fx_diff,
                "pct": fx_pct,
                "sign": fx_sign,
                "as_of": fx_as_of,
                "alert": fx_pct <= -1.0,
            }
        except Exception as exc:  # noqa: BLE001
            reference_quotes["usdjpy"] = {"error": str(exc)}

    # =========================================================================
    # STEP 1 [진입 허가 — 살 것인가, 말 것인가] (4개)
    # =========================================================================
    # 4) VIX 지수 (^VIX) — 2pt 완충 구간 (≤24 허용 / 24~26 대기 / >26 차단)
    try:
        symbol, df, src, _ = get_series("vix", ["^VIX"])
        latest, diff, pct, delta_color, sign, as_of = _daily_change(df)
        prev_vix = float(df["Close"].iloc[-2]) if len(df) >= 2 else latest
        if latest <= 24.0:
            signal, status_text = "green", "진입 허용 (≤24)"
        elif latest <= 26.0:
            signal, status_text = "yellow", "완충 대기 (24~26)"
        else:
            signal, status_text = "red", "공포 차단 (>26)"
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
                "detail_html": f"기준: ≤ 24 허용 / 24~26 대기 / &gt; 26 차단<br>전일: {prev_vix:,.2f} | 기준일: {as_of}",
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

    # 5) 신용 위험 필터 (HYG / IEF) + 미국 은행주 신용 보조 (KBE 합병)
    kbe_sub_html = '<div class="kbe-subline">은행주(KBE): 데이터 수신 대기</div>'
    try:
        _, kbe_raw, _, _ = get_series("kbe", ["KBE"], allow_toss=True)
        kbe_df = kbe_raw.copy()
        kbe_df["MA20"] = kbe_df["Close"].rolling(window=20).mean()
        kbe_close = float(kbe_df["Close"].iloc[-1])
        kbe_ma20 = float(kbe_df["MA20"].iloc[-1])
        kbe_52w_high = float(kbe_df["Close"].tail(252).max())
        kbe_dd_pct = ((kbe_close - kbe_52w_high) / kbe_52w_high * 100.0) if kbe_52w_high > 0 else 0.0
        kbe_above_20 = (not pd.isna(kbe_ma20)) and (kbe_close >= kbe_ma20)
        kbe_as_of = kbe_df.index[-1].strftime("%Y-%m-%d")

        if kbe_dd_pct <= -20.0:
            kbe_status, kbe_emoji, kbe_label, kbe_color = "red", "🔴", "시스템 전이 경고", "#F87171"
        elif (not kbe_above_20) or kbe_dd_pct <= -15.0:
            kbe_status, kbe_emoji, kbe_label, kbe_color = "yellow", "🟡", "신용 경계", "#FACC15"
        else:
            kbe_status, kbe_emoji, kbe_label, kbe_color = "green", "🟢", "금융 안정", "#4ADE80"

        reference_quotes["kbe"] = {
            "price": kbe_close,
            "ma20": kbe_ma20,
            "high_52w": kbe_52w_high,
            "dd_pct": kbe_dd_pct,
            "above_20": kbe_above_20,
            "status": kbe_status,
            "label": kbe_label,
            "bear": kbe_dd_pct <= -20.0,
            "as_of": kbe_as_of,
        }
        ox_str = "O" if kbe_above_20 else "X"
        kbe_sub_html = (
            f'<div class="kbe-subline">'
            f'은행주(KBE): <b>${kbe_close:,.2f}</b> | 52주 고점 대비 {kbe_dd_pct:.1f}% | 20일선({ox_str}) '
            f'<span style="color:{kbe_color}; font-weight:700;">{kbe_emoji} {kbe_label}</span>'
            f"</div>"
        )
    except Exception as exc:  # noqa: BLE001
        reference_quotes["kbe"] = {"error": str(exc), "bear": False}
        kbe_sub_html = f'<div class="kbe-subline">은행주(KBE): 수신 실패 ({exc})</div>'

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
                "title": "신용 위험 필터 (+KBE)",
                "ticker_used": "HYG / IEF · KBE",
                "signal": signal,
                "status_text": status_text,
                "value_str": f"{latest:.4f}",
                "delta_str": f"{sign}{diff:.4f} ({sign}{pct:.2f}%)",
                "delta_color": delta_color,
                "detail_html": (
                    f"20일선: <b>{ma20:.4f}</b> ({gap_sign}{gap_pct:.2f}%)<br>"
                    f"{low_txt} | {time_tag}"
                    f"{kbe_sub_html}"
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
        records.append(_make_error_record("hyg_ief", "step1", "신용 위험 필터 (+KBE)", "HYG / IEF · KBE", exc))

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

            # 2일 연속 20일선 종가 안착 여부 (정규장 장중에는 오늘 미완성 행 제외 · 직전 2거래일 확정 종가 기준)
            above_20_2days = _compute_above_20_2days(df, session_state)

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

            # 색상 통일: 20·50·200일선 모두 하회 시 QQQ·SOXX 동일하게 🔴(이평선 하회)
            below_all_ma = (not ok20) and (not ok50) and (not ok200)
            if below_all_ma:
                signal = "red"
                status_text = "이평선 하회"
            elif key == "soxx":
                if latest >= soxx_box_high and latest > high_ma:
                    signal, status_text = "green", "박스·추세 완성"
                elif latest >= soxx_box_high:
                    signal, status_text = "green", "박스 상단 돌파"
                elif latest > low_ma:
                    signal, status_text = "yellow", "1차 돌파 (min선↑)"
                elif ok20:
                    signal, status_text = "yellow", "20일선 회복"
                else:
                    signal, status_text = "red", "이평선 하회"
            else:
                if latest > high_ma:
                    signal, status_text = "green", "추세 완성 (max선↑)"
                elif latest > low_ma:
                    signal, status_text = "yellow", "1차 돌파 (min선↑)"
                elif ok20:
                    signal, status_text = "yellow", "20일선 회복"
                else:
                    signal, status_text = "red", "이평선 하회"

            if key == "soxx":
                if latest >= soxx_box_high:
                    box_pos = "상단 돌파"
                elif latest < soxx_box_low:
                    box_pos = "하단 이탈"
                else:
                    box_pos = "박스 내"
                box_line = f"<br>큰 박스권: <b>${soxx_box_low:,.2f} ~ ${soxx_box_high:,.2f}</b> ({box_pos})"
            else:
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
    # STEP 2 [종목 선택 — 무엇을 살 것인가] (3개: QQQ/SPY, SOXX/QQQ, RSP/SPY)
    # =========================================================================
    ratio_specs = [
        ("qqq_spy", "기술주 상대강도", "QQQ", "qqq", "SPY", "spy", "기술주 주도", "기술주 약세", "S&amp;P → 기술주 가속 여부", False),
        ("soxx_qqq", "반도체 상대강도", "SOXX", "soxx", "QQQ", "qqq", "반도체 비중 확대", "빅테크·지수 우선", "위: 반도체 · 아래: QQQ 압축", False),
        ("rsp_spy", "시장 확산 / 로테이션", "RSP", "rsp", "SPY", "spy", "대형 기술주 우위", "자금 확산·순환매", "아래: QQQ 집중 · 위: 동일가중 순환매", True),
    ]
    for r_key, r_title, num_sym, num_ck, den_sym, den_ck, green_lbl, other_lbl, desc_txt, invert_polarity in ratio_specs:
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
            if invert_polarity:
                # RSP/SPY: < 20일선 → 🟢 대형 기술주 우위 / ≥ 20일선 → 🟡 자금 확산·순환매
                if latest < ma20:
                    signal, status_text = "green", green_lbl
                else:
                    signal, status_text = "yellow", other_lbl
            else:
                if latest >= ma20:
                    signal, status_text = "green", green_lbl
                else:
                    signal, status_text = "red", other_lbl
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
        ("soxx_vol", "SOXX 돌파 거래량 검증", "SOXX", "soxx", soxx_box_high),
        ("qqq_vol", "QQQ 돌파 거래량 검증", "QQQ", "qqq", qqq_box_high),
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

            value_str = f"예상 {vol_ratio:.2f}배 (장중 환산)" if is_proj else f"{vol_ratio:.2f}배 (확정)"
            if is_proj and raw_intra is not None and prog_pct is not None:
                delta_str = (
                    f"장중 {prog_pct:.0f}% 경과 · 현재 {_format_kr_volume(raw_intra)} "
                    f"→ 예상 {_format_kr_volume(eff_vol)} / 20일평균 {_format_kr_volume(vol_ma20)}"
                )
            else:
                delta_str = f"확정 {_format_kr_volume(eff_vol)} / 20일평균 {_format_kr_volume(vol_ma20)}"

            c_m20 = '<span class="chk-ok">✔</span>' if broke_ma20 else '<span class="chk-no">✘</span>'
            c_box = (
                f' · ${box_high:,.0f} {"<span class=\"chk-ok\">✔</span>" if broke_box else "<span class=\"chk-no\">✘</span>"}'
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
    # 레버리지 ETF 현황 (SOXL · QLD) + S&P500(SPY) 차트 데이터 + 참고용(원유·비트코인)
    # =========================================================================
    for lev_key, lev_title, lev_sym in [
        ("soxl", "🚀 SOXL (반도체 3배)", "SOXL"),
        ("qld", "🚀 QLD (나스닥100 2배)", "QLD"),
    ]:
        try:
            sym, df, src, live_ts_kst = get_series(lev_key, [lev_sym], allow_toss=True)
            latest, diff, pct, delta_color, sign, as_of = _daily_change(df)
            hist: list[dict] = []
            # 직전 6거래일 종가·등락률 히스토리 (어제부터 과거 6일: index[-2] .. index[-7])
            day_labels = ["어제", "그저께", "3일전", "4일전", "5일전", "6일전"]
            for offset, d_lbl in enumerate(day_labels, start=2):
                if len(df) >= offset + 1:
                    c_cur = float(df["Close"].iloc[-offset])
                    c_prev = float(df["Close"].iloc[-(offset + 1)])
                    if c_prev != 0:
                        d_pct = (c_cur - c_prev) / c_prev * 100.0
                        hist.append(
                            {
                                "label": d_lbl,
                                "date": df.index[-offset].strftime("%m/%d"),
                                "close": c_cur,
                                "pct": d_pct,
                            }
                        )

            reference_quotes[lev_key] = {
                "title": lev_title,
                "ticker": sym,
                "price": latest,
                "diff": diff,
                "pct": pct,
                "sign": sign,
                "delta_color": delta_color,
                "as_of": as_of,
                "source": src,
                "time_tag": _format_kst_short(live_ts_kst) if src == "toss" and live_ts_kst is not None else as_of,
                "history": hist,
            }
        except Exception as exc:  # noqa: BLE001
            reference_quotes[lev_key] = {"title": lev_title, "ticker": lev_sym, "error": str(exc)}

    # SPY 이동평균선 차트용 데이터 (기존 캐시된 spy 시계열 재사용)
    try:
        sym, spy_raw, spy_src, _ = get_series("spy", ["SPY"], allow_toss=True)
        spy_df = spy_raw.copy()
        spy_df["MA20"] = spy_df["Close"].rolling(window=20).mean()
        spy_df["MA50"] = spy_df["Close"].rolling(window=50).mean()
        spy_df["MA200"] = spy_df["Close"].rolling(window=200).mean()
        spy_latest, _, _, _, _, spy_as_of = _daily_change(spy_df)
        reference_quotes["spy_chart"] = {
            "ticker": sym,
            "source": spy_src,
            "latest_close": spy_latest,
            "ma20": float(spy_df["MA20"].iloc[-1]) if not pd.isna(spy_df["MA20"].iloc[-1]) else None,
            "ma50": float(spy_df["MA50"].iloc[-1]) if not pd.isna(spy_df["MA50"].iloc[-1]) else None,
            "ma200": float(spy_df["MA200"].iloc[-1]) if not pd.isna(spy_df["MA200"].iloc[-1]) else None,
            "as_of": spy_as_of,
            "df": spy_df,
        }
    except Exception as exc:  # noqa: BLE001
        reference_quotes["spy_chart"] = {"error": str(exc)}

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
    elif toss_status == "disabled":
        toss_data_kst = "미사용 (정규장 확정 종가 모드)"
    elif toss_status == "unconfigured":
        toss_data_kst = "미연동 (.env 키 미설정)"
    else:
        toss_data_kst = "연동 오류 (yfinance 대체)"

    rate_tag = f" · 금리 기준: {max(fred_latest_dates)}" if fred_latest_dates else ""
    if use_live_toss:
        yf_index_dt, yf_fx_dt = _fetch_yf_live_timestamps_cached()
        yf_candidates = [dt for dt in (yf_index_dt, yf_fx_dt) if dt is not None]
        if yf_candidates:
            yf_data_kst = _format_kst(max(yf_candidates))
            yf_parts = []
            if yf_index_dt is not None:
                yf_parts.append(f"VIX·금리: {_format_kst_short(yf_index_dt)}")
            if yf_fx_dt is not None:
                yf_parts.append(f"환율·유가: {_format_kst_short(yf_fx_dt)}")
            yf_detail = " · ".join(yf_parts) + rate_tag
        else:
            yf_dates = [r["as_of_date"] for r in records if r.get("source") == "yfinance" and r.get("as_of_date") != "-"]
            latest_yf_day = max(yf_dates) if yf_dates else "-"
            yf_data_kst = f"{latest_yf_day} (일봉 종가 기준)"
            yf_detail = f"VIX·금리·환율·3년 일봉 기준{rate_tag}"
    else:
        yf_dates = [r["as_of_date"] for r in records if r.get("source") == "yfinance" and r.get("as_of_date") != "-"]
        latest_yf_day = max(yf_dates) if yf_dates else "-"
        yf_data_kst = f"{latest_yf_day} (확정 일봉 종가 기준)"
        yf_detail = f"5분봉 호출 생략 · 확정 종가 고속 모드{rate_tag}"

    sync_meta = {
        "reset_kst": reset_kst,
        "toss_status": toss_status,
        "toss_data_kst": toss_data_kst,
        "toss_detail": str(toss_bundle.get("status_message", "")),
        "yf_data_kst": yf_data_kst,
        "yf_detail": yf_detail,
    }

    return records, reference_quotes, sync_meta


def load_all_indicators(
    use_live_toss: bool = True,
    price_cfg: Optional[dict[str, float]] = None,
) -> tuple[list[IndicatorResult], dict[str, dict], DataSyncMeta]:
    cfg_items = tuple(sorted((price_cfg or DEFAULT_PRICE_CONFIG).items()))
    records, reference_quotes, sync_meta = _fetch_raw_indicators(
        use_live_toss=use_live_toss,
        price_cfg_items=cfg_items,
    )
    indicators = [IndicatorResult(**record) for record in records]
    return indicators, reference_quotes, DataSyncMeta(**sync_meta)


# -----------------------------------------------------------------------------
# UI 렌더링 함수
# -----------------------------------------------------------------------------
def _build_signal_card_html(item: IndicatorResult, is_regular_live: bool = False) -> str:
    style = SIGNAL_STYLES[item.signal]
    if item.source == "toss":
        live_tag = '<span class="live-tag">(진행중)</span>' if is_regular_live else ""
        src_badge = f'<span class="src-badge src-badge-toss">⚡토스</span>{live_tag}'
    elif item.source == "treasury":
        src_badge = '<span class="src-badge src-badge-fred">미재무부</span>'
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


def render_signal_grid(items: list[IndicatorResult], grid_class: str, is_regular_live: bool = False) -> None:
    cards_html = "".join(_build_signal_card_html(item, is_regular_live=is_regular_live) for item in items).replace("$", "&#36;")
    st.markdown(f'<div class="{grid_class}">{cards_html}</div>', unsafe_allow_html=True)


def render_leverage_footer(reference_quotes: dict[str, dict], is_regular_live: bool = False) -> None:
    """국제 유가 현황 위에 SOXL · QLD를 세로 1줄씩 배치하고 최근 5거래일 등락률 히스토리를 큼직하게 렌더링합니다."""
    cards_html = ""
    for key, fallback_title, fallback_ticker, accent in [
        ("soxl", "🚀 SOXL (반도체 3배)", "SOXL", "#2DD4BF"),
        ("qld", "🚀 QLD (나스닥100 2배)", "QLD", "#38BDF8"),
    ]:
        item = reference_quotes.get(key, {})
        title = item.get("title", fallback_title)
        ticker = item.get("ticker", fallback_ticker)
        if "price" in item:
            price_str = f"${float(item['price']):,.2f}"
            delta_str = f"{item['sign']}{float(item['diff']):,.2f} ({item['sign']}{float(item['pct']):.2f}%)"
            delta_color = item.get("delta_color", "#CBD5E1")
            src = item.get("source", "yfinance")
            if src == "toss":
                live_tag = '<span class="live-tag">(진행중)</span>' if is_regular_live else ""
                src_badge = f'<span class="src-badge src-badge-toss">⚡토스</span>{live_tag}'
            else:
                src_badge = '<span class="src-badge src-badge-yf">YF</span>'
            meta_txt = f"{ticker}{src_badge} · 기준: {item.get('time_tag', item.get('as_of', '-'))}"

            chips_html = ""
            for h in item.get("history", []):
                hp = float(h["pct"])
                h_sign = "+" if hp > 0 else ""
                h_color = "#4ADE80" if hp > 0 else ("#F87171" if hp < 0 else "#CBD5E1")
                close_txt = (
                    f' <b style="color:#F8FAFC;">${float(h["close"]):,.2f}</b>'
                    if h.get("close") is not None
                    else ""
                )
                chips_html += (
                    f'<span class="lev-hist-chip">'
                    f'{h["label"]}({h["date"]}){close_txt} '
                    f'<span style="color:{h_color}; font-weight:800;">({h_sign}{hp:.2f}%)</span>'
                    f"</span>"
                )
            hist_bar = (
                '<div class="lev-hist-bar">'
                '<span class="lev-hist-label">📅 최근 6일 종가·등락률</span>'
                f"{chips_html}"
                "</div>"
                if chips_html
                else ""
            )
            price_block = (
                '<div class="lev-price-wrap">'
                f'<span class="lev-price">{price_str}</span>'
                f'<span class="lev-delta" style="color: {delta_color};">{delta_str}</span>'
                "</div>"
            )
        else:
            meta_txt = f"{ticker} · 오류: {item.get('error', '데이터 없음')}"
            price_block = '<div class="lev-price-wrap"><span class="lev-delta" style="color: #94A3B8;">수신 실패</span></div>'
            hist_bar = ""

        cards_html += (
            f'<div class="lev-card" style="border-left-color: {accent};">'
            '<div class="lev-top">'
            '<div>'
            f'<div class="lev-title">{title}</div>'
            f'<div class="lev-meta">{meta_txt}</div>'
            "</div>"
            f"{price_block}"
            "</div>"
            f"{hist_bar}"
            "</div>"
        )
    cards_html = cards_html.replace("$", "&#36;")
    st.markdown(f'<div class="lev-stack">{cards_html}</div>', unsafe_allow_html=True)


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


def render_strategy_guide_footer(price_cfg: Optional[dict[str, float]] = None) -> None:
    """맨 하단에 HTML/CSS 기반 KBE 2단 신용 방어선 · 단계별 투입 메커니즘 표 · 실전 집행 체크를 렌더링합니다."""
    cfg = price_cfg or DEFAULT_PRICE_CONFIG
    qqq_tb_txt = f"{_fmt_price_compact(cfg['qqq_track_b_low'])}–{_fmt_price_compact(cfg['qqq_track_b_high'])}"
    soxx_tb_txt = f"{_fmt_price_compact(cfg['soxx_track_b_low'])}–{_fmt_price_compact(cfg['soxx_track_b_high'])}"
    soxx_hi_txt = _fmt_price_compact(cfg["soxx_box_high"])

    html = (
        '<div class="guide-panel">'
        '<div class="guide-heading">🏛️ 은행주(KBE) × 회사채(HYG/IEF) 2단 신용 방어선</div>'
        '<div class="guide-sub">'
        "HYG/IEF(회사채)보다 은행주(KBE)가 먼저 무너지는 경우가 많아, 금융 시스템 전이 여부를 미리 잡는 선행 경보로 활용합니다."
        "</div>"
        '<div class="guide-kbe-grid">'
        # 1) 금융 안정
        '<div class="guide-kbe-card" style="--kbe-accent:#4ADE80;">'
        '<div class="guide-kbe-title">🟢 금융 안정</div>'
        '<div class="guide-kbe-cond">KBE 20일선 위 &amp; 고점 대비 -15% 초과</div>'
        '<div class="guide-kbe-desc">정상 진행 (<b>1배 현물</b> + 조건 충족 시 <b>QLD·SOXL</b> 허용)</div>'
        "</div>"
        # 2) 신용 경계
        '<div class="guide-kbe-card" style="--kbe-accent:#FACC15;">'
        '<div class="guide-kbe-title">🟡 신용 경계</div>'
        '<div class="guide-kbe-cond">KBE 20일선 아래 또는 -15% ~ -20%</div>'
        '<div class="guide-kbe-desc">신규 매수 시 <b>레버리지 비중 축소</b> 및 보수적 분할 대응</div>'
        "</div>"
        # 3) 선행 경보 — 1배 전용
        '<div class="guide-kbe-card" style="--kbe-accent:#FB923C;">'
        '<div class="guide-kbe-title">🟠 선행 경보 — 1배 전용</div>'
        '<div class="guide-kbe-cond">KBE ≤ -20% 단독 (HYG/IEF 지지·초록)</div>'
        '<div class="guide-kbe-desc">T10Y2Y &lt; 0과 동일하게 <b>QLD·SOXL 신규 진입 자동 잠금</b> (1배 현물만 허용 · 해제: KBE ≥ -17% 또는 20일선 탈환)</div>'
        "</div>"
        # 4) 시스템 전이 확정 — 전면 동결
        '<div class="guide-kbe-card" style="--kbe-accent:#F87171;">'
        '<div class="guide-kbe-title">🔴 시스템 전이 확정 — 전면 동결</div>'
        '<div class="guide-kbe-cond">KBE ≤ -20% AND HYG/IEF 빨강 동반 이탈</div>'
        '<div class="guide-kbe-desc"><b>STEP 0급 비상 차단 적용</b> — 1배 현물 포함 모든 신규 현금 투입 즉시 중단</div>'
        "</div>"
        "</div>"
        "</div>"
        # 섹션 2: 단계별 투입 메커니즘 표
        '<div class="guide-panel">'
        '<div class="guide-heading">📊 단계별 투입 메커니즘 (100% 자금 배분 기준)</div>'
        '<div class="guide-sub">'
        "가용 현금 <b>100%</b> 기준 (QQQ·SOXX 합산) &nbsp;|&nbsp; "
        'STEP 0 필수: <span class="mech-badge mb-red">명목 &lt; 5.25% · 실질 &lt; 3.0%</span> (차단 후 ≤ 2.85% 재개) &nbsp;|&nbsp; '
        'VIX 히스테리시스: <span class="mech-badge mb-green">≤ 24 허용</span> '
        '<span class="mech-badge mb-yellow">24–26 완충 대기</span> '
        '<span class="mech-badge mb-red">&gt; 26 차단</span>'
        "</div>"
        '<div class="mech-table-wrap">'
        '<table class="mech-table">'
        "<colgroup>"
        '<col style="width:13%;">'
        '<col style="width:12%;">'
        '<col style="width:22%;">'
        '<col style="width:33%;">'
        '<col style="width:20%;">'
        "</colgroup>"
        "<thead><tr>"
        "<th>단계</th>"
        '<th class="col-center">표준 비중</th>'
        "<th>매수 대상</th>"
        "<th>발동 조건 — STEP 0 통과 필수</th>"
        "<th>핵심 역할</th>"
        "</tr></thead>"
        "<tbody>"
        # 1차 매수
        "<tr>"
        '<td><div class="mech-stage-main">1차 매수</div><div class="mech-stage-sub">선발대</div></td>'
        '<td class="col-center"><div class="mech-pct">15%</div><div class="mech-pct-sub">(15–20%)</div></td>'
        '<td><b>1배 현물 전용</b><br><span style="color:#94A3B8;font-size:0.74rem;">QQQ 압축 우선 · 레버리지 전면 금지</span></td>'
        '<td><span class="mech-badge mb-green">VIX ≤ 24 (2일 연속)</span> + '
        '<span class="mech-badge mb-green">HYG/IEF 저점 지지·초록 (2일 연속)</span> + 빅이벤트 통과</td>'
        "<td>바닥 탐색 · 흔들려도 버틸 소량 정찰</td>"
        "</tr>"
        # 2차 트랙 A (비중 rowspan=2)
        "<tr>"
        '<td><div class="mech-stage-main">2차 트랙 A</div><div class="mech-stage-sub">추세 전환</div></td>'
        '<td class="col-center" rowspan="2" style="border-left:1px solid rgba(51,65,85,0.6);border-right:1px solid rgba(51,65,85,0.6);">'
        '<div class="mech-pct">35%</div><div class="mech-pct-sub">트랙 A·B 합산<br>(35–40%, 중복 금지)</div></td>'
        '<td><b>1배 현물 + QLD / SOXL 1차</b><br><span style="color:#94A3B8;font-size:0.74rem;">잠금 시 1배 현물 전용</span></td>'
        '<td><span class="mech-badge mb-green">VIX ≤ 24</span> + '
        '<span class="mech-badge mb-blue">20일선 2일 안착</span> + '
        '<span class="mech-badge mb-green">HYG/IEF 초록</span><br>'
        f'<span style="color:#CBD5E1;font-size:0.74rem;">• SOXL: <b>SOXX/QQQ 초록</b> + <b>SOXX ≥ {soxx_hi_txt}</b> 필수<br>'
        '• <span style="color:#FB923C;">T10Y2Y &lt; 0</span> 또는 <span style="color:#FB923C;">KBE ≤ -20%</span> 시 1배 전용</span></td>'
        "<td>단기 추세 전환 확인 → 본대 투입 &amp; 레버리지 1차 개시</td>"
        "</tr>"
        # 2차 트랙 B
        "<tr>"
        '<td><div class="mech-stage-main">2차 트랙 B</div><div class="mech-stage-sub">투매 저점</div></td>'
        '<td><b>1배 현물 전용</b><br><span style="color:#94A3B8;font-size:0.74rem;">레버리지 전면 금지</span></td>'
        '<td><span class="mech-badge mb-orange">저점 밴드 도달</span> '
        f'(<b>QQQ {qqq_tb_txt}</b> / <b>SOXX {soxx_tb_txt}</b>)<br>'
        '<span style="color:#CBD5E1;font-size:0.74rem;">• KBE·HYG/IEF 동반 붕괴(전면 동결) 아님</span></td>'
        "<td>과매도 투매 구간 저가 분할 확보</td>"
        "</tr>"
        # 3차 매수
        "<tr>"
        '<td><div class="mech-stage-main">3차 매수</div><div class="mech-stage-sub">추세 완성</div></td>'
        '<td class="col-center"><div class="mech-pct">35%</div><div class="mech-pct-sub">(30–35%)</div></td>'
        '<td><b>주도 본주(1배) + QLD / SOXL 2차</b><br><span style="color:#94A3B8;font-size:0.74rem;">잠금 시 1배 현물 전용</span></td>'
        '<td><span class="mech-badge mb-blue">현재가 &gt; max(50일, 200일)</span> + '
        '<span class="mech-badge mb-green">VIX ≤ 24</span> + '
        '<span class="mech-badge mb-green">HYG/IEF 초록</span><br>'
        '<span style="color:#CBD5E1;font-size:0.74rem;">• SOXL: <b>SOXX/QQQ 초록</b> 필수 · '
        '<span style="color:#FB923C;">T10Y2Y &lt; 0</span> 또는 <span style="color:#FB923C;">KBE ≤ -20%</span> 시 1배 전용</span></td>'
        "<td>중장기 정배열 확정 → 레버리지 2차 투입으로 수익 극대화</td>"
        "</tr>"
        # 상시 버퍼
        "<tr>"
        '<td><div class="mech-stage-main">상시 버퍼</div><div class="mech-stage-sub">현금 방패</div></td>'
        '<td class="col-center"><div class="mech-pct" style="color:#CBD5E1;">15%</div><div class="mech-pct-sub">(10–15%)</div></td>'
        '<td><b>달러 현금 / 초단기 파킹(SGOV)</b></td>'
        "<td>상시 유지 (총 주식 투입 상한 <b>85–90%</b>)</td>"
        "<td>돌발 변수 대비 최종 안전판</td>"
        "</tr>"
        "</tbody></table></div>"
        # 섹션 3: 실전 집행 & 리스크 관리 체크 2x2 미니 카드
        '<div class="ops-grid">'
        '<div class="ops-card" style="--ops-accent:#38BDF8;">'
        '<div class="ops-title">⏰ 판정 · 주문 시각</div>'
        '<div class="ops-body">매일 <b>06:30–08:00 KST</b> 정규장 확정 종가로 1회 판정 → 당일 밤 개장 초반(<b>23:30–00:30 KST</b>) 변동성 회피 후 지정가 집행</div>'
        "</div>"
        '<div class="ops-card" style="--ops-accent:#4ADE80;">'
        '<div class="ops-title">📊 거래량 · 쿨다운</div>'
        '<div class="ops-body">돌파 당일 거래량 <b>20일 평균 1.2배</b> 미만 시 속임수 주의(축소 정찰 또는 대기) · 동일 단계 진입 후 <b>최소 5거래일</b> 쿨다운 적용</div>'
        "</div>"
        '<div class="ops-card" style="--ops-accent:#FACC15;">'
        '<div class="ops-title">🚫 박스권 중앙 금지</div>'
        '<div class="ops-body">추세 없는 박스권 중앙(<b>QQQ $620–$660</b>, <b>SOXX $128–$142</b>) 추격 금지 — 하단 투매 밴드 또는 상단 돌파 시에만 행동</div>'
        "</div>"
        '<div class="ops-card" style="--ops-accent:#F87171;">'
        '<div class="ops-title">✂️ 레버리지 강제 컷</div>'
        '<div class="ops-body">보유 <b>QLD·SOXL</b>은 <b>STEP 0 차단</b> · <b>T10Y2Y &lt; 0</b> · <b>KBE ≤ -20% 2일 확정</b> 또는 기준 지수 <b>20일선 2일 재이탈</b> 시 즉시 1배 현물로 다운그레이드(또는 정리)</div>'
        "</div>"
        "</div>"
        "</div>"
    ).replace("$", "&#36;")
    st.markdown(html, unsafe_allow_html=True)


def render_price_config_editor(price_cfg: dict[str, float]) -> None:
    """대시보드 최하단에 고정 가격대 지표 요약표와 직접 수정·영구 저장 폼을 렌더링합니다."""
    table_html = (
        '<div class="guide-panel">'
        '<div class="guide-heading">⚙️ 고정 가격대 지표 현황 &amp; 직접 수정 (box_levels.json 영구 저장)</div>'
        '<div class="guide-sub">'
        "주가 수준이 크게 바뀌면 아래 입력란에서 숫자를 수정하고 <b>저장 및 즉시 적용</b>을 누르세요. "
        "차트 기준선 · STEP 2 배분 가이드 · STEP 3 돌파 거래량 · 분할매수 엔진 · 브렌트유 알람에 즉시 반영됩니다."
        "</div>"
        '<div class="mech-table-wrap">'
        '<table class="mech-table">'
        "<colgroup>"
        '<col style="width:12%;">'
        '<col style="width:26%;">'
        '<col style="width:22%;">'
        '<col style="width:40%;">'
        "</colgroup>"
        "<thead><tr>"
        "<th>종목</th>"
        "<th>고정 가격 지표</th>"
        '<th class="col-center">현재 설정값</th>'
        "<th>어디에 쓰이나?</th>"
        "</tr></thead>"
        "<tbody>"
        "<tr>"
        '<td><b>QQQ</b></td>'
        "<td>트랙 B 투매 저점 밴드</td>"
        f'<td class="col-center"><span class="mech-badge mb-red">${price_cfg["qqq_track_b_low"]:,.2f} ~ ${price_cfg["qqq_track_b_high"]:,.2f}</span></td>'
        "<td>2차 트랙 B 매수 판정 · 차트 빨간 음영</td>"
        "</tr>"
        "<tr>"
        '<td><b>QQQ</b></td>'
        "<td>단기 변곡선</td>"
        f'<td class="col-center"><span class="mech-badge mb-blue">${price_cfg["qqq_pivot_mid"]:,.2f}</span></td>'
        "<td>차트 회색 참고선</td>"
        "</tr>"
        "<tr>"
        '<td><b>QQQ</b></td>'
        "<td>단기 박스 상단</td>"
        f'<td class="col-center"><span class="mech-badge mb-green">${price_cfg["qqq_box_high"]:,.2f}</span></td>'
        "<td>STEP 3 돌파 거래량 검증 · 차트 초록선</td>"
        "</tr>"
        "<tr>"
        '<td><b>SOXX</b></td>'
        "<td>트랙 B 투매 저점 / 박스 하단</td>"
        f'<td class="col-center"><span class="mech-badge mb-red">${price_cfg["soxx_track_b_low"]:,.2f} ~ ${price_cfg["soxx_track_b_high"]:,.2f}</span></td>'
        "<td>2차 트랙 B 매수 판정 · 차트 빨간 음영</td>"
        "</tr>"
        "<tr>"
        '<td><b>SOXX</b></td>'
        "<td>단기 변곡선</td>"
        f'<td class="col-center"><span class="mech-badge mb-blue">${price_cfg["soxx_pivot_mid"]:,.2f}</span></td>'
        "<td>차트 회색 참고선</td>"
        "</tr>"
        "<tr>"
        '<td><b>SOXX</b></td>'
        "<td>큰 박스 상단 (SOXL 관문)</td>"
        f'<td class="col-center"><span class="mech-badge mb-green">${price_cfg["soxx_box_high"]:,.2f}</span></td>'
        "<td><b>STEP 2 배분 가이드 · SOXL 진입 관문 · STEP 3 돌파 검증 · 차트 초록선</b></td>"
        "</tr>"
        "<tr>"
        '<td><b>브렌트유</b></td>'
        "<td>상단 유가 알람선 (주의 / 긴급)</td>"
        f'<td class="col-center"><span class="mech-badge mb-yellow">${price_cfg["brent_warn"]:,.2f}</span> / <span class="mech-badge mb-red">${price_cfg["brent_alert"]:,.2f}</span></td>'
        "<td>도달 시에만 최상단 경고 배너 자동 표시</td>"
        "</tr>"
        "</tbody></table></div></div>"
    ).replace("$", "&#36;")
    st.markdown(table_html, unsafe_allow_html=True)

    with st.form("price_config_editor_form", clear_on_submit=False):
        c1, c2, c3 = st.columns(3)
        with c1:
            st.markdown("**QQQ 고정 가격대 ($)**")
            q_tb_lo = st.number_input("QQQ 트랙 B 하단", value=float(price_cfg["qqq_track_b_low"]), step=1.0, format="%.2f")
            q_tb_hi = st.number_input("QQQ 트랙 B 상단", value=float(price_cfg["qqq_track_b_high"]), step=1.0, format="%.2f")
            q_mid = st.number_input("QQQ 단기 변곡선", value=float(price_cfg["qqq_pivot_mid"]), step=1.0, format="%.2f")
            q_hi = st.number_input("QQQ 단기 박스 상단", value=float(price_cfg["qqq_box_high"]), step=1.0, format="%.2f")
        with c2:
            st.markdown("**SOXX 고정 가격대 ($)**")
            s_tb_lo = st.number_input("SOXX 트랙 B / 박스 하단", value=float(price_cfg["soxx_track_b_low"]), step=0.5, format="%.2f")
            s_tb_hi = st.number_input("SOXX 트랙 B 상단", value=float(price_cfg["soxx_track_b_high"]), step=0.5, format="%.2f")
            s_mid = st.number_input("SOXX 단기 변곡선", value=float(price_cfg["soxx_pivot_mid"]), step=0.5, format="%.2f")
            s_hi = st.number_input("SOXX 큰 박스 상단 (SOXL 관문)", value=float(price_cfg["soxx_box_high"]), step=0.5, format="%.2f")
        with c3:
            st.markdown("**브렌트유 상단 알람 ($)**")
            b_warn = st.number_input("브렌트유 주의 알람 ($)", value=float(price_cfg["brent_warn"]), step=1.0, format="%.2f")
            b_alert = st.number_input("브렌트유 긴급 알람 ($)", value=float(price_cfg["brent_alert"]), step=1.0, format="%.2f")

        bcol1, bcol2, _ = st.columns([1.4, 1.1, 3.5])
        save_clicked = bcol1.form_submit_button("💾 저장 및 즉시 적용", type="primary", width="stretch")
        reset_clicked = bcol2.form_submit_button("↩️ 기본값 복원", width="stretch")

    if save_clicked:
        new_cfg = {
            "qqq_track_b_low": min(float(q_tb_lo), float(q_tb_hi)),
            "qqq_track_b_high": max(float(q_tb_lo), float(q_tb_hi)),
            "qqq_pivot_mid": float(q_mid),
            "qqq_box_high": float(q_hi),
            "soxx_track_b_low": min(float(s_tb_lo), float(s_tb_hi)),
            "soxx_track_b_high": max(float(s_tb_lo), float(s_tb_hi)),
            "soxx_pivot_mid": float(s_mid),
            "soxx_box_high": float(s_hi),
            "brent_warn": min(float(b_warn), float(b_alert)),
            "brent_alert": max(float(b_warn), float(b_alert)),
        }
        _save_price_config(new_cfg)
        st.rerun()
    elif reset_clicked:
        _save_price_config(dict(DEFAULT_PRICE_CONFIG))
        st.rerun()


def render_sync_time_bar(sync_meta: DataSyncMeta) -> None:
    if sync_meta.toss_status == "connected":
        toss_accent = "#4ADE80"
    elif sync_meta.toss_status == "disabled":
        toss_accent = "#94A3B8"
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
    """STEP 0 비상 차단기(명목 <5.25% & 실질 <3.0%) 통과 여부를 판정합니다."""
    reasons: list[str] = []
    tnx = indicator_map["tnx"]
    real10 = indicator_map["real10y"]

    if tnx.latest_close is not None and tnx.latest_close >= TNX_KILL_SWITCH:
        reasons.append(f"미 10년 명목금리 {tnx.latest_close:.2f}% (≥5.25%)")
    if real10.latest_close is not None and real10.latest_close >= REAL10Y_KILL_SWITCH:
        reasons.append(f"미 10년 실질금리 {real10.latest_close:.2f}% (≥3.0%)")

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
    track_b_low: float,
    track_b_high: float,
    require_soxx_qqq_for_lev: bool = False,
    soxl_box_gate: Optional[float] = None,
    leverage_locked: bool = False,
    leverage_lock_reason: str = "",
) -> dict:
    """이원화 1·2·3단계 분할 매수 판정 결과와 카드 HTML을 함께 반환합니다."""
    # VIX 2pt 완충 구간: ≤24 진입 허용 / 24~26 완충 대기 / >26 진입 차단
    vix_ok = vix.latest_close is not None and vix.latest_close <= 24.0
    vix_in_buffer = vix.latest_close is not None and (24.0 < vix.latest_close <= 26.0)
    vix_prev: Optional[float] = None
    if vix.df is not None and "Close" in vix.df.columns and len(vix.df) >= 2:
        vix_prev = float(vix.df["Close"].iloc[-2])
    else:
        vix_prev = vix.latest_close
    vix_ok_2d = vix_ok and (vix_prev is not None and vix_prev <= 24.0)

    hyg_green = hyg_ief.signal == "green"
    hyg_step1_ok = hyg_green or hyg_ief.low_hold
    # 1차 진입용 HYG/IEF 2거래일 연속 종가 확인
    hyg_prev_step1_ok = hyg_step1_ok
    if hyg_ief.df is not None and "Close" in hyg_ief.df.columns and len(hyg_ief.df) >= 22:
        hyg_closes = hyg_ief.df["Close"].astype(float)
        prev_hyg_c = float(hyg_closes.iloc[-2])
        prev_hyg_ma20 = float(hyg_ief.df["MA20"].iloc[-2]) if "MA20" in hyg_ief.df.columns else float(hyg_closes.iloc[-21:-1].mean())
        prev_hyg_low20 = float(hyg_closes.iloc[-22:-2].min())
        hyg_prev_step1_ok = (prev_hyg_c >= prev_hyg_low20) or (not pd.isna(prev_hyg_ma20) and prev_hyg_c >= prev_hyg_ma20)
    hyg_step1_ok_2d = hyg_step1_ok and hyg_prev_step1_ok

    soxx_qqq_green = soxx_qqq.signal == "green"
    lock_reason_txt = leverage_lock_reason or "장단기 금리차 역전 또는 은행주(KBE) 약세장"

    has_target = (
        target.latest_close is not None
        and target.ma20 is not None
        and target.ma50 is not None
        and target.ma200 is not None
    )

    vix_txt = f"{vix.latest_close:.2f}" if vix.latest_close is not None else "오류"
    vix_prev_txt = f"{vix_prev:.2f}" if vix_prev is not None else "-"
    short_sym = "SOXX" if target.key == "soxx" else "QQQ"
    unmet: list[str] = []

    if has_target:
        price = target.latest_close
        ma20 = target.ma20
        ma50 = target.ma50
        ma200 = target.ma200
        max_ma = max(ma50, ma200)

        above_20_2d = target.above_20_2days
        above_max = price > max_ma
        soxl_box_ok = (soxl_box_gate is None) or (price >= soxl_box_gate)
        soxl_lev_allowed = (not leverage_locked) and (
            (not require_soxx_qqq_for_lev) or (soxx_qqq_green and soxl_box_ok)
        )

        # 1차 매수 (선발대 · 합산 15~20% · 1배 현물 전용, 2거래일 연속 종가 확인)
        step1_ok = step0_ok and vix_ok_2d and hyg_step1_ok_2d

        # 2차 매수 (본대 · 합산 35~40%): 트랙 A (20일선 2일 종가 안착) OR 트랙 B (투매 저점)
        track_a_ok = step0_ok and vix_ok and hyg_green and above_20_2d
        track_b_ok = step0_ok and (price <= track_b_high)
        step2_ok = track_a_ok or track_b_ok

        # 3차 매수 (추세 완성 · 합산 30~35%, 버퍼 10~15% 유지): max(50일, 200일) 돌파
        step3_ok = step0_ok and vix_ok and hyg_green and above_max

        # 핵심 미충족 조건 요약 수집
        if vix_in_buffer:
            unmet.append(f"VIX 완충 대기 24~26 ({vix_txt})")
        elif not vix_ok:
            unmet.append(f"VIX > 26 차단 ({vix_txt})")
        elif not vix_ok_2d:
            unmet.append(f"VIX ≤ 24 2일 연속 미충족 (전일 {vix_prev_txt})")
        if not hyg_step1_ok:
            unmet.append("HYG/IEF 저점 이탈")
        elif not hyg_step1_ok_2d:
            unmet.append("HYG/IEF 2일 연속 확인 미충족")
        elif not hyg_green:
            unmet.append("HYG/IEF 20일선 하회")
        if not above_20_2d:
            unmet.append(f"{short_sym} 20일선 2일 안착 미충족")

        step1_detail = (
            '<div class="cond-list">'
            + _cond_line(step0_ok, "STEP 0 비상 차단기 통과 (명목 <5.25% · 실질 <3.0%)")
            + _cond_line(vix_ok_2d, f"VIX ≤ 24 2일 연속 종가 확인 (현재 {vix_txt} · 전일 {vix_prev_txt} · 24~26 대기)")
            + _cond_line(hyg_step1_ok_2d, "HYG/IEF 저점 지지 또는 초록불 (2일 연속 종가 확인)")
            + "</div>"
        )

        track_a_lines = [
            _cond_line(step0_ok and vix_ok and hyg_green, f"STEP 0 통과 · VIX ≤ 24 ({vix_txt}) · HYG/IEF 초록불"),
            _cond_line(above_20_2d, f"현재가 &gt; 20일선 ${ma20:,.2f} (종가 2일 안착 · 현재 ${price:,.2f})"),
        ]
        if leverage_locked:
            track_a_lines.append(
                _cond_line(False, f"{lock_reason_txt} → {lev_name} 자동 잠금 (1배 현물 전용)")
            )
        elif require_soxx_qqq_for_lev:
            track_a_lines.append(
                _cond_line(
                    soxx_qqq_green and soxl_box_ok,
                    f"SOXL 추가 관문: SOXX/QQQ 초록({'✔' if soxx_qqq_green else '✘'}) &amp; SOXX ≥ ${soxl_box_gate:,.2f}({'✔' if soxl_box_ok else '✘'})",
                )
            )
        track_a_header = (
            f"[트랙 A · 추세 전환 — 1배 현물 전용 ({lock_reason_txt} · 레버리지 잠금)]"
            if leverage_locked
            else f"[트랙 A · 추세 전환 — 1배 현물 + {lev_name} 1차]"
        )
        step2_detail = (
            f'<div class="cond-track-title">{track_a_header}</div>'
            + '<div class="cond-list">'
            + "".join(track_a_lines)
            + "</div>"
            + '<div class="cond-track-title">[트랙 B · 투매 저점 — 1배 현물 전용 (레버리지 금지)]</div>'
            + '<div class="cond-list">'
            + _cond_line(step0_ok, "STEP 0 비상 차단기 통과")
            + _cond_line(
                price <= track_b_high,
                f"저점 밴드 도달 ${track_b_low:,.2f}~${track_b_high:,.2f} (현재 ${price:,.2f})",
            )
            + "</div>"
        )

        step3_lines = [
            _cond_line(step0_ok, "STEP 0 비상 차단기 통과"),
            _cond_line(vix_ok and hyg_green, f"VIX ≤ 24 ({vix_txt}) &amp; HYG/IEF 초록불"),
            _cond_line(above_max, f"현재가 &gt; max(50일, 200일) ${max_ma:,.2f} (현재 ${price:,.2f})"),
        ]
        if leverage_locked:
            step3_lines.append(
                _cond_line(False, f"{lock_reason_txt} → {lev_name} 자동 잠금 (1배 현물 전용)")
            )
        step3_detail = '<div class="cond-list">' + "".join(step3_lines) + "</div>"
    else:
        step1_ok = step2_ok = step3_ok = track_a_ok = track_b_ok = False
        soxl_lev_allowed = False
        unmet.append(f"{short_sym} 시세 수신 대기")
        step1_detail = step2_detail = step3_detail = '<div class="cond-item">기준 ETF 데이터를 불러오지 못했습니다.</div>'

    if not step0_ok:
        rank = -1
        stage_label = "🚫 매수 금지 (STEP 0 차단)"
        stage_accent = "#F87171"
        stage_bg = "rgba(248, 113, 113, 0.18)"
    elif step3_ok:
        rank = 5
        stage_label = (
            "3차 추세 완성 (1배 현물 전용)"
            if leverage_locked
            else f"3차 추세 완성 ({lev_name} 2차)"
        )
        stage_accent = "#4ADE80"
        stage_bg = "rgba(74, 222, 128, 0.16)"
    elif track_a_ok:
        rank = 3
        if leverage_locked:
            stage_label = "2차 트랙 A (1배 현물 전용)"
        elif require_soxx_qqq_for_lev and not soxl_lev_allowed:
            stage_label = "2차 트랙 A (현물 본대 · SOXL 대기)"
        else:
            stage_label = f"2차 트랙 A (추세 전환 · {lev_name} 1차)"
        stage_accent = "#4ADE80"
        stage_bg = "rgba(74, 222, 128, 0.14)"
    elif track_b_ok:
        rank = 2
        stage_label = "2차 트랙 B (투매 저점 · 1배 현물)"
        stage_accent = "#FB923C"
        stage_bg = "rgba(251, 146, 60, 0.18)"
    elif step1_ok:
        rank = 1
        stage_label = "1차 탐색 매수 가능 (1배 현물)"
        stage_accent = "#4ADE80"
        stage_bg = "rgba(74, 222, 128, 0.16)"
    else:
        rank = 0
        stage_label = "완전 관망 (조건 대기)"
        stage_accent = "#94A3B8"
        stage_bg = "rgba(148, 163, 184, 0.16)"

    step2_target_txt = (
        "트랙 A/B 모두: 1배 현물 전용 (장단기 금리차 역전 → 레버리지 잠금)"
        if leverage_locked
        else f"트랙 A: 1배 현물 + {lev_name} 1차  |  트랙 B: 1배 현물 전용 (레버리지 금지)"
    )
    step3_target_txt = (
        "매수 대상: 주도 본주 1배 현물 전용 (장단기 금리차 역전 → 레버리지 잠금)"
        if leverage_locked
        else f"매수 대상: 주도 본주 + {lev_name} 2차"
    )

    steps = [
        (
            "1차 매수 (선발대 · 탐색)",
            "합산 15~20%",
            "매수 대상: 1배 현물 전용 (QQQ 압축 우선 · 레버리지 금지)",
            "pass" if step1_ok else "fail",
            step1_detail,
        ),
        (
            "2차 매수 (본대 · 확신)",
            "합산 35~40%",
            step2_target_txt,
            "pass" if step2_ok else "fail",
            step2_detail,
        ),
        (
            "3차 매수 (추세 완성)",
            "합산 30~35% (버퍼 10~15%)",
            step3_target_txt,
            "pass" if step3_ok else "fail",
            step3_detail,
        ),
    ]

    step_rows_html = ""
    for s_name, alloc_txt, target_txt, state, cond_text in steps:
        if state == "pass":
            icon = "✅"
            row_border = "rgba(74, 222, 128, 0.45)"
            row_title = "#4ADE80"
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
        "unmet": unmet,
        "step1_ok": step1_ok,
        "track_a_ok": track_a_ok,
        "track_b_ok": track_b_ok,
        "step3_ok": step3_ok,
        "card_html": card_html,
    }


def _summarize_top_action(
    qqq_eval: dict,
    soxx_eval: dict,
    step0_ok: bool,
    step0_reasons: list[str],
    session_state: dict,
) -> dict:
    """메인 배너와 AI 브리핑 요약 탭이 동일한 최종 행동 판정 문구·색상을 공유하도록 계산합니다."""
    best = qqq_eval if qqq_eval["rank"] >= soxx_eval["rank"] else soxx_eval

    unmet_merged: list[str] = []
    for r in qqq_eval.get("unmet", []) + soxx_eval.get("unmet", []):
        if r not in unmet_merged:
            unmet_merged.append(r)
    unmet_summary = " · ".join(unmet_merged[:3]) if unmet_merged else "핵심 진입 조건 충족"

    if not step0_ok:
        verdict = "🚫 최종 판정: [STEP 0 비상 차단]"
        sub = f"즉시 매수 중단 · 차단 사유: {' · '.join(step0_reasons)}"
        accent = "#F87171"
        bg = "rgba(248, 113, 113, 0.15)"
    elif best["rank"] == 5:
        verdict = "🟢 최종 판정: [3차 추세 완성 — 매수 가능]"
        sub = f"QQQ: {qqq_eval['stage_label']} · SOXX: {soxx_eval['stage_label']}"
        accent = "#4ADE80"
        bg = "rgba(74, 222, 128, 0.15)"
    elif best["rank"] == 3:
        verdict = "🟢 최종 판정: [2차 트랙A 추세 전환]"
        sub = f"QQQ: {qqq_eval['stage_label']} · SOXX: {soxx_eval['stage_label']}"
        accent = "#4ADE80"
        bg = "rgba(74, 222, 128, 0.14)"
    elif best["rank"] == 2:
        verdict = "🟠 최종 판정: [2차 트랙B 투매 저점]"
        sub = f"1배 현물 분할 대응 구간 · QQQ: {qqq_eval['stage_label']} · SOXX: {soxx_eval['stage_label']}"
        accent = "#FB923C"
        bg = "rgba(251, 146, 60, 0.16)"
    elif best["rank"] == 1:
        verdict = "🟢 최종 판정: [1차 탐색 매수 가능]"
        sub = f"1배 현물(QQQ 압축 우선) 합산 15~20% · 미충족(2차): {unmet_summary}"
        accent = "#4ADE80"
        bg = "rgba(74, 222, 128, 0.14)"
    else:
        verdict = "⏸️ 최종 판정: [완전 관망]"
        sub = f"핵심 미충족: {unmet_summary}"
        accent = "#94A3B8"
        bg = "rgba(30, 41, 59, 0.92)"

    if step0_ok and best["rank"] > 0 and not session_state["is_confirmed"]:
        sub += " (장중 미확정 — 종가 확정 후 집행 권장)"

    return {
        "verdict": verdict,
        "sub": sub,
        "accent": accent,
        "bg": bg,
        "unmet_summary": unmet_summary,
        "best_rank": best["rank"],
    }


def _compute_waterfall_state(use_live_toss: bool, price_cfg: dict[str, float]) -> dict:
    """4단계 Waterfall 신호등과 분할 매수 엔진 판정 상태를 일괄 계산합니다 (캐시 재사용)."""
    indicators, reference_quotes, sync_meta = load_all_indicators(
        use_live_toss=use_live_toss,
        price_cfg=price_cfg,
    )
    indicator_map = {item.key: item for item in indicators}
    step0_ok, step0_reasons = _evaluate_step0(indicator_map)
    if use_live_toss:
        session_state = _compute_us_session_state(datetime.now(KST))
        is_regular_live = bool(session_state["is_regular_live"])
    else:
        session_state = {
            "mode": "confirmed_close",
            "is_confirmed": True,
            "is_regular_live": False,
            "badge_text": "🟢 [정규장 확정 종가 모드]",
            "badge_desc": "토스 실시간 시세 제외 · Yahoo Finance 미국 정규장 마감 확정 종가 기준",
            "accent": "#4ADE80",
            "bg": "rgba(74, 222, 128, 0.16)",
            "progress": 1.0,
            "us_date": datetime.now(US_EASTERN).date(),
        }
        is_regular_live = False

    t10y2y_item = indicator_map["t10y2y"]
    t10y2y_val = t10y2y_item.latest_close
    t10y2y_inverted = (t10y2y_val is not None) and (t10y2y_val < 0.0)
    kbe_ref = reference_quotes.get("kbe", {})
    kbe_bear = bool(kbe_ref.get("bear", False))
    kbe_dd_pct = kbe_ref.get("dd_pct")

    if kbe_bear and indicator_map["hyg_ief"].signal == "red":
        step0_ok = False
        dd_s = f"{kbe_dd_pct:.1f}%" if kbe_dd_pct is not None else "≤-20%"
        step0_reasons = list(step0_reasons) + [f"시스템 전이 확정: KBE({dd_s}) + HYG/IEF 동반 이탈"]

    lev_lock_reasons: list[str] = []
    if t10y2y_inverted:
        lev_lock_reasons.append("장단기 금리차 역전")
    if kbe_bear:
        lev_lock_reasons.append("은행주(KBE) ≤ -20%")
    leverage_locked = len(lev_lock_reasons) > 0
    leverage_lock_reason = " · ".join(lev_lock_reasons)

    qqq_eval = _evaluate_target_split_buy(
        card_title="나스닥100 본주 & QLD (2배)",
        lev_name="QLD",
        target=indicator_map["qqq"],
        vix=indicator_map["vix"],
        hyg_ief=indicator_map["hyg_ief"],
        soxx_qqq=indicator_map["soxx_qqq"],
        step0_ok=step0_ok,
        step0_reasons=step0_reasons,
        track_b_low=price_cfg["qqq_track_b_low"],
        track_b_high=price_cfg["qqq_track_b_high"],
        require_soxx_qqq_for_lev=False,
        soxl_box_gate=None,
        leverage_locked=leverage_locked,
        leverage_lock_reason=leverage_lock_reason,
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
        track_b_low=price_cfg["soxx_track_b_low"],
        track_b_high=price_cfg["soxx_track_b_high"],
        require_soxx_qqq_for_lev=True,
        soxl_box_gate=price_cfg["soxx_box_high"],
        leverage_locked=leverage_locked,
        leverage_lock_reason=leverage_lock_reason,
    )
    top_action = _summarize_top_action(
        qqq_eval=qqq_eval,
        soxx_eval=soxx_eval,
        step0_ok=step0_ok,
        step0_reasons=step0_reasons,
        session_state=session_state,
    )
    return {
        "indicators": indicators,
        "indicator_map": indicator_map,
        "reference_quotes": reference_quotes,
        "sync_meta": sync_meta,
        "step0_ok": step0_ok,
        "step0_reasons": step0_reasons,
        "session_state": session_state,
        "is_regular_live": is_regular_live,
        "t10y2y_inverted": t10y2y_inverted,
        "t10y2y_val": t10y2y_val,
        "kbe_bear": kbe_bear,
        "kbe_dd_pct": kbe_dd_pct,
        "leverage_locked": leverage_locked,
        "leverage_lock_reason": leverage_lock_reason,
        "qqq_eval": qqq_eval,
        "soxx_eval": soxx_eval,
        "top_action": top_action,
    }


def render_top_action_banner(
    qqq_eval: dict,
    soxx_eval: dict,
    step0_ok: bool,
    step0_reasons: list[str],
    session_state: dict,
    t10y2y_inverted: bool = False,
    t10y2y_val: Optional[float] = None,
    kbe_bear: bool = False,
    kbe_dd_pct: Optional[float] = None,
) -> None:
    """STEP 0 배너 위 최상단에 1초 만에 결론을 볼 수 있는 최종 행동 판정 히어로 바를 렌더링합니다."""
    top = _summarize_top_action(
        qqq_eval=qqq_eval,
        soxx_eval=soxx_eval,
        step0_ok=step0_ok,
        step0_reasons=step0_reasons,
        session_state=session_state,
    )
    verdict = top["verdict"]
    sub = top["sub"]
    accent = top["accent"]
    bg = top["bg"]

    warn_tags: list[str] = []
    if t10y2y_inverted:
        val_txt = f" ({t10y2y_val:+.2f}%p)" if t10y2y_val is not None else ""
        warn_tags.append(f'<span class="hero-warn-tag">⚠️ 장단기 금리차 역전{val_txt} · 레버리지(QLD/SOXL) 금지</span>')
    if kbe_bear:
        dd_txt = f" ({kbe_dd_pct:.1f}%)" if kbe_dd_pct is not None else ""
        warn_tags.append(f'<span class="hero-warn-tag">⚠️ 은행주(KBE) 약세장{dd_txt} · 레버리지(QLD/SOXL) 자동 잠금</span>')
    warn_html = f'<div class="hero-warn-row">{"".join(warn_tags)}</div>' if warn_tags else ""

    html = (
        f'<div class="action-hero" style="--ah-accent:{accent}; --ah-bg:{bg};">'
        '<div class="action-hero-left">'
        '<div class="action-hero-label">⚡ 오늘의 최종 행동 판정 (4단계 Waterfall 종합 결론)</div>'
        f'<div class="action-hero-verdict">{verdict}</div>'
        f'<div class="action-hero-sub">{sub}</div>'
        f"{warn_html}"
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
TREND_MIN_GAP = 5  # 하단 지지선 최소 경과 거래일
TREND_EXCLUDE_RECENT = 2  # 최근 1~2일 돌파 캔들이 추세선을 끌어올리지 않도록 최근 2거래일 제외


def _compute_envelope_trendlines(
    full_df: Optional[pd.DataFrame],
    lookback: int = 60,
    tag: str = "3M",
    min_gap: int = TREND_MIN_GAP,
    exclude_recent: int = TREND_EXCLUDE_RECENT,
) -> Optional[dict]:
    """최근 N거래일 일봉 종가 기준 추세선을 계산합니다 (최근 5거래일 제외 후 오늘까지 투영).

    - 상단 저항선 (Upper Envelope): 최근 5거래일을 제외한 구간에서 최고점 P1(쌍봉/평탄 고점이면 우측 어깨)을 잡고,
      최소 12~15거래일(lookback//4) 이후~최근 5거래일 전 사이의 점 중 기울기가 가장 완만한 점 P2와 연결해 오늘까지 투영.
      → 돌파 발생 시 현재가가 추세선을 뚫고 올라가는 모습이 그대로 보이며, SPY 같은 단기 쌍봉의 수평 왜곡을 방지합니다.
    - 하단 수평 바닥선 (항상): 구간 최저 종가 L1 가격.
    - 하단 우상향 지지선 (조건부, Lower Envelope): 최근 5거래일을 제외한 구간에서 L1 → 최소 12~15거래일(lookback//4) 이후 점 중
      기울기가 가장 작은 점 L2(기울기 ≥ 0일 때만)를 연결해 오늘까지 투영하고, 상단 저항선 역전 및 과도한 급등(고가+2% 초과) 시 제외.
    """
    if full_df is None or "Close" not in full_df.columns:
        return None
    src = full_df[["Close"]].dropna().reset_index()
    src = src.rename(columns={src.columns[0]: "Date"})
    w = src.tail(int(lookback)).reset_index(drop=True)
    n = len(w)
    calc_end = n - int(exclude_recent)
    if calc_end < min_gap * 2 + 1:
        return None

    dates = pd.to_datetime(w["Date"])
    t = (dates - dates.iloc[0]).dt.total_seconds().astype(float).values / 86400.0
    c = w["Close"].astype(float).values
    c_hist = c[:calc_end]  # 최근 5거래일 제외한 추세선 계산용 시계열
    last = n - 1
    cur = float(c[last])

    def pct(v: float) -> float:
        return (v / cur - 1.0) * 100.0 if cur else 0.0

    def line_df(i0: int, y0: float, y1: float, label: str) -> pd.DataFrame:
        return pd.DataFrame({"Date": [dates.iloc[i0], dates.iloc[last]], "가격": [y0, y1], "라벨": [label, label]})

    out: dict = {"tag": tag, "lookback": n, "current": cur, "upper": None, "floor": None, "support": None, "fill_df": None}

    # 1) 상단 저항 대각선 (Upper Envelope) — 최근 5거래일 제외 + 단기 쌍봉 왜곡 방지(우측 어깨 & 최소 간격 확보)
    first_p1 = int(np.argmax(c_hist))
    peak_val = float(c_hist[first_p1])
    # 절대 고점 대비 0.35% 이내의 단기 쌍봉/평탄 고점이 12거래일 내 존재하면 우측 어깨를 시작점 P1으로 채택
    shoulder_end = min(calc_end, first_p1 + 13)
    near_peaks = [idx for idx in range(first_p1, shoulder_end) if c_hist[idx] >= peak_val * 0.9965]
    p1 = near_peaks[-1] if near_peaks else first_p1

    upper_min_gap = max(12, n // 4)  # 60일 기준 최소 15거래일(약 3주) 이상 떨어진 스윙 고점과 연결
    if calc_end - 1 - p1 >= upper_min_gap:
        js = np.arange(p1 + upper_min_gap, calc_end)
        dt_up = t[js] - t[p1]
        slopes = (c[js] - c[p1]) / dt_up
        k = int(np.argmax(slopes))
        s = float(slopes[k])
        end_val = float(c[p1] + s * (t[last] - t[p1]))
        out["upper"] = {
            "kind": "diagonal",
            "start": p1,
            "t0": float(t[p1]),
            "p2": int(js[k]),
            "slope": s,
            "y0": float(c[p1]),
            "end_val": end_val,
            "df": line_df(p1, float(c[p1]), end_val, f"{tag} 저항 ${end_val:,.2f} ({pct(end_val):+.1f}%)"),
        }

    # 2) 하단 수평 바닥선 (항상 표시 — 전체 구간 절대 최저 종가)
    l1_all = int(np.argmin(c))
    floor_val = float(c[l1_all])
    out["floor"] = {
        "start": 0,
        "val": floor_val,
        "l1_date": dates.iloc[l1_all],
        "df": line_df(0, floor_val, floor_val, f"{tag} 바닥 ${floor_val:,.2f} ({pct(floor_val):+.1f}%)"),
    }

    # 3) 하단 우상향 지지선 (조건부 · Lower Envelope · 최근 5거래일 제외 후 오늘까지 투영)
    l1 = int(np.argmin(c_hist))
    support_min_gap = max(12, n // 4)
    if calc_end - 1 - l1 >= support_min_gap:
        js = np.arange(l1 + support_min_gap, calc_end)
        dt_lo = t[js] - t[l1]
        slopes = (c[js] - c[l1]) / dt_lo
        k = int(np.argmin(slopes))
        s = float(slopes[k])
        if s >= 0:
            end_val = float(c[l1] + s * (t[last] - t[l1]))
            upper_end = out["upper"]["end_val"] if out["upper"] is not None else None
            if end_val <= float(np.max(c)) * 1.02 and (upper_end is None or end_val <= upper_end):
                out["support"] = {
                    "start": l1,
                    "t0": float(t[l1]),
                    "l2": int(js[k]),
                    "slope": s,
                    "y0": float(c[l1]),
                    "end_val": end_val,
                    "df": line_df(l1, float(c[l1]), end_val, f"{tag} 지지 ${end_val:,.2f} ({pct(end_val):+.1f}%)"),
                }

    # 4) 저항선 + 우상향 지지선이 동시에 있을 때만 수렴 음영 (달력 일수 기준 직선 경계)
    up, sp = out["upper"], out["support"]
    if up is not None and sp is not None:
        start = max(up["start"], sp["start"])
        ts = t[start:n]
        u = up["y0"] + up["slope"] * (ts - up["t0"])
        lo = sp["y0"] + sp["slope"] * (ts - sp["t0"])
        mask = u >= lo
        if int(mask.sum()) >= 2:
            out["fill_df"] = pd.DataFrame(
                {"Date": dates.iloc[start:n].values[mask], "upper": u[mask], "lower": lo[mask]}
            )

    return out


def _compute_regression_channel(plot_df: pd.DataFrame) -> Optional[pd.DataFrame]:
    """표시 구간 종가의 선형 회귀 중심선 및 ±1.5σ 채널을 달력 시간(Date:T) 기준 완벽한 직선으로 계산합니다."""
    n = len(plot_df)
    if n < 10:
        return None
    dts = pd.to_datetime(plot_df["Date"])
    x = (dts - dts.iloc[0]).dt.total_seconds().astype(float).values / 86400.0
    if x[-1] <= 0:
        return None
    y = plot_df["Close"].astype(float).values
    slope, intercept = np.polyfit(x, y, 1)
    mid = slope * x + intercept
    std = float(np.std(y - mid))
    dir_txt = "상승" if slope >= 0 else "하락"
    return pd.DataFrame(
        {
            "Date": dts.values,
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
    ref_lines: Optional[list[dict]] = None,
    ref_bands: Optional[list[tuple[float, float, str, str]]] = None,
    show_swing_trendlines: bool = True,
    show_regression_channel: bool = True,
    trend_lookback: int = 60,
    trend_tag: str = "3M",
    chart_key: Optional[str] = None,
) -> None:
    """종가·20/50/200일선 + 60거래일(3M) 외곽선 추세선 + 회귀 채널 + 신규 박스권 기준선/투매음영을 렌더링합니다."""
    latest_px: Optional[float] = item.latest_close
    px_diff: Optional[float] = None
    px_pct: Optional[float] = None
    px_color = "#CBD5E1"
    px_sign = ""
    px_as_of = item.as_of_date
    if item.df is not None and "Close" in item.df.columns and len(item.df["Close"].dropna()) >= 2:
        try:
            latest_px, px_diff, px_pct, px_color, px_sign, px_as_of = _daily_change(item.df)
        except Exception:  # noqa: BLE001
            pass

    if latest_px is not None:
        delta_part = (
            f'<span style="font-size:0.82rem;font-weight:700;color:{px_color};">'
            f'{px_sign}{px_pct:.2f}% ({px_sign}${abs(px_diff):,.2f})</span>'
            if px_diff is not None and px_pct is not None
            else ""
        )
        src_part = "⚡ 토스 실시간" if item.source == "toss" else f"기준일 {html.escape(str(px_as_of))}"
        hdr_html = (
            '<div style="display:flex;align-items:baseline;flex-wrap:wrap;gap:0.45rem 0.6rem;margin:0.15rem 0 0.45rem;">'
            f'<span style="font-size:1.18rem;font-weight:800;color:#F8FAFC;">{html.escape(item.title)}</span>'
            f'<span style="display:inline-flex;align-items:baseline;gap:0.4rem;padding:0.14rem 0.56rem;'
            f'border-radius:8px;background:rgba(15,23,42,0.72);border:1px solid {close_color}55;">'
            f'<span style="font-size:0.98rem;font-weight:900;color:{close_color};font-variant-numeric:tabular-nums;">'
            f'${latest_px:,.2f}</span>'
            f'{delta_part}'
            '</span>'
            f'<span style="font-size:0.74rem;color:#94A3B8;">{src_part}</span>'
            '</div>'
        ).replace("$", "&#36;")
        st.markdown(hdr_html, unsafe_allow_html=True)
    else:
        st.markdown(f"#### {item.title}")

    required_cols = {"Close", "MA20", "MA50", "MA200"}
    if item.df is None or not required_cols.issubset(item.df.columns):
        st.error(item.error_message or "차트를 그릴 데이터가 없습니다.")
        return

    raw_plot_df = item.df[["Close", "MA20", "MA50", "MA200"]].copy().reset_index()
    raw_plot_df = raw_plot_df.rename(columns={raw_plot_df.columns[0]: "Date"})
    raw_plot_df["Date"] = pd.to_datetime(raw_plot_df["Date"])
    raw_plot_df = raw_plot_df.sort_values("Date").reset_index(drop=True)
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

    # Y축: 표시 구간의 종가 + 20·50·200일선 + 트랙B 밴드 범위에 맞춰 자동 확대
    # (하단 라벨 잘림 방지를 위해 하단 여백을 7~8% 넉넉히 확보)
    y_min, y_max = float(long_df["가격"].min()), float(long_df["가격"].max())
    if ref_bands and item.latest_close is not None:
        for low_v, high_v, _, _ in ref_bands:
            if months == 3 or item.latest_close <= high_v * 1.15 or y_min <= high_v * 1.12:
                y_min = min(y_min, low_v)
    y_span = max(y_max - y_min, y_max * 0.05)
    pad_top = max(y_span * 0.05, y_max * 0.005)
    pad_bottom = max(y_span * 0.08, y_min * 0.015)
    y_dom_low, y_dom_high = y_min - pad_bottom, y_max + pad_top
    shared_y_scale = alt.Scale(domain=[y_dom_low, y_dom_high], zero=False, nice=False)

    # X축: 선택 기간 [시작일, 마지막 거래일 + 우측 라벨 여백]으로 명시 고정
    # 기간별 X축 포맷 분기 (최근 3개월: %m/%d 약 2주 간격 / 6M·1Y·3Y: %Y-%m 월 단위 중복 제거)
    d0, d1 = pd.Timestamp(plot_df["Date"].min()), pd.Timestamp(plot_df["Date"].max())
    right_pad_days = max(17, int((d1 - d0).days * 0.17))
    d_end = d1 + pd.Timedelta(days=right_pad_days)
    shared_x_scale = alt.Scale(
        domain=[
            alt.DateTime(year=d0.year, month=d0.month, date=d0.day),
            alt.DateTime(year=d_end.year, month=d_end.month, date=d_end.day),
        ],
        nice=False,
    )
    if months == 3:
        x_axis = alt.Axis(format="%m/%d", tickCount={"interval": "week", "step": 2}, labelOverlap=True)
    else:
        x_axis = alt.Axis(format="%Y-%m", tickCount={"interval": "month", "step": 1}, labelOverlap=True)

    domain = ["종가", "20일선", "50일선", "200일선"]
    colors = [close_color, "#22C55E", "#F59E0B", "#EF4444"]
    layers: list[alt.Chart] = []

    # 1) 연한 선형 회귀 채널 (±1.5σ)
    if show_regression_channel:
        reg_df = _compute_regression_channel(raw_plot_df)
        if reg_df is not None:
            layers.append(
                alt.Chart(reg_df)
                .mark_area(color="#93C5FD", opacity=0.08, clip=True)
                .encode(
                    x=alt.X("Date:T", scale=shared_x_scale),
                    y=alt.Y("lower:Q", scale=shared_y_scale),
                    y2="upper:Q",
                )
            )
            for col in ("upper", "lower"):
                layers.append(
                    alt.Chart(reg_df)
                    .mark_line(color="#93C5FD", opacity=0.30, strokeDash=[2, 4], strokeWidth=1.0, clip=True)
                    .encode(x=alt.X("Date:T", scale=shared_x_scale), y=alt.Y(f"{col}:Q", scale=shared_y_scale))
                )
            layers.append(
                alt.Chart(reg_df)
                .mark_line(color="#BAE6FD", opacity=0.52, strokeDash=[3, 3], strokeWidth=1.4, clip=True)
                .encode(
                    x=alt.X("Date:T", scale=shared_x_scale),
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

    # 2) 하단 트랙B 투매 음영 (빨간 반투명 가로 음영 · 라벨 우측 여백 정렬)
    if ref_bands:
        for low_v, high_v, band_label, band_color in ref_bands:
            band_df = pd.DataFrame({"x1": [d0], "x2": [d1], "y1": [low_v], "y2": [high_v], "ymid": [(low_v + high_v) / 2.0], "label": [band_label]})
            layers.append(
                alt.Chart(band_df)
                .mark_rect(color=band_color, opacity=0.18, clip=True)
                .encode(
                    x=alt.X("x1:T", scale=shared_x_scale),
                    x2="x2:T",
                    y=alt.Y("y1:Q", scale=shared_y_scale),
                    y2="y2:Q",
                    tooltip=[alt.Tooltip("label:N", title="구간")],
                )
            )
            if y_dom_low <= high_v <= y_dom_high:
                layers.append(
                    alt.Chart(band_df)
                    .mark_text(align="left", dx=6, dy=0, color=band_color, fontSize=11, fontWeight="bold", clip=True)
                    .encode(
                        x=alt.X("x2:T", scale=shared_x_scale),
                        y=alt.Y("ymid:Q", scale=shared_y_scale),
                        text="label:N",
                    )
                )

    # 3) 추세선 수렴 음영 (상단 저항선 + 우상향 하단 지지선이 동시에 존재할 때만)
    trend = _compute_envelope_trendlines(item.df, lookback=trend_lookback, tag=trend_tag) if show_swing_trendlines else None
    if trend is not None and trend.get("fill_df") is not None:
        layers.append(
            alt.Chart(trend["fill_df"])
            .mark_area(color="#C4B5FD", opacity=0.13, clip=True)
            .encode(
                x=alt.X("Date:T", scale=shared_x_scale),
                y=alt.Y("lower:Q", scale=shared_y_scale),
                y2="upper:Q",
            )
        )

    # 4) 이동평균선(20·50·200일: 점선 통일 · width 1.3 · opacity 0.55) + 종가(실선 · width 2.6 · opacity 1.0 강조)
    ma_df = long_df[long_df["구분"] != "종가"]
    close_df = long_df[long_df["구분"] == "종가"]
    color_enc = alt.Color("구분:N", scale=alt.Scale(domain=domain, range=colors), legend=alt.Legend(orient="top", title=None))

    layers.append(
        alt.Chart(ma_df)
        .mark_line(strokeWidth=1.3, opacity=0.55, strokeDash=[6, 4], clip=True)
        .encode(
            x=alt.X("Date:T", title="날짜", axis=x_axis, scale=shared_x_scale),
            y=alt.Y("가격:Q", title="가격 ($)", scale=shared_y_scale),
            color=color_enc,
            tooltip=[
                alt.Tooltip("Date:T", title="날짜", format="%Y-%m-%d"),
                alt.Tooltip("구분:N", title="구분"),
                alt.Tooltip("가격:Q", title="수치", format=",.2f"),
            ],
        )
    )
    layers.append(
        alt.Chart(close_df)
        .mark_line(strokeWidth=2.6, opacity=1.0, clip=True)
        .encode(
            x=alt.X("Date:T", title="날짜", axis=x_axis, scale=shared_x_scale),
            y=alt.Y("가격:Q", title="가격 ($)", scale=shared_y_scale),
            color=color_enc,
            tooltip=[
                alt.Tooltip("Date:T", title="날짜", format="%Y-%m-%d"),
                alt.Tooltip("구분:N", title="구분"),
                alt.Tooltip("가격:Q", title="수치", format=",.2f"),
            ],
        )
    )
    if latest_px is not None and y_dom_low <= latest_px <= y_dom_high:
        cur_line_df = pd.DataFrame({"Date": [d0, d1], "y": [latest_px, latest_px]})
        cur_pt_df = pd.DataFrame({"Date": [d1], "y": [latest_px], "label": [f"현재가 ${latest_px:,.2f}"]})
        layers.append(
            alt.Chart(cur_line_df)
            .mark_line(color=close_color, opacity=0.35, strokeDash=[2, 3], strokeWidth=1.0, clip=True)
            .encode(x=alt.X("Date:T", scale=shared_x_scale), y=alt.Y("y:Q", scale=shared_y_scale))
        )
        layers.append(
            alt.Chart(cur_pt_df)
            .mark_point(filled=True, size=64, color=close_color, stroke="#0F172A", strokeWidth=1.5, clip=True)
            .encode(
                x=alt.X("Date:T", scale=shared_x_scale),
                y=alt.Y("y:Q", scale=shared_y_scale),
                tooltip=[
                    alt.Tooltip("label:N", title="구분"),
                    alt.Tooltip("Date:T", title="날짜", format="%Y-%m-%d"),
                    alt.Tooltip("y:Q", title="가격", format=",.2f"),
                ],
            )
        )

    # 5) 60거래일(3M) 외곽선 추세선 (마지막 거래일까지만 작도, 라벨은 우측 빈 여백에 정렬)
    trend_caption: Optional[str] = None
    if trend is not None:
        specs: list[tuple[dict, str, list[int], float, int]] = []
        if trend["upper"] is not None:
            specs.append((trend["upper"], "#F472B6", [7, 3], 1.6, -6))
        if trend["support"] is not None:
            specs.append((trend["support"], "#4ADE80", [7, 3], 1.6, 6))
        if trend["floor"] is not None:
            specs.append((trend["floor"], "#FB923C", [3, 3], 1.2, 10))

        for info, color, dash, width, dy in specs:
            tl_df = info["df"]
            layers.append(
                alt.Chart(tl_df)
                .mark_line(color=color, opacity=0.85, strokeDash=dash, strokeWidth=width, clip=True)
                .encode(
                    x=alt.X("Date:T", scale=shared_x_scale),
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
                .mark_text(align="left", dx=6, dy=dy, color=color, fontSize=11, fontWeight="bold", clip=True)
                .encode(x=alt.X("Date:T", scale=shared_x_scale), y=alt.Y("가격:Q", scale=shared_y_scale), text="라벨:N")
            )

        up, sp, fl = trend["upper"], trend["support"], trend["floor"]
        if up is not None and sp is not None and up["slope"] < 0:
            shape = "저항 하락 + 지지 우상향 → 삼각 수렴 (돌파 방향 대기)"
        elif up is not None and sp is not None:
            shape = "저항·지지 동반 상승 → 반등 채널"
        elif up is None:
            shape = "고점 최근 5거래일 이내 (상단 대각선 생략 · 바닥 수평선 유지)"
        else:
            shape = "우상향 지지 미확인 (바닥 수평선만 유지)"
        trend_caption = (
            f"📐 **{trend_tag} 외곽선 추세선 ({trend['lookback']}거래일 · 종가 기준)** · {shape}"
            f" · 바닥 \\${fl['val']:,.2f}"
        )

    # 6) 핵심 박스권 기준선 (마지막 거래일까지 선 작도, 라벨은 우측 빈 여백에 정렬)
    if ref_lines:
        for spec in ref_lines:
            level = float(spec["level"])
            label = str(spec["label"])
            line_color = str(spec["color"])
            width = float(spec.get("width", 1.5))
            opacity = float(spec.get("opacity", 0.85))
            dash = spec.get("dash", [5, 4])
            dy = int(spec.get("dy", -4))
            ref_line_df = pd.DataFrame({"Date": [d0, d1], "y": [level, level], "label": [label, label]})
            ref_lbl_df = pd.DataFrame({"x_end": [d1], "y": [level], "label": [label]})
            layers.append(
                alt.Chart(ref_line_df)
                .mark_line(color=line_color, strokeDash=dash, strokeWidth=width, opacity=opacity, clip=True)
                .encode(
                    x=alt.X("Date:T", scale=shared_x_scale),
                    y=alt.Y("y:Q", scale=shared_y_scale),
                    tooltip=[alt.Tooltip("label:N", title="기준선"), alt.Tooltip("y:Q", title="수치", format=",.2f")],
                )
            )
            if y_dom_low <= level <= y_dom_high:
                layers.append(
                    alt.Chart(ref_lbl_df)
                    .mark_text(align="left", dx=6, dy=dy, color=line_color, fontSize=11, fontWeight="bold", clip=True)
                    .encode(
                        x=alt.X("x_end:T", scale=shared_x_scale),
                        y=alt.Y("y:Q", scale=shared_y_scale),
                        text="label:N",
                    )
                )

    if trend_caption:
        st.caption(trend_caption)

    chart = alt.layer(*layers).resolve_scale(x="shared", y="shared").properties(height=460)
    st.altair_chart(chart, width="stretch", key=chart_key)


# -----------------------------------------------------------------------------
# 섹터별 워치리스트 (3거래일 스파크라인 · 토스 스타일 다크모드 리스트)
# -----------------------------------------------------------------------------
def _extract_close_series(raw: object, ticker: str, tz_name: str) -> pd.Series:
    """yf.download 결과(MultiIndex/단일 DataFrame)에서 해당 티커의 Close 시계열을 거래소 현지 시각으로 추출합니다."""
    if raw is None or not isinstance(raw, pd.DataFrame) or raw.empty:
        return pd.Series(dtype=float)
    try:
        if isinstance(raw.columns, pd.MultiIndex):
            lvl0 = raw.columns.get_level_values(0)
            lvl1 = raw.columns.get_level_values(-1)
            if ticker in lvl0:
                sub = raw[ticker]
            elif ticker in lvl1:
                sub = raw.xs(ticker, axis=1, level=-1)
            else:
                return pd.Series(dtype=float)
        else:
            sub = raw
        if "Close" not in sub.columns:
            return pd.Series(dtype=float)
        close = pd.to_numeric(sub["Close"], errors="coerce").dropna().astype(float)
        if close.empty:
            return pd.Series(dtype=float)
        idx = pd.DatetimeIndex(close.index)
        if idx.tz is not None:
            idx = idx.tz_convert(tz_name).tz_localize(None)
        close = pd.Series(close.values, index=idx).sort_index()
        return close[~close.index.duplicated(keep="last")]
    except Exception:  # noqa: BLE001
        return pd.Series(dtype=float)


@st.cache_data(ttl=300, show_spinner=False)
def load_sector_watchlist_data() -> tuple[dict[str, dict], str]:
    """섹터별 워치리스트 전 종목의 최근 3거래일 시간봉 스파크라인 및 1일·3일 등락률을 일괄 조회합니다."""
    us_tickers: list[str] = []
    kr_tickers: list[str] = []
    for _, items in SECTOR_WATCHLIST:
        for _, sym, mkt in items:
            if mkt == "KR":
                kr_tickers.append(sym)
            else:
                us_tickers.append(sym)

    quotes: dict[str, dict] = {}
    groups = [
        (us_tickers, "America/New_York"),
        (kr_tickers, "Asia/Seoul"),
    ]

    for syms, tz_name in groups:
        if not syms:
            continue
        try:
            raw_1h = yf.download(
                tickers=syms,
                period="5d",
                interval="1h",
                auto_adjust=False,
                progress=False,
                group_by="ticker",
                threads=True,
            )
        except Exception:  # noqa: BLE001
            raw_1h = pd.DataFrame()
        try:
            raw_1d = yf.download(
                tickers=syms,
                period="10d",
                interval="1d",
                auto_adjust=False,
                progress=False,
                group_by="ticker",
                threads=True,
            )
        except Exception:  # noqa: BLE001
            raw_1d = pd.DataFrame()

        for sym in syms:
            s_1h = _extract_close_series(raw_1h, sym, tz_name)
            s_1d = _extract_close_series(raw_1d, sym, tz_name)

            if s_1h.empty and s_1d.empty:
                quotes[sym] = {
                    "price": None,
                    "pct_1d": None,
                    "pct_3d": None,
                    "prev_1d": None,
                    "base_3d": None,
                    "spark_values": [],
                    "daily_closes": [],
                    "as_of": "-",
                    "source": "yfinance",
                    "error": "데이터 없음",
                }
                continue

            # 스파크라인: 최근 3거래일 1시간봉 (없으면 최근 4일 일봉 종가 폴백)
            if not s_1h.empty:
                h_days = s_1h.index.normalize()
                uniq_days = pd.Index(h_days).unique().sort_values()
                last3_days = uniq_days[-3:]
                spark_s = s_1h[h_days.isin(last3_days)]
                spark_values = [float(v) for v in spark_s.values]
                last_h_date = pd.Timestamp(s_1h.index[-1]).normalize()
            else:
                spark_values = [float(v) for v in s_1d.tail(4).values]
                last_h_date = None

            # 최신가 결정 (시간봉 날짜가 일봉 날짜 이상이면 최신 시간봉 가격 사용)
            if not s_1d.empty:
                last_d_date = pd.Timestamp(s_1d.index[-1]).normalize()
                if not s_1h.empty and last_h_date is not None and last_h_date >= last_d_date:
                    latest_price = float(s_1h.iloc[-1])
                    as_of = last_h_date.strftime("%Y-%m-%d")
                else:
                    latest_price = float(s_1d.iloc[-1])
                    as_of = last_d_date.strftime("%Y-%m-%d")

                # 1일 등락률
                if not s_1h.empty and last_h_date is not None and last_h_date > last_d_date:
                    prev_1d = float(s_1d.iloc[-1])
                elif len(s_1d) >= 2:
                    prev_1d = float(s_1d.iloc[-2])
                else:
                    prev_1d = float(s_1d.iloc[0])

                # 3거래일 누적 등락률
                if not s_1h.empty and last_h_date is not None and last_h_date > last_d_date:
                    base_3d = float(s_1d.iloc[-3]) if len(s_1d) >= 3 else float(s_1d.iloc[0])
                elif len(s_1d) >= 4:
                    base_3d = float(s_1d.iloc[-4])
                else:
                    base_3d = float(s_1d.iloc[0])
            else:
                latest_price = float(s_1h.iloc[-1])
                as_of = pd.Timestamp(s_1h.index[-1]).strftime("%Y-%m-%d")
                prev_1d = float(spark_values[0]) if spark_values else latest_price
                base_3d = float(spark_values[0]) if spark_values else latest_price

            pct_1d = ((latest_price - prev_1d) / prev_1d * 100.0) if prev_1d else 0.0
            pct_3d = ((latest_price - base_3d) / base_3d * 100.0) if base_3d else 0.0

            daily_closes = (
                [(pd.Timestamp(d).strftime("%Y-%m-%d"), float(v)) for d, v in s_1d.tail(6).items()]
                if not s_1d.empty
                else []
            )
            quotes[sym] = {
                "price": latest_price,
                "pct_1d": pct_1d,
                "pct_3d": pct_3d,
                "prev_1d": prev_1d,
                "base_3d": base_3d,
                "spark_values": spark_values,
                "daily_closes": daily_closes,
                "as_of": as_of,
                "source": "yfinance",
                "error": None,
            }

    fetched_kst = datetime.now(KST).strftime("%Y-%m-%d %H:%M:%S KST")
    return quotes, fetched_kst


def _to_toss_symbol(yf_sym: str, market: str) -> str:
    """yfinance 티커를 토스증권 Open API 심볼 형식으로 변환합니다."""
    if market == "KR":
        return yf_sym.replace(".KS", "").replace(".KQ", "").strip()
    return yf_sym.replace("-", ".").strip().upper()


@st.cache_data(ttl=30, show_spinner=False)
def _fetch_toss_watchlist_quotes() -> dict:
    """토스증권 Open API로 워치리스트 전 종목(미국·국내 전체) 실시간 현재가를 20개씩 묶어 조회합니다."""
    client_id, client_secret = _load_toss_credentials()
    if not client_id or not client_secret:
        return {
            "status": "unconfigured",
            "status_message": ".env 미설정 → yfinance 대체",
            "quotes": {},
            "latest_data_kst": None,
        }

    toss_syms: list[str] = []
    reverse_map: dict[str, str] = {}
    for _, items in SECTOR_WATCHLIST:
        for _, yf_sym, mkt in items:
            tsym = _to_toss_symbol(yf_sym, mkt)
            key_u = tsym.upper()
            if key_u not in reverse_map:
                reverse_map[key_u] = yf_sym
                toss_syms.append(tsym)

    quotes: dict[str, dict] = {}
    timestamps: list[datetime] = []
    batch_size = 20
    last_err: Optional[str] = None

    for i in range(0, len(toss_syms), batch_size):
        chunk = toss_syms[i : i + batch_size]
        try:
            payload = _toss_get_json(
                "/api/v1/prices",
                {"symbols": ",".join(chunk)},
                client_id,
                client_secret,
            )
            for row in payload.get("result", []) or []:
                rsym = str(row.get("symbol", "")).upper()
                raw_price = row.get("lastPrice")
                yf_key = reverse_map.get(rsym)
                if not yf_key or raw_price is None:
                    continue
                ts_kst = _parse_iso_to_kst(row.get("timestamp"))
                if ts_kst is not None:
                    timestamps.append(ts_kst)
                quotes[yf_key] = {
                    "price": float(raw_price),
                    "timestamp_kst": ts_kst,
                    "currency": str(row.get("currency", "USD")),
                }
        except PermissionError as exc:
            return {
                "status": "error",
                "status_message": f"토스 연동 오류 → yfinance 대체 ({exc})",
                "quotes": {},
                "latest_data_kst": None,
            }
        except Exception as exc:  # noqa: BLE001
            last_err = str(exc)
            if not quotes and i == 0:
                return {
                    "status": "error",
                    "status_message": f"토스 연동 오류 → yfinance 대체 ({exc})",
                    "quotes": {},
                    "latest_data_kst": None,
                }
            continue

    if not quotes:
        return {
            "status": "error",
            "status_message": f"토스 시세 응답 없음 → yfinance 대체{f' ({last_err})' if last_err else ''}",
            "quotes": {},
            "latest_data_kst": None,
        }

    return {
        "status": "connected",
        "status_message": f"토스 실시간 {len(quotes)}/{len(toss_syms)}종목 연동" + (" (일부 배치 오류)" if last_err else ""),
        "quotes": quotes,
        "latest_data_kst": max(timestamps) if timestamps else None,
    }


def _apply_toss_watchlist_overlay(base_quotes: dict[str, dict], toss_bundle: dict) -> dict[str, dict]:
    """캐시된 yfinance 기본 시계열을 변경하지 않고 토스 실시간 현재가를 덮어쓴 새 딕셔너리를 반환합니다."""
    toss_map = toss_bundle.get("quotes") or {}
    out: dict[str, dict] = {}
    for _, items in SECTOR_WATCHLIST:
        for _, sym, mkt in items:
            q = dict(base_quotes.get(sym, {}))
            spark = list(q.get("spark_values", []))
            tq = toss_map.get(sym)
            if tq is not None and tq.get("price") is not None:
                live_price = float(tq["price"])
                live_ts_kst = tq.get("timestamp_kst")
                if mkt == "KR":
                    live_trade_date = (live_ts_kst or datetime.now(KST)).strftime("%Y-%m-%d")
                else:
                    live_trade_date = _to_us_trading_date(live_ts_kst).strftime("%Y-%m-%d")

                daily_closes = q.get("daily_closes") or []
                if daily_closes:
                    last_d_date = daily_closes[-1][0]
                    if live_trade_date > last_d_date:
                        prev_1d = float(daily_closes[-1][1])
                        base_3d = float(daily_closes[-3][1]) if len(daily_closes) >= 3 else float(daily_closes[0][1])
                        spark.append(live_price)
                    else:
                        prev_1d = float(daily_closes[-2][1]) if len(daily_closes) >= 2 else float(daily_closes[0][1])
                        base_3d = float(daily_closes[-4][1]) if len(daily_closes) >= 4 else float(daily_closes[0][1])
                        if len(spark) >= 2:
                            spark[-1] = live_price
                        elif len(spark) == 1:
                            spark.append(live_price)
                        else:
                            spark = [live_price]
                    q["pct_1d"] = ((live_price - prev_1d) / prev_1d * 100.0) if prev_1d else 0.0
                    q["pct_3d"] = ((live_price - base_3d) / base_3d * 100.0) if base_3d else 0.0
                    q["prev_1d"] = prev_1d
                    q["base_3d"] = base_3d
                else:
                    if len(spark) >= 2:
                        spark[-1] = live_price
                    elif len(spark) == 1:
                        spark.append(live_price)
                    else:
                        spark = [live_price]

                q["price"] = live_price
                q["spark_values"] = spark
                q["as_of"] = live_trade_date
                q["source"] = "toss"
                q["error"] = None
            out[sym] = q
    return out


def _build_sparkline_svg(
    values: list[float],
    color: str,
    grad_id: str,
    width: int = 78,
    height: int = 32,
    ref_value: Optional[float] = None,
) -> str:
    """최근 3거래일 가격 시계열을 그라데이션 영역 포함 초경량 인라인 SVG 스파크라인으로 생성합니다."""
    clean = [float(v) for v in values if v is not None and np.isfinite(v)]
    if len(clean) < 2:
        return '<div class="wl-spark-empty">-</div>'

    ref_clean = float(ref_value) if (ref_value is not None and np.isfinite(ref_value)) else None
    safe_id = re.sub(r"[^A-Za-z0-9]", "_", grad_id)
    pad_x, pad_y = 2.5, 4.0
    plot_w = width - pad_x * 2 - 2.0  # 우측 끝 점 여백
    plot_h = height - pad_y * 2

    vmin = min(clean)
    vmax = max(clean)
    if ref_clean is not None:
        vmin = min(vmin, ref_clean)
        vmax = max(vmax, ref_clean)
    span = vmax - vmin
    n = len(clean)

    def _xy(i: int, val: float) -> tuple[float, float]:
        x = pad_x + (i / (n - 1)) * plot_w
        if span <= 1e-12:
            y = pad_y + plot_h / 2.0
        else:
            y = pad_y + (1.0 - (val - vmin) / span) * plot_h
        return x, y

    pts = [_xy(i, v) for i, v in enumerate(clean)]
    line_pts = " ".join(f"{x:.1f},{y:.1f}" for x, y in pts)
    area_pts = (
        f"{pts[0][0]:.1f},{height - 1.5:.1f} "
        + line_pts
        + f" {pts[-1][0]:.1f},{height - 1.5:.1f}"
    )
    base_y = _xy(0, ref_clean)[1] if ref_clean is not None else pts[0][1]
    end_x, end_y = pts[-1]

    return (
        f'<svg width="{width}" height="{height}" viewBox="0 0 {width} {height}" '
        f'xmlns="http://www.w3.org/2000/svg" aria-hidden="true">'
        f'<defs><linearGradient id="sg_{safe_id}" x1="0" y1="0" x2="0" y2="1">'
        f'<stop offset="0%" stop-color="{color}" stop-opacity="0.32"/>'
        f'<stop offset="100%" stop-color="{color}" stop-opacity="0.0"/>'
        f'</linearGradient></defs>'
        f'<line x1="{pad_x:.1f}" y1="{base_y:.1f}" x2="{end_x:.1f}" y2="{base_y:.1f}" '
        f'stroke="rgba(148,163,184,0.28)" stroke-width="0.9" stroke-dasharray="2,2"/>'
        f'<polygon points="{area_pts}" fill="url(#sg_{safe_id})"/>'
        f'<polyline points="{line_pts}" fill="none" stroke="{color}" '
        f'stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/>'
        f'<circle cx="{end_x:.1f}" cy="{end_y:.1f}" r="2.1" fill="{color}"/>'
        f'</svg>'
    )


def render_sector_watchlist_tab(use_live_toss: bool = True) -> None:
    """섹터별 스파크라인 워치리스트 탭을 렌더링합니다."""
    total_cnt = sum(len(items) for _, items in SECTOR_WATCHLIST)

    sector_names = ["전체"] + [name for name, _ in SECTOR_WATCHLIST]
    selected_sector = (
        st.pills(
            "섹터 필터",
            options=sector_names,
            default="전체",
            selection_mode="single",
            label_visibility="collapsed",
            key="wl_sector_filter",
        )
        or "전체"
    )

    cur_cols = st.session_state.get("wl_cols_choice") or "2열 보기"
    cur_basis = st.session_state.get("wl_basis_choice") or "1일 등락 기준"
    cur_sort = st.session_state.get("wl_sort_choice") or "기본 순서"
    cur_color = st.session_state.get("wl_color_scheme") or "🇰🇷 상승 빨강 · 하락 파랑"
    cur_search = str(st.session_state.get("wl_search_q") or "").strip()
    cur_basis_short = "3거래일" if str(cur_basis).startswith("3거래일") else "1일"
    cur_color_short = "🇰🇷" if str(cur_color).startswith("🇰🇷") else "🇺🇸"
    search_tag = f" · 검색 '{cur_search}'" if cur_search else ""
    exp_label = f"⚙️ 보기 · 정렬 · 검색 옵션 ({cur_cols} · {cur_basis_short} · {cur_sort} · {cur_color_short}{search_tag})"

    with st.expander(exp_label, expanded=False):
        c_scheme, c_basis = st.columns([1.4, 1.2])
        with c_scheme:
            color_scheme = st.radio(
                "색상 기준",
                options=["🇰🇷 상승 빨강 · 하락 파랑", "🇺🇸 상승 초록 · 하락 빨강"],
                index=0,
                horizontal=True,
                key="wl_color_scheme",
            )
        with c_basis:
            basis_choice = st.radio(
                "표시 · 라인 색상 기준",
                options=["1일 등락 기준", "3거래일 누적"],
                index=0,
                horizontal=True,
                key="wl_basis_choice",
                help="스파크라인 곡선은 항상 최근 3거래일 시간봉 흐름을 그리며, 곡선 색상·대표 등락률·회색 점선 기준선이 선택한 기준(전일 종가 / 3거래일 기준가)에 맞춰 동기화됩니다.",
            )
        c_sort, c_cols = st.columns([1.15, 1.15])
        with c_sort:
            sort_choice = (
                st.segmented_control(
                    "섹터 내 정렬",
                    options=["기본 순서", "상승률 순", "하락률 순"],
                    default="기본 순서",
                    selection_mode="single",
                    key="wl_sort_choice",
                )
                or "기본 순서"
            )
        with c_cols:
            cols_choice = (
                st.segmented_control(
                    "카드 배치",
                    options=["2열 보기", "3열 보기", "1열 보기"],
                    default="2열 보기",
                    selection_mode="single",
                    key="wl_cols_choice",
                )
                or "2열 보기"
            )
        search_q = st.text_input(
            "종목명 / 티커 검색",
            value="",
            placeholder="예: 엔비디아, NVDA, 삼성, 005930",
            key="wl_search_q",
        ).strip().lower()

    spinner_msg = (
        f"섹터별 {total_cnt}종목의 토스 실시간 시세 및 최근 3거래일 흐름을 불러오는 중입니다..."
        if use_live_toss
        else f"섹터별 {total_cnt}종목의 yfinance 최근 3거래일 시세 데이터를 불러오는 중입니다..."
    )
    with st.spinner(spinner_msg):
        base_quotes, fetched_kst = load_sector_watchlist_data()
        toss_bundle: Optional[dict] = None
        if use_live_toss:
            toss_bundle = _fetch_toss_watchlist_quotes()
            quotes = (
                _apply_toss_watchlist_overlay(base_quotes, toss_bundle)
                if toss_bundle.get("quotes")
                else base_quotes
            )
        else:
            quotes = base_quotes

    if color_scheme.startswith("🇰🇷"):
        up_color, down_color, flat_color = "#F04452", "#3182F6", "#94A3B8"
        up_bg, down_bg = "rgba(240, 68, 82, 0.16)", "rgba(49, 130, 246, 0.16)"
    else:
        up_color, down_color, flat_color = "#22C55E", "#EF4444", "#94A3B8"
        up_bg, down_bg = "rgba(34, 197, 94, 0.16)", "rgba(239, 68, 68, 0.16)"

    use_3d_primary = basis_choice.startswith("3거래일")
    primary_key = "pct_3d" if use_3d_primary else "pct_1d"
    sub_key = "pct_1d" if use_3d_primary else "pct_3d"
    sub_prefix = "1일" if use_3d_primary else "3일"
    grid_cols = {"1열 보기": 1, "2열 보기": 2, "3열 보기": 3}.get(cols_choice, 2)

    def _pick_color(val: Optional[float]) -> str:
        if val is None or abs(val) < 0.005:
            return flat_color
        return up_color if val > 0 else down_color

    def _fmt_price(val: Optional[float], mkt: str) -> str:
        if val is None:
            return "-"
        return f"{val:,.0f}원" if mkt == "KR" else f"${val:,.2f}"

    def _fmt_pct(val: Optional[float]) -> str:
        if val is None:
            return "-"
        if abs(val) < 0.005:
            return "0.00%"
        return f"{val:+.2f}%"

    # 필터링 및 요약 통계 계산
    filtered_sectors: list[tuple[str, list[tuple[str, str, str]]]] = []
    loaded_cnt = up_cnt = down_cnt = flat_cnt = 0
    for sec_name, items in SECTOR_WATCHLIST:
        if selected_sector != "전체" and sec_name != selected_sector:
            continue
        matched = [
            it for it in items
            if not search_q or (search_q in it[0].lower() or search_q in it[1].lower())
        ]
        if not matched:
            continue
        if sort_choice == "상승률 순":
            matched = sorted(
                matched,
                key=lambda x: quotes.get(x[1], {}).get(primary_key) if quotes.get(x[1], {}).get(primary_key) is not None else -9999.0,
                reverse=True,
            )
        elif sort_choice == "하락률 순":
            matched = sorted(
                matched,
                key=lambda x: quotes.get(x[1], {}).get(primary_key) if quotes.get(x[1], {}).get(primary_key) is not None else 9999.0,
            )
        filtered_sectors.append((sec_name, matched))
        for _, sym, _ in matched:
            q = quotes.get(sym, {})
            pv = q.get(primary_key)
            if pv is None:
                continue
            loaded_cnt += 1
            if abs(pv) < 0.005:
                flat_cnt += 1
            elif pv > 0:
                up_cnt += 1
            else:
                down_cnt += 1

    # 상단 요약 바
    basis_note = "라인: 최근 3거래일 흐름 · 색상/대표%/점선: 3거래일 기준가" if use_3d_primary else "라인: 최근 3거래일 흐름 · 색상/대표%/점선: 전일 종가(1일)"
    if use_live_toss and toss_bundle is not None:
        if toss_bundle.get("status") == "connected":
            t_cnt = len(toss_bundle.get("quotes") or {})
            t_ts = _format_kst_short(toss_bundle.get("latest_data_kst"))
            src_pill = (
                f'<span class="wl-summary-pill" style="background:rgba(56,189,248,0.16); color:#38BDF8;">'
                f'⚡ 토스 실시간 {t_cnt}/{total_cnt} · {t_ts} (30초 캐시)</span>'
            )
        else:
            warn_msg = html.escape(str(toss_bundle.get("status_message", "토스 연동 오류 → yfinance 대체")))
            src_pill = (
                f'<span class="wl-summary-pill" style="background:rgba(250,204,21,0.16); color:#FACC15;">'
                f'⚠️ {warn_msg}</span>'
            )
    else:
        src_pill = (
            f'<span class="wl-summary-pill" style="background:rgba(148,163,184,0.14); color:#CBD5E1;">'
            f'📊 yfinance 기준 · 조회 {fetched_kst} (5분 캐시)</span>'
        )
    summary_html = (
        '<div class="wl-summary-bar">'
        f'<strong>📊 워치리스트 요약 ({loaded_cnt}종목)</strong>'
        f'<span class="wl-summary-pill" style="background:{up_bg}; color:{up_color};">▲ 상승 {up_cnt}</span>'
        f'<span class="wl-summary-pill" style="background:{down_bg}; color:{down_color};">▼ 하락 {down_cnt}</span>'
        f'<span class="wl-summary-pill" style="background:rgba(148,163,184,0.14); color:{flat_color};">— 보합 {flat_cnt}</span>'
        f'{src_pill}'
        f'<span style="margin-left:auto; font-size:0.75rem; color:#94A3B8;">{basis_note}</span>'
        '</div>'
    )
    st.markdown(summary_html.replace("$", "&#36;"), unsafe_allow_html=True)

    if not filtered_sectors:
        st.info("검색 조건에 맞는 종목이 없습니다.")
        return

    # 섹터 카드 HTML 조립 (최단 열 우선 Masonry 배치 · 들여쓰기 0칸 · 달러 기호 &#36; 이스케이프)
    eff_cols = min(grid_cols, len(filtered_sectors))
    col_buckets: list[list[str]] = [[] for _ in range(eff_cols)]
    col_heights: list[float] = [0.0] * eff_cols
    for sec_name, items in filtered_sectors:
        vals = [quotes.get(sym, {}).get(primary_key) for _, sym, _ in items]
        valid_vals = [float(v) for v in vals if v is not None]
        if valid_vals:
            avg_v = sum(valid_vals) / len(valid_vals)
            avg_col = _pick_color(avg_v)
            avg_bg = up_bg if avg_v > 0.005 else (down_bg if avg_v < -0.005 else "rgba(148,163,184,0.12)")
            avg_pill = f'<span class="wl-sector-avg" style="color:{avg_col}; background:{avg_bg};">평균 {avg_v:+.2f}%</span>'
        else:
            avg_pill = '<span class="wl-sector-avg" style="color:#94A3B8;">평균 -</span>'

        rows_html: list[str] = []
        for disp_name, sym, mkt in items:
            q = quotes.get(sym, {})
            price_val = q.get("price")
            p_val = q.get(primary_key)
            s_val = q.get(sub_key)
            spark_vals = q.get("spark_values", [])
            line_col = _pick_color(p_val)
            ref_val = q.get("base_3d") if use_3d_primary else q.get("prev_1d")
            svg_html = (
                _build_sparkline_svg(spark_vals, line_col, grad_id=sym, ref_value=ref_val)
                if spark_vals
                else '<div class="wl-spark-empty">-</div>'
            )

            mkt_cls = "wl-mkt-kr" if mkt == "KR" else "wl-mkt-us"
            mkt_lbl = "KR" if mkt == "KR" else "US"
            disp_ticker = sym.replace(".KS", "").replace(".KQ", "") if mkt == "KR" else sym
            safe_name = html.escape(disp_name)
            safe_ticker = html.escape(disp_ticker)

            if q.get("error"):
                sub_html = f'<div class="wl-pct-sub">{html.escape(str(q["error"]))}</div>'
            else:
                sub_html = f'<div class="wl-pct-sub">{sub_prefix} {_fmt_pct(s_val)}</div>'

            live_mark = '<span style="color:#38BDF8; font-weight:700;" title="토스 Open API 실시간 시세">⚡</span>' if q.get("source") == "toss" else ""
            rows_html.append(
                '<div class="wl-row">'
                f'<div class="wl-spark">{svg_html}</div>'
                '<div class="wl-info">'
                f'<div class="wl-name">{safe_name}</div>'
                f'<div class="wl-meta"><span class="wl-mkt-tag {mkt_cls}">{mkt_lbl}</span><span>{safe_ticker}</span>{live_mark}</div>'
                '</div>'
                '<div class="wl-price-col">'
                f'<div class="wl-price">{_fmt_price(price_val, mkt)}</div>'
                f'<div class="wl-pct" style="color:{line_col};">{_fmt_pct(p_val)}</div>'
                f'{sub_html}'
                '</div>'
                '</div>'
            )

        card_html = (
            '<div class="wl-sector-card">'
            '<div class="wl-sector-hdr">'
            f'<div><span class="wl-sector-title">{html.escape(sec_name)}</span>'
            f'<span class="wl-sector-count">{len(items)}</span></div>'
            f'{avg_pill}'
            '</div>'
            + "".join(rows_html)
            + '</div>'
        )
        best_col = min(range(eff_cols), key=lambda c: col_heights[c])
        col_buckets[best_col].append(card_html)
        col_heights[best_col] += len(items) + 1.6

    cols_html = [f'<div class="wl-col">' + "".join(bucket) + '</div>' for bucket in col_buckets]
    grid_html = f'<div class="wl-grid wl-cols-{eff_cols}">' + "".join(cols_html) + '</div>'
    st.markdown(grid_html.replace("$", "&#36;"), unsafe_allow_html=True)


# -----------------------------------------------------------------------------
# 📸 AI 브리핑 요약 (핵심 10개 신호 + 13개 섹터 평균 + 급등락 Top 3)
# -----------------------------------------------------------------------------
def _compute_watchlist_snapshot(quotes: dict[str, dict], sort_by_change: bool = True) -> dict:
    """워치리스트 전체에서 섹터별 평균 등락률(1일·3일)과 당일 급등·급락 Top 3를 계산합니다."""
    loaded_cnt = up_cnt = down_cnt = flat_cnt = 0
    sectors: list[dict] = []
    movers_pool: list[dict] = []

    for sec_name, items in SECTOR_WATCHLIST:
        vals_1d: list[float] = []
        vals_3d: list[float] = []
        for disp_name, sym, mkt in items:
            q = quotes.get(sym, {})
            p1 = q.get("pct_1d")
            p3 = q.get("pct_3d")
            if p1 is not None:
                p1f = float(p1)
                vals_1d.append(p1f)
                loaded_cnt += 1
                if abs(p1f) < 0.005:
                    flat_cnt += 1
                elif p1f > 0:
                    up_cnt += 1
                else:
                    down_cnt += 1
                disp_ticker = sym.replace(".KS", "").replace(".KQ", "") if mkt == "KR" else sym
                movers_pool.append(
                    {
                        "name": disp_name,
                        "sym": sym,
                        "disp_ticker": disp_ticker,
                        "mkt": mkt,
                        "sector": sec_name,
                        "price": q.get("price"),
                        "pct_1d": p1f,
                        "pct_3d": float(p3) if p3 is not None else None,
                        "source": q.get("source", "yfinance"),
                    }
                )
            if p3 is not None:
                vals_3d.append(float(p3))

        sectors.append(
            {
                "name": sec_name,
                "count": len(items),
                "avg_1d": (sum(vals_1d) / len(vals_1d)) if vals_1d else None,
                "avg_3d": (sum(vals_3d) / len(vals_3d)) if vals_3d else None,
            }
        )

    if sort_by_change:
        sectors.sort(
            key=lambda s: (0, -float(s["avg_1d"])) if s["avg_1d"] is not None else (1, 0.0)
        )

    gainers_sorted = sorted(movers_pool, key=lambda x: x["pct_1d"], reverse=True)
    top_gainers = gainers_sorted[:3]
    gainer_syms = {m["sym"] for m in top_gainers}
    losers_sorted = [m for m in sorted(movers_pool, key=lambda x: x["pct_1d"]) if m["sym"] not in gainer_syms]
    top_losers = losers_sorted[:3]

    return {
        "loaded_cnt": loaded_cnt,
        "up_cnt": up_cnt,
        "down_cnt": down_cnt,
        "flat_cnt": flat_cnt,
        "sectors": sectors,
        "top_gainers": top_gainers,
        "top_losers": top_losers,
    }


def _snap_ox(flag: bool) -> str:
    return '<span style="color:#4ADE80;font-weight:700;">O</span>' if flag else '<span style="color:#F87171;font-weight:700;">X</span>'


def _snap_fmt_pct(val: Optional[float]) -> str:
    if val is None:
        return "-"
    if abs(val) < 0.005:
        return "0.00%"
    return f"{val:+.2f}%"


def _snap_fmt_px(val: Optional[float], mkt: str) -> str:
    if val is None:
        return "-"
    return f"{val:,.0f}원" if mkt == "KR" else f"${val:,.2f}"


def _snap_card(
    title: str,
    accent: str,
    badge: str,
    value_str: str,
    delta_str: str,
    delta_color: str,
    meta_html: str,
) -> str:
    return (
        f'<div class="snap-card" style="--sc-accent:{accent};">'
        '<div class="snap-card-top">'
        f'<span class="snap-card-title">{html.escape(title)}</span>'
        f'<span class="snap-card-badge">{html.escape(badge)}</span>'
        '</div>'
        f'<div class="snap-val">{html.escape(value_str)}</div>'
        f'<div class="snap-delta" style="color:{delta_color};">{html.escape(delta_str)}</div>'
        f'<div class="snap-meta">{meta_html}</div>'
        '</div>'
    )


def _snap_eng_chip(label: str, passed: bool) -> str:
    if passed:
        return f'<span class="snap-eng-chip" style="background:rgba(74,222,128,0.16);color:#4ADE80;border-color:rgba(74,222,128,0.35);">{html.escape(label)} ✔</span>'
    return f'<span class="snap-eng-chip" style="background:rgba(100,116,139,0.14);color:#94A3B8;border-color:rgba(100,116,139,0.28);">{html.escape(label)} ✘</span>'


def _build_ai_brief_html(
    wf: dict,
    wl_snap: dict,
    wl_meta: dict,
    price_cfg: dict[str, float],
    kr_colors: bool = True,
) -> str:
    """한 화면 캡처용 AI 브리핑 요약 HTML을 생성합니다 (0-indent, $ -> &#36; 이스케이프)."""
    if kr_colors:
        up_color, down_color, flat_color = "#F04452", "#3182F6", "#94A3B8"
    else:
        up_color, down_color, flat_color = "#22C55E", "#EF4444", "#94A3B8"

    def _pick_col(val: Optional[float]) -> str:
        if val is None or abs(val) < 0.005:
            return flat_color
        return up_color if val > 0 else down_color

    def _sig_accent(item: Optional[IndicatorResult]) -> str:
        sig = item.signal if item is not None else "error"
        return SIGNAL_STYLES.get(sig, SIGNAL_STYLES["error"])["accent"]

    def _sig_emoji(item: Optional[IndicatorResult]) -> str:
        sig = item.signal if item is not None else "error"
        return SIGNAL_STYLES.get(sig, SIGNAL_STYLES["error"])["emoji"]

    def _sig_badge(item: Optional[IndicatorResult]) -> str:
        if item is None:
            return "⚪ 없음"
        return f'{_sig_emoji(item)} {item.status_text}'

    imap: dict[str, IndicatorResult] = wf.get("indicator_map") or {}
    refs: dict[str, dict] = wf.get("reference_quotes") or {}
    indicators: list[IndicatorResult] = wf.get("indicators") or []
    sync_meta: DataSyncMeta = wf["sync_meta"]
    session_state: dict = wf["session_state"]
    top: dict = wf["top_action"]
    qqq_eval: dict = wf["qqq_eval"]
    soxx_eval: dict = wf["soxx_eval"]

    g_cnt = sum(1 for x in indicators if x.signal == "green")
    y_cnt = sum(1 for x in indicators if x.signal == "yellow")
    r_cnt = sum(1 for x in indicators if x.signal == "red")
    n_cnt = sum(1 for x in indicators if x.signal == "neutral")
    neutral_pill = (
        f'<span class="snap-pill" style="background:rgba(100,116,139,0.2);color:#CBD5E1;">⚪ {n_cnt}</span>'
        if n_cnt > 0
        else ""
    )

    hero_html = (
        f'<div class="snap-hero" style="--sh-accent:{top["accent"]};--sh-bg:{top["bg"]};">'
        '<div class="snap-hero-left">'
        f'<div class="snap-hero-title">{html.escape(top["verdict"])}</div>'
        f'<div class="snap-hero-sub">{html.escape(top["sub"])}</div>'
        '</div>'
        '<div class="snap-hero-right">'
        f'<span class="snap-pill" style="background:{session_state["bg"]};color:{session_state["accent"]};">{html.escape(session_state["badge_text"])}</span>'
        f'<span class="snap-pill" style="background:rgba(74,222,128,0.16);color:#4ADE80;">🟢 {g_cnt}</span>'
        f'<span class="snap-pill" style="background:rgba(250,204,21,0.18);color:#FACC15;">🟡 {y_cnt}</span>'
        f'<span class="snap-pill" style="background:rgba(248,113,113,0.16);color:#F87171;">🔴 {r_cnt}</span>'
        f'{neutral_pill}'
        f'<span class="snap-pill" style="background:rgba(30,41,59,0.85);color:#CBD5E1;">KST {html.escape(sync_meta.reset_kst)}</span>'
        '</div>'
        '</div>'
    )

    if wf.get("leverage_locked"):
        lev_chip = (
            f'<span class="snap-eng-chip" style="background:rgba(248,113,113,0.18);color:#F87171;border-color:rgba(248,113,113,0.38);">'
            f'🔒 레버리지 잠금 ({html.escape(str(wf.get("leverage_lock_reason") or "잠금"))})</span>'
        )
    else:
        lev_chip = (
            '<span class="snap-eng-chip" style="background:rgba(74,222,128,0.14);color:#4ADE80;border-color:rgba(74,222,128,0.32);">'
            '🔓 QLD/SOXL 조건부 허용</span>'
        )
    step0_chip = (
        '<span class="snap-eng-chip" style="background:rgba(74,222,128,0.14);color:#4ADE80;">STEP 0 통과</span>'
        if wf.get("step0_ok")
        else '<span class="snap-eng-chip" style="background:rgba(248,113,113,0.2);color:#F87171;">STEP 0 차단</span>'
    )

    engine_strip_html = (
        '<div class="snap-engine-strip">'
        f'{step0_chip}{lev_chip}'
        '<span style="color:#475569;">|</span>'
        '<span class="snap-eng-group"><b style="color:#E2E8F0;">QQQ</b>'
        f'{_snap_eng_chip("1차", bool(qqq_eval.get("step1_ok")))}'
        f'{_snap_eng_chip("2차A", bool(qqq_eval.get("track_a_ok")))}'
        f'{_snap_eng_chip("2차B", bool(qqq_eval.get("track_b_ok")))}'
        f'{_snap_eng_chip("3차", bool(qqq_eval.get("step3_ok")))}'
        f'<span style="color:{qqq_eval["stage_accent"]};font-weight:700;">({html.escape(qqq_eval["stage_label"])})</span></span>'
        '<span style="color:#475569;">|</span>'
        '<span class="snap-eng-group"><b style="color:#E2E8F0;">SOXX</b>'
        f'{_snap_eng_chip("1차", bool(soxx_eval.get("step1_ok")))}'
        f'{_snap_eng_chip("2차A", bool(soxx_eval.get("track_a_ok")))}'
        f'{_snap_eng_chip("2차B", bool(soxx_eval.get("track_b_ok")))}'
        f'{_snap_eng_chip("3차", bool(soxx_eval.get("step3_ok")))}'
        f'<span style="color:{soxx_eval["stage_accent"]};font-weight:700;">({html.escape(soxx_eval["stage_label"])})</span></span>'
        '</div>'
    )

    # ---- 핵심 10개 신호등 지표 카드 (5×2) ----
    tnx = imap.get("tnx")
    real10 = imap.get("real10y")
    t10y2y = imap.get("t10y2y")
    hyg = imap.get("hyg_ief")
    vix = imap.get("vix")
    qqq = imap.get("qqq")
    qqq_vol = imap.get("qqq_vol")
    soxx = imap.get("soxx")
    soxx_vol = imap.get("soxx_vol")
    soxx_qqq = imap.get("soxx_qqq")
    qqq_spy = imap.get("qqq_spy")
    rsp_spy = imap.get("rsp_spy")
    kbe = refs.get("kbe") or {}
    brent = refs.get("brent") or {}

    cards: list[str] = []

    # 1. US10Y 명목금리
    cards.append(
        _snap_card(
            "1. US10Y 명목금리",
            _sig_accent(tnx),
            _sig_badge(tnx),
            tnx.value_str if tnx else "-",
            tnx.delta_str if tnx else "-",
            tnx.delta_color if tnx else "#94A3B8",
            f'차단 기준: &lt;5.25%<br>기준일 {html.escape(tnx.as_of_date if tnx else "-")}',
        )
    )
    # 2. 10Y 실질금리
    cards.append(
        _snap_card(
            "2. 10Y 실질금리",
            _sig_accent(real10),
            _sig_badge(real10),
            real10.value_str if real10 else "-",
            real10.delta_str if real10 else "-",
            real10.delta_color if real10 else "#94A3B8",
            f'차단 기준: &lt;3.00%<br>기준일 {html.escape(real10.as_of_date if real10 else "-")}',
        )
    )
    # 3. 장단기 금리차 T10Y2Y
    cards.append(
        _snap_card(
            "3. 장단기차 T10Y2Y",
            _sig_accent(t10y2y),
            _sig_badge(t10y2y),
            t10y2y.value_str if t10y2y else "-",
            t10y2y.delta_str if t10y2y else "-",
            t10y2y.delta_color if t10y2y else "#94A3B8",
            f'잠금 기준: &lt;0%p 레버리지 금지<br>기준일 {html.escape(t10y2y.as_of_date if t10y2y else "-")}',
        )
    )
    # 4. 은행주 KBE
    if "price" in kbe:
        k_st = str(kbe.get("status", "neutral"))
        k_acc = SIGNAL_STYLES.get(k_st, SIGNAL_STYLES["neutral"])["accent"]
        k_em = SIGNAL_STYLES.get(k_st, SIGNAL_STYLES["neutral"])["emoji"]
        k_dd = kbe.get("dd_pct")
        k_dd_s = f"52주 고점대비 {float(k_dd):.1f}%" if k_dd is not None else "-"
        k_dd_col = "#F87171" if (k_dd is not None and float(k_dd) <= -20.0) else ("#FACC15" if (k_dd is not None and float(k_dd) <= -15.0) else "#4ADE80")
        k_ma_ox = _snap_ox(bool(kbe.get("above_20", False)))
        cards.append(
            _snap_card(
                "4. 은행주 KBE",
                k_acc,
                f'{k_em} {kbe.get("label", "-")}',
                f'${float(kbe["price"]):,.2f}',
                k_dd_s,
                k_dd_col,
                f'20일선 {k_ma_ox} · ≤-20% 잠금<br>기준일 {html.escape(str(kbe.get("as_of", "-")))}',
            )
        )
    else:
        cards.append(
            _snap_card("4. 은행주 KBE", "#94A3B8", "⚪ 오류", "-", "수신 실패", "#94A3B8", "20일선 - · ≤-20% 잠금")
        )
    # 5. 신용 HYG/IEF
    if hyg and hyg.latest_close is not None and hyg.ma20 is not None:
        h_gap = (hyg.latest_close - hyg.ma20) / hyg.ma20 * 100.0
        h_low = _snap_ox(bool(hyg.low_hold))
        h_meta = f'20일선 {hyg.ma20:.4f} ({h_gap:+.2f}%)<br>20일 저점지지 {h_low} · {html.escape(hyg.as_of_date)}'
    else:
        h_meta = f'20일선 -<br>기준일 {html.escape(hyg.as_of_date if hyg else "-")}'
    cards.append(
        _snap_card(
            "5. 신용 HYG/IEF",
            _sig_accent(hyg),
            _sig_badge(hyg),
            hyg.value_str if hyg else "-",
            hyg.delta_str if hyg else "-",
            hyg.delta_color if hyg else "#94A3B8",
            h_meta,
        )
    )
    # 6. VIX 변동성
    v_prev_txt = "-"
    if vix is not None and vix.df is not None and "Close" in vix.df.columns and len(vix.df) >= 2:
        v_prev_txt = f'{float(vix.df["Close"].iloc[-2]):.2f}'
    cards.append(
        _snap_card(
            "6. 변동성 VIX",
            _sig_accent(vix),
            _sig_badge(vix),
            vix.value_str if vix else "-",
            vix.delta_str if vix else "-",
            vix.delta_color if vix else "#94A3B8",
            f'기준: ≤24 / 24~26 / &gt;26<br>전일 {v_prev_txt} · {html.escape(vix.as_of_date if vix else "-")}',
        )
    )
    # 7. 브렌트유 BZ=F
    b_warn = float(price_cfg["brent_warn"])
    b_alert = float(price_cfg["brent_alert"])
    if "price" in brent:
        bp = float(brent["price"])
        if bp >= b_alert:
            b_acc, b_badge = "#F87171", "🔴 돌파 경보"
        elif bp >= b_warn:
            b_acc, b_badge = "#FACC15", "🟡 경계 도달"
        else:
            b_acc, b_badge = "#4ADE80", "🟢 안정"
        b_delta = f'{brent.get("sign", "")}{float(brent.get("diff", 0.0)):,.2f} ({brent.get("sign", "")}{float(brent.get("pct", 0.0)):.2f}%)'
        cards.append(
            _snap_card(
                "7. 브렌트유 BZ=F",
                b_acc,
                b_badge,
                f'${bp:,.2f}',
                b_delta,
                str(brent.get("delta_color", "#CBD5E1")),
                f'경계 {_fmt_price_compact(b_warn)} / 돌파 {_fmt_price_compact(b_alert)}<br>기준일 {html.escape(str(brent.get("as_of", "-")))}',
            )
        )
    else:
        cards.append(
            _snap_card(
                "7. 브렌트유 BZ=F",
                "#94A3B8",
                "⚪ 오류",
                "-",
                "수신 실패",
                "#94A3B8",
                f'경계 {_fmt_price_compact(b_warn)} / 돌파 {_fmt_price_compact(b_alert)}',
            )
        )
    # 8. QQQ 나스닥100 + 거래량 배수
    if qqq and qqq.latest_close is not None and qqq.ma20 is not None and qqq.ma50 is not None and qqq.ma200 is not None:
        q_ma_line = (
            f'20{_snap_ox(qqq.latest_close > qqq.ma20)} '
            f'50{_snap_ox(qqq.latest_close > qqq.ma50)} '
            f'200{_snap_ox(qqq.latest_close > qqq.ma200)} · '
            f'2일{_snap_ox(bool(qqq.above_20_2days))}'
        )
        q_vol_s = f'{qqq_vol.latest_close:.2f}x' if (qqq_vol and qqq_vol.latest_close is not None) else "-"
        q_vol_em = _sig_emoji(qqq_vol) if qqq_vol else "⚪"
        q_meta = f'{q_ma_line}<br>거래량 {q_vol_em} {q_vol_s} (기준 1.2x)'
    else:
        q_meta = '이평선 -<br>거래량 - (기준 1.2x)'
    cards.append(
        _snap_card(
            "8. QQQ 나스닥100",
            _sig_accent(qqq),
            _sig_badge(qqq),
            qqq.value_str if qqq else "-",
            qqq.delta_str if qqq else "-",
            qqq.delta_color if qqq else "#94A3B8",
            q_meta,
        )
    )
    # 9. SOXX 반도체 + 박스권 + 거래량 배수
    s_box_hi = float(price_cfg["soxx_box_high"])
    s_lo_b = float(price_cfg["soxx_track_b_low"])
    s_hi_b = float(price_cfg["soxx_track_b_high"])
    if soxx and soxx.latest_close is not None and soxx.ma20 is not None and soxx.ma50 is not None and soxx.ma200 is not None:
        s_ma_line = (
            f'20{_snap_ox(soxx.latest_close > soxx.ma20)} '
            f'50{_snap_ox(soxx.latest_close > soxx.ma50)} '
            f'200{_snap_ox(soxx.latest_close > soxx.ma200)}'
        )
        s_vol_s = f'{soxx_vol.latest_close:.2f}x' if (soxx_vol and soxx_vol.latest_close is not None) else "-"
        s_vol_em = _sig_emoji(soxx_vol) if soxx_vol else "⚪"
        s_meta = (
            f'{s_ma_line} · Vol {s_vol_em}{s_vol_s}<br>'
            f'상단{_fmt_price_compact(s_box_hi)} · 저점{_fmt_price_compact(s_lo_b)}~{_fmt_price_compact(s_hi_b)}'
        )
    else:
        s_meta = f'이평선 -<br>상단{_fmt_price_compact(s_box_hi)} · 저점{_fmt_price_compact(s_lo_b)}~{_fmt_price_compact(s_hi_b)}'
    cards.append(
        _snap_card(
            "9. SOXX 반도체",
            _sig_accent(soxx),
            _sig_badge(soxx),
            soxx.value_str if soxx else "-",
            soxx.delta_str if soxx else "-",
            soxx.delta_color if soxx else "#94A3B8",
            s_meta,
        )
    )
    # 10. 상대강도 SOXX/QQQ (+ QQQ/SPY, RSP/SPY)
    if soxx_qqq and soxx_qqq.latest_close is not None and soxx_qqq.ma20 is not None:
        sq_gap = (soxx_qqq.latest_close - soxx_qqq.ma20) / soxx_qqq.ma20 * 100.0
        sq_meta = (
            f'20일선 {soxx_qqq.ma20:.4f} ({sq_gap:+.2f}%)<br>'
            f'QQQ/SPY {_sig_emoji(qqq_spy)} · RSP/SPY {_sig_emoji(rsp_spy)}'
        )
    else:
        sq_meta = f'20일선 -<br>QQQ/SPY {_sig_emoji(qqq_spy)} · RSP/SPY {_sig_emoji(rsp_spy)}'
    cards.append(
        _snap_card(
            "10. 상대강도 SOXX/QQQ",
            _sig_accent(soxx_qqq),
            _sig_badge(soxx_qqq),
            soxx_qqq.value_str if soxx_qqq else "-",
            soxx_qqq.delta_str if soxx_qqq else "-",
            soxx_qqq.delta_color if soxx_qqq else "#94A3B8",
            sq_meta,
        )
    )

    signals_hdr = (
        '<div class="snap-sec-hdr">'
        '<span>🚦 신호등 핵심 10개 지표</span>'
        f'<span class="snap-sec-sub">토스: {html.escape(sync_meta.toss_data_kst)} · yf: {html.escape(sync_meta.yf_data_kst)}</span>'
        '</div>'
    )
    signals_grid = '<div class="snap-grid-5">' + "".join(cards) + '</div>'

    # ---- 워치리스트 요약 (13개 섹터 평균 + 급등·급락 Top 3) ----
    sector_rows: list[str] = []
    for sec in wl_snap.get("sectors", []):
        a1 = sec.get("avg_1d")
        a3 = sec.get("avg_3d")
        c1 = _pick_col(a1)
        sector_rows.append(
            '<div class="snap-sec-row">'
            f'<span class="snap-sec-name">{html.escape(sec["name"])} <span style="color:#64748B;font-weight:600;font-size:0.64rem;">{sec["count"]}</span></span>'
            '<span class="snap-sec-nums">'
            f'<span style="color:{c1};font-weight:800;">{_snap_fmt_pct(a1)}</span>'
            f'<span style="color:#64748B;font-size:0.63rem;">3일 {_snap_fmt_pct(a3)}</span>'
            '</span>'
            '</div>'
        )

    def _mover_rows_html(items: list[dict]) -> str:
        if not items:
            return '<div class="snap-meta">데이터 없음</div>'
        out: list[str] = []
        for m in items:
            col = _pick_col(m["pct_1d"])
            live_icon = "⚡" if m.get("source") == "toss" else ""
            out.append(
                '<div class="snap-mover-row">'
                '<div class="snap-mover-left">'
                f'<div class="snap-mover-name">{html.escape(m["name"])} {live_icon}</div>'
                f'<div class="snap-mover-sub">{html.escape(m["disp_ticker"])} · {html.escape(m["sector"])}</div>'
                '</div>'
                '<div class="snap-mover-right">'
                f'<div class="snap-mover-pct" style="color:{col};">{_snap_fmt_pct(m["pct_1d"])}</div>'
                f'<div class="snap-mover-px">{_snap_fmt_px(m.get("price"), m["mkt"])} · 3일 {_snap_fmt_pct(m.get("pct_3d"))}</div>'
                '</div>'
                '</div>'
            )
        return "".join(out)

    wl_src_label = html.escape(str(wl_meta.get("src_label", "yfinance")))
    wl_loaded = int(wl_snap.get("loaded_cnt", 0))
    wl_up = int(wl_snap.get("up_cnt", 0))
    wl_dn = int(wl_snap.get("down_cnt", 0))
    wl_fl = int(wl_snap.get("flat_cnt", 0))

    left_panel = (
        '<div class="snap-panel">'
        '<div class="snap-panel-hdr">'
        f'<span>📊 {len(SECTOR_WATCHLIST)}개 섹터 평균 등락률 (1일 · 3일)</span>'
        f'<span style="font-size:0.68rem;font-weight:700;">'
        f'<span style="color:{up_color};">▲{wl_up}</span> '
        f'<span style="color:{down_color};">▼{wl_dn}</span> '
        f'<span style="color:{flat_color};">—{wl_fl}</span> '
        f'<span style="color:#64748B;">({wl_loaded}종목)</span></span>'
        '</div>'
        f'<div class="snap-sector-grid">{"".join(sector_rows)}</div>'
        '</div>'
    )

    right_panel = (
        '<div class="snap-panel">'
        '<div class="snap-panel-hdr">'
        '<span>🔥 당일 급등 · 급락 Top 3 (1일)</span>'
        f'<span style="font-size:0.66rem;font-weight:600;color:#94A3B8;">{wl_src_label}</span>'
        '</div>'
        '<div class="snap-movers-grid">'
        f'<div><div class="snap-mover-title" style="color:{up_color};">▲ 급등 Top 3</div>{_mover_rows_html(wl_snap.get("top_gainers", []))}</div>'
        f'<div><div class="snap-mover-title" style="color:{down_color};">▼ 급락 Top 3</div>{_mover_rows_html(wl_snap.get("top_losers", []))}</div>'
        '</div>'
        '</div>'
    )

    wl_grid = f'<div class="snap-wl-grid">{left_panel}{right_panel}</div>'
    full_html = hero_html + engine_strip_html + signals_hdr + signals_grid + wl_grid
    return full_html.replace("$", "&#36;")


def _build_ai_brief_text(
    wf: dict,
    wl_snap: dict,
    wl_meta: dict,
    price_cfg: dict[str, float],
) -> str:
    """AI 채팅 붙여넣기용 초저토큰 1클릭 복사 텍스트 요약을 생성합니다."""
    imap: dict[str, IndicatorResult] = wf.get("indicator_map") or {}
    refs: dict[str, dict] = wf.get("reference_quotes") or {}
    sync_meta: DataSyncMeta = wf["sync_meta"]
    session_state: dict = wf["session_state"]
    top: dict = wf["top_action"]
    qqq_eval: dict = wf["qqq_eval"]
    soxx_eval: dict = wf["soxx_eval"]

    def _ox(flag: bool) -> str:
        return "O" if flag else "X"

    tnx = imap.get("tnx")
    real10 = imap.get("real10y")
    t10y2y = imap.get("t10y2y")
    hyg = imap.get("hyg_ief")
    vix = imap.get("vix")
    qqq = imap.get("qqq")
    qqq_vol = imap.get("qqq_vol")
    soxx = imap.get("soxx")
    soxx_vol = imap.get("soxx_vol")
    soxx_qqq = imap.get("soxx_qqq")
    qqq_spy = imap.get("qqq_spy")
    rsp_spy = imap.get("rsp_spy")
    kbe = refs.get("kbe") or {}
    brent = refs.get("brent") or {}

    lev_txt = f"잠금({wf.get('leverage_lock_reason')})" if wf.get("leverage_locked") else "조건부 허용"
    lines: list[str] = [
        f"[신호등 요약 | {sync_meta.reset_kst} KST | {session_state['badge_text']}]",
        f"판정: {top['verdict']} ({top['sub']})",
        f"엔진: STEP0={'통과' if wf.get('step0_ok') else '차단'} | 레버리지={lev_txt}",
        f"  QQQ: 1차{_ox(bool(qqq_eval.get('step1_ok')))} 2차A{_ox(bool(qqq_eval.get('track_a_ok')))} 2차B{_ox(bool(qqq_eval.get('track_b_ok')))} 3차{_ox(bool(qqq_eval.get('step3_ok')))} -> {qqq_eval['stage_label']}",
        f"  SOXX: 1차{_ox(bool(soxx_eval.get('step1_ok')))} 2차A{_ox(bool(soxx_eval.get('track_a_ok')))} 2차B{_ox(bool(soxx_eval.get('track_b_ok')))} 3차{_ox(bool(soxx_eval.get('step3_ok')))} -> {soxx_eval['stage_label']}",
        f"STEP0: US10Y={tnx.value_str if tnx else '-'} ({tnx.status_text if tnx else '-'}) | 10Y실질={real10.value_str if real10 else '-'} ({real10.status_text if real10 else '-'}) | T10Y2Y={t10y2y.value_str if t10y2y else '-'} ({t10y2y.status_text if t10y2y else '-'})",
    ]

    if "price" in kbe:
        k_dd = f"{float(kbe['dd_pct']):.1f}%" if kbe.get("dd_pct") is not None else "-"
        kbe_txt = f"${float(kbe['price']):,.2f} (52주 {k_dd}, 20일{_ox(bool(kbe.get('above_20')))}, {kbe.get('label', '-')})"
    else:
        kbe_txt = "-"
    if hyg and hyg.latest_close is not None and hyg.ma20 is not None:
        h_gap = (hyg.latest_close - hyg.ma20) / hyg.ma20 * 100.0
        hyg_txt = f"{hyg.value_str} (20일 {h_gap:+.2f}%, 저점지지{_ox(bool(hyg.low_hold))}, {hyg.status_text})"
    else:
        hyg_txt = "-"
    lines.append(f"신용: KBE={kbe_txt} | HYG/IEF={hyg_txt}")

    b_txt = (
        f"${float(brent['price']):,.2f} ({brent.get('sign', '')}{float(brent.get('pct', 0.0)):.2f}%, 경계{_fmt_price_compact(price_cfg['brent_warn'])}/돌파{_fmt_price_compact(price_cfg['brent_alert'])})"
        if "price" in brent
        else "-"
    )
    lines.append(f"변동성/원유: VIX={vix.value_str if vix else '-'} ({vix.status_text if vix else '-'}) | 브렌트={b_txt}")

    if qqq and qqq.latest_close is not None and qqq.ma20 is not None and qqq.ma50 is not None and qqq.ma200 is not None:
        qv = f"{qqq_vol.latest_close:.2f}x" if (qqq_vol and qqq_vol.latest_close is not None) else "-"
        q_txt = f"{qqq.value_str} ({qqq.delta_str}) [20{_ox(qqq.latest_close > qqq.ma20)}/50{_ox(qqq.latest_close > qqq.ma50)}/200{_ox(qqq.latest_close > qqq.ma200)}, 2일{_ox(bool(qqq.above_20_2days))}, Vol {qv}]"
    else:
        q_txt = "-"
    if soxx and soxx.latest_close is not None and soxx.ma20 is not None and soxx.ma50 is not None and soxx.ma200 is not None:
        sv = f"{soxx_vol.latest_close:.2f}x" if (soxx_vol and soxx_vol.latest_close is not None) else "-"
        s_txt = f"{soxx.value_str} ({soxx.delta_str}) [20{_ox(soxx.latest_close > soxx.ma20)}/50{_ox(soxx.latest_close > soxx.ma50)}/200{_ox(soxx.latest_close > soxx.ma200)}, Vol {sv}, 박스상단{_fmt_price_compact(price_cfg['soxx_box_high'])}]"
    else:
        s_txt = "-"
    lines.append(f"QQQ: {q_txt}")
    lines.append(f"SOXX: {s_txt}")

    if soxx_qqq and soxx_qqq.latest_close is not None and soxx_qqq.ma20 is not None:
        sq_gap = (soxx_qqq.latest_close - soxx_qqq.ma20) / soxx_qqq.ma20 * 100.0
        sq_txt = f"{soxx_qqq.value_str} (20일 {sq_gap:+.2f}%, {soxx_qqq.status_text})"
    else:
        sq_txt = "-"
    lines.append(
        f"상대강도: SOXX/QQQ={sq_txt} | QQQ/SPY={qqq_spy.status_text if qqq_spy else '-'} | RSP/SPY={rsp_spy.status_text if rsp_spy else '-'}"
    )

    lines.append(
        f"[워치리스트 ({wl_snap.get('loaded_cnt', 0)}종목 | ▲{wl_snap.get('up_cnt', 0)} ▼{wl_snap.get('down_cnt', 0)} —{wl_snap.get('flat_cnt', 0)}) | {wl_meta.get('src_label', 'yfinance')}]"
    )
    sec_parts = [f"{s['name']} {_snap_fmt_pct(s['avg_1d'])}(3일{_snap_fmt_pct(s['avg_3d'])})" for s in wl_snap.get("sectors", [])]
    if sec_parts:
        lines.append("섹터(1일/3일): " + " | ".join(sec_parts))

    g_parts = [f"{m['name']}({_snap_fmt_pct(m['pct_1d'])})" for m in wl_snap.get("top_gainers", [])]
    l_parts = [f"{m['name']}({_snap_fmt_pct(m['pct_1d'])})" for m in wl_snap.get("top_losers", [])]
    lines.append("급등 Top3: " + (", ".join(g_parts) if g_parts else "-"))
    lines.append("급락 Top3: " + (", ".join(l_parts) if l_parts else "-"))
    return "\n".join(lines)


def render_ai_brief_tab(
    use_live_toss: bool,
    price_cfg: dict[str, float],
    kr_colors: bool = True,
    sort_sectors_by_change: bool = True,
) -> None:
    """한 화면 캡처 및 초저토큰 텍스트 복사용 AI 브리핑 요약 탭을 렌더링합니다."""
    spinner_msg = (
        "신호등 핵심 10개 지표와 워치리스트 요약을 집계하는 중입니다..."
        if use_live_toss
        else "미국 정규장 확정 종가 기준 신호등·워치리스트 요약을 집계하는 중입니다..."
    )
    with st.spinner(spinner_msg):
        wf = _compute_waterfall_state(use_live_toss=use_live_toss, price_cfg=price_cfg)
        base_quotes, fetched_kst = load_sector_watchlist_data()
        total_cnt = sum(len(items) for _, items in SECTOR_WATCHLIST)
        if use_live_toss:
            toss_bundle = _fetch_toss_watchlist_quotes()
            if toss_bundle.get("status") == "connected" and toss_bundle.get("quotes"):
                quotes = _apply_toss_watchlist_overlay(base_quotes, toss_bundle)
                t_cnt = len(toss_bundle.get("quotes") or {})
                t_ts = _format_kst_short(toss_bundle.get("latest_data_kst"))
                wl_src_label = f"⚡ 토스 실시간 {t_cnt}/{total_cnt} · {t_ts}"
            else:
                quotes = base_quotes
                wl_src_label = f"📊 yfinance ({fetched_kst})"
        else:
            quotes = base_quotes
            wl_src_label = f"📊 yfinance ({fetched_kst})"

        wl_snap = _compute_watchlist_snapshot(quotes, sort_by_change=sort_sectors_by_change)
        wl_meta = {"src_label": wl_src_label}

    brief_html = _build_ai_brief_html(
        wf=wf,
        wl_snap=wl_snap,
        wl_meta=wl_meta,
        price_cfg=price_cfg,
        kr_colors=kr_colors,
    )
    st.markdown(brief_html, unsafe_allow_html=True)

    brief_text = _build_ai_brief_text(
        wf=wf,
        wl_snap=wl_snap,
        wl_meta=wl_meta,
        price_cfg=price_cfg,
    )
    with st.expander("📋 텍스트 1클릭 복사 (AI 브리핑 채팅 붙여넣기용 · 초저토큰)", expanded=False):
        st.caption("스크린샷 대신 아래 우측 상단 복사 아이콘을 눌러 채팅에 붙여넣으면 토큰 소모를 크게 줄일 수 있습니다.")
        st.code(brief_text, language="text")


# -----------------------------------------------------------------------------
# 메인 화면 구성 (4단계 Waterfall · 3분 컷 대시보드)
# -----------------------------------------------------------------------------
def main() -> None:
    tab_options = ["🚦 4단계 매매 신호등", "📈 섹터별 워치리스트", "📸 AI 브리핑 요약", "⚙️ 전략 가이드 · 가격 설정"]
    active_tab = st.segmented_control(
        "화면 선택",
        options=tab_options,
        default=tab_options[0],
        label_visibility="collapsed",
        key="main_nav_tab",
    )
    if active_tab is None:
        active_tab = tab_options[0]

    if active_tab == tab_options[1]:
        wl_sec_cnt = len(SECTOR_WATCHLIST)
        wl_all_items = [it for _, items in SECTOR_WATCHLIST for it in items]
        wl_total_cnt = len(wl_all_items)
        wl_us_cnt = sum(1 for _, _, m in wl_all_items if m == "US")
        wl_kr_cnt = wl_total_cnt - wl_us_cnt
        wl_hdr, wl_mode_col, wl_btn_col = st.columns([3.6, 2.3, 1.3], vertical_alignment="bottom")
        with wl_hdr:
            st.title("📈 섹터별 워치리스트 (3거래일 스파크라인)")
            st.caption(f"{wl_sec_cnt}개 핵심 섹터 · {wl_total_cnt}종목 (미국 {wl_us_cnt} / 국내 {wl_kr_cnt}) · 토스 Open API 실시간 현재가 + yfinance 최근 3거래일 1시간봉")
        with wl_mode_col:
            wl_data_mode = st.radio(
                "데이터 기준 선택",
                options=["⚡ 토스 실시간", "📊 yfinance 기준"],
                index=0,
                horizontal=True,
                key="wl_data_mode",
                help=f"토스 실시간 선택 시 미국 {wl_us_cnt}종목(데이·프리·정규·애프터) 및 국내 {wl_kr_cnt}종목 현재가를 토스 Open API 실시간 시세로 덮어씁니다.",
            )
        with wl_btn_col:
            if st.button("🔄 워치리스트 새로고침", width="stretch", type="primary", key="wl_refresh_btn"):
                load_sector_watchlist_data.clear()
                _fetch_toss_watchlist_quotes.clear()
                st.rerun()
        render_sector_watchlist_tab(use_live_toss=wl_data_mode.startswith("⚡"))
        return

    if active_tab == tab_options[2]:
        snap_hdr, snap_mode_col, snap_col_col, snap_btn_col = st.columns(
            [2.6, 2.0, 1.6, 1.1], vertical_alignment="bottom"
        )
        with snap_hdr:
            st.markdown(
                '<div style="font-size:1.35rem;font-weight:900;color:#F8FAFC;line-height:1.2;">📸 AI 브리핑 요약</div>'
                f'<div style="font-size:0.74rem;color:#94A3B8;margin-top:0.1rem;">신호등 핵심 10개 + {len(SECTOR_WATCHLIST)}개 섹터 평균 + 급등락 Top 3 한 화면 캡처</div>',
                unsafe_allow_html=True,
            )
        with snap_mode_col:
            snap_data_mode = st.radio(
                "데이터 기준",
                options=["⚡ 실시간", "🟢 확정 종가"],
                index=0,
                horizontal=True,
                key="snap_data_mode",
            )
        with snap_col_col:
            snap_color_mode = st.radio(
                "색상",
                options=["🇰🇷 빨강↑", "🇺🇸 초록↑"],
                index=0,
                horizontal=True,
                key="snap_color_mode",
            )
        with snap_btn_col:
            if st.button("🔄 새로고침", width="stretch", type="primary", key="snap_refresh_btn"):
                _fetch_waterfall_base_market_data.clear()
                _fetch_toss_live_bundle_cached.clear()
                _fetch_yf_live_timestamps_cached.clear()
                load_sector_watchlist_data.clear()
                _fetch_toss_watchlist_quotes.clear()
                st.rerun()
        price_cfg = _load_price_config()
        render_ai_brief_tab(
            use_live_toss=snap_data_mode.startswith("⚡"),
            price_cfg=price_cfg,
            kr_colors=snap_color_mode.startswith("🇰🇷"),
            sort_sectors_by_change=True,
        )
        return

    if active_tab == tab_options[3]:
        st.title("⚙️ 전략 가이드 · 고정 가격대 설정")
        st.caption("KBE × HYG/IEF 2단 신용 방어선 · 단계별 투입 메커니즘 · 고정 가격대 지표 영구 저장 (box_levels.json)")
        price_cfg = _load_price_config()
        render_strategy_guide_footer(price_cfg)
        st.divider()
        render_price_config_editor(price_cfg)
        return

    header_col, mode_col, btn_col = st.columns([3.6, 2.3, 1.3], vertical_alignment="bottom")
    with header_col:
        st.title("🚦 미국 증시 4단계 Waterfall 신호등 대시보드")
        st.caption("토스증권 Open API (미국 ETF 실시간) + Yahoo Finance (VIX·금리·유가·3년 일봉) + 미 재무부/FRED (실질금리·장단기금리차)")
    with mode_col:
        data_mode = st.radio(
            "데이터 기준 선택",
            options=["⚡ 실시간 데이터 기준", "🟢 미국 정규장 확정 종가 기준"],
            index=0,
            horizontal=True,
            help="정규장 확정 종가 기준 선택 시 토스 장중 시세를 제외하고 yfinance 마감 확정 일봉 종가만으로 판정합니다.",
        )
    with btn_col:
        if st.button("🔄 데이터 리셋 (새로고침)", width="stretch", type="primary"):
            _fetch_waterfall_base_market_data.clear()
            _fetch_toss_live_bundle_cached.clear()
            _fetch_yf_live_timestamps_cached.clear()
            st.rerun()

    use_live_toss = data_mode.startswith("⚡")
    price_cfg = _load_price_config()

    spinner_msg = (
        "토스증권 Open API · Yahoo Finance · 미 재무부/FRED 실시간 데이터를 불러오는 중입니다..."
        if use_live_toss
        else "미국 정규장 확정 종가(Yahoo Finance · 미 재무부/FRED) 데이터를 불러오는 중입니다..."
    )
    with st.spinner(spinner_msg):
        wf = _compute_waterfall_state(
            use_live_toss=use_live_toss,
            price_cfg=price_cfg,
        )

    indicators = wf["indicators"]
    reference_quotes = wf["reference_quotes"]
    sync_meta = wf["sync_meta"]
    indicator_map = wf["indicator_map"]
    step0_ok = wf["step0_ok"]
    step0_reasons = wf["step0_reasons"]
    session_state = wf["session_state"]
    is_regular_live = wf["is_regular_live"]
    t10y2y_inverted = wf["t10y2y_inverted"]
    t10y2y_val = wf["t10y2y_val"]
    kbe_bear = wf["kbe_bear"]
    kbe_dd_pct = wf["kbe_dd_pct"]
    qqq_eval = wf["qqq_eval"]
    soxx_eval = wf["soxx_eval"]

    # 최상단: 최종 행동 판정 히어로 바 + 정규장 종가/장중 구분 배지
    render_top_action_banner(
        qqq_eval=qqq_eval,
        soxx_eval=soxx_eval,
        step0_ok=step0_ok,
        step0_reasons=step0_reasons,
        session_state=session_state,
        t10y2y_inverted=t10y2y_inverted,
        t10y2y_val=t10y2y_val,
        kbe_bear=kbe_bear,
        kbe_dd_pct=kbe_dd_pct,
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

    # STEP 0 비상 차단기 종합 배너 (+ 2026-12-18까지 USD/JPY BOJ 한시 알약 우측 표시)
    boj_pill_html = ""
    if datetime.now(KST).date() <= BOJ_TEMP_DEADLINE:
        fx_ref = reference_quotes.get("usdjpy", {})
        if "price" in fx_ref:
            fx_alert = bool(fx_ref.get("alert", False))
            boj_accent = "#F87171" if fx_alert else "#4ADE80"
            boj_bg = "rgba(248, 113, 113, 0.16)" if fx_alert else "rgba(74, 222, 128, 0.14)"
            boj_status = "🔴 급락 경보" if fx_alert else "🟢 안정"
            boj_pill_html = (
                f'<span class="boj-pill" style="--boj-accent:{boj_accent}; --boj-bg:{boj_bg};" '
                f'title="전일 대비 {fx_ref["sign"]}{fx_ref["pct"]:.2f}% ({fx_ref["as_of"]}) · 2026-12-18 이후 자동 숨김">'
                f'엔/달러 ¥{float(fx_ref["price"]):,.2f} · {boj_status} (12/18 BOJ 한시)</span>'
            )

    if not step0_ok:
        kb_html = (
            '<div class="kill-banner" style="--kb-accent:#F87171; --kb-bg:rgba(248,113,113,0.14);">'
            '<div>'
            '<div class="kill-banner-title">🛑 STEP 0 비상 차단기 발동 — 즉시 매수 중단 (전면 관망)</div>'
            f'<div class="kill-banner-desc">발동 사유: {" · ".join(step0_reasons)}</div>'
            "</div>"
            f"{boj_pill_html}"
            "</div>"
        )
    else:
        t10y_note = " · ⚠️ 장단기 금리차 역전(레버리지 금지)" if t10y2y_inverted else " · 장단기 금리차 정상"
        kb_html = (
            '<div class="kill-banner" style="--kb-accent:#4ADE80; --kb-bg:rgba(74,222,128,0.10);">'
            '<div>'
            '<div class="kill-banner-title">✅ STEP 0 비상 차단기 통과 — 아래 STEP 1 → 2 → 3 순차 점검 가능</div>'
            f'<div class="kill-banner-desc">미 10년 명목(&lt;5.25%) · 실질(&lt;3.0%) 통과{t10y_note}</div>'
            "</div>"
            f"{boj_pill_html}"
            "</div>"
        )
    st.markdown(kb_html, unsafe_allow_html=True)

    # 브렌트유 조건부 알람 배너 (주의 알람선 도달 시에만 화면에 노출, 평소엔 숨김)
    brent_ref = reference_quotes.get("brent", {})
    brent_warn = float(price_cfg["brent_warn"])
    brent_alert = float(price_cfg["brent_alert"])
    if "price" in brent_ref and float(brent_ref["price"]) >= brent_warn:
        bp = float(brent_ref["price"])
        is_alert = bp >= brent_alert
        b_accent = "#F87171" if is_alert else "#FACC15"
        b_bg = "rgba(248,113,113,0.14)" if is_alert else "rgba(250,204,21,0.14)"
        b_title = (
            f"🛢️ 브렌트유 ${bp:,.2f} — {_fmt_price_compact(brent_alert)} 돌파 알람!"
            if is_alert
            else f"🛢️ 브렌트유 ${bp:,.2f} — {_fmt_price_compact(brent_warn)} 경계 도달 알람"
        )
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
        '<span class="section-sub">명목 &lt;5.25% · 실질 &lt;3.0% 필수 · 장단기 금리차 역전(&lt;0%p) 시 레버리지 금지</span></div>',
        unsafe_allow_html=True,
    )
    render_signal_grid(step0_items, "signal-grid-3", is_regular_live=is_regular_live)

    st.divider()

    # -------------------------------------------------------------------------
    # STEP 1 [진입 허가 — 살 것인가, 말 것인가] (4개)
    # -------------------------------------------------------------------------
    step1_items = [x for x in indicators if x.group == "step1"]
    st.markdown(
        (
            '<div class="section-label">🟢 STEP 1 · 진입 허가 (When — 살 것인가, 말 것인가)'
            '<span class="section-sub">VIX · HYG/IEF (+KBE 은행주) · QQQ &amp; SOXX 20·50·200일선</span></div>'
        ).replace("$", "&#36;"),
        unsafe_allow_html=True,
    )
    render_signal_grid(step1_items, "signal-grid-4", is_regular_live=is_regular_live)

    st.divider()

    # -------------------------------------------------------------------------
    # STEP 2 [종목 선택 — 무엇을 살 것인가] (3개 + 배분 가이드)
    # -------------------------------------------------------------------------
    step2_items = [x for x in indicators if x.group == "step2"]
    st.markdown(
        '<div class="section-label">🎯 STEP 2 · 종목 선택 (What — 무엇을 살 것인가)'
        '<span class="section-sub">QQQ/SPY → SOXX/QQQ + 시장 확산/로테이션(RSP/SPY)</span></div>',
        unsafe_allow_html=True,
    )
    render_signal_grid(step2_items, "signal-grid-3", is_regular_live=is_regular_live)

    soxx_qqq_item = indicator_map["soxx_qqq"]
    soxx_item = indicator_map["soxx"]
    rsp_spy_item = indicator_map["rsp_spy"]
    soxx_gate = float(price_cfg["soxx_box_high"])
    soxx_below_gate = (
        soxx_qqq_item.signal != "green"
        or soxx_item.latest_close is None
        or soxx_item.latest_close < soxx_gate
    )
    rsp_rotating = rsp_spy_item.signal == "yellow"
    rot_note = " <b>(동일가중 순환매 진행 중 — 추격 주의)</b>" if rsp_rotating else ""

    if soxx_below_gate:
        guide_accent = "#38BDF8"
        guide_msg = (
            "<b>💡 현재 섹터 배분 가이드:</b> 반도체 추세 미확인 → "
            "<b>신규 현금은 1배 QQQ(빅테크·지수)로 물량 압축, 반도체·SOXL 신규 진입 보류</b>"
            f"{rot_note}"
        )
    else:
        guide_accent = "#4ADE80"
        guide_msg = (
            f"<b>💡 현재 섹터 배분 가이드:</b> <code>SOXX / QQQ ≥ 20일선</code> &amp; <code>SOXX ≥ ${soxx_gate:,.2f}</code> → "
            "<b>반도체 주도·박스 상단 돌파 확인</b>. 브로드컴·TSMC·SOXX(조건 충족 시 SOXL) 비중 확대 검토."
            f"{rot_note}"
        )
    st.markdown(
        f'<div class="guide-banner" style="--gb-accent:{guide_accent};">{guide_msg}</div>'.replace("$", "&#36;"),
        unsafe_allow_html=True,
    )

    st.divider()

    # -------------------------------------------------------------------------
    # STEP 3 [돌파 검증 — 진짜인가, 속임수인가] (2개)
    # -------------------------------------------------------------------------
    step3_items = [x for x in indicators if x.group == "step3"]
    st.markdown(
        '<div class="section-label">🔍 STEP 3 · 돌파 거래량 검증 (20일 평균 × 1.2배)'
        '<span class="section-sub">장중에는 경과 시간 환산 예상치 표시 · 저항선 미돌파 시 회색(대기) 유지</span></div>',
        unsafe_allow_html=True,
    )
    render_signal_grid(step3_items, "signal-grid-2", is_regular_live=is_regular_live)

    st.divider()

    # -------------------------------------------------------------------------
    # 이원화 1·2·3단계 분할 매수 엔진
    # -------------------------------------------------------------------------
    st.subheader("🎯 이원화 1·2·3단계 분할 매수 엔진 (가용 현금 100% 기준)")
    st.caption(
        "※ QQQ·SOXX 두 카드 합산 투입 한도 기준 (중복 투입 금지) · 전 단계 STEP 0 통과 필수 · 1차/트랙B는 1배 현물 전용 · 잔여 10~15% 버퍼"
    )

    split_html = f'<div class="stage-grid">{qqq_eval["card_html"]}{soxx_eval["card_html"]}</div>'.replace("$", "&#36;")
    st.markdown(split_html, unsafe_allow_html=True)

    st.divider()

    # -------------------------------------------------------------------------
    # 하단 차트: QQQ · SOXX · SPY 이동평균선 (20·50·200일) + 60거래일 외곽선 추세선 + 핵심 박스권
    # -------------------------------------------------------------------------
    chart_header_col, range_col = st.columns([3.0, 2.4], vertical_alignment="center")
    with chart_header_col:
        st.header("📈 QQQ · SOXX · SPY 이동평균선 & 추세선 (20 / 50 / 200일)")
    with range_col:
        period_choice = st.radio(
            "차트 표시 기간",
            options=["전체 (3년)", "최근 1년", "최근 6개월", "최근 3개월"],
            index=3,
            horizontal=True,
            label_visibility="collapsed",
        )

    opt_col1, opt_col2, opt_col3, opt_col4 = st.columns([1.2, 1.5, 1.3, 2.2], vertical_alignment="center")
    with opt_col1:
        show_ref_lines = st.checkbox("핵심 기준선·투매음영 표시", value=True)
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
            help="최근 N거래일 일봉 종가 기준으로 상단 외곽선·바닥선·우상향 지지선을 계산합니다. (기본 60거래일 3M)",
        )
    trend_lookback, trend_tag = TREND_LOOKBACK_OPTIONS[trend_choice]

    months_map = {"전체 (3년)": None, "최근 1년": 12, "최근 6개월": 6, "최근 3개월": 3}
    selected_months = months_map[period_choice]

    qqq_item = indicator_map["qqq"]
    qqq_refs: Optional[list[dict]] = None
    qqq_bands: Optional[list[tuple[float, float, str, str]]] = None
    if show_ref_lines:
        q_hi_v = float(price_cfg["qqq_box_high"])
        q_mid_v = float(price_cfg["qqq_pivot_mid"])
        q_lo_b = float(price_cfg["qqq_track_b_low"])
        q_hi_b = float(price_cfg["qqq_track_b_high"])
        qqq_refs = [
            {"level": q_hi_v, "label": f"단기 박스 상단 {_fmt_price_compact(q_hi_v)}", "color": "#4ADE80", "width": 1.6, "opacity": 0.90, "dash": [6, 4], "dy": -4},
            {"level": q_mid_v, "label": f"단기 변곡 {_fmt_price_compact(q_mid_v)}", "color": "#94A3B8", "width": 1.2, "opacity": 0.40, "dash": [4, 4], "dy": -4},
        ]
        qqq_bands = [(q_lo_b, q_hi_b, f"트랙B 저점 {_fmt_price_compact(q_lo_b)}–{_fmt_price_compact(q_hi_b)}", "#F87171")]

    soxx_refs: Optional[list[dict]] = None
    soxx_bands: Optional[list[tuple[float, float, str, str]]] = None
    if show_ref_lines:
        s_hi_v = float(price_cfg["soxx_box_high"])
        s_mid_v = float(price_cfg["soxx_pivot_mid"])
        s_lo_b = float(price_cfg["soxx_track_b_low"])
        s_hi_b = float(price_cfg["soxx_track_b_high"])
        soxx_refs = [
            {"level": s_hi_v, "label": f"큰 박스 상단 {_fmt_price_compact(s_hi_v)}", "color": "#4ADE80", "width": 1.6, "opacity": 0.90, "dash": [6, 4], "dy": -4},
            {"level": s_mid_v, "label": f"단기 변곡 {_fmt_price_compact(s_mid_v)}", "color": "#94A3B8", "width": 1.2, "opacity": 0.40, "dash": [4, 4], "dy": -4},
        ]
        soxx_bands = [(s_lo_b, s_hi_b, f"트랙B 저점 {_fmt_price_compact(s_lo_b)}–{_fmt_price_compact(s_hi_b)}", "#F87171")]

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
        chart_key=f"chart_qqq_{period_choice}_{trend_tag}_{show_ref_lines}_{show_swing_tl}_{show_reg_ch}",
    )
    st.divider()
    render_ma_chart(
        soxx_item,
        months=selected_months,
        close_color="#2DD4BF",
        ref_lines=soxx_refs,
        ref_bands=soxx_bands,
        show_swing_trendlines=show_swing_tl,
        show_regression_channel=show_reg_ch,
        trend_lookback=trend_lookback,
        trend_tag=trend_tag,
        chart_key=f"chart_soxx_{period_choice}_{trend_tag}_{show_ref_lines}_{show_swing_tl}_{show_reg_ch}",
    )
    st.divider()
    spy_info = reference_quotes.get("spy_chart", {})
    spy_chart_item = IndicatorResult(
        key="spy",
        group="ref",
        title="S&P500 (SPY)",
        ticker_used="SPY (20·50·200일)",
        signal="neutral",
        status_text="",
        value_str="",
        delta_str="",
        delta_color="#CBD5E1",
        detail_html="",
        as_of_date=str(spy_info.get("as_of", "-")),
        source=str(spy_info.get("source", "yfinance")),
        latest_close=spy_info.get("latest_close"),
        ma20=spy_info.get("ma20"),
        ma50=spy_info.get("ma50"),
        ma200=spy_info.get("ma200"),
        df=spy_info.get("df"),
        error_message=spy_info.get("error"),
    )
    render_ma_chart(
        spy_chart_item,
        months=selected_months,
        close_color="#A78BFA",
        ref_lines=None,
        ref_bands=None,
        show_swing_trendlines=show_swing_tl,
        show_regression_channel=show_reg_ch,
        trend_lookback=trend_lookback,
        trend_tag=trend_tag,
        chart_key=f"chart_spy_{period_choice}_{trend_tag}_{show_ref_lines}_{show_swing_tl}_{show_reg_ch}",
    )

    # -------------------------------------------------------------------------
    # 대시보드 최하단: 레버리지 ETF 현황 (SOXL · QLD) + 국제 유가 현황 + 비트코인 1줄 참고
    # -------------------------------------------------------------------------
    st.divider()
    st.markdown('<div class="section-label">🚀 레버리지 ETF 현황 (SOXL · QLD)</div>', unsafe_allow_html=True)
    render_leverage_footer(reference_quotes, is_regular_live=is_regular_live)

    st.divider()
    st.markdown('<div class="section-label">🛢️ 국제 유가 현황 (WTI 원유 · 브렌트유)</div>', unsafe_allow_html=True)
    render_oil_footer(reference_quotes)

    btc_ref = reference_quotes.get("btc", {})
    if "price" in btc_ref:
        btc_html = (
            '<div style="margin-top:0.55rem; padding:0.5rem 0.85rem; border-radius:9px; '
            'background:#1E293B; border:1px solid #334155; font-size:0.80rem; color:#CBD5E1; '
            'display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:0.4rem;">'
            f'<span>₿ <b>비트코인 (BTC-USD · 참고용)</b>: '
            f'<b style="color:#F8FAFC;">${float(btc_ref["price"]):,.0f}</b> '
            f'<span style="color:{btc_ref.get("delta_color", "#CBD5E1")}; font-weight:700;">'
            f'({btc_ref["sign"]}{float(btc_ref["diff"]):,.0f}, {btc_ref["sign"]}{float(btc_ref["pct"]):.2f}%)</span></span>'
            f'<span style="font-size:0.74rem; color:#94A3B8;">기준일 {btc_ref.get("as_of", "-")} · PQC 개별 악재 왜곡으로 참고용</span>'
            "</div>"
        ).replace("$", "&#36;")
        st.markdown(btc_html, unsafe_allow_html=True)


if __name__ == "__main__":
    main()
