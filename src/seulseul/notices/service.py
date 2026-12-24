"""설정 채널의 Slack 메시지에서 링크별 공지를 수집한다."""

import logging
from collections.abc import Callable, Collection, Mapping
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Protocol
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from seulseul.ai.client import AiClientError
from seulseul.ai.model import NoticeAnalysis
from seulseul.notices.events import (
    NoticeMessageEvent,
    evaluate_notice_event,
    parse_notice_event,
)
from seulseul.notices.model import Notice
from seulseul.notices.repository import (
    AmbiguousNoticeError,
    InMemoryNoticeRepository,
    NoticeRepository,
)
from seulseul.notices.urls import canonicalize_url, extract_notice_urls, linked_hosts

logger = logging.getLogger(__name__)

DEFAULT_MAX_STORED_NOTICES = 50
SEOUL_TIMEZONE = ZoneInfo("Asia/Seoul")
AUTO_RETRY_DELAYS = (300, 900, 3600)
MAX_LOGGED_HOSTS = 3


class NoticeAnalyzerProtocol(Protocol):
    def analyze(self, notice_text: str, notice_url: str, posted_at: datetime) -> NoticeAnalysis: ...


class NoticeRetryError(Exception):
    """선택한 공지를 재처리할 수 없을 때 발생한다."""

    def __init__(self, message: str, *, auto_retryable: bool = False) -> None:
        super().__init__(message)
        self.auto_retryable = auto_retryable


class NoticeService:
    def __init__(
        self,
        allowed_channel_ids: Collection[str],
        max_stored_notices: int = DEFAULT_MAX_STORED_NOTICES,
        analyzer: NoticeAnalyzerProtocol | None = None,
        repository: NoticeRepository | None = None,
        on_change: Callable[[], None] = lambda: None,
        on_result: Callable[[Notice], None] = lambda notice: None,
        permalink_resolver: Callable[[str, str], str] | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
        retry_channel_ids: Collection[str] = (),
    ) -> None:
        if not allowed_channel_ids:
            raise ValueError("공지 채널 ID를 하나 이상 설정해야 합니다.")
        if max_stored_notices < 1:
            raise ValueError(
                f"max_stored_notices는 1 이상이어야 합니다. 전달된 값: {max_stored_notices}"
            )
        self._allowed_channel_ids = frozenset(allowed_channel_ids)
        self._retry_channel_ids = self._allowed_channel_ids.union(retry_channel_ids)
        self._analyzer = analyzer
        self._repository = repository or InMemoryNoticeRepository(max_stored_notices)
        self._on_change = on_change
        self._on_result = on_result
        self._permalink_resolver = permalink_resolver
        self._clock = clock

    def parse_event(
        self, event: Mapping[str, Any], bot_user_id: str | None, bot_id: str | None = None
    ) -> NoticeMessageEvent | None:
        parsed = parse_notice_event(event, self._allowed_channel_ids, bot_user_id, bot_id)
        if parsed is not None and parsed.kind == "created" and not extract_notice_urls(parsed.text):
            return None
        return parsed

    def exclusion_reason(
        self, event: Mapping[str, Any], bot_user_id: str | None, bot_id: str | None = None
    ) -> str:
        """수집하지 않은 이유. 본문·작성자·전체 URL은 포함하지 않는다."""
        result = evaluate_notice_event(event, self._allowed_channel_ids, bot_user_id, bot_id)
        if isinstance(result, str):
            return result
        hosts = linked_hosts(result.text)
        if not hosts:
            return "링크 없음"
        return f"제출 링크 아님({', '.join(hosts[:MAX_LOGGED_HOSTS])})"

    def stored_permalink(self, workspace_id: str, event: NoticeMessageEvent) -> str | None:
        notices = self._repository.source_notices(workspace_id, event.channel_id, event.message_ts)
        return notices[0].source_permalink if notices else None

    @staticmethod
    def needs_permalink(event: NoticeMessageEvent) -> bool:
        return event.kind != "deleted" and bool(extract_notice_urls(event.text))

    def prepare_registration(
        self,
        event: Mapping[str, Any],
        *,
        workspace_id: str,
        source_permalink: str,
    ) -> list[Notice]:
        """등록 내용을 메모리에서 분석한다. 승인 전 DB·알림·원본 예약을 변경하지 않는다."""
        parsed = self.parse_event(event, None)
        if parsed is None or parsed.kind != "created":
            raise ValueError("등록할 새 공지 원문과 제출 링크가 필요합니다.")
        preview = NoticeService(
            self._allowed_channel_ids,
            analyzer=self._analyzer,
            repository=InMemoryNoticeRepository(len(extract_notice_urls(parsed.text))),
            clock=self._clock,
        )
        return preview.record_channel_message(
            event, workspace_id=workspace_id, source_permalink=source_permalink
        )

    def save_registration(
        self,
        prepared: list[Notice],
        manual_analyses: Mapping[str, NoticeAnalysis],
    ) -> list[Notice]:
        """확인한 링크들을 한 이벤트로 저장하며 입력 중 선점된 원본은 덮어쓰지 않는다."""
        if not prepared:
            raise ValueError("저장할 공지 분석 결과가 없습니다.")
        first = prepared[0]
        source = (first.workspace_id, first.channel_id, first.message_ts, first.text)
        links = extract_notice_urls(first.text)
        if (
            first.channel_id not in self._allowed_channel_ids
            or any((n.workspace_id, n.channel_id, n.message_ts, n.text) != source for n in prepared)
            or [(n.original_url, n.canonical_url) for n in prepared] != list(links)
            or not manual_analyses.keys() <= {canonical for _, canonical in links}
        ):
            raise ValueError("미리보기의 원문과 제출 링크를 보존해야 합니다.")
        results = []
        for notice in prepared:
            analysis = manual_analyses.get(notice.canonical_url)
            if analysis is not None:
                notice = self._build_notice(
                    workspace_id=notice.workspace_id,
                    channel_id=notice.channel_id,
                    message_ts=notice.message_ts,
                    text=notice.text,
                    original_url=notice.original_url,
                    canonical_url=notice.canonical_url,
                    source_permalink=notice.source_permalink,
                    posted_at=notice.posted_at,
                    analysis_override=analysis,
                )
            if notice.processing_status != "processed" or notice.analysis is None:
                raise ValueError("모든 제출 링크의 분석 결과를 확인해야 합니다.")
            results.append(notice)
        event = NoticeMessageEvent(
            first.channel_id, first.message_ts, Decimal(first.message_ts), "created", first.text
        )
        if not self._repository.begin_event(first.workspace_id, event, require_new_source=True):
            return []
        changed = self._repository.apply_event(first.workspace_id, event, results)
        if changed:
            self._on_change()
            if self._analyzer is not None:
                # 수동 보완은 콘솔에서 확인한다. 이미 해결한 미리보기 실패를 재처리 DM으로
                # 보내거나 수동 입력을 AI 성공으로 표시하지 않는다.
                for notice in prepared:
                    if notice.canonical_url not in manual_analyses:
                        self._notify_result(notice)
        return changed or []

    def record_channel_message(
        self,
        event: Mapping[str, Any],
        *,
        workspace_id: str,
        source_permalink: str = "",
        bot_user_id: str | None = None,
        bot_id: str | None = None,
        collection_error: str | None = None,
        collection_retryable: bool = False,
        manual_analysis: NoticeAnalysis | None = None,
        manual_canonical_url: str | None = None,
        expected_notice: Notice | None = None,
    ) -> list[Notice]:
        """최신 원본 이벤트만 적용하고 링크별 공지·체크리스트를 함께 동기화한다."""
        parsed = self.parse_event(event, bot_user_id, bot_id)
        if parsed is None:
            return []
        if not workspace_id or (
            self.needs_permalink(parsed) and not source_permalink and not collection_error
        ):
            raise ValueError("workspace_id와 source_permalink는 비어 있을 수 없습니다.")
        links = extract_notice_urls(parsed.text)
        if manual_analysis is not None:
            if manual_canonical_url is None and len(links) != 1:
                raise ValueError("수동 분석 결과는 링크 하나가 있는 원문에만 적용할 수 있습니다.")
            if manual_canonical_url is not None and manual_canonical_url not in {
                canonical for _, canonical in links
            }:
                raise ValueError("수동 분석 결과의 링크가 원문에 없습니다.")
        if expected_notice is not None:
            if (
                manual_analysis is None
                or parsed.kind != "changed"
                or (workspace_id, parsed.channel_id, parsed.message_ts, parsed.text)
                != (
                    expected_notice.workspace_id,
                    expected_notice.channel_id,
                    expected_notice.message_ts,
                    expected_notice.text,
                )
            ):
                raise ValueError("대화형 수정은 선택한 원문을 보존해야 합니다.")
            accepted = self._repository.begin_event(
                workspace_id, parsed, expected_notice=expected_notice
            )
        else:
            accepted = self._repository.begin_event(workspace_id, parsed)
        if not accepted:
            return []
        if "\x00" in parsed.text or any(
            len(canonical.encode("utf-8")) > 2048 for _, canonical in links
        ):
            # 저장할 수 없는 URL을 자르거나 같은 키로 합치지 않는다.
            # 원본 식별자는 pending으로 남겨 운영자가 원문을 수정하도록 한다.
            logger.error(
                "공지 입력 저장 한도 초과: channel=%s ts=%s; "
                "NUL 문자 또는 URL UTF-8 2048바이트 초과. pending 조회 후 원문 수정 필요",
                parsed.channel_id,
                parsed.message_ts,
            )
            return []
        originals = {
            notice.canonical_url: notice
            for notice in self._repository.source_notices(
                workspace_id, parsed.channel_id, parsed.message_ts
            )
        }
        posted_at = datetime.fromtimestamp(float(parsed.message_ts), timezone.utc).astimezone(
            SEOUL_TIMEZONE
        )
        results = []
        attempted_urls: set[str] = set()
        for original_url, canonical_url in links:
            original = originals.get(canonical_url)
            if (
                original is not None
                and (
                    manual_analysis is None
                    or (manual_canonical_url is not None and canonical_url != manual_canonical_url)
                )
                and (
                    parsed.kind == "created"
                    or (
                        original.deleted_at is None
                        and original.text == parsed.text
                        and original.original_url == original_url
                    )
                )
            ):
                results.append(original)
                continue
            analyzed = self._build_notice(
                workspace_id=workspace_id,
                channel_id=parsed.channel_id,
                message_ts=parsed.message_ts,
                text=parsed.text,
                original_url=original_url,
                canonical_url=canonical_url,
                source_permalink=source_permalink,
                posted_at=posted_at,
                collection_error=collection_error,
                collection_retryable=collection_retryable,
                analysis_override=(
                    manual_analysis
                    if manual_analysis is not None
                    and (manual_canonical_url is None or manual_canonical_url == canonical_url)
                    else None
                ),
            )
            if (self._analyzer is not None and manual_analysis is None) or collection_error:
                attempted_urls.add(canonical_url)
            if (
                analyzed.processing_status != "processed"
                and original is not None
                and original.deleted_at is None
                and original.analysis is not None
            ):
                # 유지 링크는 마지막 성공 분석을 보존한다. 제거 후 재추가한 링크는
                # 새 분석이 성공하기 전까지 예전 분석으로 복구하지 않는다.
                analyzed = replace(
                    analyzed,
                    analysis=original.analysis,
                    processing_status="processing_failed",
                    last_error=analyzed.last_error
                    or "AI_PROVIDER가 비어 있어 수정 내용을 분석하지 못했습니다.",
                )
            results.append(analyzed)
        changed = self._repository.apply_event(workspace_id, parsed, results)
        if changed and any(n.processing_status == "processed" or n.deleted_at for n in changed):
            self._on_change()
        for notice in changed or []:
            if notice.canonical_url in attempted_urls:
                self._notify_result(notice)
        return changed or []

    def recent_notices(
        self,
        limit: int,
        *,
        workspace_id: str | None = None,
        configured_only: bool = False,
    ) -> list[Notice]:
        if limit < 1:
            raise ValueError(f"limit은 1 이상이어야 합니다. 전달된 값: {limit}")
        if configured_only:
            return self._repository.recent(
                limit, workspace_id, channel_ids=self._allowed_channel_ids
            )
        return self._repository.recent(limit, workspace_id)

    def pending_sources(
        self, limit: int, *, workspace_id: str | None = None
    ) -> list[tuple[str, str, str]]:
        """처리 중이거나 중단된 원본 식별자를 조회한다. 재처리하거나 상태를 바꾸지 않는다."""
        if limit < 1:
            raise ValueError(f"limit은 1 이상이어야 합니다. 전달된 값: {limit}")
        return self._repository.pending_sources(limit, self._allowed_channel_ids, workspace_id)

    def failed_notices(self, limit: int, *, workspace_id: str | None = None) -> list[Notice]:
        if limit < 1:
            raise ValueError(f"limit은 1 이상이어야 합니다. 전달된 값: {limit}")
        return self._repository.failed(limit, self._allowed_channel_ids, workspace_id)

    def retry_failed_notice(
        self,
        workspace_id: str,
        notice_url: str,
        channel_id: str | None = None,
        message_ts: str | None = None,
    ) -> Notice:
        """저장된 원문으로 실패 공지 하나를 다시 분석해 같은 기록을 갱신한다."""
        if self._analyzer is None:
            raise NoticeRetryError("AI_PROVIDER가 비어 있습니다. AI 설정 후 다시 실행해 주세요.")
        try:
            parsed = urlsplit(notice_url)
            if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
                raise ValueError("Invalid notice URL")
            canonical_url = canonicalize_url(notice_url)
        except ValueError as error:
            raise NoticeRetryError("공지의 올바른 http/https 제출 링크를 입력해 주세요.") from error
        try:
            original = self._repository.get(workspace_id, canonical_url, channel_id, message_ts)
        except AmbiguousNoticeError as error:
            raise NoticeRetryError(str(error)) from error
        if original is None or original.deleted_at is not None:
            raise NoticeRetryError("해당 워크스페이스에서 재처리할 공지를 찾을 수 없습니다.")
        if original.channel_id not in self._allowed_channel_ids:
            raise NoticeRetryError("현재 설정된 공지 채널의 공지만 재처리할 수 있습니다.")
        if original.processing_status != "processing_failed":
            raise NoticeRetryError("AI 분석에 실패한 공지만 재처리할 수 있습니다.")

        analyzed = self._retry_analysis(original)
        if not self._repository.replace_failed(original, analyzed):
            raise NoticeRetryError("분석 중 공지 상태가 변경되었습니다. 목록을 다시 확인해 주세요.")
        if analyzed.processing_status == "processed":
            self._on_change()
        self._notify_result(analyzed)
        return analyzed

    def _retry_analysis(self, original: Notice) -> Notice:
        source_permalink = original.source_permalink
        if not source_permalink:
            if self._permalink_resolver is None:
                raise NoticeRetryError(
                    "원문 링크 조회가 필요합니다. 운영자 재처리 CLI를 사용하세요."
                )
            try:
                source_permalink = self._permalink_resolver(
                    original.channel_id, original.message_ts
                )
                if not source_permalink:
                    raise ValueError("empty permalink")
            except Exception as error:
                raise NoticeRetryError(
                    "Slack 원문 링크를 아직 조회할 수 없습니다. 기존 실패 기록은 유지합니다.",
                    auto_retryable=getattr(error, "auto_retryable", False),
                ) from error
        analyzed = self._build_notice(
            workspace_id=original.workspace_id,
            channel_id=original.channel_id,
            message_ts=original.message_ts,
            text=original.text,
            original_url=original.original_url,
            canonical_url=original.canonical_url,
            source_permalink=source_permalink,
            posted_at=original.posted_at,
        )
        # 수정 분석 실패로 남아 있던 기존 요약이 있다면 실패 시에도 유지한다(D-011).
        if analyzed.processing_status == "processing_failed":
            analyzed = replace(analyzed, analysis=original.analysis)
        return analyzed

    def run_retries(
        self, workspace_id: str, should_stop: Callable[[], bool] = lambda: False
    ) -> None:
        """단일 운영 봇의 별도 작업. 예약을 먼저 전진시켜 재시작에도 무한 호출하지 않는다."""
        if self._analyzer is None:
            return
        for original in self._repository.due_retries(
            self._clock(), self._retry_channel_ids, workspace_id, 10
        ):
            if should_stop():
                break
            count = original.retry_count + 1
            next_at = (
                self._clock() + timedelta(seconds=AUTO_RETRY_DELAYS[count])
                if count < len(AUTO_RETRY_DELAYS)
                else None
            )
            claimed = replace(original, retry_count=count, next_retry_at=next_at)
            if not self._repository.replace_failed(original, claimed):
                continue
            try:
                result = self._retry_analysis(claimed)
            except NoticeRetryError as error:
                result = replace(
                    claimed,
                    next_retry_at=next_at if error.auto_retryable else None,
                    last_error=str(error),
                )
            result = replace(
                result,
                retry_count=count,
                next_retry_at=(
                    self._clock() + timedelta(seconds=AUTO_RETRY_DELAYS[count])
                    if result.next_retry_at is not None and count < len(AUTO_RETRY_DELAYS)
                    else None
                ),
            )
            if self._repository.replace_failed(claimed, result):
                if result.processing_status == "processed":
                    self._on_change()
                elif result.next_retry_at is None:
                    logger.warning(
                        "공지 자동 재처리 종료: channel=%s ts=%s",
                        result.channel_id,
                        result.message_ts,
                    )
                self._notify_result(result)

    def _notify_result(self, notice: Notice) -> None:
        try:
            self._on_result(notice)
        except Exception as error:
            logger.warning(
                "공지 관리자 알림 실패: channel=%s ts=%s type=%s",
                notice.channel_id,
                notice.message_ts,
                type(error).__name__,
            )

    def _build_notice(
        self,
        *,
        workspace_id: str,
        channel_id: str,
        message_ts: str,
        text: str,
        original_url: str,
        canonical_url: str,
        source_permalink: str,
        posted_at: datetime,
        collection_error: str | None = None,
        collection_retryable: bool = False,
        analysis_override: NoticeAnalysis | None = None,
    ) -> Notice:
        if collection_error:
            return Notice(
                workspace_id=workspace_id,
                channel_id=channel_id,
                message_ts=message_ts,
                text=text,
                original_url=original_url,
                canonical_url=canonical_url,
                source_permalink=source_permalink,
                posted_at=posted_at,
                processing_status="processing_failed",
                last_error=collection_error,
                next_retry_at=self._clock() + timedelta(seconds=AUTO_RETRY_DELAYS[0])
                if collection_retryable
                else None,
            )
        if analysis_override is not None:
            if len(analysis_override.title) > 255 or "\x00" in (
                analysis_override.title
                + analysis_override.summary
                + analysis_override.deadline_source_text
            ):
                raise ValueError("수동 분석 결과가 저장 규격을 벗어났습니다.")
            if analysis_override.deadline_at.tzinfo is None:
                raise ValueError("수동 마감일에는 시간대가 필요합니다.")
            return Notice(
                workspace_id=workspace_id,
                channel_id=channel_id,
                message_ts=message_ts,
                text=text,
                original_url=original_url,
                canonical_url=canonical_url,
                source_permalink=source_permalink,
                posted_at=posted_at,
                processing_status="processed",
                analysis=analysis_override,
            )
        if self._analyzer is None:
            return Notice(
                workspace_id=workspace_id,
                channel_id=channel_id,
                message_ts=message_ts,
                text=text,
                original_url=original_url,
                canonical_url=canonical_url,
                source_permalink=source_permalink,
                posted_at=posted_at,
                processing_status="ai_disabled",
            )
        try:
            analysis = self._analyzer.analyze(text, original_url, posted_at)
            if len(analysis.title) > 255 or "\x00" in (
                analysis.title + analysis.summary + analysis.deadline_source_text
            ):
                raise AiClientError("AI 결과가 DB 저장 규격을 벗어났습니다.", retryable=False)
        except Exception as error:
            # 공급자/검증기의 예상 밖 오류도 원문 예약 상태에 방치하지 않는다.
            # DB 저장 자체 실패·프로세스 강제 종료는 별도 pending 점검 대상이다.
            failure = (
                error
                if isinstance(error, AiClientError)
                else AiClientError(
                    f"AI 분석 처리 중 예외가 발생했습니다: {type(error).__name__}",
                    retryable=False,
                )
            )
            logger.warning(
                "공지 AI 분석 실패: channel=%s ts=%s url=%s 원인=%s",
                channel_id,
                message_ts,
                canonical_url,
                failure,
            )
            return Notice(
                workspace_id=workspace_id,
                channel_id=channel_id,
                message_ts=message_ts,
                text=text,
                original_url=original_url,
                canonical_url=canonical_url,
                source_permalink=source_permalink,
                posted_at=posted_at,
                processing_status="processing_failed",
                retry_count=0,
                last_error=str(failure),
                next_retry_at=self._clock() + timedelta(seconds=AUTO_RETRY_DELAYS[0])
                if failure.auto_retryable
                else None,
            )
        return Notice(
            workspace_id=workspace_id,
            channel_id=channel_id,
            message_ts=message_ts,
            text=text,
            original_url=original_url,
            canonical_url=canonical_url,
            source_permalink=source_permalink,
            posted_at=posted_at,
            processing_status="processed",
            analysis=analysis,
        )
