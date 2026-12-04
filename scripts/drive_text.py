#!/usr/bin/env python3
"""
Google Drive 폴더의 "날짜별 텍스트 파일"을 읽는 공용 모듈.
fetch_economy_news.py(한경), fetch_wsj.py(WSJ)가 함께 쓴다.

규칙을 느슨하게 둔다 — "그 날짜 파일이면 무조건 읽는다":
  - 파일 형식: .txt / .md / 그 밖의 text/* / 구글 문서 (구글 문서는 일반 텍스트로 내보내 읽음)
  - 파일 이름의 날짜: "2026년 12월 4일", "2026-12-04", "2026.12.04", "2026_12_04", "20261204",
    연도 없는 "12월 4일"(연도는 파일 수정 시각 기준)
  - 같은 날짜 파일이 여러 개면 가장 최근에 수정한 파일 하나
  - 인코딩: UTF-8(BOM 포함) → 실패하면 CP949(윈도우 메모장 ANSI)
  - 수정 반영: index.json 의 "sources"[날짜] 에 읽은 파일 id·수정 시각을 남기고,
    파일이 바뀌면 다음 실행에서 그 날짜를 다시 읽는다

Claude API를 호출하지 않는다.
"""

import io
import json
import os
import re
from datetime import date, datetime

from google.oauth2 import service_account
from googleapiclient.discovery import build
from googleapiclient.http import MediaIoBaseDownload

SCOPES = ["https://www.googleapis.com/auth/drive.readonly"]
_DRIVE_PARAMS = dict(includeItemsFromAllDrives=True, supportsAllDrives=True)
GOOGLE_DOC = "application/vnd.google-apps.document"
TEXT_EXTS = (".txt", ".md", ".markdown", ".text")


# ── Drive 접근 ────────────────────────────────────────────────

def get_drive_service():
    info = json.loads(os.environ["GOOGLE_CREDENTIALS"])
    creds = service_account.Credentials.from_service_account_info(info, scopes=SCOPES)
    return build("drive", "v3", credentials=creds)


def find_folder(service, name: str, parent_id: str | None = None) -> str | None:
    conditions = [f"name='{name}'", "mimeType='application/vnd.google-apps.folder'", "trashed=false"]
    if parent_id:
        conditions.append(f"'{parent_id}' in parents")
    print(f"  폴더 검색: '{name}'" + (f" (parent={parent_id})" if parent_id else " (전체 Drive)"))
    res = service.files().list(q=" and ".join(conditions), fields="files(id,name)", **_DRIVE_PARAMS).execute()
    files = res.get("files", [])
    if files:
        print(f"    → 발견: {files[0]['name']} (id={files[0]['id']})")
        return files[0]["id"]
    print("    → 없음")
    return None


def is_text_file(f: dict) -> bool:
    mime = f.get("mimeType", "")
    return (mime.startswith("text/") or mime == GOOGLE_DOC
            or f.get("name", "").lower().endswith(TEXT_EXTS))


def list_text_files(service, folder_id: str) -> list[dict]:
    """폴더 바로 아래의 텍스트로 읽을 수 있는 파일 전부 (페이지 넘김 포함)"""
    files, token = [], None
    while True:
        res = service.files().list(
            q=f"'{folder_id}' in parents and trashed=false and mimeType != 'application/vnd.google-apps.folder'",
            fields="nextPageToken, files(id,name,mimeType,modifiedTime)",
            pageSize=1000, pageToken=token, **_DRIVE_PARAMS,
        ).execute()
        files.extend(res.get("files", []))
        token = res.get("nextPageToken")
        if not token:
            break
    skipped = [f["name"] for f in files if not is_text_file(f)]
    if skipped:
        print(f"  텍스트가 아니라 건너뛴 파일 {len(skipped)}개: {skipped[:5]}")
    return [f for f in files if is_text_file(f)]


def decode_text(raw: bytes) -> str:
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw.decode("cp949", errors="replace")


def download_text(service, f: dict) -> str:
    if f.get("mimeType") == GOOGLE_DOC:
        req = service.files().export_media(fileId=f["id"], mimeType="text/plain")
    else:
        req = service.files().get_media(fileId=f["id"], supportsAllDrives=True)
    buf = io.BytesIO()
    dl = MediaIoBaseDownload(buf, req)
    done = False
    while not done:
        _, done = dl.next_chunk()
    return decode_text(buf.getvalue()).replace("\r\n", "\n").replace("\r", "\n")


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


def parse_date(name: str, modified: str | None = None) -> str | None:
    """파일 이름에서 날짜(YYYY-MM-DD)를 찾는다. 못 찾으면 None."""
    for pat in _FULL_PATTERNS:
        for m in pat.finditer(name):
            got = _valid(*map(int, m.groups()))
            if got:
                return got
    m = _NO_YEAR.search(name)
    if m and modified:
        mod = datetime.fromisoformat(modified.replace("Z", "+00:00"))
        month, day = int(m.group(1)), int(m.group(2))
        # 1월에 올린 "12월 31일" 파일처럼 수정 시각보다 한참 뒤 달이면 전년도로 본다
        year = mod.year - 1 if month > mod.month + 1 else mod.year
        return _valid(year, month, day)
    return None


def files_by_date(files: list[dict]) -> dict[str, dict]:
    """날짜별 파일 하나 (같은 날짜가 여럿이면 가장 최근 수정본)"""
    picked: dict[str, dict] = {}
    for f in files:
        d = parse_date(f["name"], f.get("modifiedTime"))
        if d is None:
            print(f"  [경고] 파일 이름에서 날짜를 찾지 못해 건너뜀: {f['name']}")
            continue
        if d not in picked or f.get("modifiedTime", "") > picked[d].get("modifiedTime", ""):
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
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(idx, f, ensure_ascii=False, indent=2, allow_nan=False)


def source_of(f: dict) -> dict:
    return {"file_id": f["id"], "name": f["name"], "modified": f.get("modifiedTime")}


def plan_updates(idx: dict, picked: dict[str, dict]) -> list[tuple[str, dict]]:
    """새로 읽거나 다시 읽을 (날짜, 파일) 목록.
    - 처음 보는 날짜 → 읽음 (index 의 "skipped" 에 적힌 날짜는 제외)
    - 이미 읽은 날짜인데 파일이 바뀜(다른 파일이거나 수정 시각이 다름) → 다시 읽음
    - 예전 방식으로 읽어 sources 기록이 없는 날짜 → 지금 파일을 기준으로 기록만 하고 다시 읽지 않음
    """
    skipped = set(idx.get("skipped", []))
    todo = []
    for d, f in sorted(picked.items()):
        if d in skipped:
            continue
        if d not in idx["dates"]:
            todo.append((d, f))
            continue
        src = idx["sources"].get(d)
        if src is None:
            idx["sources"][d] = source_of(f)
        elif (src.get("file_id"), src.get("modified")) != (f["id"], f.get("modifiedTime")):
            print(f"  [{d}] 파일이 바뀌어 다시 읽습니다: {f['name']}")
            todo.append((d, f))
    return todo
