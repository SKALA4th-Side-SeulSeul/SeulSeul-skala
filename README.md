<p>
<img src="docs/assets/readme/hero.png" alt="슬슬: Slack 공지를 내 할 일로 바꿔 줍니다. 제출 링크와 마감일을 찾아 개인 DM에 정리하는 봇" width="100%">
</p>

## 어떤 문제를 푸나요

SKALA 4기 광주캠퍼스의 공지는 전체 채널과 반별 채널에 나뉘어 올라옵니다. 학생은 내 반에 해당하는 제출 링크와 마감일을 직접 찾아야 했습니다. 슬슬(SeulSeul)은 공지를 읽어 학생마다 할 일을 한 줄씩 만들고, 새 메시지를 쌓지 않고 **개인 DM 하나를 계속 갱신**합니다.

- **학생:** 내 반의 할 일만 받고 버튼으로 완료를 표시합니다. 공지 원문이 바뀌면 목록도 바뀝니다.
- **운영자:** 관리 콘솔에서 실패한 공지를 다시 분석하고, 백업을 예약하고, 모든 서비스의 로그를 검색합니다.

<p>
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/readme/dm-dark.png">
  <img src="docs/assets/readme/dm-light.png" alt="학생이 받는 체크리스트 DM과 마감 알림 DM 예시" width="100%">
</picture>
</p>

<sub>코드의 화면 정의에 맞춰 다시 만든 예시이며, 공지와 날짜는 가상 데이터입니다.</sub>

## 사용 방법

1. Slack 프로필의 **성명**을 `4기_광주_2반_홍길동` 형식으로 맞춥니다. 봇은 이 이름으로 반을 구분합니다.
2. `/seulseul 시작`을 입력하면 개인 DM에 체크리스트가 도착합니다.
3. 제목을 눌러 제출한 뒤 `✓`를 누릅니다. 봇은 실제 제출 여부를 확인하지 않습니다. 잘못 눌렀다면 `완료 보기`에서 `↶`로 되돌립니다.
4. `/seulseul 해지`를 입력하면 학생 정보와 체크리스트를 지웁니다.

## 공지가 체크리스트가 되기까지

<p>
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/readme/flow-dark.png">
  <img src="docs/assets/readme/flow-light.png" alt="공지 수집, AI 분석, 원문 대조, 학생별 배정, DM 갱신 순서와 자동 재처리, 운영자 확인 경로" width="100%">
</picture>
</p>

1. **공지 수집:** 정한 채널에서 폼과 문서 링크를 찾습니다.
2. **AI 분석:** 제목, 요약, 마감일과 그 근거를 뽑습니다.
3. **원문 대조:** 코드가 원문에서 마감 후보를 따로 계산하고, 월, 일, 시각이 맞는 답만 저장합니다.
4. **학생별 배정:** 대상 반 학생에게 링크마다 한 번만 넣습니다.
5. **DM 갱신:** 새로 보내지 않고 같은 메시지를 고칩니다.

AI 서버 연결이 끊기면 5분, 15분, 1시간 뒤에 다시 분석합니다. 세 번 모두 실패하거나 마감일이 원문과 다르면 운영자가 확인합니다. 새 공지는 확인이 끝날 때까지 학생에게 보이지 않습니다.

### 체크리스트에 넣지 않는 공지

- 스레드 답글
- `docs.google.com`, `forms.gle`, `form.naver.com` 같은 폼이나 문서 주소가 아닌 링크. `naver.me` 단축 주소와 Google Drive 링크도 넣지 않습니다.
- 마감일도 행사 날짜도 없는 공지. 분석 실패로 남아 운영자가 확인합니다.

## 시스템 구성

<p>
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/readme/arch-dark.png">
  <img src="docs/assets/readme/arch-light.png" alt="Oracle ARM VM 안의 슬슬 봇, PostgreSQL, 관리 콘솔, 앱 설치 서버와 바깥의 Slack, NVIDIA Build API 연결" width="100%">
</picture>
</p>

| 선택 | 이유 |
| --- | --- |
| Slack Socket Mode | 봇이 Slack에 먼저 연결하므로 Slack 이벤트용 공개 주소가 없습니다. 앱 설치용 주소만 ngrok으로 엽니다. |
| NVIDIA Build API와 Ollama | 운영은 NVIDIA를 쓰고, API 키가 없는 로컬 개발은 Ollama를 씁니다. `.env`의 제공자와 모델 설정만 바꾸면 되고 응답 검증 코드는 같습니다. |
| PostgreSQL, SQLAlchemy, Alembic | 학생, 공지, 체크리스트의 관계를 외래 키와 UNIQUE 제약으로 지키고 구조 변경을 마이그레이션으로 남깁니다. |
| Oracle ARM VM, Rootless Docker | 요청이 없어도 멈추지 않는 서버가 필요했습니다. 봇과 DB를 전용 계정의 권한 안에서 실행합니다. |

패키지별 책임은 [아키텍처](docs/ARCHITECTURE.md), 코드를 읽는 순서는 [코드 읽기 가이드](docs/CODE_GUIDE.md)에 있습니다.

<details>
<summary><strong>데이터 모델 보기</strong> (테이블 5개)</summary>
<br>
<p>
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/readme/data-dark.png">
  <img src="docs/assets/readme/data-light.png" alt="notices, notice_sources, checklists, students, daily_checklist_messages 테이블의 관계" width="100%">
</picture>
</p>
</details>

## 개발 과정

<p>
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/readme/process-dark.png">
  <img src="docs/assets/readme/process-light.png" alt="2026년 9월 7일부터 11월 4일까지의 작업 여섯 가지를 주 단위로 보여 주는 간트 차트" width="100%">
</picture>
</p>

### 해결한 문제

**1반 학생에게 가야 할 공지가 빠졌습니다.**

- 원인: 같은 링크를 워크스페이스에서 한 번만 저장했습니다. 3반 공지가 먼저 오면 1반 공지를 무시했습니다.
- 해결: 공지는 올라온 곳마다 저장하고, 할 일은 학생과 링크마다 하나만 만듭니다.

**AI가 마감일을 맞게 답해도 분석 실패가 됐습니다.**

- 원인: AI의 답과 원문을 글자 그대로 비교했습니다. 원문의 `18:00`을 `오후 6시`로 적으면 탈락했습니다.
- 해결: 글자 대신 계산한 날짜와 시각을 비교합니다.

**본인 체크리스트인데 버튼을 누르면 오류가 반복됐습니다.**

- 원인: 로컬 봇 두 개가 함께 실행 중이었고, 종료하자 오류가 사라졌습니다.
- 해결: 봇을 한 프로세스로만 실행하고, 버튼 처리 과정을 로그의 `trace_id`로 추적합니다.

날짜별 기록은 [HISTORY.md](docs/HISTORY.md), 설계를 그렇게 정한 이유는 [DECISIONS.md](docs/DECISIONS.md)에 있습니다.

## 만든 사람

| <a href="https://github.com/kgyujin"><img src="https://github.com/kgyujin.png?size=160" width="96" alt="kgyujin"></a> | <a href="https://github.com/jeonginlee09-cpu"><img src="https://github.com/jeonginlee09-cpu.png?size=160" width="96" alt="jeonginlee09-cpu"></a> |
| :---: | :---: |
| [kgyujin](https://github.com/kgyujin) | [jeonginlee09-cpu](https://github.com/jeonginlee09-cpu) |
| 마감일 원문 대조, 앱 설치 서버<br>관리 콘솔, 로그 검색, 관리자 알림 | <!-- jeonginlee09-cpu 담당 기능: 본인이 작성 --> |

## 로컬에서 실행하기

Python 3.11, Docker Compose, Slack 앱 토큰이 필요합니다.

**1. 패키지를 설치하고 설정 파일을 만듭니다.**

```bash
python3.11 -m venv .venv && source .venv/bin/activate
python -m pip install -e '.[dev]'
cp .env.example .env
```

**2. `.env`를 채웁니다.** PostgreSQL 값이 비어 있으면 다음 단계에서 멈춥니다.

| 설정 | 환경변수 |
| --- | --- |
| Slack 토큰 | `SLACK_BOT_TOKEN`, `SLACK_APP_TOKEN` |
| 공지 채널과 대상 반 | `SLACK_NOTICE_CHANNELS`, `SLACK_NOTICE_TARGETS` |
| PostgreSQL | `POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_PASSWORD`, `DATABASE_URL` |
| NVIDIA를 쓸 때 | `AI_PROVIDER=nvidia`, `NVIDIA_API_KEY`, `NVIDIA_MODEL` |
| Ollama를 쓸 때 | `AI_PROVIDER=ollama`, `OLLAMA_MODEL` |

`AI_PROVIDER`를 비워 두면 링크만 저장하고 체크리스트는 만들지 않습니다.

**3. DB를 켜고 봇을 실행합니다.**

```bash
docker compose up -d --wait postgres
.venv/bin/alembic upgrade head
.venv/bin/python -m seulseul.main
```

Slack 앱 권한은 [slack-manifest.yaml](slack-manifest.yaml), 설정값 설명은 [.env.example](.env.example)과 [COLLABORATION.md](COLLABORATION.md)를 참고합니다.

> [!IMPORTANT]
> 같은 Slack 앱에 봇을 두 개 연결하지 않습니다. 명령과 버튼 이벤트가 서로 다른 프로세스로 갈 수 있습니다.

## 검증과 문서

```bash
./scripts/check.sh    # 문법 검사, 테스트, Ruff 검사와 포맷 검사
```

스크립트가 `.venv`와 개발 의존성을 준비합니다. Python 3.11은 미리 설치해야 합니다.

| 알고 싶은 것 | 문서 |
| --- | --- |
| 학생 화면과 용어, 처리 범위 | [제품 개요](docs/PRODUCT.md) |
| 서버 명령, 백업, 로그 검색 | [운영자 명령](docs/OPERATIONS.md), [상세 운영 절차](docs/RUNBOOK.md) |
| 서버 준비와 DB 접속 | [운영 환경](docs/DB-TODO.md), [DB 접근](docs/DB-ACCESS.md) |
| 현재 작업과 미검증 항목 | [작업 현황](docs/PLANS.md) |
