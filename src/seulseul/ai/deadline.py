"""AI가 인용한 마감 표현을 독립적으로 계산한다. 불명확하면 추측하지 않는다."""

import calendar
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from seulseul.ai.client import AiClientError

SEOUL = ZoneInfo("Asia/Seoul")
# 연도가 있으면 '2026. 10. 21.'처럼 구분자 뒤를 띄운 표기와 두 자리 연도(26.10.21)도 읽는다.
YEAR_DATE = re.compile(
    r"(?<!\d)(?<!\d\.)(?P<year>\d{4}|2[5-9]|3\d)\s*(?:년|[-/.])\s*"
    r"(?P<month>0?[1-9]|1[0-2])\s*(?:월|[-/.])\s*(?P<day>\d{1,2})(?:\s*일)?(?!\d)"
)
DATE = re.compile(
    r"(?<!\d)(?<!\d\.)(?P<month>0?[1-9]|1[0-2])\s*(?P<separator>월\s*|[-/.])"
    r"(?P<day>\d{1,2})(?:\s*일)?(?!\d)(?!\.\d)"
)
# '3-4반', '1.5배', 'Python 3.11'처럼 날짜와 모양만 같은 숫자를 가려낸다.
QUANTITY_SUFFIX = re.compile(
    r"반(?!드시)|교시|명|배|회(?!의)|주|장(?!소)|쪽|페이지|층|호|조|단계|시간|분|초|"
    r"개(?!강)|점(?!심)|%|강(?!의)|챕터|버전|간|차(?!례)|\s*(?:일\s*)?(?:정도|내외|동안)"
)
# 'Google Form 10.21'은 날짜다. 버전을 붙여 쓰는 이름 뒤에서만, 마감 표시가 없을 때 버전으로 본다.
VERSION_PREFIX = re.compile(
    r"(?<![A-Za-z])(?:python|node|java|jdk|version|ver|v)\.?[ \t]*$", re.IGNORECASE
)
DATE_MARK_AFTER = re.compile(r"\s*(?:까지|\(\s*[월화수목금토일]|\d{1,2}:\d{2})")
# Slack 취소선(~10/21~). 기간의 물결표(10/19 ~ 10/21, 10/19~10/21)와 구분한다.
STRIKETHROUGH = re.compile(r"(?<![^\s(\[*_:：,])~(?=\S)[^~\n<>]*(?<=\S)~(?![\d~])")
RELATIVE_MONTH_DATE = re.compile(r"(?P<scope>이번|다음)\s*달\s*(?P<day>\d{1,2})\s*일?")
MONTH_END_DATE = re.compile(
    r"(?:(?:(?P<year>\d{4})\s*년\s*)?(?P<month>\d{1,2})\s*월\s*"
    r"(?:말일|말|마지막\s*날)|(?P<scope>이번|다음)\s*달\s*"
    r"(?:말일|말|마지막\s*날)|월\s*말(?:일)?)"
)
RELATIVE = re.compile(
    r"내일\s*모레|"
    r"(?:하루|이틀|사흘|나흘|닷새|엿새|이레|여드레|아흐레|열흘|"
    r"\d+\s*일)\s*(?:뒤|후)|"
    r"(?:(?:이번|다음)\s*주|금주|차주)\s*[월화수목금토일]요일|"
    r"오늘|금일|당일|내일|명일|익일|모레|글피|다음\s*날"
)
# 월·연도 없이 요일이나 날짜만 쓴 표현. 다른 날짜 표현이 없고 마감 표시가 붙었을 때만 쓴다.
WEEKDAY_ONLY = re.compile(r"(?<![가-힣])(?P<weekday>[월화수목금토일])요일")
DAY_ONLY = re.compile(
    r"(?<![\d/.\-])(?P<day>\d{1,2})\s*일(?![가-힣]*\s*(?:뒤|후|전|간|차|동안|이내))"
    r"(?:\s*\(?(?P<weekday>[월화수목금토일])(?:요일|\)))?"
)
DEADLINE_MARK_AFTER = re.compile(r"[^\n,.!?~]{0,20}?까지")
DEADLINE_MARK_BEFORE = re.compile(r"(?:마감|기한)[^\n]{0,12}$")
# '공지 후 7일', '총 20일', '3일 남음'은 달력의 날짜가 아니라 일수다.
DAY_COUNT_BEFORE = re.compile(
    r"(?:(?<!오)(?<!방과)후|뒤|로부터|(?<![가-힣])(?:총|약|최대|최소))\s*$"
)
DAY_COUNT_AFTER = re.compile(r"\s*(?:남|연장)")
# '까지' 없는 '기한: 7일'은 날짜인지 일수인지 모른다. '마감: 21일'이나 요일·시각이 붙은 날만 읽는다.
DAY_LABEL_BEFORE = re.compile(
    r"마감(?:\s*(?:일|일자|일시|일정|날짜|변경))*(?:은|는|이)?\s*[:：]?\s*$"
)
DAY_TIME_AFTER = re.compile(r"\s*(?:오전|오후|저녁|밤|낮|정오|자정|\d{1,2}(?:\s*시(?!간)|:\d{2}))")
# 날짜로 읽지 못해도 다른 날을 가리키는 표현. 이때는 '18시까지'를 게시일로 보지 않는다.
DAY_MENTION = re.compile(
    r"(?<!\d)\d{1,2}\s*일(?!\s*(?:차|간|동안|과정))|[월화수목금토일]요일|전날|주말|"
    r"(?:하루|이틀|사흘|나흘|일주일)\s*전"
)
RELATIVE_DAY_OFFSETS = {
    "오늘": 0,
    "금일": 0,
    "당일": 0,
    "내일": 1,
    "명일": 1,
    "익일": 1,
    "다음날": 1,
    "모레": 2,
    "내일모레": 2,
    "글피": 3,
}
RELATIVE_KOREAN_DAY_OFFSETS = {
    "하루": 1,
    "이틀": 2,
    "사흘": 3,
    "나흘": 4,
    "닷새": 5,
    "엿새": 6,
    "이레": 7,
    "여드레": 8,
    "아흐레": 9,
    "열흘": 10,
}
KOREAN_HOURS = {
    "한": 1,
    "두": 2,
    "세": 3,
    "네": 4,
    "다섯": 5,
    "여섯": 6,
    "일곱": 7,
    "여덟": 8,
    "아홉": 9,
    "열": 10,
    "열한": 11,
    "열두": 12,
}
_HOUR_TOKEN = r"(?:\d{1,2}|" + "|".join(KOREAN_HOURS) + r")"
_KOREAN_PERIOD = r"오전|오후|새벽|아침|저녁|밤"
_LATIN_PERIOD = r"a\.?m\.?|p\.?m\.?"

KOREAN_CLOCK = re.compile(
    rf"(?<![\d가-힣])(?:(?P<period>{_KOREAN_PERIOD})\s*)?"
    rf"(?P<hour>{_HOUR_TOKEN})\s*시"
    rf"(?:\s*반|\s*(?P<minute>\d{{1,2}})\s*분"
    rf"(?:\s*(?P<second>\d{{1,2}})\s*초)?)?"
    r"(?!작|간|점|행)",
    re.IGNORECASE,
)
NUMERIC_COLON_CLOCK = re.compile(
    rf"(?<![\d가-힣])(?:(?P<period>{_KOREAN_PERIOD})\s*)?"
    r"(?P<hour>\d{1,2})\s*:\s*(?P<minute>\d{2})"
    r"(?:\s*:\s*(?P<second>\d{1,2}))?(?!\d)",
    re.IGNORECASE,
)
AMPM_CLOCK = re.compile(
    rf"(?<![\d가-힣])(?P<hour>\d{{1,2}})"
    r"(?:\s*:\s*(?P<minute>\d{2})(?:\s*:\s*(?P<second>\d{1,2}))?)?"
    rf"\s*(?P<period>{_LATIN_PERIOD})(?![A-Za-z])",
    re.IGNORECASE,
)
SYMBOLIC_CLOCK = re.compile(r"정오|자정")
# '2시간', '편한 시간'은 시각이 아니다. '1시간 뒤'처럼 기준이 필요한 시각은 해석하지 않고 거절한다.
TIME_HINT = re.compile(
    rf"(?:{_KOREAN_PERIOD}|정오|자정|"
    rf"(?<!\d)\d{{1,2}}\s*(?:{_LATIN_PERIOD})(?![A-Za-z])|"
    r"(?<!\d)\d{1,2}\s*:\s*\d{2}(?:\s*:\s*\d{1,2})?|"
    r"(?<!\d)\d{1,2}\s*시(?!간|작|점|행)|"
    rf"(?<![\d가-힣])(?:{'|'.join(KOREAN_HOURS)})\s*시(?!간|작|점|행|기|즌|스)|"
    rf"{_HOUR_TOKEN}\s*시간\s*(?:뒤|후|전|이내|안|내)|"
    r"\d{1,3}\s*분|\d{1,3}\s*초)",
    re.IGNORECASE,
)
_AMOUNT = r"(?:약\s*)?(?<!\d)\d{1,3}\s*(?:[~∼〜-]\s*\d{1,3}\s*)?(?:시간|분|초)"
# 소요 시간은 마감 시각이 아니다. '10분 이내로 제출'은 상대 시각이므로 지우지 않는다.
DURATION = re.compile(
    rf"소요\s*(?:시간|예정)?\s*[:：]?\s*{_AMOUNT}|"
    rf"{_AMOUNT}\s*(?:(?:정도|내외|가량|이내)\s*)?(?:소요|걸리|걸립|걸려|분량|짜리)|"
    rf"{_AMOUNT}\s*(?:정도|내외|가량|이면|만)(?!\s*(?:뒤|후|전))"
)
_CLOCK = (
    rf"(?:(?:{_KOREAN_PERIOD})\s*)?\d{{1,2}}\s*"
    r"(?::\s*\d{2}|시(?:\s*반|\s*\d{1,2}\s*분)?)"
)
_WEEKDAY = r"\(?\s*[월화수목금토일](?:요일)?\s*\)?"
# 기간의 시작 날짜와 끝 날짜 사이. 시작 쪽 요일·시각과 연결 기호 외의 말이 있으면 기간이 아니다.
PERIOD_LINK = re.compile(
    rf"[\s.*_]*(?:{_WEEKDAY})?[\s.,*_]*(?:{_CLOCK})?[\s*_]*"
    r"(?:부터\s*[~∼〜～–—-]?|[~∼〜～–—-])[\s*_']*"
)
PERIOD_END_DAY = re.compile(
    r"(?P<day>\d{1,2})(?:\s*일(?!\s*(?:간|차|동안))|(?=\s*\([월화수목금토일]\)))"
)
END_OF_DAY_MIDNIGHT = re.compile(
    r"자정\s*까지|"
    r"(?:마감|기한|마감일|제출\s*(?:기한|마감)|신청\s*(?:기한|마감)|"
    r"접수\s*(?:기한|마감)|등록\s*(?:기한|마감)|응답\s*(?:기한|마감))"
    r"[^\n.!?]{0,30}자정(?!\s*(?:부터|시작))"
)


@dataclass(frozen=True)
class ParsedTime:
    """원문에서 찾은 시각과 날짜 경계 이동 정보를 보관한다."""

    start: int
    end: int
    hour: int
    minute: int
    second: int
    day_offset: int = 0


def remove_strikethrough(text: str) -> str:
    """취소선으로 지운 옛 마감을 마감 후보에서 뺀다."""
    return STRIKETHROUGH.sub("", text)


def find_date_expressions(text: str) -> list[re.Match[str]]:
    """지원하는 날짜 표현을 겹치지 않게 찾아 원문 순서로 반환한다."""
    matches: list[re.Match[str]] = []
    for pattern in (YEAR_DATE, DATE, RELATIVE_MONTH_DATE, MONTH_END_DATE, RELATIVE):
        matches.extend(
            match for match in pattern.finditer(text) if not _is_plain_number(text, match)
        )
    if not matches:
        # 날짜 옆의 요일은 그 날짜의 설명이므로 다른 날짜 표현이 없을 때만 읽는다.
        for pattern in (DAY_ONLY, WEEKDAY_ONLY):
            matches.extend(
                match for match in pattern.finditer(text) if _is_deadline_day(text, match)
            )
    matches.sort(key=lambda match: (match.start(), -(match.end() - match.start())))

    selected: list[re.Match[str]] = []
    for match in matches:
        if any(
            match.start() < selected_match.end() and selected_match.start() < match.end()
            for selected_match in selected
        ):
            continue
        selected.append(match)
    return sorted(selected, key=lambda match: match.start())


def mentions_day(text: str) -> bool:
    """마감 날짜로 읽지 못한 것까지 포함해 날짜·일·요일이 적혀 있는지 확인한다."""
    return bool(find_date_expressions(text) or DAY_MENTION.search(text))


def _is_deadline_day(text: str, match: re.Match[str]) -> bool:
    """월 없이 쓴 '21일', '수요일'이 마감을 가리키는지 확인한다."""
    is_day = match.re is DAY_ONLY
    if is_day and (
        DAY_COUNT_BEFORE.search(text, 0, match.start()) or DAY_COUNT_AFTER.match(text, match.end())
    ):
        return False
    if DEADLINE_MARK_AFTER.match(text, match.end()):
        return True
    if not DEADLINE_MARK_BEFORE.search(text, 0, match.start()):
        return False
    return bool(
        not is_day
        or match["weekday"]
        or DAY_LABEL_BEFORE.search(text, 0, match.start())
        or DAY_TIME_AFTER.match(text, match.end())
    )


def _is_plain_number(text: str, match: re.Match[str]) -> bool:
    if match.re is not DATE:
        return False
    if QUANTITY_SUFFIX.match(text, match.end()):
        return True
    if match["separator"] not in {"-", "."}:
        return False
    return bool(
        VERSION_PREFIX.search(text, 0, match.start())
        and not DATE_MARK_AFTER.match(text, match.end())
    )


def keep_period_end(text: str) -> str:
    """'10/19 ~ 10/21'에서 시작 쪽을 지우고 끝나는 날짜만 남긴다. 줄을 넘는 기간은 다루지 않는다."""
    return "\n".join(_keep_line_period_end(line) for line in text.splitlines())


def _keep_line_period_end(line: str) -> str:
    dates = find_date_expressions(line)
    for index, start in enumerate(dates):
        link = PERIOD_LINK.match(line, start.end())
        if link is None:
            continue
        if index + 1 < len(dates) and dates[index + 1].start() == link.end():
            if _is_reversed_period(start, dates[index + 1]):
                continue
            return _keep_line_period_end(line[: start.start()] + line[link.end() :])
        # '10월 19일 ~ 21일'의 끝은 시작과 같은 달이다. 앞선 날짜면 다음 달인지 알 수 없다.
        end = PERIOD_END_DAY.match(line, link.end())
        if (
            end is not None
            and start.re in {YEAR_DATE, DATE}
            and int(end["day"]) >= int(start["day"])
        ):
            year = start.groupdict().get("year")
            end_date = f"{start['month']}/{end['day']}"
            if year:
                end_date = f"{year}-{start['month']}-{end['day']}"
            return line[: start.start()] + end_date + line[end.end() :]
    return line


def _is_reversed_period(start: re.Match[str], end: re.Match[str]) -> bool:
    """'10/23 ~ 10/21'처럼 끝이 앞서면 기간이 아니다. '12/28 ~ 1/3'은 해를 넘긴 기간이다."""
    if start.re not in {YEAR_DATE, DATE} or end.re not in {YEAR_DATE, DATE}:
        return False
    first, last = ((int(match["month"]), int(match["day"])) for match in (start, end))
    return last < first and not _is_next_year(last[0], first[0])


def has_explicit_year(text: str) -> bool:
    """날짜 표현 중 연도가 명시되어 있는지 확인한다."""
    return any(
        match.re in {YEAR_DATE, MONTH_END_DATE} and bool(match.groupdict().get("year"))
        for match in find_date_expressions(text)
    )


def deadline_days(text: str, posted_at: datetime) -> set[date]:
    """날짜 표현이 가리키는 서로 다른 날짜. '오늘(10/19)'처럼 겹쳐 쓴 표현은 하루로 센다."""
    posted_day = posted_at.astimezone(SEOUL).date()
    try:
        return {_resolve_date_match(match, posted_day) for match in find_date_expressions(text)}
    except (ValueError, OverflowError) as error:
        raise AiClientError("원문의 마감 날짜가 유효하지 않습니다.") from error


def parse_time_expressions(text: str) -> list[ParsedTime]:
    """서로 다른 시각을 찾고, 시각처럼 보이지만 해석하지 못한 표현은 거절한다."""
    # 위치를 유지하려고 소요 시간을 같은 길이의 공백으로 바꾼다.
    text = DURATION.sub(lambda match: " " * len(match[0]), text)
    candidates: list[ParsedTime] = []
    for match in KOREAN_CLOCK.finditer(text):
        candidates.append(_parsed_korean_clock(match))
    for match in NUMERIC_COLON_CLOCK.finditer(text):
        candidates.append(_parsed_numeric_clock(match))
    for match in AMPM_CLOCK.finditer(text):
        candidates.append(_parsed_numeric_clock(match))
    for match in SYMBOLIC_CLOCK.finditer(text):
        candidates.append(
            ParsedTime(
                start=match.start(),
                end=match.end(),
                hour=12 if match[0] == "정오" else 0,
                minute=0,
                second=0,
                day_offset=0 if match[0] == "정오" else 1,
            )
        )

    selected = _select_non_overlapping_times(candidates)
    for hint in TIME_HINT.finditer(text):
        if not any(
            parsed.start <= hint.start() and hint.end() <= parsed.end for parsed in selected
        ):
            raise AiClientError(
                "원문의 마감 시각을 해석할 수 없습니다. 지원 형식으로 명시해 주세요."
            )
    # '18:00(오후 6시)'처럼 같은 시각을 겹쳐 쓴 표현은 하나로 센다.
    distinct = {
        (time.hour, time.minute, time.second, time.day_offset): time for time in reversed(selected)
    }
    return sorted(distinct.values(), key=lambda time: time.start)


def time_expression_count(text: str) -> int:
    """원문에 있는 시각 수를 반환하며, 미해석 시각은 후보에서 제외할 수 있게 표시한다."""
    try:
        return len(parse_time_expressions(text))
    except AiClientError:
        return 2


def has_time_expression(text: str) -> bool:
    """지원 여부와 관계없이 원문에 시각 표현이 있는지 확인한다."""
    try:
        return bool(parse_time_expressions(text))
    except AiClientError:
        return bool(TIME_HINT.search(text))


def expected_deadline(evidence: str, posted_at: datetime) -> datetime:
    """지원하는 날짜·상대 날짜·시각 표현을 한국 시간 기준으로 계산한다."""
    evidence = keep_period_end(evidence)
    days = deadline_days(evidence, posted_at)
    if len(days) != 1:
        raise AiClientError(
            "마감 표현에서 날짜 하나를 확정할 수 없습니다. 명시적인 날짜가 필요합니다."
        )

    if "자정" in evidence and not END_OF_DAY_MIDNIGHT.search(evidence):
        # 시작 시각이나 날짜 경계가 불명확한 '자정'은 마감 시각으로 추측하지 않는다.
        raise AiClientError("자정은 날짜 경계가 모호합니다. 자정까지 또는 24:00으로 적어 주세요.")

    if re.search(r"UTC|GMT|[+-]\d{2}:\d{2}", evidence, re.IGNORECASE):
        raise AiClientError("마감 표현은 한국 시간 기준의 날짜와 시각으로 적어 주세요.")

    times = parse_time_expressions(evidence)
    if len(times) > 1:
        raise AiClientError("마감 표현에 시각이 여러 개 있습니다.")
    day = next(iter(days))
    if not times:
        hour, minute, second, day_offset = 23, 59, 0, 0
    else:
        parsed = times[0]
        hour, minute, second, day_offset = (
            parsed.hour,
            parsed.minute,
            parsed.second,
            parsed.day_offset,
        )
    try:
        result_day = day + timedelta(days=day_offset)
        return datetime(
            result_day.year,
            result_day.month,
            result_day.day,
            hour,
            minute,
            second,
            tzinfo=SEOUL,
        )
    except (ValueError, OverflowError) as error:
        raise AiClientError("마감 시각이 지원 범위를 벗어났습니다.") from error


def _resolve_date_match(match: re.Match[str], posted_day: date) -> date:
    if match.re is YEAR_DATE:
        year = int(match["year"])
        return date(year + 2000 if year < 100 else year, int(match["month"]), int(match["day"]))

    if match.re is DATE:
        month = int(match["month"])
        return date(_yearless_year(month, posted_day), month, int(match["day"]))

    if match.re is DAY_ONLY:
        day = int(match["day"])
        year, month = _shift_month(
            posted_day.year, posted_day.month, 0 if day >= posted_day.day else 1
        )
        resolved = date(year, month, day)
        if match["weekday"] and "월화수목금토일"[resolved.weekday()] != match["weekday"]:
            raise AiClientError("원문의 날짜와 요일이 서로 다릅니다.")
        return resolved

    if match.re is WEEKDAY_ONLY:
        offset = ("월화수목금토일".index(match["weekday"]) - posted_day.weekday()) % 7
        if offset == 0:
            raise AiClientError("게시일과 같은 요일이라 오늘인지 다음 주인지 확정할 수 없습니다.")
        return posted_day + timedelta(days=offset)

    if match.re is RELATIVE_MONTH_DATE:
        scope = match.group("scope")
        year, month = _shift_month(posted_day.year, posted_day.month, 1 if scope == "다음" else 0)
        return date(year, month, int(match.group("day")))

    if match.re is MONTH_END_DATE:
        text = re.sub(r"\s+", "", match[0])
        if match.groupdict().get("month"):
            month = int(match.group("month"))
            year = int(match.group("year") or _yearless_year(month, posted_day))
        elif text.startswith("다음달"):
            year, month = _shift_month(posted_day.year, posted_day.month, 1)
        else:
            year, month = posted_day.year, posted_day.month
        return date(year, month, calendar.monthrange(year, month)[1])

    phrase = re.sub(r"\s+", "", match[0])
    if phrase in RELATIVE_DAY_OFFSETS:
        return posted_day + timedelta(days=RELATIVE_DAY_OFFSETS[phrase])
    if phrase in RELATIVE_KOREAN_DAY_OFFSETS:
        return posted_day + timedelta(days=RELATIVE_KOREAN_DAY_OFFSETS[phrase])
    numeric_days = re.fullmatch(r"(\d+)일(?:뒤|후)", phrase)
    if numeric_days:
        return posted_day + timedelta(days=int(numeric_days[1]))
    korean_days = re.fullmatch(r"(.+?)(?:뒤|후)", phrase)
    if korean_days and korean_days[1] in RELATIVE_KOREAN_DAY_OFFSETS:
        return posted_day + timedelta(days=RELATIVE_KOREAN_DAY_OFFSETS[korean_days[1]])

    week_match = re.fullmatch(r"(?:(이번|다음)주|(금주|차주))([월화수목금토일])요일", phrase)
    if week_match:
        target_weekday = "월화수목금토일".index(week_match[3])
        offset = target_weekday - posted_day.weekday()
        scope = week_match[1] or week_match[2]
        if scope in {"다음", "차주"}:
            offset += 7
        return posted_day + timedelta(days=offset)
    raise AiClientError("원문의 상대 날짜를 해석할 수 없습니다.")


def _yearless_year(month: int, posted_day: date) -> int:
    """연도 없는 날짜는 게시 연도로 보되, 연말 공지의 1~2월은 다음 해로 본다(12월 공지의 1/3)."""
    return posted_day.year + _is_next_year(month, posted_day.month)


def _is_next_year(month: int, base_month: int) -> bool:
    return base_month >= 11 and month <= 2


def _shift_month(year: int, month: int, offset: int) -> tuple[int, int]:
    shifted = year * 12 + month - 1 + offset
    return shifted // 12, shifted % 12 + 1


def _parsed_korean_clock(match: re.Match[str]) -> ParsedTime:
    hour_token = match["hour"]
    hour = int(hour_token) if hour_token.isdigit() else KOREAN_HOURS[hour_token]
    minute = 30 if "반" in match[0] else int(match["minute"] or 0)
    second = int(match["second"] or 0)
    return _normalize_clock(match.start(), match.end(), hour, minute, second, match["period"])


def _parsed_numeric_clock(match: re.Match[str]) -> ParsedTime:
    return _normalize_clock(
        match.start(),
        match.end(),
        int(match["hour"]),
        int(match["minute"] or 0),
        int(match["second"] or 0),
        match["period"],
    )


def _normalize_clock(
    start: int,
    end: int,
    hour: int,
    minute: int,
    second: int,
    period: str | None,
) -> ParsedTime:
    if minute > 59 or second > 59:
        raise AiClientError("원문의 마감 시각이 유효하지 않습니다.")
    day_offset = 0
    normalized_period = period.lower().replace(".", "") if period else None
    if normalized_period:
        if not 1 <= hour <= 12:
            raise AiClientError("원문의 오전/오후 마감 시각이 유효하지 않습니다.")
        if normalized_period in {"오후", "저녁", "밤", "pm"}:
            hour = hour % 12 + 12
            if normalized_period in {"저녁", "밤"} and hour == 12:
                hour = 0
                day_offset = 1
        else:
            hour %= 12
    elif hour > 24:
        raise AiClientError("원문의 마감 시각이 유효하지 않습니다.")
    if hour == 24:
        if minute or second:
            raise AiClientError("24시는 분·초 없이 사용해야 합니다.")
        hour = 0
        day_offset = 1
    return ParsedTime(start, end, hour, minute, second, day_offset)


def _select_non_overlapping_times(candidates: list[ParsedTime]) -> list[ParsedTime]:
    selected: list[ParsedTime] = []
    for candidate in sorted(candidates, key=lambda item: (item.start, -(item.end - item.start))):
        if any(
            candidate.start < existing.end and existing.start < candidate.end
            for existing in selected
        ):
            continue
        selected.append(candidate)
    return sorted(selected, key=lambda item: item.start)
