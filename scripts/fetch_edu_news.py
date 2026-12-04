#!/usr/bin/env python3
"""
시도교육청 뉴스 헤드라인 수집 스크립트

Google 뉴스 RSS 검색으로 17개 시도교육청 관련 기사의 제목·언론사·시각·링크만 모아
data/edu_news/YYYY-MM-DD.json 에 교육청별로 저장합니다.

Claude API를 호출하지 않습니다 — API 키도 필요 없고 비용이 발생하지 않습니다.
(Google 뉴스 RSS는 공식 API가 아니므로 형식이 바뀌면 수집이 멈출 수 있습니다.
 이 스크립트가 실패해도 워크플로의 다른 단계에는 영향이 없도록 continue-on-error 로 실행합니다.)

수집 범위: 교육청별 마지막 성공 수집(index.json 의 last_run[교육청]) 이후 기사. 최대 7일, 첫 실행은 최근 24시간.
          수집이 실패한 교육청은 last_run 을 갱신하지 않아 다음 실행에서 다시 받는다.

중복 제외:
  1. 같은 링크
  2. 같은 기사가 여러 교육청 검색에 걸린 경우 → 제목에 먼저 나오는 교육청 하나에만 배정
  3. 같은 소식을 여러 언론사가 쓴 경우 → 같은 교육청 안에서 제목이 비슷하면 하나로 묶고 dup_count/dup_sources 로 표시
  4. 지난 14일 동안 이미 수집한 기사(링크, 같은 교육청의 비슷한 제목)는 다시 넣지 않음

같은 날 여러 번 실행하면 그날 파일에 새 기사만 이어 붙입니다.
"""

import json
import os
import re
import sys
import time
import urllib.parse
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta
from email.utils import parsedate_to_datetime

import pytz
import requests

OUT_DIR = "data/edu_news"
INDEX_PATH = os.path.join(OUT_DIR, "index.json")
KST = pytz.timezone("Asia/Seoul")

MAX_LOOKBACK = timedelta(days=7)
FIRST_RUN_LOOKBACK = timedelta(hours=24)
SEEN_DAYS = 14                 # 이 기간 안에 수집한 기사는 다시 넣지 않음
SIMILARITY = 0.5               # 제목 유사도(글자 2-gram 겹침 비율) 기준 — 이상이면 같은 소식으로 묶음
RSS_URL = "https://news.google.com/rss/search?q={q}&hl=ko&gl=KR&ceid=KR:ko"
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; edu-news-dashboard/1.0)"}
REQUEST_GAP = 1.0              # 요청 사이 간격(초)
RETRY_WAITS = (10, 30)         # 429 응답 시 재시도 전 대기(초)

# 표시 순서 = 정의 순서. 별칭은 검색어이자 "제목에 어느 교육청이 나오는지" 판정에 쓰임
OFFICES = {
    "서울": ["서울시교육청", "서울특별시교육청", "서울교육청"],
    "부산": ["부산시교육청", "부산광역시교육청", "부산교육청"],
    "대구": ["대구시교육청", "대구광역시교육청", "대구교육청"],
    "인천": ["인천시교육청", "인천광역시교육청", "인천교육청"],
    "광주": ["광주시교육청", "광주광역시교육청", "광주교육청"],
    "대전": ["대전시교육청", "대전광역시교육청", "대전교육청"],
    "울산": ["울산시교육청", "울산광역시교육청", "울산교육청"],
    "세종": ["세종시교육청", "세종특별자치시교육청", "세종교육청"],
    "경기": ["경기도교육청", "경기교육청"],
    "강원": ["강원도교육청", "강원특별자치도교육청", "강원교육청"],
    "충북": ["충청북도교육청", "충북교육청"],
    "충남": ["충청남도교육청", "충남교육청"],
    "전북": ["전북특별자치도교육청", "전라북도교육청", "전북교육청"],
    "전남": ["전라남도교육청", "전남교육청"],
    "경북": ["경상북도교육청", "경북교육청"],
    "경남": ["경상남도교육청", "경남교육청"],
    "제주": ["제주특별자치도교육청", "제주도교육청", "제주교육청"],
}


# ── 제목 정규화·유사도 ─────────────────────────────────────────

def clean_title(title: str, source: str) -> str:
    """Google 뉴스 제목 끝의 ' - 언론사' 제거"""
    title = (title or "").strip()
    if source and title.endswith(f" - {source}"):
        title = title[: -len(source) - 3].rstrip()
    return title


def normalize(title: str) -> str:
    """비교용: [단독]·(종합) 같은 꼬리표와 기호·공백을 없애고 소문자로"""
    t = re.sub(r"\[[^\]]*\]|\([^)]*\)|【[^】]*】|<[^>]*>", " ", title)
    t = re.sub(r"[^0-9a-zA-Z가-힣]", "", t)
    return t.lower()


def bigrams(norm: str) -> set[str]:
    return {norm[i:i + 2] for i in range(len(norm) - 1)} if len(norm) > 1 else {norm}


def similar(a: set[str], b: set[str]) -> bool:
    """짧은 쪽 제목의 2-gram 중 겹치는 비율 (overlap coefficient)"""
    if not a or not b:
        return False
    return len(a & b) / min(len(a), len(b)) >= SIMILARITY


def office_in_title(title: str) -> str | None:
    """제목에 가장 먼저 등장하는 교육청"""
    best, best_pos = None, len(title) + 1
    for office, aliases in OFFICES.items():
        for alias in aliases:
            pos = title.find(alias)
            if 0 <= pos < best_pos:
                best, best_pos = office, pos
    return best


# ── 수집 ──────────────────────────────────────────────────────

def fetch_office(office: str, day: str) -> list[dict]:
    """하루치(after:day before:day+1) 검색. RSS는 한 번에 최대 100건이라 하루 단위로 나눠 받는다."""
    nxt = (datetime.strptime(day, "%Y-%m-%d") + timedelta(days=1)).strftime("%Y-%m-%d")
    query = " OR ".join(f'"{a}"' for a in OFFICES[office]) + f" after:{day} before:{nxt}"
    url = RSS_URL.format(q=urllib.parse.quote(query))
    # 요청이 몰리면 Google 이 429(Too Many Requests)를 돌려준다 → 잠시 쉬었다가 재시도
    for wait in RETRY_WAITS:
        resp = requests.get(url, headers=HEADERS, timeout=20)
        if resp.status_code != 429:
            break
        print(f"  [429] {office} {day} — {wait}초 후 재시도")
        time.sleep(wait)
    else:
        resp = requests.get(url, headers=HEADERS, timeout=20)
    resp.raise_for_status()
    root = ET.fromstring(resp.content)

    items = []
    for it in root.iter("item"):
        source = (it.findtext("source") or "").strip()
        title = clean_title(it.findtext("title"), source)
        link = (it.findtext("link") or "").strip()
        pub = it.findtext("pubDate")
        if not title or not link or not pub:
            continue
        try:
            published = parsedate_to_datetime(pub).astimezone(KST)
        except (TypeError, ValueError):
            continue
        items.append({"title": title, "source": source, "link": link,
                      "published": published, "query_office": office})
    return items


# ── 저장된 데이터 ─────────────────────────────────────────────

def load_json(path: str, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def save_json(path: str, data) -> None:
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2, allow_nan=False)


def load_seen(now: datetime) -> tuple[set[str], dict[str, list[set[str]]]]:
    """최근 SEEN_DAYS 일 동안 저장한 기사의 링크(전체)와 제목 2-gram(교육청별)"""
    links: set[str] = set()
    grams: dict[str, list[set[str]]] = {o: [] for o in OFFICES}
    for i in range(SEEN_DAYS + 1):
        day = (now - timedelta(days=i)).strftime("%Y-%m-%d")
        data = load_json(os.path.join(OUT_DIR, f"{day}.json"), None)
        if not data:
            continue
        for office, arts in data.get("offices", {}).items():
            for a in arts:
                links.add(a["link"])
                links.update(a.get("dup_links", []))
                grams.setdefault(office, []).append(bigrams(normalize(a["title"])))
    return links, grams


# ── 중복 제거 ─────────────────────────────────────────────────

def dedupe(items: list[dict], seen_links: set[str],
           seen_grams: dict[str, list[set[str]]]) -> dict[str, list[dict]]:
    """제목 유사도 비교는 같은 교육청 안에서만 한다.
    (교육청마다 같은 형식의 공지 — 예: '2027학년도 초등학교 입학 준비 안내' — 를 내므로
     교육청을 넘어 비교하면 서로 다른 교육청 기사가 합쳐져 사라진다)"""
    # 오래된 기사부터 처리 → 같은 소식 중 가장 먼저 나온 기사가 대표가 됨
    items = sorted(items, key=lambda x: x["published"])
    groups: dict[str, list[dict]] = {o: [] for o in OFFICES}
    links_done: set[str] = set()

    for it in items:
        if it["link"] in links_done or it["link"] in seen_links:
            continue
        links_done.add(it["link"])
        # 여러 교육청 검색에 걸린 같은 링크는 위에서 걸러지고, 배정은 제목 기준이라 검색 순서와 무관
        office = office_in_title(it["title"]) or it["query_office"]
        grams = bigrams(normalize(it["title"]))
        if any(similar(grams, g) for g in seen_grams.get(office, [])):
            continue    # 지난 실행에서 이미 보여 준 소식

        for g in groups[office]:
            if similar(grams, g["_grams"]):
                if it["source"] and it["source"] not in g["dup_sources"] and it["source"] != g["source"]:
                    g["dup_sources"].append(it["source"])
                g["dup_links"].append(it["link"])
                g["dup_count"] += 1
                break
        else:
            groups[office].append({
                "title": it["title"], "source": it["source"], "link": it["link"],
                "published": it["published"],
                "dup_count": 0, "dup_sources": [], "dup_links": [], "_grams": grams,
            })

    by_office: dict[str, list[dict]] = {o: [] for o in OFFICES}
    for office, office_groups in groups.items():
        by_office[office] = sorted(
            ({
                "title":       g["title"],
                "source":      g["source"],
                "link":        g["link"],
                "published":   g["published"].strftime("%Y-%m-%d %H:%M"),
                "dup_count":   g["dup_count"],
                "dup_sources": g["dup_sources"],
                "dup_links":   g["dup_links"],
            } for g in office_groups),
            key=lambda a: a["published"], reverse=True,
        )
    return by_office


# ── 메인 ──────────────────────────────────────────────────────

def main() -> int:
    os.makedirs(OUT_DIR, exist_ok=True)
    now = datetime.now(KST)
    index = load_json(INDEX_PATH, {"dates": [], "last_run": {}})
    # 교육청별 마지막 성공 수집 시각. 수집이 (일부라도) 실패한 교육청은 갱신하지 않아
    # 다음 실행에서 실패 구간부터 다시 받는다. (이미 저장된 기사는 링크·제목 비교로 걸러짐)
    last_run = index.get("last_run") or {}
    if isinstance(last_run, str):       # 혹시 남아 있을 예전 형식(전체 공통 시각) 호환
        last_run = {o: last_run for o in OFFICES}

    def since_for(office: str) -> datetime:
        if last_run.get(office):
            since = datetime.fromisoformat(last_run[office]) - timedelta(hours=1)  # 발행 시각 지연 여유
            return max(since, now - MAX_LOOKBACK)
        return now - FIRST_RUN_LOOKBACK

    print("교육청 뉴스 수집")
    raw, failed, sinces = [], [], {}
    for office in OFFICES:
        since = sinces[office] = since_for(office)
        # 검색 날짜 경계가 KST 와 정확히 맞지 않으므로 하루 앞부터 오늘까지 조회 (겹치는 기사는 링크로 걸러짐)
        first = (since - timedelta(days=1)).date()
        search_days = [(first + timedelta(days=i)).strftime("%Y-%m-%d")
                       for i in range((now.date() - first).days + 1)]
        got, errors = [], 0
        for day in search_days:
            try:
                got.extend(fetch_office(office, day))
            except Exception as e:
                errors += 1
                print(f"  [WARN] {office} {day} 수집 실패: {e}")
            time.sleep(REQUEST_GAP)
        if errors:
            failed.append(office)
        else:
            last_run[office] = now.isoformat()
        recent = [i for i in got if i["published"] >= since]
        raw.extend(recent)
        print(f"  {office}: {len(recent)}건 ({since:%m-%d %H:%M} 이후, 검색 {len(search_days)}일"
              f"{f', 실패 {errors}회' if errors else ''})")

    if len(failed) == len(OFFICES) and not raw:
        print("[ERROR] 모든 교육청 수집 실패 — 저장하지 않습니다")
        return 1

    seen_links, seen_grams = load_seen(now)
    by_office = dedupe(raw, seen_links, seen_grams)
    new_total = sum(len(a) for a in by_office.values())

    today = now.strftime("%Y-%m-%d")
    path = os.path.join(OUT_DIR, f"{today}.json")
    day = load_json(path, {"date": today, "runs": [], "offices": {}})
    for office in OFFICES:
        merged = by_office[office] + day["offices"].get(office, [])
        merged.sort(key=lambda a: a["published"], reverse=True)
        day["offices"][office] = merged
    day["offices"] = {o: day["offices"][o] for o in OFFICES}   # 표시 순서 고정
    day["runs"].append({"collected_at": now.strftime("%Y-%m-%d %H:%M KST"),
                        "since": min(sinces.values()).strftime("%Y-%m-%d %H:%M KST"),
                        "new": new_total, "failed": failed})
    day["total"] = sum(len(a) for a in day["offices"].values())
    save_json(path, day)

    dates = set(index.get("dates", []))
    dates.add(today)
    index = {"dates": sorted(dates, reverse=True), "last_run": last_run}
    save_json(INDEX_PATH, index)

    print(f"완료: 새 헤드라인 {new_total}건 (수집 {len(raw)}건에서 중복 제외) → {path}")
    if failed:
        print(f"  수집 실패 교육청: {', '.join(failed)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
