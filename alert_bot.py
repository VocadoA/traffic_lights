from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import io
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
from typing import Optional


def _ensure_ascii_ca_bundle() -> None:
    """Windows 한글 경로에서 curl_cffi(yfinance) SSL 오류(curl 77)를 방지합니다."""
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

import numpy as np
import pandas as pd
import requests
import yfinance as yf

try:
    from zoneinfo import ZoneInfo

    US_EASTERN = ZoneInfo("America/New_York")
except Exception:  # noqa: BLE001
    US_EASTERN = timezone(timedelta(hours=-5))

KST = timezone(timedelta(hours=9))
BASE_DIR = Path(__file__).resolve().parent
ENV_FILE_PATH = BASE_DIR / ".env"
PRICE_CONFIG_PATH = BASE_DIR / "box_levels.json"
STATE_FILE_PATH = BASE_DIR / "alert_state.json"
FRED_CSV_BASE = "https://fred.stlouisfed.org/graph/fredgraph.csv?id="

# 전략 기준 상수 (app.py와 동일)
TNX_KILL_SWITCH = 5.25
REAL10Y_KILL_SWITCH = 3.0
VIX_ENTRY_MAX = 24.0
VIX_BLOCK_MIN = 26.0
VOLUME_BREAKOUT_MULT = 1.20
DEFAULT_COOLDOWN_MINUTES = 180  # 동일 경보 중복 방지 쿨다운 (3시간)

DEFAULT_PRICE_CONFIG: dict[str, float] = {
    "qqq_track_b_low": 608.00,
    "qqq_track_b_high": 615.00,
    "qqq_pivot_mid": 647.00,
    "qqq_box_high": 672.00,
    "soxx_track_b_low": 123.40,
    "soxx_track_b_high": 125.00,
    "soxx_pivot_mid": 135.00,
    "soxx_box_high": 146.00,
    "brent_warn": 92.00,
    "brent_alert": 95.00,
}


# -----------------------------------------------------------------------------
# 환경 설정 & 상태 파일 유틸리티
# -----------------------------------------------------------------------------
def _read_dotenv(path: Path) -> dict[str, str]:
    vals: dict[str, str] = {}
    if not path.exists():
        return vals
    for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        vals[k.strip()] = v.strip().strip('"').strip("'")
    return vals


def _load_telegram_credentials() -> tuple[str, str]:
    dotenv = _read_dotenv(ENV_FILE_PATH)
    token = os.environ.get("TELEGRAM_BOT_TOKEN") or dotenv.get("TELEGRAM_BOT_TOKEN", "")
    chat_id = os.environ.get("TELEGRAM_CHAT_ID") or dotenv.get("TELEGRAM_CHAT_ID", "")
    return token.strip(), chat_id.strip()


def _load_price_config() -> dict[str, float]:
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


def _load_state() -> dict[str, str]:
    if not STATE_FILE_PATH.exists():
        return {}
    try:
        raw = json.loads(STATE_FILE_PATH.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def _save_state(state: dict[str, str]) -> None:
    STATE_FILE_PATH.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


def _should_fire(state: dict[str, str], key: str, now: datetime, cooldown_min: int) -> bool:
    prev_iso = state.get(key)
    if not prev_iso:
        return True
    try:
        prev_dt = datetime.fromisoformat(prev_iso)
        return (now - prev_dt) >= timedelta(minutes=cooldown_min)
    except Exception:  # noqa: BLE001
        return True


def send_telegram(message: str, dry_run: bool = False) -> bool:
    """텔레그램 봇으로 HTML 메시지를 전송합니다."""
    if dry_run:
        print("=== [DRY-RUN TELEGRAM MESSAGE] ===")
        print(message)
        print("==================================")
        return True

    token, chat_id = _load_telegram_credentials()
    if not token or not chat_id:
        print("[ERROR] TELEGRAM_BOT_TOKEN 또는 TELEGRAM_CHAT_ID가 설정되지 않았습니다.", file=sys.stderr)
        return False

    url = f"https://api.telegram.org/bot{token}/sendMessage"
    resp = requests.post(
        url,
        json={
            "chat_id": chat_id,
            "text": message,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        },
        timeout=15,
    )
    if resp.status_code != 200:
        print(f"[ERROR] 텔레그램 발송 실패 ({resp.status_code}): {resp.text}", file=sys.stderr)
        return False
    return True


# -----------------------------------------------------------------------------
# 데이터 수집 (yfinance + FRED · 토스 API 불필요)
# -----------------------------------------------------------------------------
def _download_fred_latest(series_id: str) -> tuple[Optional[float], Optional[float], str]:
    """FRED 공개 CSV에서 최신값·전일값·기준일을 가져옵니다."""
    try:
        resp = requests.get(f"{FRED_CSV_BASE}{series_id}", timeout=12)
        resp.raise_for_status()
        raw = pd.read_csv(io.StringIO(resp.text))
        if raw.shape[1] < 2:
            return None, None, "-"
        d_col, v_col = raw.columns[0], raw.columns[1]
        raw[v_col] = pd.to_numeric(raw[v_col], errors="coerce")
        raw = raw.dropna(subset=[d_col, v_col])
        if raw.empty:
            return None, None, "-"
        latest = float(raw[v_col].iloc[-1])
        prev = float(raw[v_col].iloc[-2]) if len(raw) >= 2 else latest
        as_of = str(raw[d_col].iloc[-1])
        return latest, prev, as_of
    except Exception:  # noqa: BLE001
        return None, None, "-"


def _fetch_intraday_quote(ticker: str, prepost: bool = True) -> Optional[dict]:
    """전일 일봉 종가 대비 현재(장중·프리/애프터·선물 포함) 등락률을 계산합니다."""
    try:
        daily = yf.download(ticker, period="10d", interval="1d", auto_adjust=False, progress=False)
        if daily is None or daily.empty:
            return None
        if isinstance(daily.columns, pd.MultiIndex):
            daily = daily.xs(ticker, axis=1, level=-1) if ticker in daily.columns.get_level_values(-1) else daily.droplevel(0, axis=1)
        closes = daily["Close"].dropna().astype(float)
        if len(closes) < 2:
            return None

        # 기본값: 일봉 최신 vs 직전 종가
        latest_price = float(closes.iloc[-1])
        prev_close = float(closes.iloc[-2])
        latest_date = pd.Timestamp(closes.index[-1]).normalize()

        # 분봉(prepost 포함)으로 최신 체결가 보강
        try:
            intra = yf.download(ticker, period="2d", interval="5m", prepost=prepost, auto_adjust=False, progress=False)
            if intra is not None and not intra.empty:
                if isinstance(intra.columns, pd.MultiIndex):
                    intra = intra.xs(ticker, axis=1, level=-1) if ticker in intra.columns.get_level_values(-1) else intra.droplevel(0, axis=1)
                ic = intra["Close"].dropna().astype(float)
                if not ic.empty:
                    live_p = float(ic.iloc[-1])
                    live_ts = pd.Timestamp(ic.index[-1])
                    live_day = live_ts.tz_localize(None).normalize() if live_ts.tzinfo else live_ts.normalize()
                    latest_price = live_p
                    # 분봉이 일봉 마지막 날보다 새로운 거래일이면 일봉 마지막 종가를 전일 종가로 사용
                    if live_day > latest_date:
                        prev_close = float(closes.iloc[-1])
        except Exception:  # noqa: BLE001
            pass

        pct = ((latest_price - prev_close) / prev_close * 100.0) if prev_close != 0 else 0.0
        return {
            "ticker": ticker,
            "price": latest_price,
            "prev_close": prev_close,
            "pct": pct,
        }
    except Exception:  # noqa: BLE001
        return None


def _fetch_daily_history(tickers: list[str], period: str = "18mo") -> dict[str, pd.DataFrame]:
    """여러 티커의 일봉 시계열을 일괄 다운로드합니다."""
    raw = yf.download(
        tickers=tickers,
        period=period,
        interval="1d",
        auto_adjust=False,
        progress=False,
        group_by="ticker",
        threads=True,
    )
    out: dict[str, pd.DataFrame] = {}
    for sym in tickers:
        try:
            sub = raw[sym].copy() if isinstance(raw.columns, pd.MultiIndex) else raw.copy()
            sub = sub.dropna(subset=["Close"])
            idx = pd.DatetimeIndex(sub.index)
            if idx.tz is not None:
                idx = idx.tz_localize(None)
            sub.index = idx.normalize()
            out[sym] = sub[~sub.index.duplicated(keep="last")].sort_index()
        except Exception:  # noqa: BLE001
            continue
    return out


# -----------------------------------------------------------------------------
# 모드 1: 15~20분 간격 실시간 이상 신호 · 차단기 감시
# -----------------------------------------------------------------------------
def run_alert_check(cooldown_min: int = DEFAULT_COOLDOWN_MINUTES, dry_run: bool = False) -> int:
    now_kst = datetime.now(KST)
    now_str = now_kst.strftime("%Y-%m-%d %H:%M KST")
    cfg = _load_price_config()
    state = _load_state()
    alerts: list[tuple[str, str]] = []  # (key, message_line)

    # 1) 유가 급등 1차 경보기 (브렌트유 BZ=F 단일화: +4% 주의 / +6% 긴급 + 절대 가격선)
    brent_q = _fetch_intraday_quote("BZ=F", prepost=True)
    if brent_q:
        p, pct = brent_q["price"], brent_q["pct"]
        if pct >= 6.0:
            alerts.append(("BZ=F_up6", f"🚨 <b>[긴급] 브렌트유 +{pct:.2f}% 급등</b> (${p:,.2f}) — 지정학/인플레 쇼크 경계"))
        elif pct >= 4.0:
            alerts.append(("BZ=F_up4", f"⚠️ <b>[주의] 브렌트유 +{pct:.2f}% 급등</b> (${p:,.2f})"))

        if p >= cfg["brent_alert"]:
            alerts.append(("brent_lvl_alert", f"🚨 <b>[긴급] 브렌트유 ${cfg['brent_alert']:,.0f} 돌파</b> (현재 ${p:,.2f})"))
        elif p >= cfg["brent_warn"]:
            alerts.append(("brent_lvl_warn", f"⚠️ <b>[주의] 브렌트유 ${cfg['brent_warn']:,.0f} 도달</b> (현재 ${p:,.2f})"))

    # 2) VIX 공포 확산 경보기 (^VIX: >26 긴급 또는 VIX≥20 & +15% 주의 / +25% 긴급)
    vix_q = _fetch_intraday_quote("^VIX", prepost=False)
    if vix_q:
        vp, vpct = vix_q["price"], vix_q["pct"]
        if vp > VIX_BLOCK_MIN:
            alerts.append(("vix_block", f"🛑 <b>[긴급] VIX {vp:.2f} (&gt;26 진입 차단선 돌파)</b> ({vpct:+.1f}%)"))

        if vp >= 20.0:
            if vpct >= 25.0:
                alerts.append(("vix_up25", f"🚨 <b>[긴급] VIX 하루 +{vpct:.1f}% 폭등</b> (현재 {vp:.2f})"))
            elif vpct >= 15.0:
                alerts.append(("vix_up15", f"⚠️ <b>[주의] VIX 하루 +{vpct:.1f}% 급등</b> (현재 {vp:.2f})"))

    # 3) 포트폴리오 급락 경보 (종목별 변동성 차등 적용 + QQQ/NQ=F 중복 병합)
    qqq_q = _fetch_intraday_quote("QQQ", prepost=True)
    nq_q = _fetch_intraday_quote("NQ=F", prepost=True)

    def _nasdaq_sev(q: Optional[dict]) -> Optional[str]:
        if not q:
            return None
        if q["pct"] <= -4.0:
            return "urgent"
        if q["pct"] <= -2.5:
            return "warn"
        return None

    q_sev = _nasdaq_sev(qqq_q)
    n_sev = _nasdaq_sev(nq_q)
    if q_sev or n_sev:
        is_urgent = (q_sev == "urgent") or (n_sev == "urgent")
        nasdaq_key = "nasdaq_dn40" if is_urgent else "nasdaq_dn25"
        prefix = "🚨 <b>[긴급]" if is_urgent else "📉 <b>[주의]"
        if q_sev and n_sev:
            alerts.append(
                (
                    nasdaq_key,
                    f"{prefix} 나스닥100 급락</b> — QQQ {qqq_q['pct']:.2f}% (${qqq_q['price']:,.2f}) · NQ=F {nq_q['pct']:.2f}% ({nq_q['price']:,.2f})",
                )
            )
        elif q_sev:
            alerts.append((nasdaq_key, f"{prefix} QQQ {qqq_q['pct']:.2f}% 하락</b> (${qqq_q['price']:,.2f})"))
        else:
            alerts.append((nasdaq_key, f"{prefix} 나스닥100 선물(NQ=F) {nq_q['pct']:.2f}% 하락</b> ({nq_q['price']:,.2f}) <i>(정규장 외 선물)</i>"))

    soxx_q = _fetch_intraday_quote("SOXX", prepost=True)
    if soxx_q:
        sp, spct = soxx_q["price"], soxx_q["pct"]
        if spct <= -6.0:
            alerts.append(("SOXX_dn60", f"🚨 <b>[긴급] SOXX {spct:.2f}% 폭락</b> (${sp:,.2f})"))
        elif spct <= -4.0:
            alerts.append(("SOXX_dn40", f"📉 <b>[주의] SOXX {spct:.2f}% 급락</b> (${sp:,.2f})"))

    ks_q = _fetch_intraday_quote("^KS200", prepost=True)
    if ks_q:
        kp, kpct = ks_q["price"], ks_q["pct"]
        if kpct <= -3.5:
            alerts.append(("KS200_dn35", f"🚨 <b>[긴급] 코스피200 {kpct:.2f}% 급락</b> ({kp:,.2f})"))
        elif kpct <= -2.0:
            alerts.append(("KS200_dn20", f"📉 <b>[주의] 코스피200 {kpct:.2f}% 하락</b> ({kp:,.2f})"))

    # 4) STEP 0 비상 차단기 & 레버리지 잠금 경보 (^TNX, DFII10, T10Y2Y, KBE)
    tnx_q = _fetch_intraday_quote("^TNX", prepost=False)
    if tnx_q and tnx_q["price"] >= TNX_KILL_SWITCH:
        alerts.append(("step0_tnx", f"🛑 <b>[STEP 0 발동] 미 10년 명목금리 {tnx_q['price']:.2f}% (≥5.25%)</b>"))

    real10, _, real_dt = _download_fred_latest("DFII10")
    if real10 is not None and real10 >= REAL10Y_KILL_SWITCH:
        alerts.append(("step0_real10", f"🛑 <b>[STEP 0 발동] 미 10년 실질금리 {real10:.2f}% (≥3.0%)</b> [{real_dt}]"))

    t10y2y, _, t10_dt = _download_fred_latest("T10Y2Y")
    if t10y2y is not None and t10y2y < 0.0:
        alerts.append(("lev_t10y2y", f"🔒 <b>[레버리지 잠금] 장단기 금리차 역전 {t10y2y:+.2f}%p</b> [{t10_dt}] — QLD·SOXL 금지"))

    kbe_hist = _fetch_daily_history(["KBE"], period="14mo").get("KBE")
    if kbe_hist is not None and not kbe_hist.empty:
        kbe_c = float(kbe_hist["Close"].iloc[-1])
        kbe_hi = float(kbe_hist["Close"].tail(252).max())
        kbe_dd = (kbe_c / kbe_hi - 1.0) * 100.0 if kbe_hi > 0 else 0.0
        if kbe_dd <= -20.0:
            alerts.append(("lev_kbe", f"🟠 <b>[은행주 선행경보] KBE 52주 고점 대비 {kbe_dd:.1f}% (≤-20%)</b> — 레버리지 자동 잠금"))

    # 쿨다운 필터링 후 신규 알림만 발송
    fired: list[str] = []
    for key, line in alerts:
        if _should_fire(state, key, now_kst, cooldown_min):
            fired.append(line)
            state[key] = now_kst.isoformat()

    if not fired:
        print(f"[{now_str}] 신규 이상 경보 없음 (체크 완료)")
        return 0

    msg = (
        f"🚨 <b>미국 증시 이상 신호 경보</b>\n"
        f"<code>{now_str}</code>\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        + "\n\n".join(fired)
        + "\n━━━━━━━━━━━━━━━━━━\n"
        + "<i>※ 동일 경보 3시간 쿨다운 · yfinance/FRED</i>"
    )
    ok = send_telegram(msg, dry_run=dry_run)
    if ok and not dry_run:
        _save_state(state)
    return 0 if ok else 1


# -----------------------------------------------------------------------------
# 모드 2: 매일 아침 07:00 KST 미국 정규장 확정 종가 3분 컷 브리핑
# -----------------------------------------------------------------------------
def run_daily_briefing(dry_run: bool = False) -> int:
    now_kst = datetime.now(KST)
    cfg = _load_price_config()

    tickers = ["QQQ", "SOXX", "SPY", "HYG", "IEF", "RSP", "KBE", "SOXL", "QLD", "^VIX", "^TNX", "CL=F", "BZ=F"]
    hist = _fetch_daily_history(tickers, period="18mo")
    real10, _, real_dt = _download_fred_latest("DFII10")
    t10y2y, _, t10_dt = _download_fred_latest("T10Y2Y")

    def _last_pair(sym: str) -> tuple[Optional[float], Optional[float], str]:
        df = hist.get(sym)
        if df is None or df.empty:
            return None, None, "-"
        c = df["Close"].astype(float)
        cur = float(c.iloc[-1])
        prev = float(c.iloc[-2]) if len(c) >= 2 else cur
        pct = (cur / prev - 1.0) * 100.0 if prev else 0.0
        return cur, pct, df.index[-1].strftime("%Y-%m-%d")

    tnx_v, tnx_pct, tnx_dt = _last_pair("^TNX")
    vix_v, vix_pct, _ = _last_pair("^VIX")
    vix_df = hist.get("^VIX")
    vix_prev = float(vix_df["Close"].iloc[-2]) if vix_df is not None and len(vix_df) >= 2 else vix_v

    # HYG/IEF 계산
    hyg_green = hyg_low_hold = hyg_step1_2d = False
    hyg_str = "수신 실패"
    if "HYG" in hist and "IEF" in hist:
        m = pd.concat([hist["HYG"]["Close"].rename("H"), hist["IEF"]["Close"].rename("I")], axis=1, join="inner").dropna()
        if len(m) >= 22:
            r = m["H"] / m["I"]
            ma20 = r.rolling(20).mean()
            c1, m1, lo1 = float(r.iloc[-1]), float(ma20.iloc[-1]), float(r.iloc[-21:-1].min())
            c2, m2, lo2 = float(r.iloc[-2]), float(ma20.iloc[-2]), float(r.iloc[-22:-2].min())
            hyg_low_hold = c1 >= lo1
            hyg_green = (c1 >= m1) and hyg_low_hold
            hyg_step1_2d = (hyg_green or hyg_low_hold) and ((c2 >= m2) or (c2 >= lo2))
            emoji = "🟢" if hyg_green else ("🟡" if hyg_low_hold else "🔴")
            hyg_str = f"{emoji} {c1:.4f} (20MA {m1:.4f})"

    # KBE 계산
    kbe_bear = False
    kbe_dd_val: Optional[float] = None
    kbe_str = "수신 실패"
    if "KBE" in hist and len(hist["KBE"]) >= 20:
        kc = hist["KBE"]["Close"].astype(float)
        k_cur = float(kc.iloc[-1])
        k_hi = float(kc.tail(252).max())
        k_dd = (k_cur / k_hi - 1.0) * 100.0
        kbe_dd_val = k_dd
        k_m20 = float(kc.rolling(20).mean().iloc[-1])
        kbe_bear = k_dd <= -20.0
        k_emoji = "🔴" if kbe_bear else ("🟡" if (k_cur < k_m20 or k_dd <= -15.0) else "🟢")
        kbe_str = f"{k_emoji} ${k_cur:,.2f} (52주 {k_dd:.1f}%)"

    # STEP 0 판정 (KBE + HYG/IEF 동반 붕괴 포함)
    step0_reasons: list[str] = []
    if tnx_v is not None and tnx_v >= TNX_KILL_SWITCH:
        step0_reasons.append(f"명목금리 {tnx_v:.2f}%")
    if real10 is not None and real10 >= REAL10Y_KILL_SWITCH:
        step0_reasons.append(f"실질금리 {real10:.2f}%")
    if kbe_bear and (not hyg_green and not hyg_low_hold):
        step0_reasons.append("KBE+HYG/IEF 동반 붕괴")
    step0_ok = len(step0_reasons) == 0

    t10_inv = t10y2y is not None and t10y2y < 0.0
    lev_lock_reasons: list[str] = []
    if t10_inv:
        lev_lock_reasons.append("금리차 역전")
    if kbe_bear:
        lev_lock_reasons.append(f"KBE {kbe_dd_val:.1f}%" if kbe_dd_val is not None else "KBE ≤-20%")
    lev_locked = len(lev_lock_reasons) > 0

    # QQQ & SOXX 이평선·거래량·단계 판정
    vix_ok = vix_v is not None and vix_v <= VIX_ENTRY_MAX
    vix_2d = vix_ok and (vix_prev is not None and vix_prev <= VIX_ENTRY_MAX)

    # 상대강도 (RSP/SPY는 20일선 하회가 대형 기술주 우위=🟢, 상회가 순환매=🟡)
    def _ratio_above20(num: str, den: str, invert_color: bool = False) -> tuple[Optional[bool], str]:
        if num not in hist or den not in hist:
            return None, "-"
        mm = pd.concat([hist[num]["Close"].rename("N"), hist[den]["Close"].rename("D")], axis=1, join="inner").dropna()
        if len(mm) < 20:
            return None, "-"
        rr = mm["N"] / mm["D"]
        above = float(rr.iloc[-1]) >= float(rr.rolling(20).mean().iloc[-1])
        if invert_color:
            em = "🟡" if above else "🟢"
            lbl = "순환매" if above else "기술주 우위"
            return above, f"{em} {float(rr.iloc[-1]):.4f} ({lbl})"
        em = "🟢" if above else "🔴"
        return above, f"{em} {float(rr.iloc[-1]):.4f}"

    qqq_spy_ok, qqq_spy_txt = _ratio_above20("QQQ", "SPY")
    soxx_qqq_ok, soxx_qqq_txt = _ratio_above20("SOXX", "QQQ")
    rsp_spy_ok, rsp_spy_txt = _ratio_above20("RSP", "SPY", invert_color=True)

    def _eval_etf(sym: str, tb_hi: float, box_hi: float, is_soxx: bool) -> dict:
        df = hist.get(sym)
        if df is None or len(df) < 200:
            return {"line1": f"▸ <b>{sym}</b> 데이터 부족", "line2": "", "stage": "관망", "vol_txt": "-"}
        c = df["Close"].astype(float)
        p, prev = float(c.iloc[-1]), float(c.iloc[-2])
        pct = (p / prev - 1.0) * 100.0
        m20, m50, m200 = float(c.rolling(20).mean().iloc[-1]), float(c.rolling(50).mean().iloc[-1]), float(c.rolling(200).mean().iloc[-1])
        prev_m20 = float(c.rolling(20).mean().iloc[-2])
        above20_2d = (p > m20) and (prev > prev_m20)
        above_max = p > max(m50, m200)

        vol_txt = "-"
        if "Volume" in df.columns:
            vv = df["Volume"].dropna()
            vv = vv[vv > 0]
            if len(vv) >= 21:
                vr = float(vv.iloc[-1]) / float(vv.iloc[-21:-1].mean())
                v_ok = vr >= VOLUME_BREAKOUT_MULT
                brk = (p > m20) or (p >= box_hi)
                v_em = "🟢" if (brk and v_ok) else ("🔴" if brk else "⚪")
                vol_txt = f"{v_em} {vr:.2f}배"

        if not step0_ok:
            stg = "🛑 STEP 0 차단"
        elif vix_ok and hyg_green and above_max:
            stg = "3차 추세완성 (1배 전용)" if lev_locked else "3차 추세완성"
        elif vix_ok and hyg_green and above20_2d:
            if lev_locked:
                stg = "2차 트랙A (1배 전용)"
            elif is_soxx and not (bool(soxx_qqq_ok) and p >= box_hi):
                stg = "2차 트랙A (현물·SOXL 대기)"
            else:
                stg = f"2차 트랙A ({'SOXL' if is_soxx else 'QLD'} 1차)"
        elif p <= tb_hi:
            stg = "2차 트랙B (투매저점·1배)"
        elif vix_2d and hyg_step1_2d:
            stg = "1차 선발대 (1배 현물)"
        else:
            stg = "⏸️ 관망"

        return {
            "line1": f"▸ <b>{sym}</b>  <b>${p:,.2f}</b> ({pct:+.2f}%)",
            "line2": f"   <code>20일 ${m20:,.1f} · 50일 ${m50:,.1f} · 200일 ${m200:,.1f}</code>",
            "stage": stg,
            "vol_txt": vol_txt,
        }

    q_ev = _eval_etf("QQQ", cfg["qqq_track_b_high"], cfg["qqq_box_high"], is_soxx=False)
    s_ev = _eval_etf("SOXX", cfg["soxx_track_b_high"], cfg["soxx_box_high"], is_soxx=True)

    soxl_p, soxl_pct, _ = _last_pair("SOXL")
    qld_p, qld_pct, _ = _last_pair("QLD")
    wti_p, wti_pct, _ = _last_pair("CL=F")
    brent_p, brent_pct, _ = _last_pair("BZ=F")

    vix_badge = "🟢" if vix_ok else ("🟡" if (vix_v is not None and vix_v <= VIX_BLOCK_MIN) else "🔴")
    step0_line = "✅ 통과" if step0_ok else f"🛑 차단 ({', '.join(step0_reasons)})"
    lev_note = f"\n🔒 <b>레버리지 잠금</b> ({' · '.join(lev_lock_reasons)} → 1배 전용)" if lev_locked else ""

    tnx_txt = f"{tnx_v:.2f}%" if tnx_v is not None else "-"
    r10_txt = f"{real10:.2f}%" if real10 is not None else "-"
    t10_txt = f"{t10y2y:+.2f}%p" if t10y2y is not None else "-"
    vix_txt = f"{vix_v:.2f}" if vix_v is not None else "-"
    vix_p_txt = f"{vix_prev:.2f}" if vix_prev is not None else "-"

    lines = [
        f"🌅 <b>미국 정규장 확정 종가 브리핑</b>",
        f"<code>{now_kst.strftime('%Y-%m-%d %H:%M KST')} | 종가 {tnx_dt}</code>",
        "",
        "<blockquote>"
        f"🎯 <b>오늘의 분할매수 판정</b>\n"
        f"• QQQ  : <b>{q_ev['stage']}</b>\n"
        f"• SOXX : <b>{s_ev['stage']}</b>{lev_note}"
        "</blockquote>",
        "",
        f"🛑 <b>STEP 0 · 비상 차단기</b>  {step0_line}",
        f"• 명목 10Y: <b>{tnx_txt}</b> (&lt;5.25%)",
        f"• 실질 10Y: <b>{r10_txt}</b> (&lt;3.0%)",
        f"• 장단기차: <b>{t10_txt}</b> ({t10_dt})",
        "──────────────────",
        f"🟢 <b>STEP 1 · 진입 허가</b>",
        f"• VIX: {vix_badge} <b>{vix_txt}</b> (전일 {vix_p_txt} · ≤24)",
        f"• HYG/IEF: {hyg_str}",
        f"• 은행 KBE: {kbe_str}",
        q_ev["line1"],
        q_ev["line2"],
        s_ev["line1"],
        s_ev["line2"],
        "──────────────────",
        f"🎯 <b>STEP 2·3 · 섹터 &amp; 거래량</b>",
        f"• QQQ/SPY  : {qqq_spy_txt}",
        f"• SOXX/QQQ : {soxx_qqq_txt}",
        f"• RSP/SPY  : {rsp_spy_txt}",
        f"• 거래량(1.2x): QQQ {q_ev['vol_txt']} | SOXX {s_ev['vol_txt']}",
        "──────────────────",
        f"🚀 <b>레버리지 &amp; 🛢️ 유가</b>",
        f"• QLD  : <b>{f'${qld_p:,.2f}' if qld_p is not None else '-'}</b> ({f'{qld_pct:+.2f}%' if qld_pct is not None else '-'})",
        f"• SOXL : <b>{f'${soxl_p:,.2f}' if soxl_p is not None else '-'}</b> ({f'{soxl_pct:+.2f}%' if soxl_pct is not None else '-'})",
        f"• WTI  : <b>{f'${wti_p:,.2f}' if wti_p is not None else '-'}</b> ({f'{wti_pct:+.2f}%' if wti_pct is not None else '-'})",
        f"• 브렌트: <b>{f'${brent_p:,.2f}' if brent_p is not None else '-'}</b> ({f'{brent_pct:+.2f}%' if brent_pct is not None else '-'})",
    ]
    msg = "\n".join(lines)
    ok = send_telegram(msg, dry_run=dry_run)
    return 0 if ok else 1


def maybe_run_post_close_briefing(now_utc: Optional[datetime] = None, dry_run: bool = False) -> int:
    """미국 정규장 종료 30분 후(16:30~21:00 ET · 서머타임 자동 반영) 오늘·직전 거래일 종가가 yfinance에 정상 반영되면 1회 브리핑을 발송합니다."""
    ref_utc = now_utc if now_utc is not None else datetime.now(timezone.utc)
    ny_now = ref_utc.astimezone(US_EASTERN)

    # 미국 평일(월~금) 정규장 종료 30분 후(16:30 ET) ~ 21:00 ET 사이만 자동 발송 체크
    if ny_now.weekday() > 4:
        return 0
    ny_mins = ny_now.hour * 60 + ny_now.minute
    if not (16 * 60 + 30 <= ny_mins <= 21 * 60):
        return 0

    ny_today = ny_now.strftime("%Y-%m-%d")
    state = _load_state()
    prev_briefing_date = state.get("last_briefing_us_date")
    if prev_briefing_date == ny_today:
        return 0

    # yfinance에 오늘(ny_today) 확정 종가가 실제로 올라왔는지 확인 (휴장일 중복 발송 자동 방지)
    hist_check = _fetch_daily_history(["QQQ", "SOXX"], period="10d")
    qqq_hist = hist_check.get("QQQ")
    soxx_hist = hist_check.get("SOXX")
    if qqq_hist is None or qqq_hist.empty:
        return 0
    latest_bar_day = qqq_hist.index[-1].strftime("%Y-%m-%d")
    if latest_bar_day != ny_today:
        print(f"[{ny_now.strftime('%Y-%m-%d %H:%M ET')}] 아직 오늘({ny_today}) 확정 종가 미반영 (최신: {latest_bar_day}) — 다음 주기 대기")
        return 0
    if soxx_hist is not None and not soxx_hist.empty:
        soxx_latest = soxx_hist.index[-1].strftime("%Y-%m-%d")
        if soxx_latest != ny_today:
            print(f"[{ny_now.strftime('%Y-%m-%d %H:%M ET')}] SOXX 오늘({ny_today}) 확정 종가 미반영 (최신: {soxx_latest}) — 다음 주기 대기")
            return 0

    # 17:30 ET 이전에는 직전 브리핑 발송일이 일봉 목록에 그대로 있는지 확인 (마감 직후 전일 행 누락 방지)
    qqq_days = {idx.strftime("%Y-%m-%d") for idx in qqq_hist.index}
    soxx_days = {idx.strftime("%Y-%m-%d") for idx in soxx_hist.index} if (soxx_hist is not None and not soxx_hist.empty) else set()
    earliest_day = qqq_hist.index[0].strftime("%Y-%m-%d")
    if prev_briefing_date and (earliest_day <= prev_briefing_date < ny_today) and ny_mins < 17 * 60 + 30:
        missing_qqq = prev_briefing_date not in qqq_days
        missing_soxx = bool(soxx_days) and (prev_briefing_date not in soxx_days)
        if missing_qqq or missing_soxx:
            missing_lbl = "/".join([s for s, m in (("QQQ", missing_qqq), ("SOXX", missing_soxx)) if m])
            print(
                f"[{ny_now.strftime('%Y-%m-%d %H:%M ET')}] {missing_lbl} 직전 거래일({prev_briefing_date}) 행 일시 누락 감지 — 다음 주기 재시도"
            )
            return 0

    rc = run_daily_briefing(dry_run=dry_run)
    if rc == 0 and not dry_run:
        state = _load_state()
        state["last_briefing_us_date"] = ny_today
        _save_state(state)
    return rc


def main() -> int:
    parser = argparse.ArgumentParser(description="미국 증시 4단계 Waterfall 텔레그램 알람 & 아침 브리핑 봇")
    parser.add_argument("--mode", choices=["auto", "alert", "briefing", "test"], default="auto")
    parser.add_argument("--cooldown", type=int, default=DEFAULT_COOLDOWN_MINUTES, help="동일 경보 쿨다운(분)")
    parser.add_argument("--dry-run", action="store_true", help="텔레그램 전송 없이 콘솔 출력만 테스트")
    args = parser.parse_args()

    if args.mode == "test":
        now_str = datetime.now(KST).strftime("%Y-%m-%d %H:%M:%S KST")
        ok = send_telegram(f"✅ <b>미국 증시 알람봇 텔레그램 연결 성공!</b>\n<code>{now_str}</code>", dry_run=args.dry_run)
        return 0 if ok else 1
    if args.mode == "briefing":
        return run_daily_briefing(dry_run=args.dry_run)
    if args.mode == "alert":
        return run_alert_check(cooldown_min=args.cooldown, dry_run=args.dry_run)

    # auto 모드: 이상 신호 감시 + 미국장 종료 직후(확정 종가 반영 시) 자동 1회 브리핑
    rc1 = run_alert_check(cooldown_min=args.cooldown, dry_run=args.dry_run)
    rc2 = maybe_run_post_close_briefing(dry_run=args.dry_run)
    return 0 if (rc1 == 0 and rc2 == 0) else 1


if __name__ == "__main__":
    raise SystemExit(main())
