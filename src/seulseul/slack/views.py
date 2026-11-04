"""Slack에 보여 줄 메시지 문구를 만든다."""

import json
import re
from html import escape
from typing import Any
from urllib.parse import unquote, urlsplit
from zoneinfo import ZoneInfo

from seulseul.checklists.model import DailyChecklistBoard

SLACK_TEXT_LIMIT = 3000


def build_reminder_message(reminder):
    title = escape(_short_title(reminder.title), quote=False).replace("|", "｜")
    deadline = reminder.deadline.astimezone(ZoneInfo("Asia/Seoul"))
    return {
        "text": f"제출 마감 알림: {reminder.title} · {deadline:%m/%d %H:%M} 마감",
        "blocks": [
            {
                "type": "section",
                "text": {"type": "plain_text", "text": "⏰ 제출 마감이 다가오고 있어요"},
            },
            {
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": _submission_text(reminder.url, title, reminder.source_permalink),
                },
                "accessory": {
                    "type": "button",
                    "text": {"type": "plain_text", "text": "닫기"},
                    "action_id": "reminder_close",
                    "value": str(reminder.item_id),
                },
            },
            {
                "type": "context",
                "elements": [{"type": "plain_text", "text": f"{deadline:%m/%d %H:%M} 마감"}],
            },
        ],
    }


def build_notice_result_message(notice):
    """공지 분석 결과를 짧은 관리자 DM으로 표시한다."""
    success = notice.processing_status == "processed"
    title = _short_title(notice.analysis.title) if success and notice.analysis else "분석 실패"
    heading = (
        "✅ 공지 분석 성공"
        if success
        else "❌ 공지 수집 실패"
        if (notice.last_error or "").startswith("Slack 원문 링크")
        else "❌ 공지 분석 실패"
    )
    deadline = (
        notice.analysis.deadline_at.astimezone(ZoneInfo("Asia/Seoul")).strftime("%m/%d %H:%M")
        if success and notice.analysis
        else None
    )
    details = _submission_text(
        notice.original_url,
        escape(title, quote=False).replace("|", "｜"),
        notice.source_permalink,
        icon="📝",
    )
    blocks = [
        {"type": "section", "text": {"type": "plain_text", "text": heading}},
        {
            "type": "section",
            "text": {"type": "mrkdwn", "text": details},
            "accessory": {
                "type": "button",
                "text": {"type": "plain_text", "text": "닫기"},
                "action_id": "notice_result_close",
                "value": "close",
            },
        },
    ]
    if deadline:
        blocks.append(
            {"type": "context", "elements": [{"type": "plain_text", "text": f"{deadline} 마감"}]}
        )
    elif notice.next_retry_at:
        blocks.append(
            {"type": "context", "elements": [{"type": "plain_text", "text": "자동 재처리 예정"}]}
        )
    else:
        blocks.append(
            {
                "type": "context",
                "elements": [{"type": "plain_text", "text": "관리자 재처리 확인 필요"}],
            }
        )
    if success and notice.analysis:
        summary = " ".join(notice.analysis.summary.split())[:240]
        blocks.append({"type": "section", "text": {"type": "plain_text", "text": summary}})
    elif notice.last_error:
        reason = re.sub(
            r"https?://\S+|(?:nvapi-|xox[baprs]-)[A-Za-z0-9_-]+",
            "[민감 정보 숨김]",
            notice.last_error.split(", 응답:", 1)[0],
        )
        reason = " ".join(reason.split())[:240]
        blocks.append(
            {"type": "section", "text": {"type": "plain_text", "text": f"원인: {reason}"}}
        )
    if notice.source_permalink:
        blocks.append(
            {
                "type": "context",
                "elements": [
                    {"type": "mrkdwn", "text": _source_text(notice.source_permalink, "원문 보기")}
                ],
            }
        )
    return {
        "text": f"{heading}: {title}" + (f" · {deadline} 마감" if deadline else ""),
        "blocks": blocks,
    }


def build_daily_checklist_message(
    board: DailyChecklistBoard, *, use_container: bool = True
) -> dict[str, Any]:
    """일반 DM에 보낼 Block Kit 화면. 원문 전체와 내부 오류는 포함하지 않는다."""
    seoul = ZoneInfo("Asia/Seoul")
    heading = "내 체크리스트"
    counts = f"미완료 {board.pending_count}개 · 완료 {board.completed_count}개"
    view_hint = (
        f"완료 목록: {board.completed_count}개"
        if board.show_completed
        else f"미완료 목록: {board.pending_count}개"
    )
    refreshed = board.refreshed_at.astimezone(seoul)
    weekday = "월화수목금토일"[refreshed.weekday()]
    view_hint += f" · 마지막 갱신 {refreshed:%m/%d}({weekday})"
    rows: list[dict[str, Any]] = []

    def button(label: str, operation: str, item_id: str | None = None) -> dict[str, Any]:
        value = {"daily": str(board.id)}
        if item_id is not None:
            value["item"] = item_id
        return {
            "type": "button",
            "text": {"type": "plain_text", "text": label},
            "action_id": f"checklist_{operation}",
            "value": json.dumps(value),
        }

    if not board.items:
        rows.append(
            {
                "type": "section",
                "text": {
                    "type": "plain_text",
                    "text": "완료한 항목이 없어요."
                    if board.show_completed
                    else "현재 남은 할 일이 없어요.",
                },
            }
        )
    for item in board.items:
        title = _short_title(item.title)
        if item.source_count > 1:
            duplicate_label = f"[{item.source_position}/{item.source_count}] "
            metadata_label = _link_reference(item.original_url)
        else:
            duplicate_label = ""
            metadata_label = _link_domain(item.original_url)
        link_label = escape(title, quote=False).replace("|", "｜")
        control = button(
            "↶" if item.completed else "✓", "undo" if item.completed else "complete", str(item.id)
        )
        control["accessibility_label"] = (
            f"{title}: {'완료 취소' if item.completed else '완료로 표시'}"
        )
        deadline_text = f"· {item.deadline_at.astimezone(seoul):%m/%d %H:%M} 마감 · "
        rows.extend(
            [
                {
                    "type": "section",
                    "text": {
                        "type": "mrkdwn",
                        "text": _submission_text(
                            item.original_url, duplicate_label + link_label, item.source_permalink
                        ),
                    },
                    "accessory": control,
                },
                {
                    "type": "context",
                    "elements": [
                        {"type": "plain_text", "text": metadata_label},
                        {
                            "type": "mrkdwn",
                            "text": deadline_text
                            + _source_text(
                                item.source_permalink, limit=SLACK_TEXT_LIMIT - len(deadline_text)
                            ),
                        },
                    ],
                },
            ]
        )
    if use_container:
        blocks = [
            {
                "type": "container",
                "title": {"type": "plain_text", "text": heading},
                "subtitle": {"type": "plain_text", "text": view_hint},
                "width": "full",
                "has_header_divider": True,
                "child_blocks": rows,
            }
        ]
    else:
        # 최신 카드 서식을 받지 못하는 워크스페이스도 동일한 정보·버튼을 제공한다.
        blocks = [
            {"type": "header", "text": {"type": "plain_text", "text": heading}},
            {"type": "context", "elements": [{"type": "plain_text", "text": view_hint}]},
            *rows,
        ]
    blocks.append(
        {
            "type": "actions",
            "elements": [
                button(
                    f"미완료 보기 ({board.pending_count})"
                    if board.show_completed
                    else f"완료 보기 ({board.completed_count})",
                    "pending" if board.show_completed else "completed",
                ),
                button("새로고침", "refresh"),
            ],
        }
    )
    navigation = []
    if board.page > 0:
        navigation.append(button("이전", "previous"))
    if board.page + 1 < board.page_count:
        navigation.append(button("다음", "next"))
    if navigation:
        blocks.append({"type": "actions", "elements": navigation})
    if board.page_count > 1:
        blocks.append(
            {
                "type": "context",
                "elements": [
                    {"type": "plain_text", "text": f"{board.page + 1}/{board.page_count}"}
                ],
            }
        )
    return {"text": f"{heading} — {counts}\n{view_hint}", "blocks": blocks}


def _link(url: str) -> str:
    return url.replace("|", "%7C").replace("&", "&amp;").replace("<", "%3C").replace(">", "%3E")


def _source_link(url: str, label: str, limit: int = SLACK_TEXT_LIMIT) -> str | None:
    rendered = f"<{_link(url)}|{label}>"
    return rendered if url and len(rendered) <= limit else None


def _source_text(url: str, label: str = "원문", *, limit: int = SLACK_TEXT_LIMIT) -> str:
    return _source_link(url, label, limit) or ("원문 링크 표시 불가" if url else "원문 링크 없음")


def _submission_text(url: str, label: str, source: str, *, icon: str | None = None) -> str:
    """URL을 잘라 목적지를 바꾸지 않고 Slack의 실제 표시 길이에 맞춘다."""
    prefix = f"{icon or _link_icon(url)} *"
    rendered = f"{prefix}<{_link(url)}|{label}>*"
    if len(rendered) <= SLACK_TEXT_LIMIT:
        return rendered
    note = "\n제출 링크가 길어 공지 원문에서 확인해 주세요."
    source_link = _source_link(source, label, SLACK_TEXT_LIMIT - len(prefix) - len(note) - 1)
    if source_link:
        return f"{prefix}{source_link}*{note}"
    return f"{prefix}{label}*\n제출 링크가 길어 표시할 수 없어요. 운영자에게 확인해 주세요."


def _short_title(title: str) -> str:
    compact = " ".join(title.split())
    return compact if len(compact) <= 28 else compact[:27].rstrip() + "…"


def _link_domain(url: str) -> str:
    try:
        return urlsplit(url).hostname or "링크"
    except ValueError:
        return "링크"


def _link_reference(url: str) -> str:
    """같은 원문에서 나온 링크를 짧은 호스트·경로로 구분한다."""
    try:
        parsed = urlsplit(url)
        reference = f"{parsed.hostname or '링크'}{unquote(parsed.path).rstrip('/')}"
    except ValueError:
        return "링크"
    if len(reference) <= 36:
        return reference
    return reference[:35].rstrip() + "…"


def _link_icon(url: str) -> str:
    """검증된 공지 링크의 표시용 아이콘만 선택한다. 수집·배정 조건은 바꾸지 않는다."""
    try:
        parsed = urlsplit(url)
        label = f"{parsed.hostname or ''}{unquote(parsed.path)}".lower()
    except ValueError:
        return "🔗"
    if "form" in label:
        return "📝"
    if "docs" in label:
        return "📄"
    return "🔗"
