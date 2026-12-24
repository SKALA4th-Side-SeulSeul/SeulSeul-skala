<p>
<img src="docs/assets/readme/hero.png" alt="슬슬: Slack 공지를 내 할 일로 바꿔 줍니다. 제출 링크와 마감일을 찾아 개인 DM에 정리하는 봇" width="100%">
</p>

<p>
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/readme/stack-dark.png">
  <img src="docs/assets/readme/stack-light.png" alt="사용 기술: Python 3.11, Slack Socket Mode, PostgreSQL 18, NVIDIA Build API, Docker Compose" width="100%">
</picture>
</p>

<p>
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/readme/dm-dark.png">
  <img src="docs/assets/readme/dm-light.png" alt="학생이 받는 체크리스트 DM과 마감 알림 DM 예시" width="100%">
</picture>
</p>

<sub>코드의 화면 정의에 맞춰 다시 만든 예시이며, 공지와 날짜는 가상 데이터입니다.</sub>

## 어떤 문제를 푸나요

SKALA 4기 광주캠퍼스의 공지는 전체 채널과 반별 채널에 나뉘어 올라옵니다. 학생은 내 반에 해당하는 제출 링크와 마감일을 직접 찾아야 했습니다. 슬슬(SeulSeul)은 공지를 읽어 학생마다 할 일을 한 줄씩 만들고, 새 메시지를 쌓지 않고 **개인 DM 하나를 계속 갱신**합니다.

- **학생:** 내 반의 할 일만 받고 버튼으로 완료를 표시합니다. 공지 원문이 바뀌면 목록도 바뀝니다.
- **운영자:** 관리 콘솔에서 실패한 공지를 다시 분석하고, 백업을 예약하고, 모든 서비스의 로그를 검색합니다.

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

AI가 답한 마감일을 그대로 쓰지 않습니다. 코드가 원문에서 마감 후보를 따로 계산하고, 월, 일, 시각이 맞는 답만 저장합니다. 맞지 않으면 분석 실패로 남겨 운영자가 확인합니다.

## 시스템 구성

<p>
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/readme/arch-dark.png">
  <img src="docs/assets/readme/arch-light.png" alt="Oracle ARM VM 안의 슬슬 봇, PostgreSQL, 관리 콘솔, 앱 설치 서버와 바깥의 Slack, NVIDIA Build API 연결" width="100%">
</picture>
</p>

| 선택 | 이유 |
| --- | --- |
| Slack Socket Mode | 봇이 Slack에 먼저 연결하므로 공개 요청 URL을 열지 않습니다. |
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
  <img src="docs/assets/readme/process-light.png" alt="개발 기간 8주, 자동 테스트 845개, 설계 결정 기록 46건과 2026년 9월 7일부터 11월 4일까지의 작업 여덟 가지를 주 단위로 보여 주는 간트 차트" width="100%">
</picture>
</p>

수치는 2026년 11월 4일 기준입니다. 날짜별 구현과 검증 기록은 [HISTORY.md](docs/HISTORY.md), 설계를 그렇게 정한 이유와 해결한 문제는 [DECISIONS.md](docs/DECISIONS.md)에 있습니다.

## 만든 사람

| <a href="https://github.com/kgyujin"><img src="https://github.com/kgyujin.png?size=160" width="96" alt="kgyujin"></a> | <a href="https://github.com/jeonginlee09-cpu"><img src="https://github.com/jeonginlee09-cpu.png?size=160" width="96" alt="jeonginlee09-cpu"></a> |
| :---: | :---: |
| [kgyujin](https://github.com/kgyujin) | [jeonginlee09-cpu](https://github.com/jeonginlee09-cpu) |

## 로컬에서 실행하기

Python 3.11, Docker Compose, Slack 앱 토큰이 필요합니다.

```bash
python3.11 -m venv .venv && source .venv/bin/activate
python -m pip install -e '.[dev]'
cp .env.example .env              # 아래 설명을 보고 값을 채웁니다
docker compose up -d postgres
.venv/bin/alembic upgrade head
.venv/bin/python -m seulseul.main
```

`.env`에는 Slack 토큰 2개, 공지 채널과 채널별 대상 반, PostgreSQL 접속 정보를 채웁니다. `AI_PROVIDER`를 비워 두면 링크만 저장하고 체크리스트는 만들지 않습니다.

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
