"""Slack 원본 메시지 식별자와 이벤트 버전을 검증한다."""

import re
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Literal

from seulseul.notices.content import message_text
from seulseul.notices.urls import extract_notice_urls

FORWARD_SKIPPED = "전달 원문의 게시일이 달라 마감을 확정할 수 없음"
TIMESTAMP = re.compile(r"[0-9]{1,12}\.[0-9]{1,6}\Z")


@dataclass(frozen=True)
class NoticeMessageEvent:
    channel_id: str
    message_ts: str
    revision: Decimal
    kind: Literal["created", "changed", "deleted"]
    text: str


def parse_notice_event(
    event: Mapping[str, Any],
    allowed_channels: Collection[str],
    bot_user_id: str | None,
    bot_id: str | None = None,
) -> NoticeMessageEvent | None:
    result = evaluate_notice_event(event, allowed_channels, bot_user_id, bot_id)
    return result if isinstance(result, NoticeMessageEvent) else None


def evaluate_notice_event(
    event: Mapping[str, Any],
    allowed_channels: Collection[str],
    bot_user_id: str | None,
    bot_id: str | None = None,
) -> NoticeMessageEvent | str:
    """수집할 이벤트를 반환하고, 수집하지 않으면 로그에 남길 이유를 반환한다.

    수정은 message.ts, 삭제는 deleted_ts를 원본 식별자로 사용한다.

    수정·삭제 payload에는 channel_type/previous_message가 없을 수 있다.
    이 경우에도 설정된 채널로 전달된 message 이벤트만 허용한다(D-019).
    """
    channel = event.get("channel")
    if event.get("type") != "message" or not isinstance(channel, str):
        return "메시지 형식 아님"
    if channel not in allowed_channels:
        return "공지 채널로 설정되지 않은 채널"
    subtype = event.get("subtype")
    if subtype == "message_changed":
        kind = "changed"
        message = event.get("message")
    elif subtype == "message_deleted":
        kind = "deleted"
        message = event.get("previous_message", {})
    elif subtype in (None, "bot_message", "file_share"):
        kind = "created"
        message = event
    else:
        return "스레드 답글" if subtype == "thread_broadcast" else "공지가 아닌 시스템 메시지"
    if not isinstance(message, Mapping):
        return "메시지 형식 아님"
    if event.get("channel_type") not in ("channel", "group"):
        if kind == "created" or event.get("channel_type") is not None:
            return "채널 메시지 아님"
    message_ts = event.get("deleted_ts") if kind == "deleted" else message.get("ts")
    if not _timestamp(message_ts):
        return "메시지 식별자 오류"
    if kind == "deleted" and message.get("ts", message_ts) != message_ts:
        return "메시지 식별자 오류"
    if message.get("thread_ts", message_ts) not in (None, message_ts):
        return "스레드 답글"
    if (bot_user_id and message.get("user") == bot_user_id) or (
        bot_id and message.get("bot_id") == bot_id
    ):
        return "SeulSeul 봇 메시지"
    if kind != "deleted" and message.get("subtype") not in (None, "bot_message", "file_share"):
        return "공지가 아닌 시스템 메시지"
    text, skipped = ("", False) if kind == "deleted" else message_text(message, message_ts)
    if text is None or (kind == "created" and not text):
        return FORWARD_SKIPPED if skipped else "본문 없음"
    if kind == "created" and skipped and not extract_notice_urls(text):
        return FORWARD_SKIPPED
    edited = message.get("edited")
    edited_ts = edited.get("ts") if isinstance(edited, Mapping) else None
    if kind == "deleted":
        revision = event.get("event_ts") or event.get("ts")
    elif kind == "changed":
        revision = edited_ts or event.get("event_ts") or event.get("ts")
    else:
        revision = edited_ts or message_ts
    if not _timestamp(revision) or Decimal(revision) < Decimal(message_ts):
        return "메시지 식별자 오류"
    return NoticeMessageEvent(channel, message_ts, Decimal(revision), kind, text)


def _timestamp(value: Any) -> bool:
    return (
        isinstance(value, str)
        and TIMESTAMP.fullmatch(value) is not None
        and Decimal(value) < Decimal("253402300799")
    )
