from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Optional

import altair as alt
import pandas as pd
import streamlit as st
import yfinance as yf


# -----------------------------------------------------------------------------
# 페이지 기본 설정
# -----------------------------------------------------------------------------
st.set_page_config(
    page_title="미국 증시 핵심 지표 신호등 대시보드",
    page_icon="🚦",
    layout="wide",
)

# -----------------------------------------------------------------------------
# 스타일 정의 (다크 슬레이트 카드 · 데스크톱 2줄 그리드 / 모바일 자동 세로 배치)
# -----------------------------------------------------------------------------
st.markdown(
    """<style>
.section-label {
    font-size: 0.92rem;
    font-weight: 700;
    color: #94A3B8;
    margin: 0.25rem 0 0.65rem 0;
    letter-spacing: -0.01em;
}
.summary-bar {
    display: flex;
    flex-wrap: wrap;
    gap: 0.65rem;
    align-items: center;
    padding: 0.8rem 1.05rem;
    border-radius: 12px;
    background-color: #1E293B;
    color: #F8FAFC;
    border: 1px solid #334155;
    margin-bottom: 1.15rem;
    font-size: 0.93rem;
}
.summary-pill {
    display: inline-flex;
    align-items: center;
    gap: 0.35rem;
    padding: 0.22rem 0.7rem;
    border-radius: 999px;
    font-weight: 700;
    font-size: 0.86rem;
}
.signal-grid-5 {
    display: grid;
    grid-template-columns: repeat(5, minmax(0, 1fr));
    gap: 0.75rem;
    width: 100%;
}
.signal-grid-3 {
    display: grid;
    grid-template-columns: repeat(3, minmax(0, 1fr));
    gap: 0.75rem;
    width: 100%;
}
.signal-card {
    background-color: #1E293B;
    color: #F8FAFC;
    border: 1px solid #334155;
    border-top: 5px solid var(--accent-color);
    border-radius: 14px;
    padding: 1rem 0.9rem 0.95rem 0.9rem;
    text-align: center;
    box-sizing: border-box;
    box-shadow: 0 4px 14px rgba(0, 0, 0, 0.22);
    display: flex;
    flex-direction: column;
    justify-content: space-between;
    gap: 0.45rem;
    min-width: 0;
}
.card-title {
    font-size: 0.94rem;
    font-weight: 700;
    color: #F8FAFC;
    line-height: 1.3;
}
.card-ticker {
    font-size: 0.76rem;
    color: #94A3B8;
    font-family: monospace;
    margin-top: 0.1rem;
}
.traffic-light-wrap {
    display: flex;
    flex-direction: column;
    align-items: center;
    justify-content: center;
    margin: 0.3rem 0;
    gap: 0.38rem;
}
.traffic-bulb {
    width: 46px;
    height: 46px;
    border-radius: 50%;
    background: var(--accent-color);
    box-shadow: 0 0 16px var(--glow-color), inset 0 -4px 8px rgba(0, 0, 0, 0.3), inset 0 4px 8px rgba(255, 255, 255, 0.35);
    border: 3px solid rgba(255, 255, 255, 0.2);
}
.status-badge {
    font-size: 1.18rem;
    font-weight: 800;
    color: var(--accent-color);
    letter-spacing: -0.02em;
}
.metric-value {
    font-size: 1.55rem;
    font-weight: 800;
    color: #FFFFFF;
    letter-spacing: -0.02em;
    line-height: 1.2;
}
.metric-delta {
    font-size: 0.83rem;
    font-weight: 600;
    margin-top: 0.12rem;
}
.metric-sub {
    font-size: 0.77rem;
    color: #CBD5E1;
    border-top: 1px solid #334155;
    padding-top: 0.5rem;
    margin-top: 0.3rem;
    line-height: 1.45;
    word-break: keep-all;
}
.metric-sub b {
    color: #F8FAFC;
}
.rsi-tag {
    display: inline-block;
    margin-top: 0.35rem;
    padding: 0.12rem 0.5rem;
    border-radius: 999px;
    background-color: rgba(148, 163, 184, 0.14);
    border: 1px solid #475569;
    font-size: 0.74rem;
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
    padding: 1.1rem 1.15rem;
    box-sizing: border-box;
    box-shadow: 0 4px 14px rgba(0, 0, 0, 0.22);
}
.stage-header {
    display: flex;
    align-items: center;
    justify-content: space-between;
    flex-wrap: wrap;
    gap: 0.5rem;
    margin-bottom: 0.85rem;
    padding-bottom: 0.65rem;
    border-bottom: 1px solid #334155;
}
.stage-title {
    font-size: 1.08rem;
    font-weight: 800;
    color: #FFFFFF;
}
.stage-subtitle {
    font-size: 0.8rem;
    color: #94A3B8;
    margin-top: 0.1rem;
}
.stage-badge {
    display: inline-flex;
    align-items: center;
    padding: 0.28rem 0.75rem;
    border-radius: 999px;
    font-size: 0.84rem;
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
    padding: 0.6rem 0.75rem;
    border-radius: 10px;
    background-color: #0F172A;
    border: 1px solid var(--row-border);
}
.step-icon {
    font-size: 1.1rem;
    line-height: 1.3;
    flex-shrink: 0;
}
.step-body {
    flex: 1;
    min-width: 0;
}
.step-name {
    font-size: 0.92rem;
    font-weight: 700;
    color: var(--row-title);
}
.step-cond {
    font-size: 0.78rem;
    color: #CBD5E1;
    margin-top: 0.15rem;
    line-height: 1.4;
    word-break: keep-all;
}
@media (max-width: 1100px) {
    .signal-grid-5 {
        grid-template-columns: repeat(3, minmax(0, 1fr));
    }
}
@media (max-width: 768px) {
    .signal-grid-5,
    .signal-grid-3,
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
    group: str  # "core" | "extra"
    title: str
    ticker_used: str
    signal: str  # "green" | "yellow" | "red" | "error"
    status_text: str
    value_str: str
    delta_str: str
    delta_color: str
    detail_html: str
    as_of_date: str
    latest_close: Optional[float] = None
    ma20: Optional[float] = None
    ma50: Optional[float] = None
    ma200: Optional[float] = None
    rsi14: Optional[float] = None
    df: Optional[pd.DataFrame] = None
    error_message: Optional[str] = None


# -----------------------------------------------------------------------------
# 데이터 수집 및 보조 지표 계산 함수
# -----------------------------------------------------------------------------
def _download_history(tickers: list[str], period: str = "3y") -> tuple[str, pd.DataFrame]:
    """후보 티커 목록에서 최근 3년 일봉 데이터를 순차 시도해 가져옵니다."""
    last_error: Optional[Exception] = None
    for symbol in tickers:
        try:
            df = yf.Ticker(symbol).history(period=period, interval="1d", auto_adjust=False)
            if df is not None and not df.empty and "Close" in df.columns:
                if isinstance(df.columns, pd.MultiIndex):
                    df.columns = df.columns.get_level_values(0)
                df = df[["Close"]].dropna().copy()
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
    """Wilder 방식의 RSI(14일)를 계산합니다."""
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
    """두 종목의 종가 비율(분자 / 분모) 시계열을 생성합니다."""
    merged = pd.concat(
        [num_df["Close"].rename("Num"), den_df["Close"].rename("Den")],
        axis=1,
        join="inner",
    ).dropna()
    merged = merged[merged["Den"] != 0]
    if merged.empty:
        raise ValueError("비율 계산을 위한 공통 거래일 데이터가 없습니다.")
    ratio_df = pd.DataFrame({"Close": merged["Num"] / merged["Den"]}, index=merged.index)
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
        "latest_close": None,
        "ma20": None,
        "ma50": None,
        "ma200": None,
        "rsi14": None,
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


@st.cache_data(ttl=1800, show_spinner=False)
def _fetch_raw_indicators() -> tuple[list[dict], str]:
    """기존 5개 + 신규 3개 핵심 지표의 최근 3년 일봉 데이터를 수집하고 판정합니다."""
    downloaded: dict[str, tuple[str, pd.DataFrame]] = {}
    download_errors: dict[str, Exception] = {}

    def get_series(cache_key: str, tickers: list[str]) -> tuple[str, pd.DataFrame]:
        if cache_key in downloaded:
            return downloaded[cache_key]
        if cache_key in download_errors:
            raise download_errors[cache_key]
        try:
            res = _download_history(tickers, period="3y")
            downloaded[cache_key] = res
            return res
        except Exception as exc:  # noqa: BLE001
            download_errors[cache_key] = exc
            raise

    records: list[dict] = []

    # 1) VIX 지수 (^VIX)
    try:
        symbol, df = get_series("vix", ["^VIX"])
        latest, diff, pct, delta_color, sign, as_of = _daily_change(df)
        if latest <= 25.0:
            signal, status_text = "green", "안전"
        else:
            signal, status_text = "red", "경고"
        records.append(
            {
                "key": "vix",
                "group": "core",
                "title": "VIX 지수",
                "ticker_used": symbol,
                "signal": signal,
                "status_text": status_text,
                "value_str": f"{latest:,.2f}",
                "delta_str": f"{sign}{diff:,.2f} ({sign}{pct:.2f}%)",
                "delta_color": delta_color,
                "detail_html": f"기준: ≤ 25 안전 / &gt; 25 경고<br>기준일: {as_of}",
                "as_of_date": as_of,
                "latest_close": latest,
                "ma20": None,
                "ma50": None,
                "ma200": None,
                "rsi14": None,
                "df": df,
                "error_message": None,
            }
        )
    except Exception as exc:  # noqa: BLE001
        records.append(_make_error_record("vix", "core", "VIX 지수", "^VIX", exc))

    # 2) 미국 10년물 국채 금리 (^TNX)
    try:
        symbol, df = get_series("tnx", ["^TNX"])
        latest, diff, pct, delta_color, sign, as_of = _daily_change(df)
        if latest <= 4.7:
            signal, status_text = "green", "안전"
        elif latest < 5.0:
            signal, status_text = "yellow", "안정"
        else:
            signal, status_text = "red", "경고"
        records.append(
            {
                "key": "tnx",
                "group": "core",
                "title": "미국 10년물 국채 금리",
                "ticker_used": symbol,
                "signal": signal,
                "status_text": status_text,
                "value_str": f"{latest:.2f}%",
                "delta_str": f"{sign}{diff:.2f}%p ({sign}{pct:.2f}%)",
                "delta_color": delta_color,
                "detail_html": f"≤4.7% 초록 · &lt;5.0% 노랑 · ≥5.0% 빨강<br>기준일: {as_of}",
                "as_of_date": as_of,
                "latest_close": latest,
                "ma20": None,
                "ma50": None,
                "ma200": None,
                "rsi14": None,
                "df": df,
                "error_message": None,
            }
        )
    except Exception as exc:  # noqa: BLE001
        records.append(_make_error_record("tnx", "core", "미국 10년물 국채 금리", "^TNX", exc))

    # 3) QQQ (나스닥100 · QLD 추종 기준) & 4) 필라델피아 반도체 지수 (^SOX · SOXL 기준)
    trend_specs = [
        ("qqq", "나스닥100 (QQQ)", ["QQQ"], "$"),
        ("sox", "필라델피아 반도체 지수", ["^SOX", "SOXX"], ""),
    ]
    for key, title, tickers, prefix in trend_specs:
        try:
            symbol, raw_df = get_series(key, tickers)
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

            gap_pct = (latest - ma200) / ma200 * 100.0
            gap_sign = "+" if gap_pct >= 0 else ""
            if latest >= ma200:
                signal, status_text = "green", "상승추세"
            else:
                signal, status_text = "red", "하락추세"

            rsi_str = f"{rsi14:.1f}" if not pd.isna(rsi14) else "-"
            detail_html = (
                f"200일선: <b>{prefix}{ma200:,.2f}</b> ({gap_sign}{gap_pct:.2f}%)<br>"
                f"기준일: {as_of}<br>"
                f'<span class="rsi-tag">RSI(14일): {rsi_str}</span>'
            )

            records.append(
                {
                    "key": key,
                    "group": "core",
                    "title": title,
                    "ticker_used": symbol,
                    "signal": signal,
                    "status_text": status_text,
                    "value_str": f"{prefix}{latest:,.2f}",
                    "delta_str": f"{sign}{diff:,.2f} ({sign}{pct:.2f}%)",
                    "delta_color": delta_color,
                    "detail_html": detail_html,
                    "as_of_date": as_of,
                    "latest_close": latest,
                    "ma20": ma20,
                    "ma50": ma50,
                    "ma200": ma200,
                    "rsi14": rsi14 if not pd.isna(rsi14) else None,
                    "df": df,
                    "error_message": None,
                }
            )
        except Exception as exc:  # noqa: BLE001
            records.append(_make_error_record(key, "core", title, tickers[0], exc))

    # 5) XLP 필수소비재 지수 (XLP)
    try:
        symbol, raw_df = get_series("xlp", ["XLP"])
        df = raw_df.copy()
        df["MA20"] = df["Close"].rolling(window=20).mean()
        latest, diff, pct, delta_color, sign, as_of = _daily_change(df)
        ma20 = float(df["MA20"].iloc[-1])
        if pd.isna(ma20):
            raise ValueError("20일 이동평균선 계산에 필요한 데이터가 부족합니다.")
        gap_pct = (latest - ma20) / ma20 * 100.0
        gap_sign = "+" if gap_pct >= 0 else ""
        if latest >= ma20:
            signal, status_text = "red", "상승추세"
        else:
            signal, status_text = "green", "하락추세"
        records.append(
            {
                "key": "xlp",
                "group": "core",
                "title": "XLP 필수소비재 지수",
                "ticker_used": symbol,
                "signal": signal,
                "status_text": status_text,
                "value_str": f"${latest:,.2f}",
                "delta_str": f"{sign}{diff:,.2f} ({sign}{pct:.2f}%)",
                "delta_color": delta_color,
                "detail_html": (
                    f"20일선: <b>${ma20:,.2f}</b> ({gap_sign}{gap_pct:.2f}%)<br>"
                    f"20일선 위 빨강 · 아래 초록 | {as_of}"
                ),
                "as_of_date": as_of,
                "latest_close": latest,
                "ma20": ma20,
                "ma50": None,
                "ma200": None,
                "rsi14": None,
                "df": df,
                "error_message": None,
            }
        )
    except Exception as exc:  # noqa: BLE001
        records.append(_make_error_record("xlp", "core", "XLP 필수소비재 지수", "XLP", exc))

    # 6) [신규] 신용 위험 필터 (HYG / IEF)
    try:
        _, hyg_df = get_series("hyg", ["HYG"])
        _, ief_df = get_series("ief", ["IEF"])
        df = _build_ratio_df(hyg_df, ief_df)
        df["MA20"] = df["Close"].rolling(window=20).mean()
        latest, diff, pct, delta_color, sign, as_of = _daily_change(df)
        ma20 = float(df["MA20"].iloc[-1])
        if pd.isna(ma20):
            raise ValueError("20일 이동평균선 계산에 필요한 데이터가 부족합니다.")
        gap_pct = (latest - ma20) / ma20 * 100.0
        gap_sign = "+" if gap_pct >= 0 else ""
        if latest >= ma20:
            signal, status_text = "green", "안전"
        else:
            signal, status_text = "red", "신용경계"
        records.append(
            {
                "key": "hyg_ief",
                "group": "extra",
                "title": "신용 위험 필터",
                "ticker_used": "HYG / IEF",
                "signal": signal,
                "status_text": status_text,
                "value_str": f"{latest:.4f}",
                "delta_str": f"{sign}{diff:.4f} ({sign}{pct:.2f}%)",
                "delta_color": delta_color,
                "detail_html": (
                    f"20일선: <b>{ma20:.4f}</b> ({gap_sign}{gap_pct:.2f}%)<br>"
                    f"20일선 위 안전 · 아래 신용경계 | {as_of}"
                ),
                "as_of_date": as_of,
                "latest_close": latest,
                "ma20": ma20,
                "ma50": None,
                "ma200": None,
                "rsi14": None,
                "df": df,
                "error_message": None,
            }
        )
    except Exception as exc:  # noqa: BLE001
        records.append(_make_error_record("hyg_ief", "extra", "신용 위험 필터", "HYG / IEF", exc))

    # 7) [신규] 달러 인덱스 (DX-Y.NYB)
    try:
        symbol, raw_df = get_series("dxy", ["DX-Y.NYB"])
        df = raw_df.copy()
        df["MA20"] = df["Close"].rolling(window=20).mean()
        latest, diff, pct, delta_color, sign, as_of = _daily_change(df)
        ma20 = float(df["MA20"].iloc[-1])
        if pd.isna(ma20):
            raise ValueError("20일 이동평균선 계산에 필요한 데이터가 부족합니다.")
        gap_pct = (latest - ma20) / ma20 * 100.0
        gap_sign = "+" if gap_pct >= 0 else ""
        # 약달러(20일선 하회) = 초록불(유동성 우호), 강달러(20일선 상회) = 빨간불(강달러 부담)
        if latest < ma20:
            signal, status_text = "green", "유동성 우호"
        else:
            signal, status_text = "red", "강달러 부담"
        records.append(
            {
                "key": "dxy",
                "group": "extra",
                "title": "달러 인덱스",
                "ticker_used": symbol,
                "signal": signal,
                "status_text": status_text,
                "value_str": f"{latest:,.2f}",
                "delta_str": f"{sign}{diff:,.2f} ({sign}{pct:.2f}%)",
                "delta_color": delta_color,
                "detail_html": (
                    f"20일선: <b>{ma20:,.2f}</b> ({gap_sign}{gap_pct:.2f}%)<br>"
                    f"20일선 아래 약달러(초록) · 위 강달러(빨강) | {as_of}"
                ),
                "as_of_date": as_of,
                "latest_close": latest,
                "ma20": ma20,
                "ma50": None,
                "ma200": None,
                "rsi14": None,
                "df": df,
                "error_message": None,
            }
        )
    except Exception as exc:  # noqa: BLE001
        records.append(_make_error_record("dxy", "extra", "달러 인덱스", "DX-Y.NYB", exc))

    # 8) [신규] 반도체 상대강도 (SOXX / QQQ)
    try:
        _, soxx_df = get_series("soxx_etf", ["SOXX"])
        _, qqq_df = get_series("qqq", ["QQQ"])
        df = _build_ratio_df(soxx_df, qqq_df)
        df["MA20"] = df["Close"].rolling(window=20).mean()
        latest, diff, pct, delta_color, sign, as_of = _daily_change(df)
        ma20 = float(df["MA20"].iloc[-1])
        if pd.isna(ma20):
            raise ValueError("20일 이동평균선 계산에 필요한 데이터가 부족합니다.")
        gap_pct = (latest - ma20) / ma20 * 100.0
        gap_sign = "+" if gap_pct >= 0 else ""
        if latest >= ma20:
            signal, status_text = "green", "반도체 주도"
        else:
            signal, status_text = "red", "상대 약세"
        records.append(
            {
                "key": "soxx_qqq",
                "group": "extra",
                "title": "반도체 상대강도",
                "ticker_used": "SOXX / QQQ",
                "signal": signal,
                "status_text": status_text,
                "value_str": f"{latest:.4f}",
                "delta_str": f"{sign}{diff:.4f} ({sign}{pct:.2f}%)",
                "delta_color": delta_color,
                "detail_html": (
                    f"20일선: <b>{ma20:.4f}</b> ({gap_sign}{gap_pct:.2f}%)<br>"
                    f"20일선 위 반도체 주도 · 아래 상대 약세 | {as_of}"
                ),
                "as_of_date": as_of,
                "latest_close": latest,
                "ma20": ma20,
                "ma50": None,
                "ma200": None,
                "rsi14": None,
                "df": df,
                "error_message": None,
            }
        )
    except Exception as exc:  # noqa: BLE001
        records.append(_make_error_record("soxx_qqq", "extra", "반도체 상대강도", "SOXX / QQQ", exc))

    updated_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    return records, updated_at


def load_all_indicators() -> tuple[list[IndicatorResult], str]:
    """캐시된 원시 데이터를 IndicatorResult 객체 목록으로 변환합니다."""
    records, updated_at = _fetch_raw_indicators()
    return [IndicatorResult(**record) for record in records], updated_at


# -----------------------------------------------------------------------------
# UI 렌더링 함수
# -----------------------------------------------------------------------------
def _build_signal_card_html(item: IndicatorResult) -> str:
    """개별 지표의 신호등 카드 HTML을 생성합니다 (마크다운 오인식 방지를 위해 한 줄 출력)."""
    style = SIGNAL_STYLES[item.signal]
    return (
        f'<div class="signal-card" style="--accent-color: {style["accent"]}; --glow-color: {style["glow"]};">'
        f"<div>"
        f'<div class="card-title">{item.title}</div>'
        f'<div class="card-ticker">{item.ticker_used}</div>'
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
    """지표 카드 목록을 지정된 반응형 그리드로 렌더링합니다."""
    cards_html = "".join(_build_signal_card_html(item) for item in items)
    st.markdown(f'<div class="{grid_class}">{cards_html}</div>', unsafe_allow_html=True)


def _build_stage_box_html(
    etf_name: str,
    etf_desc: str,
    target: IndicatorResult,
    vix: IndicatorResult,
    hyg_ief: IndicatorResult,
    prefix: str,
) -> str:
    """QLD / SOXL 3단계 분할 매수 체크리스트 박스 HTML을 생성합니다."""
    vix_ok = vix.latest_close is not None and vix.latest_close <= 25.0
    credit_ok = hyg_ief.signal == "green"

    has_target = (
        target.latest_close is not None
        and target.ma20 is not None
        and target.ma50 is not None
        and target.ma200 is not None
    )

    if has_target:
        price = target.latest_close
        ma20 = target.ma20
        ma50 = target.ma50
        ma200 = target.ma200

        above_20 = price > ma20
        above_50 = price > ma50
        golden_20_50 = ma20 > ma50
        above_200 = price > ma200

        step1_ok = vix_ok and credit_ok and above_20
        step2_ok = above_50 or golden_20_50
        step3_ok = above_200

        vix_val_txt = f"{vix.latest_close:.2f}" if vix.latest_close is not None else "오류"
        step1_detail = (
            f"VIX ≤ 25 ({vix_val_txt} {'✓' if vix_ok else '✗'}) · "
            f"HYG/IEF 초록불 ({'✓' if credit_ok else '✗'}) · "
            f"현재가 &gt; 20일선 ({prefix}{price:,.2f} vs {prefix}{ma20:,.2f} {'✓' if above_20 else '✗'})"
        )
        step2_detail = (
            f"현재가 &gt; 50일선 ({prefix}{price:,.2f} vs {prefix}{ma50:,.2f} {'✓' if above_50 else '✗'}) "
            f"또는 20일선 &gt; 50일선 정배열 ({'✓' if golden_20_50 else '✗'})"
        )
        step3_detail = (
            f"현재가 &gt; 200일선 ({prefix}{price:,.2f} vs {prefix}{ma200:,.2f} {'✓' if above_200 else '✗'})"
        )
    else:
        step1_ok = step2_ok = step3_ok = False
        step1_detail = step2_detail = step3_detail = "기준 지수 데이터를 불러오지 못했습니다."

    met_count = sum([step1_ok, step2_ok, step3_ok])
    if step1_ok and step2_ok and step3_ok:
        stage_label = "3단계 매수 구간 (추세 완성)"
        stage_accent = "#4ADE80"
        stage_bg = "rgba(74, 222, 128, 0.16)"
    elif step1_ok and step2_ok:
        stage_label = "2단계 매수 구간 (확신)"
        stage_accent = "#4ADE80"
        stage_bg = "rgba(74, 222, 128, 0.14)"
    elif step1_ok:
        stage_label = "1단계 매수 구간 (탐색)"
        stage_accent = "#FACC15"
        stage_bg = "rgba(250, 204, 21, 0.16)"
    elif met_count > 0:
        stage_label = f"경계 / 관망 (충족 {met_count}/3)"
        stage_accent = "#FACC15"
        stage_bg = "rgba(250, 204, 21, 0.14)"
    else:
        stage_label = "관망 구간 (0/3 충족)"
        stage_accent = "#F87171"
        stage_bg = "rgba(248, 113, 113, 0.16)"

    steps = [
        ("1차 매수 (탐색)", step1_ok, step1_detail),
        ("2차 매수 (확신)", step2_ok, step2_detail),
        ("3차 매수 (추세 완성)", step3_ok, step3_detail),
    ]

    step_rows_html = ""
    for step_name, passed, cond_text in steps:
        icon = "✅" if passed else "❌"
        row_border = "rgba(74, 222, 128, 0.45)" if passed else "rgba(148, 163, 184, 0.25)"
        row_title = "#4ADE80" if passed else "#94A3B8"
        step_rows_html += (
            f'<div class="step-row" style="--row-border: {row_border}; --row-title: {row_title};">'
            f'<div class="step-icon">{icon}</div>'
            f'<div class="step-body">'
            f'<div class="step-name">{step_name}</div>'
            f'<div class="step-cond">{cond_text}</div>'
            f"</div>"
            f"</div>"
        )

    rsi_badge = f" · RSI(14): {target.rsi14:.1f}" if target.rsi14 is not None else ""
    return (
        f'<div class="stage-card" style="--stage-accent: {stage_accent}; --stage-bg: {stage_bg};">'
        f'<div class="stage-header">'
        f"<div>"
        f'<div class="stage-title">{etf_name}</div>'
        f'<div class="stage-subtitle">{etf_desc} ({target.ticker_used}){rsi_badge}</div>'
        f"</div>"
        f'<div class="stage-badge">{stage_label}</div>'
        f"</div>"
        f'<div class="step-list">{step_rows_html}</div>'
        f"</div>"
    )


def render_split_buy_section(indicator_map: dict[str, IndicatorResult]) -> None:
    """QLD / SOXL 3단계 분할 매수 신호 요약 섹션을 렌더링합니다."""
    st.subheader("🎯 QLD / SOXL 3단계 분할 매수 신호")
    qld_html = _build_stage_box_html(
        etf_name="QLD (나스닥100 2배)",
        etf_desc="기준 지수: QQQ",
        target=indicator_map["qqq"],
        vix=indicator_map["vix"],
        hyg_ief=indicator_map["hyg_ief"],
        prefix="$",
    )
    soxl_html = _build_stage_box_html(
        etf_name="SOXL (반도체 3배)",
        etf_desc="기준 지수: 필라델피아 반도체",
        target=indicator_map["sox"],
        vix=indicator_map["vix"],
        hyg_ief=indicator_map["hyg_ief"],
        prefix="",
    )
    st.markdown(f'<div class="stage-grid">{qld_html}{soxl_html}</div>', unsafe_allow_html=True)


def render_ma_chart(item: IndicatorResult, months: Optional[int], close_color: str) -> None:
    """종가와 20일·50일·200일 이동평균선이 함께 표시되는 인터랙티브 라인 차트를 렌더링합니다."""
    st.subheader(f"{item.title} ({item.ticker_used})")

    required_cols = {"Close", "MA20", "MA50", "MA200"}
    if item.df is None or not required_cols.issubset(item.df.columns):
        st.error(item.error_message or "차트를 그릴 데이터가 없습니다.")
        return

    plot_df = item.df[["Close", "MA20", "MA50", "MA200"]].copy().reset_index()
    if months is not None:
        cutoff = plot_df["Date"].max() - pd.DateOffset(months=months)
        plot_df = plot_df[plot_df["Date"] >= cutoff]

    plot_df = plot_df.rename(
        columns={
            "Close": "종가",
            "MA20": "20일선",
            "MA50": "50일선",
            "MA200": "200일선",
        }
    )
    long_df = plot_df.melt(
        id_vars=["Date"],
        value_vars=["종가", "20일선", "50일선", "200일선"],
        var_name="구분",
        value_name="가격",
    ).dropna(subset=["가격"])

    domain = ["종가", "20일선", "50일선", "200일선"]
    colors = [close_color, "#22C55E", "#F59E0B", "#EF4444"]
    dashes = [[1, 0], [1, 0], [1, 0], [6, 4]]

    chart = (
        alt.Chart(long_df)
        .mark_line(strokeWidth=2.0)
        .encode(
            x=alt.X("Date:T", title="날짜", axis=alt.Axis(format="%Y-%m")),
            y=alt.Y("가격:Q", title="가격 / 지수", scale=alt.Scale(zero=False)),
            color=alt.Color(
                "구분:N",
                scale=alt.Scale(domain=domain, range=colors),
                legend=alt.Legend(orient="top", title=None),
            ),
            strokeDash=alt.StrokeDash(
                "구분:N",
                scale=alt.Scale(domain=domain, range=dashes),
                legend=None,
            ),
            tooltip=[
                alt.Tooltip("Date:T", title="날짜", format="%Y-%m-%d"),
                alt.Tooltip("구분:N", title="구분"),
                alt.Tooltip("가격:Q", title="수치", format=",.2f"),
            ],
        )
        .properties(height=380)
        .interactive()
    )

    st.altair_chart(chart, use_container_width=True)


# -----------------------------------------------------------------------------
# 메인 화면 구성
# -----------------------------------------------------------------------------
def main() -> None:
    # 상단 헤더 및 새로고침 버튼
    header_col, btn_col = st.columns([5, 1.3], vertical_alignment="bottom")
    with header_col:
        st.title("🚦 미국 증시 핵심 지표 신호등 대시보드")
        st.caption("Yahoo Finance 최근 3년 일봉 데이터 기준 · QLD / SOXL 추세 전환 분할 매매 가이드")
    with btn_col:
        if st.button("🔄 데이터 새로고침", use_container_width=True, type="primary"):
            st.cache_data.clear()
            st.rerun()

    with st.spinner("최근 3년 미국 증시 데이터를 불러오는 중입니다..."):
        indicators, updated_at = load_all_indicators()

    # 종합 신호 요약 바 (전체 8개 지표 기준)
    green_cnt = sum(1 for x in indicators if x.signal == "green")
    yellow_cnt = sum(1 for x in indicators if x.signal == "yellow")
    red_cnt = sum(1 for x in indicators if x.signal == "red")

    summary_html = (
        '<div class="summary-bar">'
        "<strong>📊 전체 신호등 요약 (8개)</strong>"
        f'<span class="summary-pill" style="background:{SIGNAL_STYLES["green"]["pill_bg"]}; color:{SIGNAL_STYLES["green"]["accent"]};">'
        f"🟢 초록불 {green_cnt}개</span>"
        f'<span class="summary-pill" style="background:{SIGNAL_STYLES["yellow"]["pill_bg"]}; color:{SIGNAL_STYLES["yellow"]["accent"]};">'
        f"🟡 노란불 {yellow_cnt}개</span>"
        f'<span class="summary-pill" style="background:{SIGNAL_STYLES["red"]["pill_bg"]}; color:{SIGNAL_STYLES["red"]["accent"]};">'
        f"🔴 빨간불 {red_cnt}개</span>"
        f'<span style="margin-left:auto; color:#CBD5E1; font-size:0.84rem;">마지막 업데이트: {updated_at}</span>'
        "</div>"
    )
    st.markdown(summary_html, unsafe_allow_html=True)

    # 1줄: 기존 핵심 신호등 5개 (^VIX, ^TNX, QQQ, ^SOX, XLP)
    core_items = [x for x in indicators if x.group == "core"]
    extra_items = [x for x in indicators if x.group == "extra"]

    st.markdown('<div class="section-label">📌 핵심 시장 지표 (5)</div>', unsafe_allow_html=True)
    render_signal_grid(core_items, "signal-grid-5")

    st.divider()

    # 2줄: 추세 전환 분할 매매용 신규 신호등 3개 (HYG/IEF, DX-Y.NYB, SOXX/QQQ)
    st.markdown(
        '<div class="section-label">🧭 추세 전환 & 유동성 보조 필터 (3)</div>',
        unsafe_allow_html=True,
    )
    render_signal_grid(extra_items, "signal-grid-3")

    st.divider()

    # QLD / SOXL 3단계 분할 매수 신호 체크리스트
    indicator_map = {item.key: item for item in indicators}
    render_split_buy_section(indicator_map)

    st.divider()

    # 하단: QQQ & ^SOX 종가 + 20일·50일·200일 이동평균선 차트
    chart_header_col, range_col = st.columns([3.5, 2], vertical_alignment="center")
    with chart_header_col:
        st.header("📈 주요 지수 종가 & 이동평균선 (20 / 50 / 200일)")
    with range_col:
        period_choice = st.radio(
            "차트 표시 기간",
            options=["전체 (3년)", "최근 1년", "최근 6개월"],
            horizontal=True,
            label_visibility="collapsed",
        )

    months_map = {"전체 (3년)": None, "최근 1년": 12, "최근 6개월": 6}
    selected_months = months_map[period_choice]

    left_chart_col, right_chart_col = st.columns(2, gap="large")
    with left_chart_col:
        render_ma_chart(indicator_map["qqq"], months=selected_months, close_color="#38BDF8")
    with right_chart_col:
        render_ma_chart(indicator_map["sox"], months=selected_months, close_color="#A78BFA")

    # 하단 안내 문구
    with st.expander("ℹ️ 지표 및 신호등 / 분할 매수 기준 안내"):
        st.markdown(
            """
            **1. 핵심 시장 지표 (상단 1줄)**
            - **VIX 지수 (`^VIX`)**: 종가 ≤ 25 → 🟢 안전 / 종가 > 25 → 🔴 경고
            - **미국 10년물 국채 금리 (`^TNX`)**: 종가 ≤ 4.7% → 🟢 안전 / 4.7% 초과 ~ 5.0% 미만 → 🟡 안정 / 5.0% 이상 → 🔴 경고
            - **나스닥100 (`QQQ`)**: 종가 ≥ 200일선 → 🟢 상승추세 / 미만 → 🔴 하락추세 *(하단 RSI 14일 병기)*
            - **필라델피아 반도체 지수 (`^SOX`)**: 종가 ≥ 200일선 → 🟢 상승추세 / 미만 → 🔴 하락추세 *(하단 RSI 14일 병기, 조회 실패 시 `SOXX` 대체)*
            - **XLP 필수소비재 지수 (`XLP`)**: 종가 ≥ 20일선 → 🔴 상승추세 / 미만 → 🟢 하락추세

            **2. 추세 전환 & 유동성 보조 필터 (2줄)**
            - **신용 위험 필터 (`HYG / IEF`)**: 비율 ≥ 20일선 → 🟢 안전 / 미만 → 🔴 신용경계
            - **달러 인덱스 (`DX-Y.NYB`)**: 종가 < 20일선(약달러) → 🟢 유동성 우호 / 종가 ≥ 20일선(강달러) → 🔴 강달러 부담
            - **반도체 상대강도 (`SOXX / QQQ`)**: 비율 ≥ 20일선 → 🟢 반도체 주도 / 미만 → 🔴 상대 약세

            **3. QLD / SOXL 3단계 분할 매수 신호**
            - **1차 매수 (탐색)**: `VIX ≤ 25` **AND** `HYG/IEF 초록불` **AND** `현재가 > 20일선`
            - **2차 매수 (확신)**: `현재가 > 50일선` **OR** `20일선 > 50일선 (정배열)`
            - **3차 매수 (추세 완성)**: `현재가 > 200일선`
            """
        )


if __name__ == "__main__":
    main()
