#!/usr/bin/env python3
"""
AI 글(대시보드 해석, 블로그 초안)을 Claude API 없이 저장하는 스크립트.

글은 이 저장소에서 작업하는 에이전트(Claude Code 등)가 직접 쓰고, 이 스크립트는
자료·지시문 준비와 형식 검사·저장만 한다. API를 부르지 않으므로 API 비용이 없다.
지시문·검사 규칙은 generate_comments.py / generate_blog.py 의 것을 그대로 쓴다.

순서 (dashboard, blog 각각):
    python scripts/ai_local.py prepare dashboard        → build/dashboard_prompt.txt
    (에이전트가 읽고 build/dashboard.json 작성)
    python scripts/ai_local.py save dashboard           → data/ai_notes.json

    python scripts/ai_local.py prepare blog [--force]   → build/blog_prompt_YYYY-MM-DD.txt
    (에이전트가 읽고 build/blog.json 작성: save_blog_post 도구 입력과 같은 형식)
    python scripts/ai_local.py save blog                → data/blog/YYYY-MM-DD.json + 블로그/*.txt

    python scripts/ai_local.py export blog              → 아직 txt가 없는 날짜의 글을 블로그/*.txt 로 저장

저장한 뒤 글을 고치려면 build/*.json 을 고치고 save 만 다시 실행한다.
"""

import glob
import json
import os
import re
import sys
from datetime import datetime

import generate_blog as blog
import generate_comments as comments

BUILD_DIR = "build"
NOTES_PATH = "data/ai_notes.json"
TXT_DIR = "블로그"          # 로컬 전용(.gitignore). 사용자가 퇴고할 수 있는 사본


def input_path(kind: str) -> str:
    return f"{BUILD_DIR}/{kind}.json"


def ctx_path(kind: str) -> str:
    return f"{BUILD_DIR}/{kind}_ctx.json"


def write_json(path: str, obj) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    text = json.dumps(obj, ensure_ascii=False, indent=2, allow_nan=False)   # 실패하면 기존 파일을 건드리지 않음
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


def fail(msg: str) -> None:
    print(f"[오류] {msg}")
    sys.exit(1)


def start(kind: str, ctx: dict) -> None:
    """이전 원고가 새 자료로 잘못 저장되지 않게 지우고, save 때 쓸 자료를 남긴다."""
    if os.path.exists(input_path(kind)):
        os.remove(input_path(kind))
    write_json(ctx_path(kind), ctx)


def load_draft(kind: str) -> tuple[dict, dict]:
    for path, hint in ((ctx_path(kind), f"prepare {kind} 를 먼저 실행하세요"), (input_path(kind), "원고를 먼저 쓰세요")):
        if not os.path.exists(path):
            fail(f"{path} 가 없습니다. {hint}.")
    try:
        return blog.read_json(input_path(kind)), blog.read_json(ctx_path(kind))
    except json.JSONDecodeError as e:
        fail(f"JSON 형식 오류: {e}")


def schema_errors(val, schema: dict, where: str = "") -> list[str]:
    """도구 스키마에서 쓰는 만큼만 검사 (type / required / enum / minItems / maxItems / 빈 문자열)."""
    kinds = schema.get("type")
    kinds = kinds if isinstance(kinds, list) else [kinds]
    py = {"object": dict, "array": list, "string": str, "null": type(None)}
    if not any(isinstance(val, py[k]) for k in kinds):
        return [f"{where or '전체'}: {'/'.join(kinds)} 이어야 함"]
    errs = []
    if isinstance(val, dict):
        props = schema.get("properties", {})
        errs += [f"{where}{k}: 없음" for k in schema.get("required", []) if k not in val]
        errs += [f"{where}{k}: 모르는 필드" for k in val if k not in props]
        for k, v in val.items():
            if k in props:
                errs += schema_errors(v, props[k], f"{where}{k}.")
    elif isinstance(val, list):
        if len(val) < schema.get("minItems", 0) or len(val) > schema.get("maxItems", len(val)):
            errs.append(f"{where[:-1]}: 항목 {len(val)}개 (허용 {schema.get('minItems', 0)}~{schema.get('maxItems', '∞')})")
        for i, v in enumerate(val):
            errs += schema_errors(v, schema["items"], f"{where}{i}.")
    elif isinstance(val, str):
        if not val.strip():
            errs.append(f"{where[:-1]}: 비어 있음")
        elif "enum" in schema and val not in schema["enum"]:
            errs.append(f"{where[:-1]}: {val!r} 는 {schema['enum']} 중 하나여야 함")
    return errs


def check_schema(draft, tool: dict) -> None:
    errs = schema_errors(draft, tool["input_schema"])
    if errs:
        fail("형식이 맞지 않아 저장하지 않았습니다:\n  - " + "\n  - ".join(errs))


# ── 대시보드 ─────────────────────────────────────────────────

def prepare_dashboard() -> None:
    data = comments.load_data()
    start("dashboard", {"market_updated_at": data.get("updated_at")})
    path = f"{BUILD_DIR}/dashboard_prompt.txt"
    with open(path, "w", encoding="utf-8") as f:
        f.write(f"{comments.SYSTEM_PROMPT}\n\n[시장 데이터]\n{comments.build_prompt(data)}\n\n"
                f"[출력 형식: {input_path('dashboard')}]\n"
                f"{json.dumps(comments.TOOL['input_schema'], ensure_ascii=False, indent=2)}\n")
    print(f"준비 완료: {path} (시세 {data.get('updated_at')})\n다음: {input_path('dashboard')} 작성 → save dashboard")


def save_dashboard() -> None:
    draft, ctx = load_draft("dashboard")
    now_market = comments.load_data().get("updated_at")
    if ctx["market_updated_at"] != now_market:
        fail(f"준비한 뒤 시세가 갱신됐습니다 ({ctx['market_updated_at']} → {now_market}). prepare 부터 다시 하세요.")
    check_schema(draft, comments.TOOL)
    write_json(NOTES_PATH, {
        "written_at": datetime.now(blog.KST).strftime("%Y-%m-%d %H:%M KST"),
        "market_updated_at": now_market,
        **comments.to_dashboard(draft),
    })
    print(f"저장: {NOTES_PATH} — {draft['situation']['headline']}")


# ── 블로그 ───────────────────────────────────────────────────

def prepare_blog(force: bool) -> None:
    ctx = blog.prepare(force)
    if ctx is None:
        return
    start("blog", ctx)
    print(f"준비 완료. 다음: {input_path('blog')} 작성 → save blog")


def save_blog() -> None:
    draft, ctx = load_draft("blog")
    check_schema(draft, blog.POST_TOOL)
    post, reason = blog.parse_post(draft)
    if post is None:
        fail(reason)
    # 자료 날짜는 원고에 적힌 값 대신 실제로 쓴 자료로 채운다
    post["source_dates"] = {"hankyung": ctx["news_date"], "wsj": ctx["wsj_date"],
                            "market": ctx["market"].get("updated_at")}
    if not blog.finalize(post, ctx):
        sys.exit(1)
    write_txt(ctx["today"])


def txt_files(date: str) -> dict[str, str]:
    """그 날짜 글의 {txt 경로: 내용}. 예전 단일 글 형식도 받는다."""
    data = blog.read_json(f"{blog.BLOG_DIR}/{date}.json")
    out = {}
    for i, p in enumerate(data.get("posts") or [data], 1):
        name = re.sub(r'[\\/:*?"<>|\s]+', " ", f"{date}_{i}_{p['category']}_{p['title']}")[:100].rstrip(" .")
        out[f"{TXT_DIR}/{name}.txt"] = f"{p['title']}\n\n{p['body']}\n"
    return out


def write_txt(date: str) -> None:
    """txt 저장. 내용이 다른 기존 파일은 사용자가 고친 것일 수 있어 지우지 않고 '이전' 폴더로 옮긴다."""
    new = txt_files(date)
    os.makedirs(TXT_DIR, exist_ok=True)
    for old in glob.glob(f"{TXT_DIR}/{date}_*.txt"):
        old = old.replace("\\", "/")
        with open(old, encoding="utf-8-sig", errors="replace") as f:
            if f.read() == new.get(old):
                del new[old]
                continue
        os.makedirs(f"{TXT_DIR}/이전", exist_ok=True)
        stamp = datetime.now(blog.KST).strftime("%Y%m%d-%H%M%S-%f")
        os.rename(old, f"{TXT_DIR}/이전/{stamp}_{os.path.basename(old)}")
        print(f"  [보관] 내용이 달라 이전 폴더로 옮김: {os.path.basename(old)}")
    for path, text in new.items():
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        print(f"  txt 저장:           {path}")


def export_blog() -> None:
    dates = blog.read_json(f"{blog.BLOG_DIR}/index.json").get("dates", [])
    todo = [d for d in sorted(dates) if not glob.glob(f"{TXT_DIR}/{d}_*.txt")]
    for d in todo:
        write_txt(d)
    print(f"완료: {len(todo)}일치 저장 (txt가 이미 있는 날짜는 건너뜀)")


def main() -> None:
    args = [a for a in sys.argv[1:] if a != "--force"]
    force = "--force" in sys.argv[1:]
    commands = {
        ("prepare", "dashboard"): prepare_dashboard,
        ("save", "dashboard"): save_dashboard,
        ("prepare", "blog"): lambda: prepare_blog(force),
        ("save", "blog"): save_blog,
        ("export", "blog"): export_blog,
    }
    run = commands.get(tuple(args))
    if run is None:
        print(__doc__)
        sys.exit(2)
    run()


if __name__ == "__main__":
    main()
