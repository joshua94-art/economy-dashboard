#!/usr/bin/env python3
"""
Claude API로 시장 데이터를 해석해 대시보드 문구를 생성합니다 (API 호출 1회).
  - situation        : "오늘의 상황 정리" (한 줄 요약 + 지표 조합 해석 + 지켜볼 것)
  - indicator_notes  : 지표별 "지금 주식에 무슨 뜻인지" + 호재/중립/부담 신호
  - section_comments : 한국·미국 지수 섹션 코멘트
  - briefing         : 전체 아침 브리핑
ANTHROPIC_API_KEY 환경변수가 필요합니다.

응답은 tool use(입력 스키마 강제)로 받아 JSON이 깨지지 않게 합니다.

※ 지금은 워크플로에서 꺼져 있고(if: false), 에이전트가 ai_local.py 로 직접 씁니다.
   지시문·스키마·데이터 정리(build_prompt, to_dashboard)는 ai_local.py 도 함께 씁니다.
"""

import json
import os

from usage_log import record

DATA_PATH = "data/market_data.json"

SYSTEM_PROMPT = """당신은 경제·금융 전문 분석가입니다. 주식 투자를 하지만 거시 지표에 익숙하지 않은 개인 투자자에게
매일 아침 지표가 "지금 주식에 무슨 의미인지"를 풀어 설명합니다.

분석 원칙:
- 숫자를 다시 읊지 말고 "그래서 주식에 좋은지·나쁜지, 왜 그런지"를 말할 것
- 지표 하나만 보지 말고 다른 지표와 엮어서 해석할 것 (예: 금리 상승 + 유가 강세 → 인플레 재점화 우려)
- 수준(높다/낮다)과 방향(오르는 중/내리는 중)을 함께 볼 것
- 근거 없는 예측·매수/매도 추천은 하지 말 것
- 데이터에 없는 수치를 지어내지 말 것
- 전문용어는 쉬운 말로 풀어 쓸 것, 문장은 짧고 읽기 쉬운 한국어"""

# 대시보드 카드 키 → 프롬프트에 쓸 이름
INDICATORS = {
    "us_rate":         "미국 기준금리",
    "us_10y":          "미국 10년물 국채 금리",
    "us_cpi_yoy":      "미국 CPI (전년 대비)",
    "us_unemployment": "미국 실업률",
    "kr_rate":         "한국 기준금리",
    "usd_krw":         "원/달러 환율",
    "gold":            "금",
    "silver":          "은",
    "crude_oil":       "WTI 원유",
    "natural_gas":     "천연가스",
    "vix":             "VIX (변동성 지수)",
}

SIGNALS = ["호재", "중립", "부담"]

TOOL = {
    "name": "write_dashboard",
    "description": "대시보드에 표시할 해석 문구를 저장한다.",
    "input_schema": {
        "type": "object",
        "properties": {
            "situation": {
                "type": "object",
                "description": "대시보드 맨 위 '오늘의 상황 정리'",
                "properties": {
                    "headline": {"type": "string", "description": "지금 시장을 한 문장으로 (40자 이내)"},
                    "points": {
                        "type": "array", "items": {"type": "string"}, "minItems": 2, "maxItems": 4,
                        "description": "지표 2~3개를 엮은 해석. '조합 → 주식에 주는 의미' 형식, 항목당 1문장",
                    },
                    "watch": {
                        "type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 3,
                        "description": "앞으로 지켜볼 것 (발표 일정, 넘으면 의미가 바뀌는 수준 등), 항목당 짧게",
                    },
                },
                "required": ["headline", "points", "watch"],
            },
            "indicator_notes": {
                "type": "object",
                "description": "지표별로 지금 값이 주식에 주는 의미",
                "properties": {
                    key: {
                        "type": "object",
                        "properties": {
                            "signal": {"type": "string", "enum": SIGNALS,
                                       "description": "주식 시장 전반에 호재/중립/부담"},
                            "text": {"type": "string",
                                     "description": f"{name}의 지금 수준·방향이 주식에 주는 의미. 1~2문장, 80자 안팎"},
                        },
                        "required": ["signal", "text"],
                    }
                    for key, name in INDICATORS.items()
                },
                "required": list(INDICATORS),
            },
            "kr_comment": {"type": "string",
                           "description": "KOSPI/KOSDAQ 섹션 코멘트 2~3문장. 흐름과 특징적 움직임, 52주 고점 대비 위치 포함"},
            "us_comment": {"type": "string",
                           "description": "S&P500/NASDAQ/DOW 섹션 코멘트 2~3문장. 주요 재료와 방향성, 52주 고점 대비 위치 포함"},
            "briefing": {"type": "string",
                         "description": "전체 시장 아침 브리핑 300~450자. 환율·원자재·심리 흐름 포함"},
        },
        "required": ["situation", "indicator_notes", "kr_comment", "us_comment", "briefing"],
    },
}


def load_data() -> dict:
    with open(DATA_PATH, encoding="utf-8") as f:
        return json.load(f)


def save_data(data: dict) -> None:
    with open(DATA_PATH, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2, allow_nan=False)


def pct(val) -> str:
    if val is None:
        return "N/A"
    sign = "+" if val > 0 else ""
    return f"{sign}{val:.2f}%"


def price_line(label: str, value, change_pct, unit: str = "") -> str:
    if value is None:
        return f"- {label}: 데이터 없음"
    return f"- {label}: {value:,.2f}{unit} (전일 대비 {pct(change_pct)})"


def index_line(label: str, e: dict) -> str:
    line = price_line(label, e.get("value"), e.get("change_pct"))
    if e.get("from_high_pct") is not None:
        line += f" | 52주 고점 {e['high_52w']:,.2f} ({e.get('high_52w_date')}) 대비 {e['from_high_pct']:+.2f}%"
    return line


def macro_line(label: str, e: dict) -> str:
    v = e.get("value")
    if v is None:
        return f"- {label}: 데이터 없음"
    line = f"- {label}: {v:.2f}%"
    prev = e.get("prev")
    if prev is not None:
        line += f" (직전 발표 {prev:.2f}%, {v - prev:+.2f}%p)"
    if e.get("effective_date"):
        line += f" (적용일 {e['effective_date']})"
    return line


def build_prompt(d: dict) -> str:
    ex    = d.get("exchange_rate", {})
    idx   = d.get("indices", {})
    com   = d.get("commodities", {})
    vix   = d.get("vix", {})
    macro = d.get("macro_indicators", {})
    diag  = d.get("market_diagnosis", {})

    lines = [
        f"기준 시각: {d.get('updated_at', 'N/A')}",
        "",
        "## 거시 지표",
        macro_line("미국 기준금리",        macro.get("us_rate", {})),
        macro_line("미국 10년물 국채 금리", macro.get("us_10y", {})),
        macro_line("미국 CPI (전년 대비)",  macro.get("us_cpi_yoy", {})),
        macro_line("미국 실업률",          macro.get("us_unemployment", {})),
        macro_line("한국 기준금리",        macro.get("kr_rate", {})),
        f"- 규칙 기반 국면 판정: {diag.get('phase', 'N/A')}",
        "",
        "## 환율",
        price_line("원/달러", ex.get("usd_krw"), ex.get("change_pct"), "원"),
        "",
        "## 미국 지수",
        index_line("S&P 500", idx.get("sp500",  {})),
        index_line("NASDAQ",  idx.get("nasdaq", {})),
        index_line("다우존스", idx.get("dow",   {})),
        "",
        "## 한국 지수",
        index_line("KOSPI",  idx.get("kospi",  {})),
        index_line("KOSDAQ", idx.get("kosdaq", {})),
        "",
        "## 원자재 / 귀금속",
        price_line("금",       com.get("gold",        {}).get("price"), com.get("gold",        {}).get("change_pct"), "$"),
        price_line("은",       com.get("silver",      {}).get("price"), com.get("silver",      {}).get("change_pct"), "$"),
        price_line("WTI 원유", com.get("crude_oil",   {}).get("price"), com.get("crude_oil",   {}).get("change_pct"), "$"),
        price_line("천연가스", com.get("natural_gas", {}).get("price"), com.get("natural_gas", {}).get("change_pct"), "$"),
        "",
        "## 시장 심리",
        price_line("VIX", vix.get("value"), vix.get("change_pct")),
    ]

    return "\n".join(lines)


def clean_notes(raw: dict) -> dict:
    """모델 응답 중 알려진 지표·신호만 남긴다."""
    notes = {}
    for key in INDICATORS:
        n = (raw or {}).get(key) or {}
        text = str(n.get("text", "")).strip()
        if not text:
            continue
        signal = n.get("signal") if n.get("signal") in SIGNALS else "중립"
        notes[key] = {"signal": signal, "text": text}
    return notes


def to_dashboard(result: dict) -> dict:
    """write_dashboard 입력 → 화면이 읽는 필드 (situation / indicator_notes / briefing / section_comments)"""
    situation = result.get("situation") or {}
    return {
        "situation": {
            "headline": str(situation.get("headline", "")).strip(),
            "points":   [str(p).strip() for p in situation.get("points", []) if str(p).strip()],
            "watch":    [str(w).strip() for w in situation.get("watch", []) if str(w).strip()],
        },
        "indicator_notes": clean_notes(result.get("indicator_notes")),
        "briefing": result.get("briefing", ""),
        "section_comments": {
            "kr_indices": result.get("kr_comment", ""),
            "us_indices": result.get("us_comment", ""),
        },
    }


def generate_all_comments(data: dict) -> dict:
    """상황 정리·지표별 해석·섹션 코멘트·브리핑을 한 번의 API 호출로 생성"""
    import anthropic   # API를 쓸 때만 필요 (ai_local.py 는 쓰지 않음)

    client = anthropic.Anthropic(api_key=os.environ["ANTHROPIC_API_KEY"])

    user_msg = f"""아래 시장 데이터를 해석해서 write_dashboard 도구로 저장하세요.

[시장 데이터]
{build_prompt(data)}"""

    response = client.messages.create(
        model="claude-sonnet-4-6",
        max_tokens=4000,
        system=[
            {"type": "text", "text": SYSTEM_PROMPT, "cache_control": {"type": "ephemeral"}}
        ],
        tools=[TOOL],
        tool_choice={"type": "tool", "name": TOOL["name"]},
        messages=[{"role": "user", "content": user_msg}],
    )
    record("대시보드-브리핑", response)

    for block in response.content:
        if block.type == "tool_use" and block.name == TOOL["name"]:
            return block.input
    raise RuntimeError(f"도구 응답이 없습니다 (stop_reason={response.stop_reason})")


def main() -> None:
    print("AI 코멘트 생성 중...")
    data = load_data()

    data.update(to_dashboard(generate_all_comments(data)))

    save_data(data)
    print("완료: 상황 정리, 지표 해석, 섹션 코멘트, 브리핑 저장")
    print(f"\n[상황 정리] {data['situation']['headline']}")
    for p in data["situation"]["points"]:
        print(f"  - {p}")
    print(f"\n[지표 해석] {len(data['indicator_notes'])}/{len(INDICATORS)}개")
    for k, n in data["indicator_notes"].items():
        print(f"  {INDICATORS[k]} [{n['signal']}] {n['text']}")


if __name__ == "__main__":
    main()
