#!/usr/bin/env python3
"""
경제 대시보드 시장 데이터 수집 스크립트
"""

import json
import math
import os
from datetime import datetime

import pytz
import requests
import yfinance as yf

FRED_OBSERVATIONS_URL = "https://api.stlouisfed.org/fred/series/observations"
KR_RATE_PATH = "data/kr_rate.json"

def get_price_data(ticker_str: str) -> dict | None:
    """yfinance로 현재가 / 전일비 / 등락률 조회"""
    try:
        # "5d" 는 연휴 무렵 원자재 선물에서 빈 값이 오는 경우가 있다(2027-01-01) → 넉넉히 조회하고 마지막 두 종가만 사용
        hist = yf.Ticker(ticker_str).history(period="1mo")
        # 한국 종목은 장 시작 전에 당일 행이 종가 NaN 으로 붙어 오는 경우가 있다 → 빈 행 제외
        hist = hist.dropna(subset=["Close"])
        if len(hist) < 2:
            return None
        current = float(hist["Close"].iloc[-1])
        prev    = float(hist["Close"].iloc[-2])
        change  = current - prev
        change_pct = (change / prev * 100) if prev else 0.0
        return {
            "price":      round(current,    4),
            "change":     round(change,     4),
            "change_pct": round(change_pct, 4),
            "date":       hist.index[-1].strftime("%Y-%m-%d"),   # 현재가(마지막 종가)의 날짜
        }
    except Exception as e:
        print(f"  [WARN] {ticker_str}: {e}")
        return None


def vix_to_fear_greed(vix: float) -> int:
    """VIX → 0-100 공포탐욕 점수 (역상관 선형 변환)
    VIX 10 → 100(극도의 탐욕), VIX 45 → 0(극도의 공포)
    """
    score = 100 - (vix - 10) * (100 / 35)
    return max(0, min(100, int(score)))


def fg_label(value: int) -> str:
    if value <= 24: return "극도의 공포"
    if value <= 44: return "공포"
    if value <= 55: return "중립"
    if value <= 75: return "탐욕"
    return "극도의 탐욕"


def entry(d: dict | None, key: str = "price") -> dict:
    """None-safe 데이터 딕셔너리 생성"""
    if d:
        return {"price": d["price"], "change": d["change"], "change_pct": d["change_pct"]}
    return {"price": None, "change": None, "change_pct": None}


def index_entry(d: dict | None) -> dict:
    if d:
        return {"value": d["price"], "change": d["change"], "change_pct": d["change_pct"]}
    return {"value": None, "change": None, "change_pct": None}


def get_52w_high(ticker_str: str) -> dict:
    """최근 1년 일봉의 장중 고가(High) 최댓값과 그 날짜"""
    empty = {"high_52w": None, "high_52w_date": None}
    try:
        hist = yf.Ticker(ticker_str).history(period="1y").dropna(subset=["High"])
        if hist.empty:
            return empty
        return {
            "high_52w":      round(float(hist["High"].max()), 4),
            "high_52w_date": hist["High"].idxmax().strftime("%Y-%m-%d"),
        }
    except Exception as e:
        print(f"  [WARN] {ticker_str} 52주 고점: {e}")
        return empty


def index_with_high(ticker_str: str) -> dict:
    """지수 현재값 + 52주 고점 대비 하락률(from_high_pct, 0 이하)"""
    raw = get_price_data(ticker_str)
    e = index_entry(raw)
    e.update(get_52w_high(ticker_str))
    value, high = e["value"], e["high_52w"]
    if value is not None and high:
        # 현재가가 기존 고점을 넘은 경우 현재가가 고점 — 날짜도 현재가 날짜로 갱신
        if value > high:
            e["high_52w"] = value
            e["high_52w_date"] = raw.get("date")
            high = value
        e["from_high_pct"] = round((value / high - 1) * 100, 2)
    else:
        e["from_high_pct"] = None
    return e


# ============================================================
# 거시 지표 (FRED API)
# ============================================================

def fred_observations(series_id: str, limit: int = 5) -> list[dict] | None:
    """FRED에서 최신순 관측치 목록을 가져온다. 결측치(".")는 제외. 실패 시 None."""
    api_key = os.environ.get("FRED_API_KEY")
    if not api_key:
        print(f"  [WARN] FRED_API_KEY 미설정 — {series_id} 스킵")
        return None
    try:
        resp = requests.get(
            FRED_OBSERVATIONS_URL,
            params={
                "series_id": series_id,
                "api_key": api_key,
                "file_type": "json",
                "sort_order": "desc",
                "limit": limit,
            },
            timeout=10,
        )
        resp.raise_for_status()
        obs = resp.json().get("observations", [])
        return [o for o in obs if o.get("value") not in (None, ".")]
    except Exception as e:
        print(f"  [WARN] FRED {series_id} 호출 실패: {e}")
        return None


def fred_latest_change(series_id: str) -> tuple[float | None, float | None]:
    """최근 2개 관측치의 (현재값, 직전값)을 반환. 실패 시 (None, None)."""
    obs = fred_observations(series_id, limit=5)
    if not obs or len(obs) < 2:
        return None, None
    return round(float(obs[0]["value"]), 4), round(float(obs[1]["value"]), 4)


def fred_cpi_yoy() -> tuple[float | None, float | None]:
    """CPIAUCSL(월간 지수)로 전년동월비 %를 직접 계산. (현재 YoY, 직전월 YoY) 반환."""
    obs = fred_observations("CPIAUCSL", limit=20)
    if not obs or len(obs) < 14:
        return None, None
    values = [float(o["value"]) for o in obs]
    current_yoy = (values[0] - values[12]) / values[12] * 100
    prev_yoy    = (values[1] - values[13]) / values[13] * 100
    return round(current_yoy, 2), round(prev_yoy, 2)


def load_kr_rate() -> dict | None:
    """data/kr_rate.json에서 한국은행 기준금리 수동 값을 읽는다."""
    try:
        with open(KR_RATE_PATH, encoding="utf-8") as f:
            return json.load(f)
    except Exception as e:
        print(f"  [WARN] {KR_RATE_PATH} 읽기 실패: {e}")
        return None


def interpret_us_rate(v: float) -> str:
    if v >= 4.5: return "고금리 기조"
    if v >= 3.5: return "중립 수준"
    return "완화적"


def interpret_us_10y(v: float) -> str:
    if v >= 4.5: return "장기 금리 부담 구간"
    if v >= 3.5: return "보통 수준"
    return "낮은 수준"


def interpret_cpi(v: float) -> str:
    if v >= 3: return "목표(2%) 상회, 인플레 압력 존재"
    if v >= 2: return "목표 근접"
    return "저물가 구간"


def interpret_unemployment(v: float) -> str:
    if v >= 4.5: return "고용 둔화 신호"
    if v >= 3.5: return "안정적"
    return "완전고용 근접"


def interpret_kr_rate(kr_rate: float, us_rate: float) -> str:
    diff = us_rate - kr_rate
    status = "역전" if diff > 0 else "정상"
    return f"한미 금리차 {abs(diff):.2f}%p, {status} 구간"


def macro_entry(value, prev, interpretation: str | None) -> dict:
    return {"value": value, "prev": prev, "interpretation": interpretation}


def collect_macro_indicators() -> dict:
    print("  거시 지표 수집 중 (FRED)...")

    us_rate, us_rate_prev = fred_latest_change("DFEDTARU")
    us_10y, us_10y_prev = fred_latest_change("DGS10")
    us_cpi_yoy, us_cpi_yoy_prev = fred_cpi_yoy()
    us_unemployment, us_unemployment_prev = fred_latest_change("UNRATE")

    kr_rate_data = load_kr_rate()
    kr_rate = kr_rate_data.get("rate") if kr_rate_data else None

    return {
        "us_rate": macro_entry(
            us_rate, us_rate_prev,
            interpret_us_rate(us_rate) if us_rate is not None else None,
        ),
        "us_10y": macro_entry(
            us_10y, us_10y_prev,
            interpret_us_10y(us_10y) if us_10y is not None else None,
        ),
        "us_cpi_yoy": macro_entry(
            us_cpi_yoy, us_cpi_yoy_prev,
            interpret_cpi(us_cpi_yoy) if us_cpi_yoy is not None else None,
        ),
        "us_unemployment": macro_entry(
            us_unemployment, us_unemployment_prev,
            interpret_unemployment(us_unemployment) if us_unemployment is not None else None,
        ),
        "kr_rate": {
            "value": kr_rate,
            "effective_date": kr_rate_data.get("effective_date") if kr_rate_data else None,
            "interpretation": (
                interpret_kr_rate(kr_rate, us_rate)
                if kr_rate is not None and us_rate is not None else None
            ),
        },
    }


# ============================================================
# 종합 시장 진단 (규칙 기반, Claude API 미사용)
# ============================================================

_TIGHTENING_PHRASES = {
    "고금리 기조",
    "장기 금리 부담 구간",
    "목표(2%) 상회, 인플레 압력 존재",
    "완전고용 근접",
}
_EASING_PHRASES = {
    "완화적",
    "낮은 수준",
    "저물가 구간",
    "고용 둔화 신호",
}


def classify_signal(interpretation: str) -> str:
    """지표 해석 문구 → 긴축 신호 / 완화 신호 / 중립"""
    if interpretation in _TIGHTENING_PHRASES:
        return "긴축 신호"
    if interpretation in _EASING_PHRASES:
        return "완화 신호"
    return "중립"


def diagnose_market(macro: dict) -> dict:
    """macro_indicators를 규칙 기반으로 집계해 국면 태그 + 요약 문장 생성."""
    if all(ind.get("value") is None for ind in macro.values()):
        return {"phase": "데이터 없음", "summary": "지표 수집 실패"}

    signals = [
        classify_signal(ind["interpretation"])
        for ind in macro.values()
        if ind.get("value") is not None and ind.get("interpretation")
    ]
    tighten = signals.count("긴축 신호")
    ease = signals.count("완화 신호")

    if tighten > ease:
        phase = "긴축 국면"
    elif ease > tighten:
        phase = "완화 기대"
    else:
        phase = "관망세"

    def fmt(v: float | None) -> str:
        return f"{v:.2f}" if v is not None else "N/A"

    us_rate    = macro.get("us_rate", {}).get("value")
    kr_rate    = macro.get("kr_rate", {}).get("value")
    cpi        = macro.get("us_cpi_yoy", {}).get("value")
    cpi_interp = macro.get("us_cpi_yoy", {}).get("interpretation")
    gap = round(us_rate - kr_rate, 2) if us_rate is not None and kr_rate is not None else None

    summary = (
        f"현재는 {phase} 구간입니다. "
        f"미국 기준금리 {fmt(us_rate)}%, 한국 기준금리 {fmt(kr_rate)}%로 "
        f"금리차 {fmt(gap)}%p이며, "
        f"CPI는 {fmt(cpi)}%로 {cpi_interp or '데이터 없음'} 상태입니다."
    )

    return {"phase": phase, "summary": summary}


def main() -> None:
    kst = pytz.timezone("Asia/Seoul")
    updated_at = datetime.now(kst).strftime("%Y-%m-%d %H:%M KST")
    print(f"[{updated_at}] 데이터 수집 시작")

    print("  환율 수집 중...")
    ex_raw = get_price_data("USDKRW=X")
    exchange_rate = {
        "usd_krw":    ex_raw["price"]      if ex_raw else None,
        "change":     ex_raw["change"]     if ex_raw else None,
        "change_pct": ex_raw["change_pct"] if ex_raw else None,
    }

    print("  미국 지수 수집 중...")
    indices = {
        "sp500":  index_with_high("^GSPC"),
        "nasdaq": index_with_high("^IXIC"),
        "dow":    index_with_high("^DJI"),
    }

    print("  한국 지수 수집 중...")
    indices["kospi"]  = index_with_high("^KS11")
    indices["kosdaq"] = index_with_high("^KQ11")

    print("  원자재 수집 중...")
    commodities = {
        "gold":        entry(get_price_data("GC=F")),
        "silver":      entry(get_price_data("SI=F")),
        "crude_oil":   entry(get_price_data("CL=F")),
        "natural_gas": entry(get_price_data("NG=F")),
    }

    print("  VIX 수집 중...")
    vix_raw = get_price_data("^VIX")
    vix = index_entry(vix_raw)
    if vix_raw:
        fg_val = vix_to_fear_greed(vix_raw["price"])
        fear_greed = {"value": fg_val, "label": fg_label(fg_val)}
    else:
        fear_greed = {"value": None, "label": None}

    macro_indicators = collect_macro_indicators()
    market_diagnosis = diagnose_market(macro_indicators)

    data = {
        "updated_at":        updated_at,
        "exchange_rate":     exchange_rate,
        "indices":           indices,
        "commodities":       commodities,
        "vix":               vix,
        "fear_greed":        fear_greed,
        "macro_indicators":  macro_indicators,
        "market_diagnosis":  market_diagnosis,
        "briefing":          "",   # generate_comments.py가 채움
    }

    # NaN/Infinity 는 브라우저가 JSON 으로 읽지 못해 대시보드 전체가 멈춘다 → null 로 저장
    data, n_fixed = _replace_nan(data)
    if n_fixed:
        print(f"  [WARN] NaN/Infinity 값 {n_fixed}개를 null 로 바꿔 저장합니다.")

    os.makedirs("data", exist_ok=True)
    with open("data/market_data.json", "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2, allow_nan=False)

    print(f"완료: data/market_data.json 저장 ({updated_at})")


def _replace_nan(obj) -> tuple[object, int]:
    """dict/list 안의 NaN·Infinity 를 None 으로 바꾼다. (결과, 바꾼 개수)"""
    if isinstance(obj, float) and not math.isfinite(obj):
        return None, 1
    if isinstance(obj, dict):
        total, out = 0, {}
        for k, v in obj.items():
            out[k], n = _replace_nan(v)
            total += n
        return out, total
    if isinstance(obj, list):
        total, out = 0, []
        for v in obj:
            nv, n = _replace_nan(v)
            out.append(nv)
            total += n
        return out, total
    return obj, 0


if __name__ == "__main__":
    main()
