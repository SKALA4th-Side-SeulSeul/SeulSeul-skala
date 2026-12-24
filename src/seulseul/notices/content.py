"""Slack 메시지에서 사람이 화면으로 보는 공지 본문을 만든다.

사람이 직접 쓴 메시지는 `text`에 링크가 들어 있다. 앱·워크플로 메시지는 본문이 `blocks`에만,
전달한 메시지는 원문이 `attachments`에만 있을 수 있어 `text`에 제출 링크가 없을 때 함께 읽는다.
"""

from collections.abc import Iterator, Mapping
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from seulseul.ai.service import deadline_moves
from seulseul.notices.urls import extract_notice_urls

SEOUL_TIMEZONE = ZoneInfo("Asia/Seoul")


def message_text(message: Mapping[str, Any], message_ts: str) -> tuple[str | None, bool]:
    """본문과, 게시일이 달라 읽지 않은 전달 원문이 있는지를 반환한다."""
    raw_text = message.get("text")
    text = raw_text.strip() if isinstance(raw_text, str) else None
    if text and extract_notice_urls(text):
        return text, False

    block_text = "\n".join(_block_lines(message.get("blocks")))
    if extract_notice_urls(block_text):
        return block_text, False

    parts = [text or block_text]
    skipped = False
    for attachment in _mappings(message.get("attachments")):
        shared = bool(attachment.get("is_share") or attachment.get("is_msg_unfurl"))
        # 링크 미리보기는 작성자가 쓴 공지가 아니므로 본문에 섞지 않는다.
        if not shared and (attachment.get("from_url") or not message.get("bot_id")):
            continue
        attachment_text = _attachment_text(attachment)
        if not extract_notice_urls(attachment_text):
            continue
        if shared and _deadline_moves(attachment_text, attachment.get("ts"), message_ts):
            # '오늘까지'는 처음 게시한 날 기준이다. 전달한 날로 계산하면 마감이 틀린다.
            skipped = True
            continue
        parts.append(attachment_text)
    body = "\n\n".join(part for part in parts if part)
    return (body if body or text is not None else None), skipped


def _attachment_text(attachment: Mapping[str, Any]) -> str:
    lines = list(_block_lines(attachment.get("blocks")))
    for shared in _mappings(attachment.get("message_blocks")):
        message = shared.get("message")
        if isinstance(message, Mapping):
            lines.extend(_block_lines(message.get("blocks")))
    block_text = "\n".join(lines)
    if extract_notice_urls(block_text):
        return block_text

    lines = [attachment.get("pretext"), attachment.get("title"), attachment.get("title_link")]
    lines.append(attachment.get("text"))
    for field in _mappings(attachment.get("fields")):
        lines.extend((field.get("title"), field.get("value")))
    lines.extend(action.get("url") for action in _mappings(attachment.get("actions")))
    return "\n".join(line for line in lines if isinstance(line, str) and line.strip())


def _block_lines(blocks: Any) -> Iterator[str]:
    for block in _mappings(blocks):
        kind = block.get("type")
        if kind == "rich_text":
            for element in _mappings(block.get("elements")):
                yield from _rich_text_lines(element)
            continue
        texts = [block.get("text"), *_mappings(block.get("fields"))]
        if kind == "context":
            texts.extend(_mappings(block.get("elements")))
        for text in texts:
            value = text.get("text") if isinstance(text, Mapping) else None
            if isinstance(value, str) and value.strip():
                yield value
        buttons = [block.get("accessory")]
        if kind == "actions":
            buttons.extend(_mappings(block.get("elements")))
        for button in buttons:
            if isinstance(button, Mapping) and isinstance(button.get("url"), str):
                label = button.get("text")
                name = label.get("text", "") if isinstance(label, Mapping) else ""
                yield f"{name} <{button['url']}>"


def _rich_text_lines(element: Mapping[str, Any]) -> Iterator[str]:
    children = _mappings(element.get("elements"))
    if element.get("type") == "rich_text_list":
        for child in children:
            yield from _rich_text_lines(child)
        return
    line = "".join(_rich_text_value(child) for child in children)
    if line.strip():
        yield line


def _rich_text_value(element: Mapping[str, Any]) -> str:
    kind = element.get("type")
    if kind == "link" and isinstance(element.get("url"), str):
        label = element.get("text")
        return f"<{element['url']}|{label}>" if isinstance(label, str) else f"<{element['url']}>"
    value = element.get("fallback") if kind == "date" else element.get("text")
    if not isinstance(value, str):
        return ""
    style = element.get("style")
    if isinstance(style, Mapping) and style.get("strike") and value.strip():
        # `text`와 같은 표기로 남겨 지운 마감을 구분한다. 표시는 앞뒤 공백 안쪽에 붙인다.
        return value.replace(value.strip(), f"~{value.strip()}~", 1)
    return value


def _mappings(value: Any) -> list[Mapping[str, Any]]:
    return [item for item in value if isinstance(item, Mapping)] if isinstance(value, list) else []


def _deadline_moves(text: str, original_ts: Any, forwarded_ts: str) -> bool:
    forwarded = _seoul_time(forwarded_ts)
    if forwarded is None:
        return True
    # 원문 게시일이 없으면 한 달 전과 비교해 '수요일까지', '21일까지'처럼 바뀌는 마감을 거른다.
    original = _seoul_time(original_ts) or forwarded - timedelta(days=31)
    return deadline_moves(text, original, forwarded)


def _seoul_time(ts: Any) -> datetime | None:
    try:
        return datetime.fromtimestamp(float(ts), SEOUL_TIMEZONE)
    except (TypeError, ValueError, OverflowError, OSError):
        return None
