# AGENTS.md — 공통 작업 규칙

Claude Code와 Codex가 함께 지키는 규칙입니다. 프로젝트 구조와 진행 상황은 `PROGRESS.md`(로컬 전용)와 `git log`를 보세요.

## 프로젝트 한 줄 요약

`index.html`(정적 페이지)이 `data/*.json`을 읽어 보여 주는 개인 경제 대시보드입니다. 데이터는 GitHub Actions(`.github/workflows/update.yml`)가 `scripts/*.py`로 만들어 커밋합니다.

## 협업 방식

- **작업 하나에 담당자 한 명.** 같은 문제를 두 에이전트가 동시에 고치지 않습니다. 누가 맡을지는 사용자가 정합니다.
- **교차 리뷰.** 한쪽이 구현하면 다른 쪽이 리뷰·검증합니다. 역할은 작업마다 바뀔 수 있습니다.
- **순서대로 작업.** 기본은 `main`에서 한 번에 한 에이전트만 작업합니다. 동시에 작업해야 할 때만 각자 별도 브랜치나 worktree를 씁니다.
- **인계 기록.** 작업이 끝나면 `PROGRESS.md`의 "작업 로그"에 짧게 남깁니다: 날짜 · 담당 · 목적 · 바꾼 파일 · 검증 결과 · 남은 문제. 커밋 메시지에 이미 있는 내용은 반복하지 않습니다.
- **커밋·푸시는 사용자가 요청할 때만.** `main`에 푸시하면 GitHub Pages에 바로 반영됩니다.

## 코드·데이터 규칙

- **`data/`를 손으로 고치지 않습니다.** 데이터 문제는 스크립트를 고친 뒤 워크플로를 다시 실행해 다시 만듭니다. (예외: 사용자가 명시적으로 요청한 초기화)
- **JSON에 `NaN`/`Infinity` 금지.** 브라우저 `JSON.parse`가 실패해 화면 전체가 멈춥니다. `json.dump(..., allow_nan=False)`를 쓰고 결측값은 `None`(null)으로 넣습니다.
- **비활성 파이프라인 보존.** `fetch_hankyung.py`, `fetch_kb_report.py`는 워크플로에서 `if: false`로 꺼져 있을 뿐 코드는 남겨 둡니다. 지우거나 다시 켜기 전에 사용자에게 확인합니다.
- **Claude API 비용.** API를 부르는 스크립트(`generate_comments.py`, `generate_blog.py`, `fetch_hankyung.py`, `fetch_kb_report.py`)는 실행할 때마다 비용이 듭니다. 테스트로 함부로 실행하지 말고, 새 호출을 추가하면 `usage_log.record()`로 사용량을 기록합니다.
- **비밀값.** API 키와 서비스 계정 JSON은 GitHub 시크릿(`ANTHROPIC_API_KEY`, `FRED_API_KEY`, `GOOGLE_CREDENTIALS`)에만 둡니다. 코드나 커밋에 넣지 않습니다.
- **Drive API.** 모든 호출에 `supportsAllDrives=True`, `includeItemsFromAllDrives=True`를 붙입니다.

## 커밋 메시지

`<type>: <한국어 설명>` 형식입니다. type은 `feat` / `fix` / `chore` / `refactor` / `test` 중 하나입니다.
예: `fix: 한국 시세 NaN 으로 대시보드가 멈추는 문제 (빈 종가 행 제외 + NaN→null)`
`📊 데이터 업데이트: ...` 커밋은 워크플로 전용이니 사람이나 에이전트가 쓰지 않습니다.

## 수정 후 확인

1. JSON 유효성 (`NaN`이 있어도 실패하게 검사):
   ```
   python -c "import json,glob;[json.load(open(f,encoding='utf-8'),parse_constant=lambda c:(_ for _ in ()).throw(ValueError(f+': '+c))) for f in glob.glob('data/**/*.json',recursive=True)];print('OK')"
   ```
2. 화면: `python -m http.server 8000`으로 띄우고 `http://localhost:8000`에서 바꾼 탭이 실제로 그려지는지, 콘솔 오류가 없는지 확인합니다(`file://`로 열면 fetch가 막힙니다).
3. 스크립트를 고쳤다면 Actions에서 워크플로를 수동 실행한 뒤 실행 로그와 다시 만들어진 데이터를 확인합니다.
