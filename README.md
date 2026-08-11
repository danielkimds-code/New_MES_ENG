# NAVER WORKS Message Translator

NAVER WORKS PC 메신저의 업무 대화를 **읽기 전용**으로 수집해서,
문맥을 고려한 자연스러운 한국어로 번역하고, 업무 정보를 추출해
SQLite / CSV / Excel 데이터베이스로 축적하는 Windows 데스크톱 프로그램입니다.

축적된 데이터는 검색·요약·재분석할 수 있습니다.

```
NAVER WORKS
  → 채팅방 탐색
  → 신규 메시지만 수집       ← Checkpoint 이후만
  → 원문 저장 (commit)
  → 문맥 기반 번역
  → 업무 의미 분석
  → CSV / Excel 저장
  → 전체 데이터 검색 / 오늘 업무 요약 / 이슈 검색 / 과거 재분석
```

---

## 가장 중요한 동작 원칙

1. **원문은 절대 삭제하지 않습니다.** 번역과 원문은 분리 저장됩니다.
2. **이미 번역한 메시지는 다시 번역하지 않습니다.** (`message_hash` UNIQUE + 상태 관리)
3. 며칠 동안 프로그램을 켜지 않아도 **마지막 처리 지점(Checkpoint)부터 이어서** 처리합니다.
4. 과거 대화를 다시 읽어도 **기존 메시지는 API 로 다시 보내지 않습니다.** (문맥 참고용으로만 사용)
5. Checkpoint 는 **채팅방별로** 저장됩니다.
6. 프로그램이 중간에 종료되어도 다시 시작하면 이어서 처리합니다.
7. **Read Only** — 메시지 전송·삭제, 채팅방 나가기, 사용자 초대, 설정 변경을 절대 하지 않습니다.
8. **NAVER WORKS ID / Password 를 저장하지 않습니다.** 로그인은 사용자가 직접 합니다.

### 재실행 시 동작 (핵심)

```
채팅방 열기
  → 최근 메시지부터 과거 방향으로 탐색
  → 저장된 Checkpoint 메시지 발견
  → 그 순간 과거 탐색 STOP          ← 무한 스크롤하지 않음
  → Checkpoint 이후 신규 메시지만 추출
  → 기존 DB 최근 메시지를 Context 로 참고
  → 신규 메시지만 번역
  → DB 추가 → Checkpoint 갱신
```

### Start Point 와 Checkpoint 의 차이

| | 의미 | 변경 빈도 |
|---|---|---|
| **Start Point** | 최초에 어디서부터 수집할지 사용자가 정한 기준 | 거의 안 바뀜 |
| **Checkpoint** | 지금까지 어디까지 처리했는지 프로그램이 기억하는 위치 | 수집할 때마다 갱신 |

---

## 설치

```bat
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
```

Python 3.10 이상 (Windows 10/11 권장).

### OpenAI API Key 설정

코드에 하드코딩하지 않습니다. 아래 중 **하나**를 사용하세요.

1. 프로그램 실행 후 `[설정] → OpenAI API` 에서 입력 (권장, Windows 자격 증명 관리자에 저장)
2. `.env` 파일 — `.env.example` 을 복사해서 사용
   ```
   copy .env.example .env
   ```
3. Windows 환경 변수 `OPENAI_API_KEY`

API Key 는 화면에서 항상 마스킹되며, 로그에도 절대 기록되지 않습니다.

---

## 실행

```bat
python main.py                  :: GUI 실행
python main.py --dummy          :: 테스트 모드(샘플 데이터)로 실행
python main.py --check          :: 연결 상태 / 라이브러리 상태만 확인
python main.py --collect        :: GUI 없이 수집 (작업 스케줄러 등록용)
python main.py --collect --no-translate
python main.py --export-csv
python main.py --export-excel
python main.py --add-room "V2E" --start-mode today
python main.py --list-rooms
```

### 처음 사용하는 순서

1. **NAVER WORKS PC 앱을 실행하고 직접 로그인**합니다.
2. `python inspect_naverworks.py` 로 UI 구조를 확인합니다. (아래 참고)
3. `python main.py` 로 프로그램을 실행합니다.
4. 상단에서 `NAVER WORKS 상태: 연결됨` 을 확인합니다.
5. `[채팅방 등록]` 으로 수집할 채팅방을 등록하고 **번역 시작 위치**를 지정합니다.
6. `[수집 + 번역]` 을 누릅니다.
7. 이후에는 같은 버튼만 누르면 **신규 메시지만** 처리됩니다.

> 처음에는 `config/settings.json` 의 `app.dummy_mode` 가 `true` 입니다.
> 샘플 데이터로 전체 기능을 먼저 확인한 뒤, `[설정] → 수집/번역` 에서 테스트 모드를 끄세요.

---

## 화면 구성

### 상단
- NAVER WORKS 연결 상태 / OpenAI API 상태
- 누적 메시지, 오늘 메시지, 번역 대기·실패, 미완료 업무 건수

### 중앙 — 등록된 채팅방
채팅방별 시작 위치, **마지막 처리 지점(Checkpoint)**, 최근 확인 시각, 누적/대기/실패 건수.
행을 우클릭하면 채팅방 단위 수집, Checkpoint 초기화·복구·수동 지정을 할 수 있습니다.

### 하단 — 실시간 수집 패널
수집이 진행되는 동안 무슨 일이 벌어지는지 바로 볼 수 있습니다.

| 탭 | 내용 |
|---|---|
| **실시간 수집** | 메시지가 화면에서 발견되는 즉시 한 행씩 추가됩니다. 상태가 `탐색됨 → 저장됨 → 번역 완료 → 번역+분석 완료` 로 갱신되고, 이미 저장된 메시지는 `중복 (이미 저장됨)` 으로 표시됩니다. Critical/High 는 색으로 강조됩니다. |
| **실행 로그** | `logs/app.log` 로 남는 내용이 실시간으로 흐릅니다. |
| **결과 요약** | 채팅방별 수집 결과 리포트 |

상단 줄에는 현재 단계, `탐색 · 저장 · 번역 · 실패` 카운터, 진행률, **[중지]** 버튼이 있습니다.

### 버튼
`[채팅방 등록]` `[신규 메시지 수집]` `[수집 + 번역]` `[오늘 업무 요약]`
`[전체 대화 검색]` `[미완료 업무]` `[Excel Export]` `[설정]` `[로그 보기]`

메뉴에는 `미처리(대기/실패) 재시도`, `UI 구조 검사`, `Checkpoint 관리`, `재번역` 이 있습니다.

---

## NAVER WORKS UI 구조 검사

NAVER WORKS PC 앱의 내부 UI 구조는 버전/환경에 따라 다릅니다.
프로그램은 특정 구조를 가정하지 않지만, 아래 도구로 실제 구조를 확인하면 정확도가 올라갑니다.

```bat
python inspect_naverworks.py                     :: 트리 + 후보 출력
python inspect_naverworks.py --depth 15
python inspect_naverworks.py --json logs\ui_tree.json
python inspect_naverworks.py --save logs\ui_tree.txt
python inspect_naverworks.py --windows           :: 열린 창 목록만
```

각 Element 의 Name / AutomationId / ControlType / ClassName / BoundingRectangle 을 출력하고,
**메시지 영역·채팅방 목록 후보**를 점수 순으로 추천합니다.

추천된 값을 `config/settings.json` 에 넣으면 휴리스틱 탐색 대신 정확히 찾아갑니다.

```json
"naverworks": {
  "selectors": {
    "chat_list_automation_id": "",
    "message_list_automation_id": "",
    "message_list_name": ""
  }
}
```

GUI 에서는 `도구 → NAVER WORKS UI 구조 검사` 로도 실행할 수 있습니다.

### 수집 방식 우선순위

1. **Windows UI Automation** (기본, 텍스트를 직접 읽음)
2. Clipboard (UI Automation 이 안 될 때)
3. 접근성 API
4. **OCR** — 마지막 수단이며 기본 비활성. 같은 화면을 반복 OCR 하지 않습니다.

---

## 데이터

| 경로 | 내용 |
|---|---|
| `data/messages.db` | SQLite 메인 DB (정본) |
| `data/checkpoints.json` | 채팅방별 마지막 처리 지점 (확인용 사본) |
| `data/messages_master.csv` | CSV Export |
| `data/messages_master.xlsx` | Excel Export |
| `logs/app.log` | 실행 로그 (민감정보 자동 마스킹) |
| `logs/crash.log` | 비정상 종료 기록 |

### 테이블

`chat_rooms` / `messages` / `checkpoints` / `tasks` / `settings`

`messages` 주요 컬럼:
`message_hash`(UNIQUE) · `datetime` · `sender` · `original_text` · `korean_translation` ·
`business_meaning` · `category` · `importance` · `model` · `lot` · `equipment` · `process` ·
`issue` · `action` · `owner` · `due_date` · `translation_status` · `analysis_status`

상태값: `pending` / `processing` / `completed` / `failed`
번역과 분석 상태는 **분리**되어 있어, 번역만 성공하고 분석이 실패한 경우 분석만 재시도합니다.

### Excel Sheet 구성
`Messages` (자동 필터, 첫 행 고정, 열 너비 자동, 중요도 색상) / `Open Tasks` / `Daily Summary` / `Chat Rooms`

---

## 비용 절감 설계

- 이미 `completed` 인 메시지는 **어떤 경우에도** API 로 다시 보내지 않습니다.
- `message_hash` 로 중복을 먼저 걸러 저장/번역 자체를 건너뜁니다.
- 기존 메시지는 **Context 로만** 사용하고 번역 대상에 넣지 않습니다. (기본 20개, 길이 제한 있음)
- 신규 메시지는 Batch(기본 15건)로 묶어 호출합니다.
- **Model / Lot / 설비 / 공정 / 담당자 / 기한은 정규식으로 먼저 추출**하고,
  AI 에는 후보만 힌트로 넘겨 판단하기 어려운 부분만 보완하게 합니다.
- API Key 가 없거나 호출이 실패해도 정규식·규칙 기반으로 최소한의 분류가 채워집니다. (비용 0)

정규식 패턴과 키워드는 `config/settings.json` 의 `extraction` 섹션에서 관리합니다.

```
Lot  : VN260619-510-036-0, SA260714-38-001-0, RW260725-261-001-0
설비  : Jet 5, Line 3, Rack số 7, ATE, Bể Ni số 2
```

---

## 용어집

일반 번역기가 오역하기 쉬운 제조 현장 용어를 `config/glossary.json` 에서 관리합니다.
AI 번역 시 **메시지에 실제로 등장하는 용어만** 골라 프롬프트에 넣습니다(토큰 절약).

```
ENIG, ENEPIG, Ni, Au, Pd, Jet, ATE, Dummy, Lot, PNL, MTO, NG, Hold,
Soldering, Etch, Catalyst, Thickness, Model, Line, Rack,
Mạ vàng(금도금), Giao ca(교대 인수인계), Dị vật(이물), Rửa(세정),
Cuốn(감김/말림), Hàng(제품), Bể(도금조), Dừng máy(설비 정지) ...
```

`[설정] → 용어집` 에서 추가·수정할 수 있습니다.

---

## 검색

### 조건 검색
날짜 / 기간 / 채팅방 / 작성자 / Model / Lot / 공정 / 설비 / Category / 중요도 / 키워드

### 자연어 검색
```
오늘 금도금 관련 문제 알려줘
최근 Ni 두께 NG 있었어?
AMB689 관련 최근 이슈 알려줘
지난 일주일 V2E에서 가장 많이 발생한 문제는?
어제 설비 고장 내용 정리해줘
```

DB 에서 근거 메시지를 **먼저 찾은 뒤** AI 가 정리합니다.
AI 는 DB 에 없는 내용을 만들어내지 않으며, 모든 항목에 **근거 메시지 id** 를 표시합니다.
결과 아래에는 항상 근거 원문 메시지가 함께 표시됩니다.

결과 항목: 핵심 내용 / 문제 / 원인(추정) / 현재 조치 / 담당자 / 모델 / Lot / 설비 / 채팅방 / 시간 / 추가 확인 사항

---

## 오늘 업무 요약

`[오늘 업무 요약]` 버튼으로 생성합니다.

```
생산 / 품질 / 설비 / ENIG·도금 / 약품 / 평가 / 긴급사항 / 미완료 업무
```

각 항목은 짧게, 관련 Model·Lot 과 근거 메시지 id 를 함께 표시합니다.
API Key 가 없으면 카테고리 기반 규칙 요약으로 대체됩니다.

---

## 미완료 업무 추적

`확인 필요`, `재검`, `Hold`, `보고 필요`, `내일 확인`, `cần kiểm tra` 등이 포함된 메시지에서
업무를 자동 등록하고 `Open / In Progress / Done` 으로 관리합니다.
키워드는 `config/settings.json` 의 `extraction.open_task_keywords` 에서 수정할 수 있습니다.

---

## 재번역 / Checkpoint 수동 조작

기본적으로 `completed` 메시지는 다시 번역하지 않습니다.
필요할 때만 아래 기능으로 명시적으로 실행합니다.

- `재번역 → 선택 날짜 / 기간 / 전체` (전체는 2단계 확인창)
- 검색 화면의 `선택 메시지 재번역`
- 채팅방 우클릭 → `Checkpoint 초기화` / `DB 기준으로 복구` / `특정 날짜부터 다시 수집`

Checkpoint 를 초기화해도 이미 저장된 메시지는 hash 중복 검사로 걸러지므로
**재번역 비용이 발생하지 않습니다.**

Checkpoint 를 못 찾은 경우에는 화면에 안내가 표시되며,
`현재 위치부터 계속` / `날짜로 다시 찾기` / `Checkpoint 재설정` 중에서 선택할 수 있습니다.

---

## 오류가 나도 데이터를 잃지 않는 구조

```
NAVER WORKS 수집 → DB 원문 저장 → commit → AI 번역 → DB 업데이트
```

- 번역보다 **원문 저장이 항상 먼저**입니다.
- Checkpoint 는 **원문이 DB 에 정상 저장된 것을 확인한 뒤에만** 갱신합니다.
- 번역 실패는 Checkpoint 갱신을 막지 않습니다.
  → 다음 실행에서 NAVER WORKS 를 다시 읽을 필요 없이, DB 에서 `failed` 인 것만 재번역합니다.
- 채팅방 하나에서 오류가 나도 전체가 멈추지 않고 다음 채팅방으로 넘어갑니다.
- 처리되지 않은 예외, 스레드 예외, Qt 내부 오류를 모두 잡아
  `logs/app.log`·`logs/crash.log` 에 남기고 화면에 표시합니다.
  **아무 메시지 없이 프로그램이 꺼지지 않습니다.**

---

## 테스트 모드 (Dummy)

NAVER WORKS 없이 전체 파이프라인을 검증할 수 있습니다.

```bat
python main.py --dummy
```

`sample_data/messages.json` 의 한국어·베트남어 혼합 샘플 대화를 사용합니다.
(`date` 값의 `TODAY`, `TODAY-1`, `TODAY-2` 는 실행일 기준으로 자동 변환됩니다.)

DB 저장 · Checkpoint · 증분 수집 · 번역 · 분석 · 검색 · 요약 · Export 를 모두 테스트할 수 있습니다.

---

## 프로젝트 구조

```
main.py                     진입점 (GUI / CLI / 크래시 핸들러)
inspect_naverworks.py       UI Automation 트리 진단 도구

naverworks/                 NAVER WORKS 제어 (Read Only)
  connector.py              실행 / 로그인 상태 확인
  inspector.py              UI 트리 검사 + 후보 추천
  navigator.py              채팅방 탐색 / 열기
  chatroom_manager.py       채팅방 등록 관리
  message_reader.py         UIA / Clipboard / OCR / Dummy 리더
  scroll_manager.py         스크롤 제어
  checkpoint_finder.py      Checkpoint 탐색 + 신규 메시지 추출  ← 핵심
  parsing.py                화면 텍스트 → 메시지 복원
  uia_backend.py            Windows 전용 라이브러리 래퍼

ai/                         OpenAI 연동
  client.py                 API 클라이언트 (재시도 / 사용량)
  prompts.py                프롬프트 템플릿
  translator.py             문맥 기반 배치 번역
  analyzer.py               업무 정보 추출 / 분류
  classifier.py             규칙 기반 분류 (API 미사용)
  extractor.py              정규식 우선 추출
  summarizer.py             오늘 요약 / 자연어 검색

core/                       오케스트레이션
  collector.py              수집 파이프라인
  search.py                 검색 서비스
  app_context.py            공용 컨텍스트

data/                       저장 계층 (+ 런타임 데이터 위치)
  database.py  models.py  checkpoint.py  csv_export.py  excel_export.py

ui/                         PySide6 GUI
  main_window.py  live_panel.py  chatroom_dialog.py
  search_dialog.py  settings_dialog.py  tasks_dialog.py
  summary_dialog.py  workers.py

utils/                      config / logger / hashing / secrets /
                            regex_extract / progress / paths

config/settings.json        모든 동작 설정 (하드코딩 최소화)
config/glossary.json        제조 현장 용어집
sample_data/messages.json   테스트용 샘플 대화
```

---

## 안전 규칙

이 프로그램이 **절대 하지 않는 것**:

- NAVER WORKS 메시지 삭제
- 메시지 자동 전송
- 채팅방 나가기
- 사용자 초대
- NAVER WORKS 설정 변경
- NAVER WORKS ID / Password 저장

자동 수집 중에는 화면에 `현재 자동 수집 중입니다. NAVER WORKS 창을 조작하지 마세요.` 가 표시됩니다.

---

## 문제 해결

| 증상 | 확인 |
|---|---|
| `NAVER WORKS 상태: 실행되지 않음` | PC 앱 실행 여부. 프로세스명이 다르면 `settings.json` 의 `naverworks.process_names` 에 추가 |
| `실행 중 (창을 찾지 못함)` | 창이 트레이에 있는지 확인. `window_title_patterns` 확인 |
| `채팅방 목록을 찾지 못했습니다` | `inspect_naverworks.py` 실행 후 `selectors.chat_list_*` 설정 |
| 메시지가 안 읽힘 | `inspect_naverworks.py` 실행 후 `selectors.message_list_*` 설정 |
| `마지막 처리 메시지를 찾지 못했습니다` | `naverworks.max_scroll` 을 늘리거나 Checkpoint 를 날짜로 재설정 |
| 번역이 전부 실패 | `[설정] → 연결 테스트`. 원문은 이미 저장되어 있으므로 `미처리 재시도` 로 복구 |
| Excel 저장 실패 | 해당 파일이 Excel 에서 열려 있는지 확인 |
| 프로그램이 갑자기 종료됨 | `logs/crash.log` 와 `logs/app.log` 확인 |
