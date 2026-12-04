#!/usr/bin/env python3
"""
WSJ(월스트리트저널) 텍스트 수집 스크립트
Google Drive "Joshua 증권 > WSJ" 폴더의 날짜별 파일을 읽어
data/wsj/ 에 섹션별 본문 + 영어 단어 목록 JSON으로 저장합니다.

Claude API를 호출하지 않습니다 — 순수 텍스트 처리이므로 비용이 발생하지 않습니다.

읽는 규칙(형식·파일 이름·인코딩·수정 반영)은 scripts/drive_text.py 참고.

섹션 나누기 — 아래 순서로 시도하고, 다 실패해도 건너뛰지 않고 본문 전체를 한 섹션으로 저장:
  1. "클러스터 N. 제목" / "그룹 N. 제목" (앞머리 이모지·기호 무관, 구분자 . : ) ])
  2. "1. 제목", "2. 제목" … 처럼 줄 맨 앞 번호가 1부터 1씩 늘어나는 짧은 제목 줄 ('## 1. 제목' 도 허용)
  3. "① 제목", "② 제목" … (원문자 번호, 1부터 차례로)
  4. 마크다운 제목 줄 ("# 제목" / "## 제목") 2개 이상
영어 단어: 각 섹션 안의 "영어 단어" 라벨(이모지 무관) 뒤 "word — 뜻" 줄들. 라벨이 없으면 단어 없음.
"""

import json
import os
import re

from drive_text import (download_text, files_by_date, find_folder, get_drive_service,
                        list_text_files, load_index, plan_updates, save_index, source_of)

WSJ_DIR = "data/wsj"
INDEX_PATH = f"{WSJ_DIR}/index.json"

# 1단계: 앞머리(한글/영문 글자만 아니면 무엇이든)는 무시하고 "클러스터 N." 부분만 본다.
_CLUSTER = re.compile(r"^[^가-힣A-Za-z]*?(클러스터|그룹)\s*(\d+)\s*[.:)\]]\s*(.+)$")
# 2단계: "1. 제목" / "1) 제목" / "## 1. 제목" / 마크다운 이스케이프 "1\. 제목"
_NUMBERED = re.compile(r"^(?:#+\s*)?(?:\*\*)?(\d{1,2})\\?[.)]\s+(.+?)(?:\*\*)?$")
# 3단계: 원문자 번호
_CIRCLED = "①②③④⑤⑥⑦⑧⑨⑩⑪⑫⑬⑭⑮⑯⑰⑱⑲⑳"
_CIRCLED_LINE = re.compile(rf"^(?:#+\s*)?([{_CIRCLED}])\s*(.+)$")
# 4단계: 마크다운 제목
_MD_HEADING = re.compile(r"^\\?#{1,3}\s+(.+)$")
_HEADING_MAX_LEN = 80    # 이보다 긴 줄은 제목이 아니라 본문 문장으로 본다

# "📖 영어 단어" 라벨도 앞머리·뒤 기호와 무관하게 인식 ("📚 영어 단어:", "영어 단어" 등)
_VOCAB_LABEL = re.compile(r"^\W*영어\s*단어\W*$")
# "word — 뜻" / "word – 뜻" / "word - 뜻" (대시 앞뒤 공백 필수 — 단어 내부 하이픈과 구분)
_VOCAB_LINE = re.compile(r"^(.+?)\s+[—–-]\s+(.+)$")
_VOCAB_META_MARKERS = ("없음", "아님", "대신")
_VOCAB_WORD_MAX_LEN = 30   # "willful blindness (n.)" 처럼 품사 표기가 붙은 숙어까지 허용


def _clean(title: str) -> str:
    return title.strip().strip("*#").strip()


def find_boundaries(lines: list[str]) -> tuple[list[tuple[int, str]], str]:
    """섹션 시작 줄 (줄 번호, 제목) 목록과 사용한 방식 이름"""
    # 1. 클러스터/그룹 — 번호가 앞보다 커야 새 섹션 (본문 속 "클러스터 1." 언급 제외)
    found, last = [], 0
    for i, line in enumerate(lines):
        m = _CLUSTER.match(line.strip())
        if m and int(m.group(2)) > last:
            last = int(m.group(2))
            found.append((i, f"{m.group(1)} {last}. {_clean(m.group(3))}"))
    if found:
        return found, "클러스터"

    # 2. 1부터 1씩 늘어나는 번호 제목
    found, nxt = [], 1
    for i, line in enumerate(lines):
        s = line.strip()
        if len(s) > _HEADING_MAX_LEN:
            continue
        m = _NUMBERED.match(s)
        if m and int(m.group(1)) == nxt:
            found.append((i, f"{nxt}. {_clean(m.group(2))}"))
            nxt += 1
    if len(found) >= 2:
        return found, "번호"

    # 3. 원문자 번호 ①②③ (1부터 차례로)
    found, nxt = [], 0
    for i, line in enumerate(lines):
        s = line.strip()
        if len(s) > _HEADING_MAX_LEN:
            continue
        m = _CIRCLED_LINE.match(s)
        if m and nxt < len(_CIRCLED) and m.group(1) == _CIRCLED[nxt]:
            found.append((i, f"{m.group(1)} {_clean(m.group(2))}"))
            nxt += 1
    if len(found) >= 2:
        return found, "원문자"

    # 4. 마크다운 제목
    found = [(i, _clean(m.group(1))) for i, line in enumerate(lines)
             if (m := _MD_HEADING.match(line.strip())) and len(line.strip()) <= _HEADING_MAX_LEN]
    if len(found) >= 2:
        return found, "마크다운 제목"

    return [], "없음"


def parse_vocab(vocab_lines: list[str]) -> tuple[list[dict], int]:
    vocab, skipped = [], 0
    for vl in vocab_lines:
        vl = vl.strip()
        if not vl:
            continue
        vm = _VOCAB_LINE.match(vl)
        if not vm:
            continue
        word, meaning = vm.group(1).strip(), vm.group(2).strip()
        # 한 줄에 " — "가 여러 번 나오면 첫 매치의 word 에 메타성 텍스트가 섞일 수 있어 거른다
        if any(marker in word for marker in _VOCAB_META_MARKERS) or len(word) > _VOCAB_WORD_MAX_LEN:
            print(f"    [경고] vocab 줄 스킵 (의심스러운 word): {vl!r}")
            skipped += 1
            continue
        vocab.append({"word": word, "meaning": meaning})
    return vocab, skipped


def parse_sections(content: str, fallback_title: str = "본문") -> tuple[list[dict], list[dict], int, str]:
    """
    Returns: (sections, vocab, skipped, method)
    sections 는 항상 1개 이상(본문이 비어 있지 않다면). vocab 은 전체 섹션을 합친 하나의 목록.
    """
    lines = content.split("\n")
    boundaries, method = find_boundaries(lines)
    if not boundaries:
        # 섹션 구조를 못 찾음 → 본문 전체를 한 섹션으로 (영어 단어 라벨이 있으면 그 뒤는 단어로)
        boundaries, method = [(-1, fallback_title)], "통짜 본문"
    elif boundaries[0][0] > 0 and any(l.strip() for l in lines[:boundaries[0][0]]):
        # 첫 섹션 앞에 글이 있으면 버리지 않고 "머리말" 섹션으로 둔다
        boundaries = [(-1, "머리말")] + boundaries

    sections, vocab, skipped = [], [], 0
    for n, (start, title) in enumerate(boundaries):
        end = boundaries[n + 1][0] if n + 1 < len(boundaries) else len(lines)
        block = lines[start + 1:end]
        label = next((j for j, l in enumerate(block) if _VOCAB_LABEL.match(l.strip())), None)
        body_lines, vocab_lines = (block, []) if label is None else (block[:label], block[label + 1:])
        body = "\n".join(body_lines).strip()
        if body or vocab_lines:
            sections.append({"title": title, "body": body})
        v, s = parse_vocab(vocab_lines)
        vocab.extend(v)
        skipped += s

    return sections, vocab, skipped, method


def process_file(service, date_display: str, file: dict) -> tuple[bool, int]:
    """파일 하나를 읽어 JSON으로 저장한다. Returns: (성공 여부, 스킵된 vocab 줄 수)."""
    print(f"  다운로드: {file['name']} ({file.get('mimeType')})")
    raw_text = download_text(service, file)
    if not raw_text.strip():
        print(f"  [{date_display}] 내용이 비어 있습니다. 건너뜀.")
        return False, 0

    # 제목은 파일 이름 기반 (WSJ 파일은 첫 줄부터 섹션 제목이라 첫 줄을 떼면 섹션 1이 사라짐)
    title = os.path.splitext(file["name"])[0]
    sections, vocab, skipped, method = parse_sections(raw_text, fallback_title=title)
    if method == "통짜 본문":
        print(f"::warning title=WSJ 섹션 구조 없음::{file['name']} 에서 섹션 제목을 찾지 못해 본문 전체를 한 덩어리로 저장했습니다.")

    os.makedirs(WSJ_DIR, exist_ok=True)
    path = f"{WSJ_DIR}/{date_display}.json"
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"date": date_display, "title": title, "sections": sections, "vocab": vocab},
                  f, ensure_ascii=False, indent=2, allow_nan=False)
    print(f"  저장: {path} (방식 {method}, 섹션 {len(sections)}개, 단어 {len(vocab)}개, 스킵 {skipped}개)")
    return True, skipped


def main() -> None:
    print("WSJ 수집 시작 (Claude API 미호출)")
    service = get_drive_service()

    root_id = find_folder(service, "Joshua 증권")
    if not root_id:
        raise RuntimeError("'Joshua 증권' 폴더를 찾을 수 없습니다.\n"
                           "서비스 계정 이메일로 해당 폴더를 공유했는지 확인하세요.")
    wsj_id = find_folder(service, "WSJ", root_id)
    if not wsj_id:
        raise RuntimeError("'WSJ' 폴더를 찾을 수 없습니다.")

    files = list_text_files(service, wsj_id)
    print(f"  → 텍스트 파일 {len(files)}개 발견")

    idx = load_index(INDEX_PATH)
    todo = plan_updates(idx, files_by_date(files))
    if not todo:
        save_index(INDEX_PATH, idx)
        print("  새로 읽을 파일이 없습니다. 종료.")
        return

    print(f"\n  읽을 날짜 {len(todo)}개: {[d for d, _ in todo]}")
    success = total_skipped = 0
    for date_display, f in todo:
        try:
            ok, skipped = process_file(service, date_display, f)
            if ok:
                idx["dates"].append(date_display)
                idx["sources"][date_display] = source_of(f)
                success += 1
            total_skipped += skipped
        except Exception as e:
            print(f"  [{date_display}] 오류 발생: {e}")
    save_index(INDEX_PATH, idx)
    print(f"\n완료: {success}/{len(todo)}개 파일 처리")
    print(f"스킵된 vocab 줄: {total_skipped}개")


if __name__ == "__main__":
    main()
