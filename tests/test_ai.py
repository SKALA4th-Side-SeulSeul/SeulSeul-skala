"""AI 클라이언트와 구조화된 공지 분석을 실제 외부 API 없이 검증한다."""

import itertools
import json
from collections.abc import Callable
from datetime import datetime
from zoneinfo import ZoneInfo

import httpx
import pytest

from seulseul.ai.client import AiClientError, OpenAICompatibleChatClient
from seulseul.ai.model import NoticeAnalysis
from seulseul.ai.service import (
    ANALYSIS_SYSTEM_PROMPT,
    MAX_NOTICE_INPUT_CHARS,
    NoticeAnalyzer,
    parse_notice_analysis,
)
from seulseul.notices.repository import InMemoryNoticeRepository
from seulseul.notices.service import NoticeService

SECRET_API_KEY = "nvapi-test-secret-key"
SEOUL = ZoneInfo("Asia/Seoul")
POSTED_AT = datetime(2026, 9, 14, 9, 0, tzinfo=SEOUL)
COMMON_PHRASE_POSTED_AT = datetime(2026, 9, 30, 0, 0, tzinfo=SEOUL)


def create_client(
    handler: Callable[[httpx.Request], httpx.Response],
    timeout_seconds: float = 5.0,
    *,
    provider: str = "nvidia",
    disable_thinking: bool = False,
) -> OpenAICompatibleChatClient:
    return OpenAICompatibleChatClient(
        base_url="https://ai.example.test/v1",
        api_key=SECRET_API_KEY,
        model="test-model",
        timeout_seconds=timeout_seconds,
        provider=provider,
        disable_thinking=disable_thinking,
        transport=httpx.MockTransport(handler),
    )


def completion_response(content: object) -> httpx.Response:
    return httpx.Response(
        200, json={"choices": [{"message": {"role": "assistant", "content": content}}]}
    )


def analysis_json(**overrides: str) -> str:
    payload = {
        "title": "과제 제출",
        "summary": "과제를 폼으로 제출합니다.",
        "deadline_at": "2026-09-20T23:59:00+09:00",
        "deadline_source_text": "9월 20일까지",
    }
    payload.update(overrides)
    return json.dumps(payload, ensure_ascii=False)


class SequenceChatClient:
    def __init__(self, responses: list[str | AiClientError]) -> None:
        self.responses = responses
        self.calls: list[tuple[str, str]] = []

    def complete(self, system_prompt: str, user_prompt: str) -> str:
        self.calls.append((system_prompt, user_prompt))
        response = self.responses[len(self.calls) - 1]
        if isinstance(response, AiClientError):
            raise response
        return response


def test_complete_sends_decided_nvidia_parameters() -> None:
    captured_requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured_requests.append(request)
        return completion_response(analysis_json())

    result = create_client(handler, disable_thinking=True).complete("시스템 지시", "사용자 입력")

    assert result == analysis_json()
    body = json.loads(captured_requests[0].content)
    assert body["temperature"] == 0.2
    assert body["top_p"] == 0.8
    assert body["max_tokens"] == 512
    assert body["stream"] is False
    assert body["chat_template_kwargs"] == {"enable_thinking": False}


def test_ollama_complete_uses_native_api_to_disable_qwen_thinking() -> None:
    captured_requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured_requests.append(request)
        return httpx.Response(
            200,
            json={"message": {"role": "assistant", "content": analysis_json()}},
        )

    result = create_client(
        handler,
        provider="ollama",
        disable_thinking=True,
    ).complete("시스템 지시", "사용자 입력")

    assert result == analysis_json()
    request = captured_requests[0]
    assert request.url.path == "/api/chat"
    body = json.loads(request.content)
    assert body["think"] is False
    assert body["stream"] is False
    assert body["keep_alive"] == "5m"
    assert body["format"] == {
        "type": "object",
        "properties": {
            "title": {"type": "string"},
            "summary": {"type": "string"},
            "deadline_at": {"type": "string"},
            "deadline_source_text": {"type": "string"},
        },
        "required": ["title", "summary", "deadline_at", "deadline_source_text"],
    }
    assert body["options"] == {
        "temperature": 0.2,
        "top_p": 0.8,
        "num_ctx": 4096,
        "num_predict": 256,
    }


@pytest.mark.parametrize(("status", "retryable"), [(401, False), (429, True), (500, True)])
def test_complete_classifies_retryable_statuses(status: int, retryable: bool) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, text=SECRET_API_KEY, headers={"Retry-After": "3"})

    with pytest.raises(AiClientError) as error:
        create_client(handler).complete("시스템", "사용자")

    assert error.value.retryable is retryable
    assert error.value.auto_retryable is retryable
    assert error.value.retry_after_seconds == 3
    assert SECRET_API_KEY not in str(error.value)


@pytest.mark.parametrize("provider", ["nvidia", "ollama"])
@pytest.mark.parametrize("status", [401, 500])
def test_http_error_body_is_absent_from_notice_storage_and_logs(
    provider: str, status: int, caplog: pytest.LogCaptureFixture
) -> None:
    private_text = "synthetic-private-response"
    client = create_client(
        lambda request: httpx.Response(status, json={"error": f"{SECRET_API_KEY} {private_text}"}),
        provider=provider,
    )
    repository = InMemoryNoticeRepository(10)
    service = NoticeService(
        {"CTEST"},
        repository=repository,
        analyzer=NoticeAnalyzer(client, sleeper=lambda seconds: None),
    )
    try:
        service.record_channel_message(
            {
                "type": "message",
                "channel": "CTEST",
                "channel_type": "channel",
                "ts": "1789344000.000100",
                "text": "9월 20일까지 제출 https://forms.example.test/task",
                "user": "UTEST",
            },
            workspace_id="TTEST",
            source_permalink="https://workspace.slack.com/archives/CTEST/p1789344000000100",
        )
    finally:
        client.close()

    notice = repository.recent(1)[0]
    assert notice.processing_status == "processing_failed"
    assert f"상태 코드: {status}" in notice.last_error
    assert "test-model" in notice.last_error
    assert (notice.next_retry_at is not None) is (status == 500)
    for output in (notice.last_error, caplog.text):
        assert SECRET_API_KEY not in output
        assert private_text not in output


def test_complete_reports_timeout_as_retryable() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out", request=request)

    with pytest.raises(AiClientError, match="5초 안에 오지 않았습니다") as error:
        create_client(handler).complete("시스템", "사용자")

    assert error.value.retryable
    assert error.value.auto_retryable


def test_complete_rejects_unexpected_response_shape() -> None:
    with pytest.raises(AiClientError, match="OpenAI 호환"):
        create_client(lambda request: httpx.Response(200, json={})).complete("시스템", "사용자")


def test_analyzer_returns_validated_json_result() -> None:
    client = SequenceChatClient([analysis_json()])
    analyzer = NoticeAnalyzer(client, sleeper=lambda seconds: None)

    result = analyzer.analyze(
        "9월 20일까지 과제를 제출하세요.", "https://forms.example.test/task", POSTED_AT
    )

    assert result == NoticeAnalysis(
        title="과제 제출",
        summary="과제를 폼으로 제출합니다.",
        deadline_at=datetime(2026, 9, 20, 23, 59, tzinfo=SEOUL),
        deadline_source_text="9월 20일까지",
    )
    assert "대상 링크: https://forms.example.test/task" in client.calls[0][1]
    assert POSTED_AT.isoformat() in client.calls[0][1]
    assert "[공지 원문 시작]" in client.calls[0][1]
    assert "[공지 원문 끝]" in client.calls[0][1]
    assert "메타데이터 문구를 사용하지 않는다" in client.calls[0][0]
    assert '"자정까지"는 해당 날짜의 24:00' in client.calls[0][0]
    assert "`deadline_at`에는 `T24:00`을 사용하지 말고" in client.calls[0][0]
    assert (
        "신청 폼·제출 폼·등록 링크가 있으면 신청·제출·등록 마감을 deadline_at으로 선택한다."
        in client.calls[0][0]
    )
    assert "신청 마감과 행사 일시가 모두 있으면 신청 마감을 우선한다." in client.calls[0][0]
    assert "변경 전과 변경 후가 함께 있으면 변경 후의 일정을 선택한다." in client.calls[0][0]
    assert (
        "deadline_source_text에는 날짜와 직접 연결된 시간 표현을 함께 인용한다."
        in client.calls[0][0]
    )


def test_analyzer_retries_invalid_json_with_decided_delays() -> None:
    client = SequenceChatClient(["not-json", "still-not-json", analysis_json()])
    delays: list[float] = []
    analyzer = NoticeAnalyzer(client, sleeper=delays.append)

    result = analyzer.analyze(
        "9월 20일까지 과제를 제출하세요.", "https://docs.example.test/task", POSTED_AT
    )

    assert result.title == "과제 제출"
    assert len(client.calls) == 3
    assert delays == [2.0, 8.0]


def test_analyzer_obeys_retry_after() -> None:
    client = SequenceChatClient(
        [AiClientError("rate limited", retry_after_seconds=7), analysis_json()]
    )
    delays: list[float] = []

    NoticeAnalyzer(client, sleeper=delays.append).analyze(
        "9월 20일까지 제출", "https://forms.example.test/task", POSTED_AT
    )

    assert delays == [7]


def test_analyzer_does_not_retry_non_retryable_error() -> None:
    client = SequenceChatClient([AiClientError("unauthorized", retryable=False)])

    with pytest.raises(AiClientError, match="unauthorized") as error:
        NoticeAnalyzer(client, sleeper=lambda seconds: None).analyze(
            "9월 20일까지 제출", "https://forms.example.test/task", POSTED_AT
        )

    assert len(client.calls) == 1
    assert error.value.retry_count == 0


def test_analyzer_reports_retry_count_after_final_failure() -> None:
    client = SequenceChatClient(["not-json", "still-not-json", "also-not-json"])

    with pytest.raises(AiClientError) as error:
        NoticeAnalyzer(client, sleeper=lambda seconds: None).analyze(
            "9월 20일까지 제출", "https://forms.example.test/task", POSTED_AT
        )

    assert len(client.calls) == 3
    assert error.value.retry_count == 2


def test_analyzer_rejects_oversized_notice_without_truncating_or_calling_ai() -> None:
    client = SequenceChatClient([analysis_json()])

    with pytest.raises(AiClientError, match="입력 제한") as error:
        NoticeAnalyzer(client, sleeper=lambda seconds: None).analyze(
            "가" * (MAX_NOTICE_INPUT_CHARS + 1),
            "https://forms.example.test/task",
            POSTED_AT,
        )

    assert not error.value.retryable
    assert client.calls == []


@pytest.mark.parametrize(
    "raw_output",
    [
        analysis_json(deadline_at="2026-09-10T23:59:00+09:00"),
        analysis_json(deadline_at="2026-09-20T23:59:00"),
        analysis_json(deadline_source_text="원문에 없는 날짜"),
        json.dumps({"title": "제목"}),
    ],
)
def test_parse_notice_analysis_rejects_invalid_results(raw_output: str) -> None:
    with pytest.raises(AiClientError):
        parse_notice_analysis(raw_output, "9월 20일까지 제출", POSTED_AT)


def test_invalid_deadline_at_error_records_received_value_and_expected_format() -> None:
    invalid_deadline = "2026-09-30 24:00 KST"

    with pytest.raises(AiClientError) as error:
        parse_notice_analysis(
            analysis_json(
                deadline_at=invalid_deadline,
                deadline_source_text="금일 24:00",
            ),
            "마감 : 금일 24:00",
            COMMON_PHRASE_POSTED_AT,
        )

    message = str(error.value)
    assert "code=deadline_at.invalid_iso8601" in message
    assert "field=deadline_at" in message
    assert "expected_format=YYYY-MM-DDTHH:MM:SS+09:00" in message
    assert f"received={invalid_deadline!r}" in message
    assert "reason=" in message
    assert "ValueError: Invalid isoformat string" in message
    assert len(message) <= 255


def test_yearless_deadline_repairs_model_year_to_slack_post_year() -> None:
    result = parse_notice_analysis(
        analysis_json(
            deadline_source_text="9월 30일 오후 6시까지",
            deadline_at="2025-09-30T18:00:00+09:00",
        ),
        "9월 30일 오후 6시까지 과제를 제출해 주세요.",
        POSTED_AT,
    )

    assert result.deadline_at == datetime(2026, 9, 30, 18, tzinfo=SEOUL)


def test_accepts_equivalent_deadline_evidence_with_slack_formatting() -> None:
    notice_text = (
        ":warning: 보안 공지 — API Key 관리 안내\n\n"
        "최근 실습 Repository에 `.env` 파일이 포함되는 사례가 확인되었습니다.\n"
        "API Key, DB Password, Access Token 등 민감 정보가 Git에 올라가지 않도록 "
        "*2026년 10월 5일 18:00까지* 확인해 주세요.\n\n"
        "• 보안 체크리스트\n"
        "https://docs.google.com/document/d/SECURITYCHECK1005/edit\n\n"
        "• 보안 점검 완료 제출\n"
        "https://forms.gle/SECURITYCHECK1005"
    )

    result = parse_notice_analysis(
        analysis_json(
            deadline_at="2026-10-05T18:00:00+09:00",
            deadline_source_text="2026년 10월 5일 오후 6시까지 확인해 주세요",
        ),
        notice_text,
        POSTED_AT,
    )

    assert result.deadline_at == datetime(2026, 10, 5, 18, tzinfo=SEOUL)


def test_accepts_deadline_evidence_with_extra_date_context() -> None:
    notice_text = (
        "보안 공지\n민감 정보가 Git에 올라가지 않도록 *2026년 10월 5일 18:00까지* 확인해 주세요."
    )

    result = parse_notice_analysis(
        analysis_json(
            deadline_at="2026-10-05T18:00:00+09:00",
            deadline_source_text=(
                "Slack 게시 시각 2026년 9월 21일 기준, 2026년 10월 5일 18:00까지 확인해 주세요"
            ),
        ),
        notice_text,
        POSTED_AT,
    )

    assert result.deadline_at == datetime(2026, 10, 5, 18, tzinfo=SEOUL)


def test_explicit_past_year_is_not_repaired() -> None:
    with pytest.raises(AiClientError, match="과거"):
        parse_notice_analysis(
            analysis_json(
                deadline_source_text="2025년 9월 30일까지",
                deadline_at="2025-09-30T23:59:00+09:00",
            ),
            "2025년 9월 30일까지 과제를 제출해 주세요.",
            POSTED_AT,
        )


@pytest.mark.parametrize(
    "source,deadline",
    [
        ("9월 28일까지", "2026-09-30T23:59:00+09:00"),
        ("9월 28일까지", "2026-09-28T18:00:00+09:00"),
        ("9/28 18:00", "2026-09-28T23:59:00+09:00"),
        ("9/28 또는 9/30", "2026-09-28T23:59:00+09:00"),
        ("나중에 제출", "2026-09-28T23:59:00+09:00"),
        ("9/31", "2026-09-30T23:59:00+09:00"),
        ("9/28 자정", "2026-09-28T23:59:00+09:00"),
        ("9/28 25:00", "2026-09-28T23:59:00+09:00"),
    ],
)
def test_deadline_must_match_independently_parsed_evidence(source, deadline):
    with pytest.raises(AiClientError):
        parse_notice_analysis(
            analysis_json(deadline_source_text=source, deadline_at=deadline), source, POSTED_AT
        )


@pytest.mark.parametrize(
    "source,deadline",
    [
        ("2026-09-28 18:30", "2026-09-28T18:30:00+09:00"),
        ("9월 28일 오후 6시 30분", "2026-09-28T18:30:00+09:00"),
        ("2026.9.28", "2026-09-28T23:59:00+09:00"),
        ("내일", "2026-09-15T23:59:00+09:00"),
        ("모레 오전 11시", "2026-09-16T11:00:00+09:00"),
        ("이번 주 금요일", "2026-09-18T23:59:00+09:00"),
        ("다음 주 월요일 정오", "2026-09-21T12:00:00+09:00"),
        ("9월 28일 오후 6시 반", "2026-09-28T18:30:00+09:00"),
        ("9월 28일 밤 9시", "2026-09-28T21:00:00+09:00"),
        ("9/28 24:00", "2026-09-29T00:00:00+09:00"),
        ("9/28 자정까지", "2026-09-29T00:00:00+09:00"),
    ],
)
def test_explicit_and_relative_deadlines_match_source(source, deadline):
    result = parse_notice_analysis(
        analysis_json(deadline_source_text=source, deadline_at=deadline), source, POSTED_AT
    )
    assert result.deadline_at.isoformat() == deadline


@pytest.mark.parametrize(
    "deadline_at",
    [
        "2026-09-30T24:00+09:00",
        "2026-09-30T24:00:00+09:00",
        "2026-09-30T24:00:00.000+09:00",
    ],
)
def test_iso_24_hour_deadline_is_normalized_to_next_day_midnight(deadline_at):
    result = parse_notice_analysis(
        analysis_json(
            deadline_at=deadline_at,
            deadline_source_text="금일 24:00",
        ),
        "마감 : 금일 24:00",
        COMMON_PHRASE_POSTED_AT,
    )

    assert result.deadline_at == datetime(2026, 10, 1, 0, 0, tzinfo=SEOUL)


@pytest.mark.parametrize(
    "source,deadline",
    [
        ("금일 밤 9시까지", "2026-09-30T21:00:00+09:00"),
        ("금일 오후 6시 반까지", "2026-09-30T18:30:00+09:00"),
        ("금일 여섯 시까지", "2026-09-30T06:00:00+09:00"),
        ("금일 6 PM까지", "2026-09-30T18:00:00+09:00"),
        ("금일 18시 30분 30초까지", "2026-09-30T18:30:30+09:00"),
        ("명일 오후 6시까지", "2026-10-01T18:00:00+09:00"),
        ("익일 오후 6시까지", "2026-10-01T18:00:00+09:00"),
        ("내일모레 오후 6시까지", "2026-10-02T18:00:00+09:00"),
        ("이틀 뒤 오후 6시까지", "2026-10-02T18:00:00+09:00"),
        ("금주 금요일까지", "2026-10-02T23:59:00+09:00"),
        ("차주 월요일까지", "2026-10-05T23:59:00+09:00"),
        ("다음 달 5일까지", "2026-10-05T23:59:00+09:00"),
        ("9월 말까지", "2026-09-30T23:59:00+09:00"),
        ("이번 달 말일까지", "2026-09-30T23:59:00+09:00"),
    ],
)
def test_common_date_and_time_phrases_are_independently_verified(source, deadline):
    result = parse_notice_analysis(
        analysis_json(deadline_at=deadline, deadline_source_text=source),
        source,
        COMMON_PHRASE_POSTED_AT,
    )

    assert result.deadline_at.isoformat() == deadline


def test_unparsed_relative_time_does_not_default_to_end_of_day():
    with pytest.raises(AiClientError):
        parse_notice_analysis(
            analysis_json(
                deadline_at="2026-09-30T23:59:00+09:00",
                deadline_source_text="금일 10분 전까지",
            ),
            "금일 10분 전까지",
            POSTED_AT,
        )


def test_deadline_at_must_match_the_selected_evidence_not_an_event_time():
    notice_text = "제출 마감: 10월 1일 오후 6시\n행사 시작: 10월 2일 오후 2시"

    with pytest.raises(AiClientError, match="인용 근거"):
        parse_notice_analysis(
            analysis_json(
                deadline_at="2026-10-02T14:00:00+09:00",
                deadline_source_text="10월 1일 오후 6시",
            ),
            notice_text,
            POSTED_AT,
        )


def test_related_date_and_time_lines_can_form_one_deadline_evidence():
    notice_text = "마감 날짜: 금일\n마감 시간: 오후 6시\n행사 시작: 10월 2일 13:00"

    result = parse_notice_analysis(
        analysis_json(
            deadline_at="2026-09-30T18:00:00+09:00",
            deadline_source_text="금일 오후 6시",
        ),
        notice_text,
        COMMON_PHRASE_POSTED_AT,
    )

    assert result.deadline_at.isoformat() == "2026-09-30T18:00:00+09:00"


@pytest.mark.parametrize(
    ("source", "deadline"),
    [
        ("금일 자정부터", "2026-10-01T00:00:00+09:00"),
        ("금일 6시부터", "2026-09-30T06:00:00+09:00"),
    ],
)
def test_submission_start_time_is_not_saved_as_a_deadline(source, deadline):
    with pytest.raises(AiClientError):
        parse_notice_analysis(
            analysis_json(
                deadline_at=deadline,
                deadline_source_text=source,
            ),
            f"제출 시작은 {source}입니다.",
            COMMON_PHRASE_POSTED_AT,
        )


def test_application_opening_time_cannot_be_the_only_deadline_candidate():
    with pytest.raises(AiClientError):
        parse_notice_analysis(
            analysis_json(
                deadline_at="2026-10-01T09:00:00+09:00",
                deadline_source_text="10월 1일 09:00",
            ),
            "신청 시작: 10월 1일 09:00\nhttps://forms.gle/one",
            COMMON_PHRASE_POSTED_AT,
        )


def test_date_only_quote_cannot_hide_explicit_time_on_same_line():
    with pytest.raises(AiClientError, match="일치"):
        parse_notice_analysis(analysis_json(), "마감: 9월 20일까지 18:00 제출", POSTED_AT)


@pytest.mark.parametrize("evidence", ["금일 13:10까지", "오늘 13:10까지", "9월 22일 13:10까지"])
def test_geumil_deadline_with_separate_presentation_time(evidence):
    source = (
        "실습 결과 리포트를 제출하세요.\n"
        "• 제출 마감: 금일 13:10까지\n"
        "• 제출 링크: https://forms.example.test/report\n"
        "전원 제출 완료\n발표 시작: 13:30\n발표 시간: 개별 5 ~ 10분"
    )
    # UTC 게시 시각도 한국 날짜로 환산한다. 재처리 시각은 사용하지 않는다.
    posted = datetime.fromisoformat("2026-09-22T00:40:36+00:00")
    result = parse_notice_analysis(
        analysis_json(deadline_source_text=evidence, deadline_at="2026-09-22T13:10:00+09:00"),
        source,
        posted,
    )
    assert result.deadline_at.isoformat() == "2026-09-22T13:10:00+09:00"


@pytest.mark.parametrize("deadline", ["2026-09-14T13:30:00+09:00", "2026-09-15T13:10:00+09:00"])
def test_geumil_rejects_wrong_time_or_day(deadline):
    with pytest.raises(AiClientError):
        parse_notice_analysis(
            analysis_json(deadline_source_text="금일 13:10까지", deadline_at=deadline),
            "제출 마감: 금일 13:10까지\n발표 시작: 13:30",
            POSTED_AT,
        )


def test_geumil_without_time_defaults_to_end_of_korean_posting_day():
    result = parse_notice_analysis(
        analysis_json(deadline_source_text="금일까지", deadline_at="2026-09-15T23:59:00+09:00"),
        "금일까지 제출",
        datetime.fromisoformat("2026-09-14T16:00:00+00:00"),
    )
    assert result.deadline_at.isoformat() == "2026-09-15T23:59:00+09:00"


def test_geumil_midnight_until_deadline_is_next_day_midnight():
    notice_text = (
        "실습 결과는 아래 설문 링크를 통해서 제출해 주세요.\n\n"
        "제출 기한은 금일 자정까지, 제출 파일명은 "
        "고유번호_이름_RAG-Pipeline.ipynb (예: G123_홍길동_RAG-Pipeline.ipynb) 입니다.\n\n"
        "제출 파일명 규칙에 맞춰서 과제 제출 기한 내 제출해 주세요."
    )
    posted_at = datetime(2026, 9, 30, 15, 46, 47, tzinfo=SEOUL)

    result = parse_notice_analysis(
        analysis_json(
            deadline_at="2026-10-01T00:00:00+09:00",
            deadline_source_text="금일 자정까지",
        ),
        notice_text,
        posted_at,
    )

    assert result.deadline_at == datetime(2026, 10, 1, 0, 0, tzinfo=SEOUL)


def test_date_quote_cannot_hide_time_on_another_line():
    text = "9월 20일까지\n마감 시간: 오후 6시"
    with pytest.raises(AiClientError, match="함께 인용"):
        parse_notice_analysis(analysis_json(), text, POSTED_AT)
    assert (
        parse_notice_analysis(
            analysis_json(deadline_source_text=text, deadline_at="2026-09-20T18:00:00+09:00"),
            text,
            POSTED_AT,
        ).deadline_at.hour
        == 18
    )


def test_date_only_deadline_ignores_unrelated_timetable_times():
    notice_text = (
        "@here 여러분~ 긴 연휴가 끝나고 다시 일상이 시작됐습니다!\n"
        "생성형 AI 서비스 개발의 이해/활용 (LangChain) 교과목 종료 서베이 "
        "https://forms.gle/example에 참여해주세요.\n"
        "※ 서베이는 익명으로 진행되며, 교육 품질 관리에 활용될 예정입니다.\n"
        "※ 마감일 : ~9/30(수)\n\n"
        "금일 타임테이블입니다.\n\n"
        "RAG Pipeline 설계 및 구축\n"
        "Day1 Time Table\n"
        "09:00 ~ 09:50 Intro: Why RAG?\n"
        "10:00 ~ 10:50 How RAG Works\n"
        "11:00 ~ 11:50 Building RAG Pipeline : Indexing\n"
        "13:10 ~ 14:00 Building RAG Pipeline : Runtime\n"
        "14:10 ~ 15:00 Limits of Basic RAG\n"
        "15:10 ~ 18:00 Hands-on"
    )
    posted_at = datetime(2026, 9, 27, 23, 38, 2, tzinfo=SEOUL)

    result = parse_notice_analysis(
        analysis_json(
            deadline_at="2026-09-30T23:59:00+09:00",
            deadline_source_text="9/30(수)",
        ),
        notice_text,
        posted_at,
    )

    assert result.deadline_at == datetime(2026, 9, 30, 23, 59, tzinfo=SEOUL)


def test_date_only_deadline_ignores_schedule_range_in_same_paragraph():
    notice_text = "설문 마감일: 9/30(수)\n교육 시간표: 09:00 ~ 18:00"

    result = parse_notice_analysis(
        analysis_json(
            deadline_at="2026-09-30T23:59:00+09:00",
            deadline_source_text="9/30(수)",
        ),
        notice_text,
        POSTED_AT,
    )

    assert result.deadline_at == datetime(2026, 9, 30, 23, 59, tzinfo=SEOUL)


def test_related_deadline_time_requires_time_in_evidence_across_paragraphs():
    notice_text = "설문 마감일: 9/30(수)\n\n마감 시간: 오후 6시"

    with pytest.raises(AiClientError, match="함께 인용"):
        parse_notice_analysis(
            analysis_json(
                deadline_at="2026-09-30T23:59:00+09:00",
                deadline_source_text="9/30(수)",
            ),
            notice_text,
            POSTED_AT,
        )


@pytest.mark.parametrize("slack_links", [False, True])
@pytest.mark.parametrize(
    ("target", "deadline", "evidence"),
    [
        ("one", "2026-09-30T23:59:00+09:00", "9월 30일까지"),
        ("two", "2026-10-01T18:00:00+09:00", "10월 1일 오후 6시까지"),
    ],
)
def test_analyzer_validates_each_link_against_its_own_deadline(
    target, deadline, evidence, slack_links
):
    first = "https://forms.gle/one"
    second = "https://docs.google.com/document/d/two"
    text = (
        "설문 제출 마감: 9월 30일까지\n"
        f"{f'<{first}|설문>' if slack_links else first}\n\n"
        "리포트 제출 마감: 10월 1일 오후 6시까지\n"
        f"{f'<{second}|리포트>' if slack_links else second}"
    )
    response = analysis_json(deadline_at=deadline, deadline_source_text=evidence)
    client = SequenceChatClient([response] * 3)

    result = NoticeAnalyzer(client, sleeper=lambda seconds: None).analyze(
        text, first if target == "one" else second, POSTED_AT
    )

    assert result.deadline_at.isoformat() == deadline


@pytest.mark.parametrize("other_intro", ["", "전체 제출 완료 후 발표합니다.\n"])
def test_analyzer_rejects_deadline_belonging_to_another_link(other_intro):
    text = (
        "설문 제출 마감: 9월 30일까지\nhttps://forms.gle/one\n\n"
        f"{other_intro}리포트 제출 마감: 10월 1일 오후 6시까지\nhttps://forms.gle/two"
    )
    response = analysis_json(
        deadline_at="2026-10-01T18:00:00+09:00",
        deadline_source_text="10월 1일 오후 6시까지",
    )
    client = SequenceChatClient([response] * 3)

    with pytest.raises(AiClientError, match="원문"):
        NoticeAnalyzer(client, sleeper=lambda seconds: None).analyze(
            text, "https://forms.gle/one", POSTED_AT
        )


@pytest.mark.parametrize("separator", ["\n", "\n\n"])
def test_analyzer_keeps_separate_deadline_time_for_single_link(separator):
    text = f"설문 제출 마감: 9월 20일까지\nhttps://forms.gle/one{separator}마감 시간: 오후 6시"
    client = SequenceChatClient([analysis_json()] * 3)

    with pytest.raises(AiClientError, match="함께 인용"):
        NoticeAnalyzer(client, sleeper=lambda seconds: None).analyze(
            text, "https://forms.gle/one", POSTED_AT
        )


def test_analyzer_keeps_common_deadline_time_for_separate_links():
    text = (
        "설문 제출 마감: 9월 20일까지\nhttps://forms.gle/one\n\n"
        "리포트 제출 마감: 10월 1일까지\nhttps://forms.gle/two\n\n"
        "공통 마감 시간: 오후 6시"
    )
    client = SequenceChatClient([analysis_json()] * 3)

    with pytest.raises(AiClientError, match="함께 인용"):
        NoticeAnalyzer(client, sleeper=lambda seconds: None).analyze(
            text, "https://forms.gle/one", POSTED_AT
        )


def test_analyzer_keeps_common_deadline_for_links_without_individual_deadlines():
    text = "제출 마감: 9월 20일까지\n\nhttps://forms.gle/one\n\nhttps://forms.gle/two"
    client = SequenceChatClient([analysis_json()] * 3)

    result = NoticeAnalyzer(client, sleeper=lambda seconds: None).analyze(
        text, "https://forms.gle/one", POSTED_AT
    )

    assert result.deadline_at.isoformat() == "2026-09-20T23:59:00+09:00"


def test_analyzer_does_not_discard_time_only_instruction_with_a_reference_link():
    text = (
        "설문 제출 마감: 9월 20일까지\nhttps://forms.gle/one\n\n"
        "공통 마감 시간: 오후 6시\n참고 문서: https://docs.google.com/document/d/rules"
    )
    client = SequenceChatClient([analysis_json()] * 3)

    with pytest.raises(AiClientError, match="함께 인용"):
        NoticeAnalyzer(client, sleeper=lambda seconds: None).analyze(
            text, "https://forms.gle/one", POSTED_AT
        )


def test_analyzer_does_not_combine_another_links_time_only_deadline():
    text = (
        "설문 제출 마감: 9월 30일까지\nhttps://forms.gle/one\n\n"
        "리포트 제출 마감: 오후 6시까지\nhttps://forms.gle/two"
    )
    response = analysis_json(
        deadline_at="2026-09-30T18:00:00+09:00",
        deadline_source_text="9월 30일까지 오후 6시까지",
    )
    client = SequenceChatClient([response] * 3)

    with pytest.raises(AiClientError) as error:
        NoticeAnalyzer(client, sleeper=lambda seconds: None).analyze(
            text, "https://forms.gle/one", POSTED_AT
        )

    assert not error.value.auto_retryable


@pytest.mark.parametrize("schedule", ["", "발표 시작: 10월 1일 오후 6시\n"])
def test_analyzer_keeps_explicit_common_deadline_with_a_reference_link(schedule):
    text = (
        "설문 제출: https://forms.gle/one\n\n"
        "모든 제출 마감: 9월 30일까지\n"
        f"{schedule}"
        "참고 문서: https://docs.google.com/document/d/rules"
    )
    response = analysis_json(
        deadline_at="2026-09-30T23:59:00+09:00", deadline_source_text="9월 30일까지"
    )
    client = SequenceChatClient([response] * 3)

    result = NoticeAnalyzer(client, sleeper=lambda seconds: None).analyze(
        text, "https://forms.gle/one", POSTED_AT
    )

    assert result.deadline_at.isoformat() == "2026-09-30T23:59:00+09:00"


def test_analyzer_preserves_changed_deadline_in_single_target_link_paragraph():
    text = (
        "설문 제출 마감 변경 전: 9월 30일까지\n"
        "설문 제출 마감 변경 후: 10월 1일까지\nhttps://forms.gle/one\n\n"
        "리포트 제출 마감: 10월 2일까지\nhttps://forms.gle/two"
    )
    response = analysis_json(
        deadline_at="2026-10-01T23:59:00+09:00", deadline_source_text="10월 1일까지"
    )
    client = SequenceChatClient([response] * 3)

    result = NoticeAnalyzer(client, sleeper=lambda seconds: None).analyze(
        text, "https://forms.gle/one", POSTED_AT
    )

    assert result.deadline_at.isoformat() == "2026-10-01T23:59:00+09:00"


@pytest.mark.parametrize(
    "common_instruction", ["공통 마감 시간: 오후 6시", "모두 기한 내 제출해 주세요."]
)
def test_analyzer_rejects_other_deadline_beside_a_common_instruction(common_instruction):
    text = (
        "설문 제출 마감: 9월 30일까지\nhttps://forms.gle/one\n\n"
        f"{common_instruction}\n"
        "리포트 제출 마감: 10월 1일 오후 6시까지\nhttps://forms.gle/two"
    )
    response = analysis_json(
        deadline_at="2026-10-01T18:00:00+09:00",
        deadline_source_text="10월 1일 오후 6시까지",
    )
    client = SequenceChatClient([response] * 3)

    with pytest.raises(AiClientError):
        NoticeAnalyzer(client, sleeper=lambda seconds: None).analyze(
            text, "https://forms.gle/one", POSTED_AT
        )


@pytest.mark.parametrize(
    ("target_deadline", "other_deadline", "selected_deadline"),
    [
        ("설문 제출 마감: 9월 30일까지", "10월 1일까지", "2026-10-01T23:59:00+09:00"),
        ("설문은 9월 30일까지", "10월 1일까지", "2026-10-01T23:59:00+09:00"),
        ("설문은 9월 30일 오후 6시까지", "9월 30일 오후 5시까지", "2026-09-30T17:00:00+09:00"),
    ],
)
def test_analyzer_rejects_an_unassigned_deadline_between_link_paragraphs(
    target_deadline, other_deadline, selected_deadline
):
    text = (
        f"{target_deadline}\nhttps://forms.gle/one\n\n"
        f"리포트 제출 마감: {other_deadline}\n\nhttps://forms.gle/two"
    )
    response = analysis_json(deadline_at=selected_deadline, deadline_source_text=other_deadline)
    client = SequenceChatClient([response] * 3)

    with pytest.raises(AiClientError) as error:
        NoticeAnalyzer(client, sleeper=lambda seconds: None).analyze(
            text, "https://forms.gle/one", POSTED_AT
        )

    assert not error.value.auto_retryable


@pytest.mark.parametrize("time_line", ["마감 시간: 오후 6시", "오후 6시까지"])
def test_analyzer_does_not_drop_separate_time_after_a_shared_date_with_another_link(time_line):
    text = (
        "설문 제출: https://forms.gle/one\n\n"
        f"모든 제출 마감: 9월 20일까지\n{time_line}\n"
        "참고 문서: https://docs.google.com/document/d/rules"
    )
    client = SequenceChatClient([analysis_json()] * 3)

    with pytest.raises(AiClientError):
        NoticeAnalyzer(client, sleeper=lambda seconds: None).analyze(
            text, "https://forms.gle/one", POSTED_AT
        )


def test_analyzer_rejects_ambiguous_deadline_assignment_in_shared_link_paragraph():
    text = (
        "설문 제출 마감: 9월 20일까지\nhttps://forms.gle/one\n"
        "리포트 제출 마감: 10월 1일까지\nhttps://forms.gle/two"
    )
    client = SequenceChatClient([analysis_json()] * 3)

    with pytest.raises(AiClientError) as error:
        NoticeAnalyzer(client, sleeper=lambda seconds: None).analyze(
            text, "https://forms.gle/one", POSTED_AT
        )

    assert not error.value.auto_retryable


def test_analyzer_retains_shared_link_paragraph_with_one_deadline():
    text = "제출 마감: 9월 20일까지\nhttps://forms.gle/one\nhttps://docs.google.com/document/d/two"
    client = SequenceChatClient([analysis_json()] * 3)

    result = NoticeAnalyzer(client, sleeper=lambda seconds: None).analyze(
        text, "https://forms.gle/one", POSTED_AT
    )

    assert result.deadline_at.isoformat() == "2026-09-20T23:59:00+09:00"


@pytest.mark.parametrize("title", ["A" * 256, "제목\x00"])
def test_title_storage_constraints_are_validated(title):
    with pytest.raises(AiClientError):
        parse_notice_analysis(analysis_json(title=title), "9월 20일까지", POSTED_AT)


@pytest.mark.parametrize("delay", ["61", "inf", "nan", "-1"])
def test_retry_after_out_of_range_fails_without_sleeping(delay):
    calls = []
    sleeps = []

    def handler(request):
        calls.append(request)
        return httpx.Response(429, headers={"Retry-After": delay})

    client = create_client(handler)
    try:
        with pytest.raises(AiClientError) as error:
            NoticeAnalyzer(client, sleeper=sleeps.append).analyze(
                "9월 20일까지", "https://forms.example.test/task", POSTED_AT
            )
        assert not error.value.retryable
        assert len(calls) == 1
        assert sleeps == []
    finally:
        client.close()


def test_retry_after_exact_limit_is_allowed():
    client = SequenceChatClient([AiClientError("limited", retry_after_seconds=60), analysis_json()])
    sleeps = []
    NoticeAnalyzer(client, sleeper=sleeps.append).analyze(
        "9월 20일까지", "https://forms.example.test/task", POSTED_AT
    )
    assert sleeps == [60]


# D-046: 정답을 내는 AI도 통과하지 못하던 실제 공지 표현. 게시일은 2026-10-19(월) 10:00이다.
NOTICE_POSTED_AT = datetime(2026, 10, 19, 10, 0, tzinfo=SEOUL)


def analyze_notice(text, deadline, evidence, posted_at=NOTICE_POSTED_AT, url="https://forms.gle/a"):
    response = analysis_json(deadline_at=deadline, deadline_source_text=evidence)
    client = SequenceChatClient([response] * 3)
    return NoticeAnalyzer(client, sleeper=lambda seconds: None).analyze(text, url, posted_at)


@pytest.mark.parametrize(
    ("text", "evidence", "deadline"),
    [
        # 기간 표현은 끝나는 날짜·시각이 마감이다.
        (
            "수요조사\n기간: 10/19(월) ~ 10/21(수) 18:00",
            "10/19(월) ~ 10/21(수) 18:00",
            "10-21T18:00",
        ),
        ("신청기간: 10월 19일 ~ 10월 23일", "10월 23일", "10-23T23:59"),
        ("신청기간: 10/19(월) 09:00 ~ 10/21(수) 18:00", "10/21(수) 18:00", "10-21T18:00"),
        ("신청기간: 10월 19일 ~ 21일", "10월 19일 ~ 21일", "10-21T23:59"),
        ("신청기간: 10/19(월) ~ 21(수) 18:00", "10/19(월) ~ 21(수) 18:00", "10-21T18:00"),
        ("10/19부터 10/21까지 신청해 주세요", "10/21까지", "10-21T23:59"),
        ("10/19-10/21 설문 제출", "10/19-10/21", "10-21T23:59"),
        # 같은 날짜·시각을 두 번 적은 표현은 하나로 본다.
        ("오늘(10/19) 18:00까지 제출", "오늘(10/19) 18:00까지", "10-19T18:00"),
        ("이번 주 수요일(10/21)까지 제출", "이번 주 수요일(10/21)까지", "10-21T23:59"),
        ("10/21 18:00(오후 6시)까지 제출", "10/21 18:00(오후 6시)까지", "10-21T18:00"),
        # 월이나 날짜를 생략한 표현은 게시일 기준으로 하나로 정해질 때만 받는다.
        ("21일(수) 18시까지 제출 바랍니다", "21일(수) 18시까지", "10-21T18:00"),
        ("5일까지 제출 바랍니다", "5일까지", "11-05T23:59"),
        ("설문은 수요일까지 제출해 주세요", "수요일까지", "10-21T23:59"),
        ("출석 설문 18시까지 제출 바랍니다", "18시까지", "10-19T18:00"),
        # 점 표기와 두 자리 연도
        ("제출 기한: 26.10.21(수) 18:00", "26.10.21(수) 18:00", "10-21T18:00"),
        ("제출 기한: '26. 10. 21.(수) 18:00", "'26. 10. 21.(수) 18:00", "10-21T18:00"),
        ("제출 기한: 2026. 10. 21.(수) 18:00", "2026. 10. 21.(수) 18:00", "10-21T18:00"),
        # 날짜·시각과 모양만 같은 숫자
        ("3-4반 대상 설문 10/21(수)까지 제출", "10/21(수)까지", "10-21T23:59"),
        ("Python 3.11 실습 결과 10/21(수)까지 제출", "10/21(수)까지", "10-21T23:59"),
        ("1:1 면담 신청 10/21(수) 18:00까지", "10/21(수) 18:00까지", "10-21T18:00"),
        ("소요 시간 10분, 10/21(수) 18:00까지 제출", "10/21(수) 18:00까지", "10-21T18:00"),
        ("10/21(수) 18:00까지 제출 (3분 소요)", "10/21(수) 18:00까지", "10-21T18:00"),
        ("편한 시간에 10/21(수)까지 제출", "10/21(수)까지", "10-21T23:59"),
        # 일정 단어가 섞여도 마감 문장이면 마감이다.
        (
            "10/21(수) 수업 시작 전(09:00)까지 제출",
            "10/21(수) 수업 시작 전(09:00)까지",
            "10-21T09:00",
        ),
        (
            "설문을 진행하니 10/21(수) 18:00까지 응답해 주세요\n아래 링크로 제출해 주세요",
            "10/21(수) 18:00까지",
            "10-21T18:00",
        ),
        (
            "설문을 진행합니다.\n기한 내 제출해 주세요.\n~10/21(수) 18:00",
            "~10/21(수) 18:00",
            "10-21T18:00",
        ),
    ],
)
def test_ordinary_notice_deadlines_are_accepted(text, evidence, deadline):
    result = analyze_notice(f"{text}\n<https://forms.gle/a>", f"2026-{deadline}:00+09:00", evidence)

    assert result.deadline_at.isoformat() == f"2026-{deadline}:00+09:00"


@pytest.mark.parametrize(
    ("text", "evidence", "deadline"),
    [
        # 영문 단어 뒤의 점·하이픈 날짜는 버전 번호가 아니다.
        ("Google Form 10.21(수)까지 제출", "10.21(수)까지", "10-21T23:59"),
        ("과제 PPT 10.21까지 제출", "10.21까지", "10-21T23:59"),
        ("SKALA 10-21까지 제출", "10-21까지", "10-21T23:59"),
        ("설문 Form 10.21 18:00까지 제출", "10.21 18:00까지", "10-21T18:00"),
        ("설문 제출 Form\n10.21(수)", "10.21(수)", "10-21T23:59"),
        ("Python 10.21까지 과제 제출", "10.21까지", "10-21T23:59"),
        # 취소선으로 지운 옛 마감은 읽지 않는다.
        ("제출 마감: 10/23 ~10/21~", "10/23", "10-23T23:59"),
        ("제출 마감: ~10/21~ 10/23까지", "10/23까지", "10-23T23:59"),
        ("제출 마감: ~10/21(수) 18:00~ 10/23(금) 18:00", "10/23(금) 18:00", "10-23T18:00"),
        # 행사 기간이 함께 있어도 실제 마감을 버리지 않는다.
        ("특강 10/26 ~ 10/28\n사전 설문: 10/23(금) 18:00", "10/23(금) 18:00", "10-23T18:00"),
        ("특강 10/26 ~ 28일\n사전 설문: 10/23(금) 18:00", "10/23(금) 18:00", "10-23T18:00"),
        ("1/2차 설문을 진행합니다. 10/21까지 제출해 주세요", "10/21까지", "10-21T23:59"),
        (
            "사전 설문: 10/21(수) 18:00\n멘토링 10/26 ~ 10/28",
            "10/21(수) 18:00",
            "10-21T18:00",
        ),
        ("수요조사 안내\n:calendar: 기간: 10/19 ~ 10/21", "10/19 ~ 10/21", "10-21T23:59"),
    ],
)
def test_reviewed_notice_deadlines_are_accepted(text, evidence, deadline):
    result = analyze_notice(f"{text}\n<https://forms.gle/a>", f"2026-{deadline}:00+09:00", evidence)

    assert result.deadline_at.isoformat() == f"2026-{deadline}:00+09:00"


@pytest.mark.parametrize(
    ("text", "evidence", "deadline"),
    [
        # 날짜를 놓치고 게시일의 시각으로 계산하지 않는다.
        ("설문 Form 10.21 18:00까지 제출", "18:00까지", "10-19T18:00"),
        # 취소된 마감, 순서가 뒤바뀐 기간
        ("제출 마감: 10/23 ~10/21~", "10/21", "10-21T23:59"),
        ("제출 마감: 10/23~10/21~", "10/21", "10-21T23:59"),
        ("제출 기간: 10/23 ~ 10/21", "10/21", "10-21T23:59"),
        ("제출 기간: 2026.10.23 ~ 10.21", "10.21", "10-21T23:59"),
        # 제출 근거가 뒤에만 있는 기간은 행사 기간일 수 있다.
        ("[멘토링 안내]\n기간: 10/26 ~ 10/28\n신청은 링크에서", "10/28", "10-28T23:59"),
        ("[워크숍 안내]\n기간: 10/26 ~ 28일\n신청은 링크에서", "10/26 ~ 28일", "10-28T23:59"),
        ("[견학 안내]\n10/26부터 10/28까지\n신청은 링크에서", "10/28까지", "10-28T23:59"),
        # 무엇의 기간인지 따로 적었거나 제출 마감이 따로 있으면 제출 기간이 아니다.
        ("수요조사 안내\n멘토링 10/26 ~ 10/28", "10/28", "10-28T23:59"),
        ("사전 설문: 10/21(수) 18:00\n기간: 10/26 ~ 10/28", "10/28", "10-28T23:59"),
    ],
)
def test_reviewed_wrong_deadlines_are_rejected(text, evidence, deadline):
    with pytest.raises(AiClientError):
        analyze_notice(f"{text}\n<https://forms.gle/a>", f"2026-{deadline}:00+09:00", evidence)


@pytest.mark.parametrize(
    ("text", "deadline"),
    [
        ("제출 기한: 21일(수)", "10-21T23:59"),
        ("제출 기한 21일 18:00", "10-21T18:00"),
        ("제출 기한은 21일까지", "10-21T23:59"),
        ("제출 마감: 21일", "10-21T23:59"),
        ("제출 마감일은 21일입니다", "10-21T23:59"),
        ("2일차 과제 18시까지 제출", "10-19T18:00"),
    ],
)
def test_day_without_a_month_is_read_when_it_is_marked_as_the_deadline(text, deadline):
    expected = f"2026-{deadline}:00+09:00"

    result = analyze_notice(f"{text}\n<https://forms.gle/a>", expected, text)

    assert result.deadline_at.isoformat() == expected


@pytest.mark.parametrize(
    ("text", "evidence", "deadline"),
    [
        # 달력의 7일이 아니라 일수다.
        ("제출 기한은 공지 후 7일입니다", "공지 후 7일", "11-07T23:59"),
        ("제출 기한: 수업 후 3일", "수업 후 3일", "11-03T23:59"),
        ("제출 기한은 총 20일입니다", "총 20일", "10-20T23:59"),
        ("수업 후 3일까지 제출", "수업 후 3일까지", "11-03T23:59"),
        ("제출 마감까지 3일 남았습니다", "3일", "11-03T23:59"),
        ("제출 마감 3일 연장합니다", "3일", "11-03T23:59"),
        # 7일인지 7일간인지 알 수 없다.
        ("제출 기한: 7일", "7일", "11-07T23:59"),
        # 날짜로 읽지 못한 일·요일이 있으면 시각만 보고 오늘 마감으로 정하지 않는다.
        ("설문 21일 18시 마감입니다", "18시", "10-19T18:00"),
        ("설문 수요일 18시 마감입니다", "18시", "10-19T18:00"),
        ("제출 기한: 7일\n18시까지 제출", "18시까지", "10-19T18:00"),
        ("교육 전날 18시까지 제출", "18시까지", "10-19T18:00"),
    ],
)
def test_day_counts_and_unread_days_are_not_deadlines(text, evidence, deadline):
    with pytest.raises(AiClientError):
        analyze_notice(f"{text}\n<https://forms.gle/a>", f"2026-{deadline}:00+09:00", evidence)


@pytest.mark.parametrize("model_year", [2026, 2027])
@pytest.mark.parametrize(
    ("posted_at", "text", "evidence", "month_day"),
    [
        (NOTICE_POSTED_AT, "제출 마감 4/21까지", "4/21까지", "04-21"),
        (datetime(2026, 12, 24, 10, tzinfo=SEOUL), "6/20 제출 과제 재안내", "6/20", "06-20"),
        (
            datetime(2026, 12, 24, 10, tzinfo=SEOUL),
            "1/2차 설문을 진행합니다. 제출해 주세요",
            "1/2",
            "01-02",
        ),
        (datetime(2026, 10, 19, 10, tzinfo=SEOUL), "제출 마감 1/3까지", "1/3까지", "01-03"),
    ],
)
def test_past_dates_are_not_moved_to_next_year(posted_at, text, evidence, month_day, model_year):
    with pytest.raises(AiClientError):
        analyze_notice(
            f"{text}\n<https://forms.gle/a>",
            f"{model_year}-{month_day}T23:59:00+09:00",
            evidence,
            posted_at,
        )


@pytest.mark.parametrize(
    "other_line",
    [
        "특강 10/26 ~ 10/28",
        "멘토링 10/26 ~ 10/28",
        "기간: 10/26 ~ 10/28",
        "워크숍 10/26 ~ 28일",
        "결과 발표: 10/30",
        "기존 마감 ~10/20(화) 18:00~ 변경",
        "1/2차 설문입니다",
        "버전 v2.1 배포",
        "신청은 링크에서",
    ],
)
def test_deadline_survives_other_lines_in_the_notice(other_line):
    """마감 줄의 표기와 위치를 바꿔도 다른 줄 때문에 정답을 버리지 않는다."""
    days = ["10/21(수)", "10.21", "10-21", "10월 21일", "이번 주 수요일", "2026.10.21"]
    times = [("", "23:59"), (" 18:00", "18:00"), (" 오후 6시", "18:00")]
    lines = [
        "{}까지 제출",
        "제출 마감: {}",
        "Google Form {}까지 제출",
        "과제 PPT {}까지",
        "사전 설문: {}",
    ]
    rejected = []
    for day, (time, clock), line in itertools.product(days, times, lines):
        deadline_line = line.format(day + time)
        for text in (f"{deadline_line}\n{other_line}", f"{other_line}\n{deadline_line}"):
            try:
                analyze_notice(
                    f"{text}\n<https://forms.gle/a>",
                    f"2026-10-21T{clock}:00+09:00",
                    deadline_line,
                )
            except AiClientError as error:
                rejected.append((text, str(error)))

    assert rejected == []


@pytest.mark.parametrize("model_year", [2026, 2027])
@pytest.mark.parametrize(
    "evidence", ["1/3(일)까지", "12/28(월) ~ 1/3(일)", "1월 3일까지", "27.1.3까지"]
)
def test_year_end_notice_uses_next_year_for_early_months(evidence, model_year):
    result = analyze_notice(
        f"회고 제출: {evidence}\n<https://forms.gle/a>",
        f"{2027 if '27.' in evidence else model_year}-01-03T23:59:00+09:00",
        evidence,
        datetime(2026, 12, 24, 10, 0, tzinfo=SEOUL),
    )

    assert result.deadline_at.isoformat() == "2027-01-03T23:59:00+09:00"


@pytest.mark.parametrize(
    ("text", "evidence", "deadline"),
    [
        # 행사 기간의 끝을 신청 마감으로 추측하지 않는다.
        ("신청자 특강 기간: 10/26 ~ 10/28", "10/28", "10-28T23:59"),
        ("[특강 안내]\n기간: 10/26 ~ 10/28\n신청은 링크에서", "10/28", "10-28T23:59"),
        ("10/26부터 10/28까지 특강을 진행합니다", "10/28까지", "10-28T23:59"),
        # 기간의 시작일을 마감으로 고른 응답
        ("신청기간: 10월 19일 ~ 10월 23일", "10월 19일", "10-19T23:59"),
        # 서로 다른 날짜·시각
        ("오늘(10/20)까지 제출", "오늘(10/20)까지", "10-20T23:59"),
        ("10/21 18:00(오후 5시)까지 제출", "10/21 18:00(오후 5시)까지", "10-21T18:00"),
        ("21일(목)까지 제출", "21일(목)까지", "10-21T23:59"),
        # 게시 요일과 같은 요일만 적으면 오늘인지 다음 주인지 모른다.
        ("월요일까지 제출", "월요일까지", "10-19T23:59"),
        # 게시 시각이 지난 시각, 상대 시각
        ("오전 9시까지 제출", "오전 9시까지", "10-19T09:00"),
        ("한 시간 이내로 제출", "한 시간 이내로", "10-19T11:00"),
        ("10/21 수업 10분 전까지 제출", "10/21 수업 10분 전까지", "10-21T23:59"),
        # 발표 날짜는 제출 마감이 아니다.
        ("결과 발표는 10/30\n설문 제출은 링크에서", "10/30", "10-30T23:59"),
        ("결과 발표: 10/30\n20명까지 신청 가능", "10/30", "10-30T23:59"),
        # 마감이 아닌 요일·시각
        ("수요일 수업 안내\n설문 제출", "수요일", "10-21T23:59"),
        ("14:00 특강 안내\n설문 제출", "14:00", "10-19T14:00"),
    ],
)
def test_ambiguous_notice_deadlines_stay_rejected(text, evidence, deadline):
    with pytest.raises(AiClientError):
        analyze_notice(f"{text}\n<https://forms.gle/a>", f"2026-{deadline}:00+09:00", evidence)


@pytest.mark.parametrize(
    ("text", "evidence", "deadline"),
    [
        ("교육 일시: 10/28(수) 14:00\n설문 제출은 링크에서", "10/28(수) 14:00", "10-28T14:00"),
        ("특강 10/28(수) 14:00\n아래 링크로 신청해 주세요", "10/28(수) 14:00", "10-28T14:00"),
        (
            "특강 안내\n일시: 10/28(수) 14:00\n설문에 참여해 주세요",
            "10/28(수) 14:00",
            "10-28T14:00",
        ),
        ("강의 10/28(수)\n링크를 확인해 주세요", "10/28(수)", "10-28T23:59"),
        # '까지'가 있어도 인원과 '끝까지'는 마감이 아니다.
        ("교육 10/28(수) 14:00\n20명까지 신청 가능", "10/28(수) 14:00", "10-28T14:00"),
        ("교육 10/28(수) 14:00\n끝까지 참여해 주세요", "10/28(수) 14:00", "10-28T14:00"),
        ("교육 10/28(수) 14:00\n빠른 시일 내에 신청", "10/28(수) 14:00", "10-28T14:00"),
        ("교육 10/28(수) 14:00\n2일 과정 신청", "10/28(수) 14:00", "10-28T14:00"),
    ],
)
def test_event_date_is_used_when_the_notice_has_no_deadline(text, evidence, deadline):
    expected = f"2026-{deadline}:00+09:00"

    result = analyze_notice(f"{text}\n<https://forms.gle/a>", expected, evidence)

    assert result.deadline_at.isoformat() == expected


@pytest.mark.parametrize(
    "submission",
    [
        "설문 제출: 10/21(수) 18:00",
        "10/21(수) 18:00까지 신청",
        # 날짜로 계산하지 못해도 마감이 따로 적힌 공지다.
        "이번 주까지 신청해 주세요",
        "이번 주 중으로 신청해 주세요",
        "교육 전날까지 신청",
        "3일 전까지 신청",
        "하루 전까지 신청",
        "금주 내 제출",
        "수업 후 3일 이내 제출",
        "제출 기한은 공지 후 7일입니다",
        "설문은 21일 마감입니다",
    ],
)
def test_event_date_does_not_replace_a_written_deadline(submission):
    text = f"교육 일시: 10/28(수) 14:00\n{submission}\n<https://forms.gle/a>"

    with pytest.raises(AiClientError):
        analyze_notice(text, "2026-10-28T14:00:00+09:00", "10/28(수) 14:00")


@pytest.mark.parametrize(
    ("target", "deadline", "evidence"),
    [("a", "10-20", "10/20(화)까지"), ("b", "10-21", "10/21(수)까지")],
)
def test_links_with_their_own_deadline_on_one_line_are_separated(target, deadline, evidence):
    text = (
        "설문 두 개 제출해 주세요\n"
        "<https://forms.gle/a|설문A> 10/20(화)까지\n<https://forms.gle/b|설문B> 10/21(수)까지"
    )
    expected = f"2026-{deadline}T23:59:00+09:00"

    result = analyze_notice(text, expected, evidence, url=f"https://forms.gle/{target}")

    assert result.deadline_at.isoformat() == expected


def test_one_line_deadline_of_another_link_is_rejected():
    text = "<https://forms.gle/a|설문A> 10/20까지\n<https://forms.gle/b|설문B> 10/21까지"

    with pytest.raises(AiClientError):
        analyze_notice(text, "2026-10-21T23:59:00+09:00", "10/21까지")


def test_time_only_target_does_not_borrow_todays_date_beside_another_links_date():
    text = "설문: 18시까지\n<https://forms.gle/a>\n\n과제: 10/21까지\n<https://forms.gle/b>"

    with pytest.raises(AiClientError):
        analyze_notice(text, "2026-10-19T18:00:00+09:00", "18시까지")


@pytest.mark.parametrize(
    "wrapped",
    [
        "```json\n{}\n```",
        "결과입니다.\n{}",
        "<think>\n날짜는 {{9/20}}\n</think>\n\n{}",
        "{}\n\n이상입니다.",
    ],
)
def test_json_wrapped_by_the_model_is_accepted(wrapped):
    raw_output = wrapped.replace("{}", analysis_json())

    result = parse_notice_analysis(raw_output, "9월 20일까지 제출", POSTED_AT)

    assert result.title == "과제 제출"


@pytest.mark.parametrize("raw_output", ["", "```json\n```", '{"title": "잘림', "{}\n{}", "[1]"])
def test_unusable_model_output_is_still_rejected(raw_output):
    with pytest.raises(AiClientError):
        parse_notice_analysis(raw_output, "9월 20일까지 제출", POSTED_AT)


def test_retry_tells_the_model_why_validation_failed():
    client = SequenceChatClient(
        [analysis_json(deadline_at="2026-09-21T23:59:00+09:00"), analysis_json()]
    )

    NoticeAnalyzer(client, sleeper=lambda seconds: None).analyze(
        "9월 20일까지 제출", "https://forms.gle/a", POSTED_AT
    )

    assert "deadline_at이 인용 근거와 일치하지 않습니다" in client.calls[1][1]


def test_retry_after_connection_error_does_not_blame_the_response():
    client = SequenceChatClient([AiClientError("timeout", auto_retryable=True), analysis_json()])

    NoticeAnalyzer(client, sleeper=lambda seconds: None).analyze(
        "9월 20일까지 제출", "https://forms.gle/a", POSTED_AT
    )

    assert client.calls[1][1] == client.calls[0][1]


def test_ollama_uses_two_context_sizes_for_real_prompts():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content)["options"]["num_ctx"])
        return httpx.Response(200, json={"message": {"content": "{}"}})

    client = create_client(handler, provider="ollama")
    for length in (0, 1_700, 5_000, MAX_NOTICE_INPUT_CHARS):
        client.complete(ANALYSIS_SYSTEM_PROMPT, "가" * length)

    # num_ctx가 바뀔 때마다 Ollama가 모델을 다시 올린다.
    assert seen == [4096, 4096, 16384, 16384]


def length_limited_client(provider: str, content: str) -> OpenAICompatibleChatClient:
    payload = (
        {"message": {"content": content}, "done_reason": "length"}
        if provider == "ollama"
        else {"choices": [{"message": {"content": content}, "finish_reason": "length"}]}
    )
    return create_client(lambda request: httpx.Response(200, json=payload), provider=provider)


@pytest.mark.parametrize("provider", ["nvidia", "ollama"])
@pytest.mark.parametrize(
    "content",
    [
        "",
        '{"title": "',
        # 추론이 끝나기 전에 잘렸으면 그 안의 JSON은 초안이다.
        "<think>\n초안 " + '{"title": "초안"}',
        '{"title": "제목"}\n다른 예: {"title": "',
    ],
)
def test_truncated_model_output_reports_its_cause(provider, content):
    with pytest.raises(AiClientError, match="길이 제한"):
        length_limited_client(provider, content).complete("지시", "공지")


@pytest.mark.parametrize("provider", ["nvidia", "ollama"])
@pytest.mark.parametrize("tail", ["", "\n\n", "\n```\n이 공지의 마감은"])
def test_complete_json_is_used_even_when_the_response_hit_the_length_limit(provider, tail):
    client = length_limited_client(provider, analysis_json() + tail)

    result = NoticeAnalyzer(client, sleeper=lambda seconds: None).analyze(
        "9월 20일까지 제출", "https://forms.gle/a", POSTED_AT
    )

    assert result.title == "과제 제출"
