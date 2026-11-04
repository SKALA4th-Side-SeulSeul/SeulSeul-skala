"""수동 공지 화면에서 공유하는 입력·취소·표시 검증."""

import argparse
from collections.abc import Callable


class InputCancelled(Exception):
    """DB 저장을 시작하기 전에 사용자가 입력을 취소했다."""


def display_value(value: str) -> str:
    # DB 원문·입력값의 터미널 제어 문자가 안내나 확인 화면을 덮어쓰지 않게 한다.
    return "".join(char if char.isprintable() else f"\\u{ord(char):04x}" for char in value)


def read_value(read: Callable[[str], str], prompt: str) -> str:
    try:
        value = read(prompt).strip()
    except (EOFError, KeyboardInterrupt):
        raise InputCancelled from None
    if value.lower() == "q":
        raise InputCancelled
    return value


def read_field(
    read: Callable[[str], str], label: str, default: str, *, maximum: int = 12_000
) -> str:
    while True:
        value = read_value(read, f"{label} [{display_value(default) or '필수 입력'}]: ") or default
        if not value or len(value) > maximum or "\x00" in value:
            print(
                f"비어 있지 않은 {maximum}자 이하의 값을 입력하세요. NUL 문자는 허용하지 않습니다."
            )
            continue
        return value


def notice_limit(value: str) -> int:
    try:
        number = int(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError("조회 개수는 1~100이어야 합니다.") from error
    if not 1 <= number <= 100:
        raise argparse.ArgumentTypeError("조회 개수는 1~100이어야 합니다.")
    return number
