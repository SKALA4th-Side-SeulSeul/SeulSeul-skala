"""공지 링크 추출·정규화를 위한 외부 호출 없는 함수."""

import re
from urllib.parse import urlsplit, urlunsplit

NOTICE_URL_HOST_LABELS = frozenset(("form", "forms", "docs"))
URL_PATTERN = re.compile(r"https?://[^\s<>|]+", re.IGNORECASE)
URL_TRAILING_PUNCTUATION = ".,;:!?)]}"


def extract_notice_urls(text: str) -> tuple[tuple[str, str], ...]:
    """원문에서 처리 대상 URL과 canonical URL 쌍을 원래 순서대로 반환한다."""
    links: list[tuple[str, str]] = []
    seen: set[str] = set()
    for match in URL_PATTERN.finditer(text):
        original_url = match.group(0).rstrip(URL_TRAILING_PUNCTUATION)
        try:
            parsed = urlsplit(original_url)
            if not parsed.hostname:
                continue
        except ValueError:
            continue
        hostname_labels = (parsed.hostname or "").lower().rstrip(".").split(".")
        if not NOTICE_URL_HOST_LABELS.intersection(hostname_labels):
            continue
        canonical_url = canonicalize_url(original_url)
        if canonical_url in seen:
            continue
        seen.add(canonical_url)
        links.append((original_url, canonical_url))
    return tuple(links)


def canonicalize_url(url: str) -> str:
    """중복 판정을 위해 scheme·host를 소문자로 만들고 query와 fragment를 제거한다."""
    parsed = urlsplit(url)
    path = parsed.path.rstrip("/") or "/"
    return urlunsplit((parsed.scheme.lower(), parsed.netloc.lower(), path, "", ""))
