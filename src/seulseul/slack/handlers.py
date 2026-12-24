"""Slack 명령어와 이벤트를 서비스에 넘기고 응답을 구성하는 핸들러."""

import logging
import re
from collections.abc import Callable, Mapping
from typing import Any
from uuid import uuid4

from slack_bolt import App

from seulseul.checklists.diagnostics import (
    OPERATIONS,
    identifier_ref,
    log_event,
    timestamp_for_log,
)
from seulseul.checklists.model import ChecklistActionError, ChecklistDeliveryError
from seulseul.checklists.service import DailyChecklistService
from seulseul.notices.service import NoticeService
from seulseul.slack.client import (
    ADMIN_NOTICE_USER_IDS,
    MessagePermalinkError,
    MessagePermalinkProvider,
    SlackChecklistClient,
    SlackCommandResponder,
    SlackWebApiClient,
    UserProfileError,
    UserProfileProvider,
)
from seulseul.users.service import InvalidStudentRealNameError, StudentService

SEULSEUL_COMMAND = "/seulseul"
START_ACTION = "시작"
WITHDRAW_ACTION = "해지"


def create_seulseul_command_handler(
    student_service: StudentService,
    profile_provider: UserProfileProvider,
) -> Callable[..., None]:
    def handle_seulseul_command(
        ack: Callable[..., None],
        respond: Callable[..., None],
        command: dict[str, Any],
        logger: logging.Logger,
    ) -> None:
        ack()
        action = str(command.get("text") or "").strip()
        workspace_id = str(command.get("team_id") or "")
        user_id = str(command.get("user_id") or "")
        if not workspace_id or not user_id:
            logger.warning("명령어 식별자 누락: action=%s", action)
            return

        actor_name = _safe_actor_name(student_service.display_name, workspace_id, user_id)
        result = "실패"
        try:
            if action == START_ACTION:
                enrolled = _enroll_student(
                    student_service, profile_provider, workspace_id, user_id, logger
                )
                if enrolled:
                    actor_name = _safe_actor_name(
                        student_service.display_name, workspace_id, user_id
                    )
                    result = "가입 완료"
                else:
                    result = "가입 실패"
            elif action == WITHDRAW_ACTION:
                deleted = student_service.withdraw(workspace_id, user_id)
                result = "해지 완료" if deleted else "미가입"
            else:
                result = "지원하지 않는 명령"
        except ChecklistDeliveryError as error:
            logger.warning(
                "명령 DM 처리 실패: actor=%s action=%s code=%s", actor_name, action, error.code
            )
            return
        except Exception as error:
            logger.error(
                "슬래시 명령 처리 실패: actor=%s action=%s type=%s",
                actor_name,
                action,
                type(error).__name__,
            )
            return
        logger.info(
            "명령어 처리: actor=%s action=%s result=%s", actor_name, action or "없음", result
        )

    return handle_seulseul_command


def _enroll_student(
    student_service: StudentService,
    profile_provider: UserProfileProvider,
    workspace_id: str,
    user_id: str,
    logger: logging.Logger,
) -> bool:
    try:
        student_service.enroll_from_profile(workspace_id, user_id, profile_provider.get_real_name)
    except UserProfileError:
        logger.warning("가입 실패: Slack 성명 조회 실패; users:read 권한·프로필 확인 필요")
        return False
    except InvalidStudentRealNameError:
        logger.warning("가입 실패: Slack 성명 형식 불일치")
        return False
    return True


def _safe_actor_name(
    provider: Callable[[str, str], str | None], workspace_id: str, user_id: str
) -> str:
    try:
        name = provider(workspace_id, user_id)
    except Exception:
        return "사용자 확인 실패"
    return name if isinstance(name, str) and name else "사용자 확인 실패"


def create_message_event_handler(
    notice_service: NoticeService, permalink_provider: MessagePermalinkProvider
) -> Callable[..., None]:
    def handle_message_event(
        event: dict[str, Any],
        body: Mapping[str, Any],
        context: Mapping[str, Any],
        logger: logging.Logger,
    ) -> None:
        bot_user_id = str(context.get("bot_user_id") or "") or None
        bot_id = str(context.get("bot_id") or "") or None
        parsed = notice_service.parse_event(event, bot_user_id, bot_id)
        if parsed is None:
            logger.info(
                "메시지 이벤트 제외: channel=%s ts=%s reason=%s",
                event.get("channel"),
                event.get("ts"),
                notice_service.exclusion_reason(event, bot_user_id, bot_id),
            )
            return

        workspace_id = str(body.get("team_id") or context.get("team_id") or "")
        if not workspace_id:
            logger.warning(
                "공지 workspace ID 누락: channel=%s ts=%s",
                event.get("channel"),
                event.get("ts"),
            )
            return

        source_permalink = ""
        collection_error = None
        collection_retryable = False
        if notice_service.needs_permalink(parsed):
            source_permalink = notice_service.stored_permalink(workspace_id, parsed) or ""
            if not source_permalink:
                try:
                    source_permalink = permalink_provider.get_message_permalink(
                        parsed.channel_id, parsed.message_ts
                    )
                except MessagePermalinkError as error:
                    logger.warning(
                        "공지 원문 링크 조회 실패: channel=%s ts=%s 원인=%s",
                        parsed.channel_id,
                        parsed.message_ts,
                        error,
                    )
                    collection_error = "Slack 원문 링크 조회 실패: 운영자 CLI로 재처리해 주세요."
                    collection_retryable = error.auto_retryable
                    if collection_retryable:
                        collection_error = (
                            "Slack 원문 링크 일시 조회 실패: 자동 재처리 예약 대상입니다."
                        )

        notices = notice_service.record_channel_message(
            event,
            workspace_id=workspace_id,
            source_permalink=source_permalink,
            bot_user_id=bot_user_id,
            bot_id=bot_id,
            collection_error=collection_error,
            collection_retryable=collection_retryable,
        )
        logger.info(
            "메시지 이벤트 처리: channel=%s ts=%s notices=%d processed=%d failed=%d",
            event.get("channel"),
            parsed.message_ts,
            len(notices),
            sum(notice.processing_status == "processed" for notice in notices),
            sum(notice.processing_status == "processing_failed" for notice in notices),
        )

    return handle_message_event


def create_user_change_handler(
    student_service: StudentService, profile_provider: UserProfileProvider
) -> Callable[..., None]:
    def handle_user_change(event, body, context, logger):
        if event.get("type") != "user_change":
            return
        user = event.get("user")
        if not isinstance(user, Mapping):
            return
        user_id = user.get("id")
        workspace_id = body.get("team_id") or context.get("team_id")
        if not isinstance(user_id, str) or not re.fullmatch(r"[UW][A-Z0-9]+", user_id):
            return
        if not isinstance(workspace_id, str) or not workspace_id:
            return
        if context.get("team_id") and context["team_id"] != workspace_id:
            return
        try:
            student_service.sync_profile(workspace_id, user_id, profile_provider.get_real_name)
        except Exception as error:
            # 성명/예외 본문에는 개인정보가 있을 수 있으므로 종류만 기록한다.
            logger.warning("학생 소속 동기화 실패: type=%s", type(error).__name__)

    return handle_user_change


def register_handlers(
    app: App,
    notice_service: NoticeService,
    student_service: StudentService,
) -> None:
    permalink_provider = SlackWebApiClient(app.client)
    app.command(SEULSEUL_COMMAND)(
        create_seulseul_command_handler(student_service, permalink_provider)
    )
    app.event("message")(create_message_event_handler(notice_service, permalink_provider))
    app.event("user_change")(create_user_change_handler(student_service, permalink_provider))


def create_checklist_action_handler(
    service: DailyChecklistService,
    actor_name_provider: Callable[[str, str], str | None] | None = None,
) -> Callable[..., None]:
    def handle_checklist_action(
        ack: Callable[..., None],
        respond: Callable[..., None],
        body: dict[str, Any],
        logger: logging.Logger,
    ) -> None:
        ack()
        responder = SlackCommandResponder(respond)
        trace_id = uuid4().hex
        actor_name = "사용자 확인 실패"
        operation = "unknown"
        try:
            action = body["actions"][0]
            operation = str(action["action_id"]).removeprefix("checklist_")
            workspace_id = str(body["team"]["id"])
            user_id = str(body["user"]["id"])
            if actor_name_provider is not None:
                actor_name = _safe_actor_name(actor_name_provider, workspace_id, user_id)
            log_event(
                logger,
                logging.INFO,
                "checklist_action_received",
                trace_id=trace_id,
                actor_name=actor_name,
                operation=operation if operation in OPERATIONS else "unknown",
                workspace_ref=identifier_ref(workspace_id),
                user_ref=identifier_ref(user_id),
                channel_ref=identifier_ref(str(body["container"]["channel_id"])),
                message_ts=timestamp_for_log(str(body["container"]["message_ts"])),
            )
            updated = service.handle_action(
                workspace_id,
                user_id,
                str(body["container"]["channel_id"]),
                str(body["container"]["message_ts"]),
                operation,
                str(action["value"]),
                trace_id=trace_id,
            )
            if not updated:
                responder.send("변경은 저장했습니다. DM 갱신을 기다리거나 새로고침을 눌러 주세요.")
        except (KeyError, IndexError, TypeError):
            log_event(
                logger,
                logging.WARNING,
                "checklist_action_invalid_body",
                trace_id=trace_id,
                actor_name=actor_name,
            )
            responder.send("버튼 정보를 확인할 수 없습니다. 최신 체크리스트를 이용해 주세요.")
        except ChecklistActionError as error:
            log_event(
                logger,
                logging.WARNING,
                "checklist_action_rejected",
                trace_id=trace_id,
                actor_name=actor_name,
                operation=operation if operation in OPERATIONS else "unknown",
            )
            responder.send(str(error))
        except Exception as error:
            log_event(
                logger,
                logging.ERROR,
                "checklist_action_error",
                trace_id=trace_id,
                actor_name=actor_name,
                operation=operation if operation in OPERATIONS else "unknown",
                error_type=type(error).__name__,
            )
            responder.send("처리 결과를 확인하지 못했습니다. 잠시 후 새로고침해 주세요.")

    return handle_checklist_action


def register_checklist_handlers(
    app: App,
    service: DailyChecklistService,
    student_service: StudentService | None = None,
) -> None:
    actor_name_provider = student_service.display_name if student_service is not None else None
    app.action("reminder_close")(create_reminder_close_handler(service))
    app.action(re.compile(r"^checklist_(complete|undo|pending|completed|previous|next|refresh)$"))(
        create_checklist_action_handler(service, actor_name_provider)
    )


def create_notice_result_close_handler(messenger: SlackChecklistClient):
    def handle(ack, respond, body, logger):
        ack()
        try:
            user_id = body["user"]["id"]
            if user_id not in ADMIN_NOTICE_USER_IDS:
                raise ChecklistDeliveryError("invalid_notice_close")
            messenger.close_notice_result(
                user_id, body["container"]["channel_id"], body["container"]["message_ts"]
            )
        except Exception as error:
            logger.warning("관리자 공지 알림 닫기 실패: type=%s", type(error).__name__)
            SlackCommandResponder(respond).send(
                "알림을 닫지 못했습니다. 본인 DM에서 다시 시도해 주세요."
            )

    return handle


def create_reminder_close_handler(service):
    def handle(ack, respond, body, logger):
        ack()
        try:
            service.close_reminder(
                body["team"]["id"],
                body["user"]["id"],
                body["container"]["channel_id"],
                body["container"]["message_ts"],
                body["actions"][0]["value"],
            )
        except ChecklistActionError as error:
            SlackCommandResponder(respond).send(str(error))
        except Exception as error:
            logger.warning("마감 알림 닫기 오류: type=%s", type(error).__name__)
            SlackCommandResponder(respond).send(
                "알림을 닫지 못했습니다. 잠시 후 다시 시도해 주세요."
            )

    return handle
