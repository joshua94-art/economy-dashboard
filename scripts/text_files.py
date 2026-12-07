#!/usr/bin/env python3
"""
저장소 폴더의 "날짜별 텍스트 파일"을 읽는 공용 모듈.
fetch_economy_news.py(한경 → 한경/), fetch_wsj.py(WSJ → WSJ/)가 함께 쓴다.

사용법: 파일을 한경/ 또는 WSJ/ 폴더에 넣고 커밋·푸시하면 워크플로가 돌면서 읽는다.

규칙을 느슨하게 둔다 — "그 날짜 파일이면 무조건 읽는다":
  - 파일 형식: .txt / .md / .markdown / .text
  - 파일 이름의 날짜: "2026년 12월 4일", "2026-12-04", "2026.12.04", "2026_12_04", "20261204",
    연도 없는 "12월 4일"(연도는 오늘 기준)
  - 같은 날짜 파일이 여러 개면 이름순으로 마지막 파일 하나 (경고 출력)
  - 인코딩: UTF-8(BOM 포함) → 실패하면 CP949(윈도우 메모장 ANSI)
  - 수정 반영: index.json 의 "sources"[날짜] 에 읽은 파일 이름·내용 해시(sha256)를 남기고,
    내용이 바뀌면 다음 실행에서 그 날짜를 다시 읽는다
    (해시가 없는 예전 기록 — 구글 드라이브에서 읽던 시절 — 은 한 번 다시 읽어 저장소 파일 기준으로 맞춘다)

Claude API를 호출하지 않는다.
"""

import hashlib
import json
import os
import re
from datetime import date, datetime, timedelta, timezone

TEXT_EXTS = (".txt", ".md", ".markdown", ".text")
KST = timezone(timedelta(hours=9))


# ── 폴더 읽기 ────────────────────────────────────────────────

def list_text_files(folder: str) -> list[dict]:
    """폴더 바로 아래의 텍스트 파일 전부: [{"name", "path"}]"""
    if not os.path.isdir(folder):
        print(f"  [경고] '{folder}' 폴더가 없습니다.")
        return []
    files, skipped = [], []
    for name in sorted(os.listdir(folder)):
        path = os.path.join(folder, name)
        if not os.path.isfile(path) or name.startswith("."):
            continue
        (files if name.lower().endswith(TEXT_EXTS) else skipped).append({"name": name, "path": path})
    if skipped:
        print(f"  텍스트가 아니라 건너뛴 파일 {len(skipped)}개: {[f['name'] for f in skipped][:5]}")
    return files


def decode_text(raw: bytes) -> str:
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw.decode("cp949", errors="replace")


# 마크다운 이스케이프("\[헤드라인]", "\---", "0\~200", "1\.")의 역슬래시. 구글 문서를 .md로 내려받으면 생긴다
_MD_ESCAPE = re.compile(r"\\([!-/:-@\[-`{-~])")


def read_text(f: dict) -> str:
    with open(f["path"], "rb") as fh:
        text = decode_text(fh.read()).replace("\r\n", "\n").replace("\r", "\n")
    if f["name"].lower().endswith((".md", ".markdown")):
        text = _MD_ESCAPE.sub(r"\1", text)
    return text


def content_hash(f: dict) -> str:
    """줄바꿈(CRLF/LF) 차이로 '수정됨'이 되지 않도록 정규화한 본문 기준"""
    return hashlib.sha256(read_text(f).encode("utf-8")).hexdigest()


# ── 파일 이름 → 날짜 ──────────────────────────────────────────

_FULL_PATTERNS = [
    re.compile(r"(\d{4})\s*년\s*(\d{1,2})\s*월\s*(\d{1,2})\s*일"),
    re.compile(r"(?<!\d)(\d{4})[-./_ ](\d{1,2})[-./_ ](\d{1,2})(?!\d)"),
    re.compile(r"(?<!\d)(20\d{2})(\d{2})(\d{2})(?!\d)"),
]
_NO_YEAR = re.compile(r"(?<!\d)(\d{1,2})\s*월\s*(\d{1,2})\s*일")


def _valid(y: int, m: int, d: int) -> str | None:
    try:
        return date(y, m, d).isoformat()
    except ValueError:
        return None


def parse_date(name: str, today: date | None = None) -> str | None:
    """파일 이름에서 날짜(YYYY-MM-DD)를 찾는다. 못 찾으면 None."""
    for pat in _FULL_PATTERNS:
        for m in pat.finditer(name):
            got = _valid(*map(int, m.groups()))
            if got:
                return got
    m = _NO_YEAR.search(name)
    if m:
        today = today or datetime.now(KST).date()
        month, day = int(m.group(1)), int(m.group(2))
        # 1월에 넣은 "12월 31일" 파일처럼 오늘보다 한참 뒤 달이면 전년도로 본다
        year = today.year - 1 if month > today.month + 1 else today.year
        return _valid(year, month, day)
    return None


def files_by_date(files: list[dict], today: date | None = None) -> dict[str, dict]:
    """날짜별 파일 하나 (같은 날짜가 여럿이면 이름순 마지막)"""
    picked: dict[str, dict] = {}
    for f in files:
        d = parse_date(f["name"], today)
        if d is None:
            print(f"  [경고] 파일 이름에서 날짜를 찾지 못해 건너뜀: {f['name']}")
            continue
        if d in picked:
            print(f"  [경고] {d} 파일이 여러 개입니다: {picked[d]['name']} / {f['name']} → 이름순 마지막 사용")
        picked[d] = f
    return picked


# ── index.json (dates / skipped / sources) ────────────────────

def load_index(path: str) -> dict:
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            idx = json.load(f)
    else:
        idx = {}
    idx.setdefault("dates", [])
    idx.setdefault("sources", {})
    return idx


def save_index(path: str, idx: dict) -> None:
    idx["dates"] = sorted(set(idx["dates"]), reverse=True)
    idx["sources"] = dict(sorted(idx["sources"].items(), reverse=True))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(idx, f, ensure_ascii=False, indent=2, allow_nan=False)


def source_of(f: dict) -> dict:
    return {"name": f["name"], "sha256": content_hash(f)}


def plan_updates(idx: dict, picked: dict[str, dict]) -> list[tuple[str, dict]]:
    """새로 읽거나 다시 읽을 (날짜, 파일) 목록.
    - 처음 보는 날짜 → 읽음 (index 의 "skipped" 에 적힌 날짜는 제외)
    - 이미 읽은 날짜인데 내용 해시가 다르거나 기록이 없음(예전 방식) → 다시 읽음
    - 해시가 같음 → 그대로
    """
    skipped = set(idx.get("skipped", []))
    todo = []
    for d, f in sorted(picked.items()):
        if d in skipped:
            continue
        if d not in idx["dates"]:
            todo.append((d, f))
            continue
        if (idx["sources"].get(d) or {}).get("sha256") != content_hash(f):
            print(f"  [{d}] 내용이 바뀌었거나 저장소 파일로 처음 읽어 다시 읽습니다: {f['name']}")
            todo.append((d, f))
    return todo
