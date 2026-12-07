#!/usr/bin/env python3
"""
경제 뉴스(수동 작성 텍스트) 수집 스크립트
저장소 "한경/" 폴더의 날짜별 파일을 읽어 (파일을 넣고 커밋·푸시하면 워크플로가 실행됨)
data/economy_news/ 에 JSON으로 저장합니다.

Claude API를 호출하지 않습니다 — 순수 텍스트 처리이므로 비용이 발생하지 않습니다.

읽는 규칙(형식·파일 이름·인코딩·수정 반영)은 scripts/text_files.py 참고.
  예: "2026년 12월 4일 한국경제신문.txt", "2026년 12월 4일 한국경제신문.md", "2026-12-04 한경.md"
본문 첫 줄을 제목으로 씁니다(마크다운 '#' 은 떼어 냄). 본문이 비어 있지 않으면 형식과 관계없이 저장합니다.
"""

import json
import os
import re

from text_files import files_by_date, list_text_files, load_index, plan_updates, read_text, save_index, source_of

SOURCE_DIR = "한경"
NEWS_DIR = "data/economy_news"
INDEX_PATH = f"{NEWS_DIR}/index.json"


def split_title_and_content(text: str) -> tuple[str | None, str]:
    """
    첫 non-empty 줄을 제목으로 분리하고, 나머지를 본문으로 반환한다.
    제목 앞의 마크다운 '#'·강조 기호는 떼어 낸다.
    제목 뒤에 이어지는 빈 줄들은 최대 1개로 정리한다.
    전체가 공백뿐이면 (None, "") 반환.
    """
    lines = text.splitlines()
    title_idx = next((i for i, line in enumerate(lines) if line.strip()), None)
    if title_idx is None:
        return None, ""

    title = re.sub(r"^\s*\\?#+\s*", "", lines[title_idx]).strip().strip("*_").strip() or lines[title_idx].strip()
    rest = lines[title_idx + 1:]

    j = 0
    while j < len(rest) and not rest[j].strip():
        j += 1
    if j > 0:
        rest = [""] + rest[j:]

    return title, "\n".join(rest)


def process_file(date_display: str, file: dict) -> bool:
    """파일 하나를 읽어 JSON으로 저장한다. 성공 시 True."""
    print(f"  읽기: {file['path']}")
    title, content = split_title_and_content(read_text(file))
    if title is None:
        print(f"  [{date_display}] 내용이 비어 있습니다. 건너뜀.")
        return False

    os.makedirs(NEWS_DIR, exist_ok=True)
    path = f"{NEWS_DIR}/{date_display}.json"
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"date": date_display, "title": title, "content": content},
                  f, ensure_ascii=False, indent=2, allow_nan=False)
    print(f"  저장: {path}")
    return True


def main() -> None:
    print("경제 뉴스 수집 시작 (Claude API 미호출)")
    files = list_text_files(SOURCE_DIR)
    print(f"  → 텍스트 파일 {len(files)}개 발견")

    idx = load_index(INDEX_PATH)
    todo = plan_updates(idx, files_by_date(files))
    if not todo:
        save_index(INDEX_PATH, idx)   # sources 기록만 갱신될 수 있음
        print("  새로 읽을 파일이 없습니다. 종료.")
        return

    print(f"\n  읽을 날짜 {len(todo)}개: {[d for d, _ in todo]}")
    success = 0
    for date_display, f in todo:
        try:
            if process_file(date_display, f):
                idx["dates"].append(date_display)
                idx["sources"][date_display] = source_of(f)
                success += 1
        except Exception as e:
            print(f"  [{date_display}] 오류 발생: {e}")
    save_index(INDEX_PATH, idx)
    print(f"\n완료: {success}/{len(todo)}개 파일 처리")


if __name__ == "__main__":
    main()
