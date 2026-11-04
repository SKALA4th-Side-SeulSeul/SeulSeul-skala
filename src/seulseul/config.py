"""환경변수를 읽고 검증하는 유일한 모듈.

다른 모듈은 os.environ을 직접 읽지 않고 이 모듈의 설정 객체를 사용한다(Ruff TID251).
로컬 개발에서는 프로젝트 루트의 .env를 읽으며, 이미 설정된 환경변수는 덮어쓰지 않는다.
"""

import math
import os
import re
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from dotenv import load_dotenv

# src/seulseul/config.py에서 두 단계 위가 프로젝트 루트다.
# 편집 설치(pip install -e) 환경을 전제로 한다.
PROJECT_ROOT = Path(__file__).resolve().parents[2]

REQUIRED_TOKEN_PREFIXES = {
    "SLACK_BOT_TOKEN": "xoxb-",
    "SLACK_APP_TOKEN": "xapp-",
}

AI_PROVIDERS = ("nvidia", "ollama")
DEFAULT_NVIDIA_BASE_URL = "https://integrate.api.nvidia.com/v1"
DEFAULT_OLLAMA_BASE_URL = "http://localhost:11434/v1"
# 로컬 모델은 첫 요청에 모델을 메모리에 올리는 시간이 들어 넉넉하게 잡는다.
DEFAULT_AI_TIMEOUT_SECONDS = 45.0
# Ollama는 API 키를 검사하지 않지만 OpenAI 호환 요청 형식상 값이 필요하다.
OLLAMA_PLACEHOLDER_API_KEY = "ollama"
SLACK_CHANNEL_ID_PATTERN = re.compile(r"^[CG][A-Z0-9]+$")
SLACK_OAUTH_SCOPE_PATTERN = re.compile(r"^[a-z][a-z0-9_.:-]*$")
DEFAULT_SLACK_OAUTH_INSTALL_PATH = "/slack/install"
DEFAULT_SLACK_OAUTH_REDIRECT_PATH = "/slack/oauth/callback"
DEFAULT_SLACK_OAUTH_SCOPES = (
    "channels:history",
    "commands",
    "groups:history",
    "users:read",
    "chat:write",
    "im:write",
    "im:history",
)


class ConfigError(Exception):
    """필수 환경변수가 없거나 형식이 잘못되었을 때 발생한다."""


@dataclass(frozen=True)
class SlackSettings:
    bot_token: str
    app_token: str
    # 채널 이름은 바뀔 수 있으므로 Slack 채널 ID만 사용한다.
    notice_channels: tuple[str, ...]
    # 봇 이벤트는 받지 않고 운영자 CLI로만 처리하는 채널입니다.
    manual_notice_channels: tuple[str, ...] = ()


@dataclass(frozen=True)
class SlackOAuthSettings:
    """외부 워크스페이스 설치용 OAuth 설정.

    설치 결과의 Bot Token은 이 설정에 넣지 않는다. Bolt의 installation store가
    워크스페이스별 토큰을 보관하며, Client Secret·Signing Secret은 환경변수에서만 읽는다.
    """

    client_id: str
    client_secret: str
    signing_secret: str
    redirect_uri: str
    scopes: tuple[str, ...]
    storage_dir: str
    port: int
    install_path: str = DEFAULT_SLACK_OAUTH_INSTALL_PATH
    redirect_uri_path: str = DEFAULT_SLACK_OAUTH_REDIRECT_PATH


@dataclass(frozen=True)
class AiSettings:
    provider: str
    base_url: str
    # 비밀값이므로 로그나 오류 메시지에 출력하지 않는다.
    api_key: str
    model: str
    timeout_seconds: float


@dataclass(frozen=True)
class DatabaseSettings:
    url: str


@contextmanager
def without_slack_oauth_environment() -> Iterator[None]:
    """단일 봇 시작 시 Bolt의 OAuth 자동 감지만 막고 원래 환경을 복원한다.

    Bolt는 빈 OAuth 변수도 설정으로 인식해 정적 Bot Token을 무시한다.
    OAuth HTTP 서버는 별도 프로세스이며 이 컨텍스트를 사용하지 않는다.
    """
    saved = {key: os.environ.pop(key, None) for key in ("SLACK_CLIENT_ID", "SLACK_CLIENT_SECRET")}
    try:
        yield
    finally:
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def load_notice_targets(
    notice_channels: tuple[str, ...],
    environ: Mapping[str, str] | None = None,
    *,
    manual_notice_channels: tuple[str, ...] = (),
) -> dict[str, int | None]:
    """공지 채널별 광주 전체(None) 또는 반 번호를 명시적으로 읽는다."""
    environ = _resolve_environ(environ)
    configured_channels = (*notice_channels, *manual_notice_channels)
    raw = _read(environ, "SLACK_NOTICE_TARGETS")
    targets: dict[str, int | None] = {}
    for entry in raw.split(","):
        channel, separator, target = entry.strip().partition("=")
        channel, target = channel.strip(), target.strip()
        if (
            not separator
            or channel in targets
            or channel not in configured_channels
            or target not in {"all", "1", "2", "3", "4"}
        ):
            raise ConfigError(
                "SLACK_NOTICE_TARGETS에 각 공지 채널을 채널ID=all 또는 채널ID=1~4로 "
                "쉼표로 구분해 입력하세요. 중복·미등록 채널은 허용하지 않습니다."
            )
        targets[channel] = None if target == "all" else int(target)
    if set(targets) != set(configured_channels):
        raise ConfigError("SLACK_NOTICE_TARGETS에 자동·수동 공지 채널의 모든 채널이 필요합니다.")
    return targets


def load_slack_settings(environ: Mapping[str, str] | None = None) -> SlackSettings:
    """Slack 연결 설정을 읽는다.

    environ을 넘기면 .env와 실제 환경변수를 읽지 않는다(테스트용).
    """
    environ = _resolve_environ(environ)
    _raise_if_missing(environ, [*REQUIRED_TOKEN_PREFIXES, "SLACK_NOTICE_CHANNELS"])

    # 토큰 값은 오류 메시지에 넣지 않는다. 로그에 비밀값이 남는 것을 막기 위함이다.
    for key, prefix in REQUIRED_TOKEN_PREFIXES.items():
        if not _read(environ, key).startswith(prefix):
            raise ConfigError(
                f"{key}는 '{prefix}'로 시작해야 합니다. "
                "Bot 토큰과 앱 수준 토큰이 바뀌지 않았는지 확인하세요."
            )

    notice_channels = tuple(
        channel.strip()
        for channel in _read(environ, "SLACK_NOTICE_CHANNELS").split(",")
        if channel.strip()
    )
    invalid_channels = [
        channel
        for channel in notice_channels
        if SLACK_CHANNEL_ID_PATTERN.fullmatch(channel) is None
    ]
    if invalid_channels:
        raise ConfigError(
            "SLACK_NOTICE_CHANNELS에는 채널 이름이 아니라 C 또는 G로 시작하는 "
            "Slack 채널 ID를 입력하세요."
        )

    manual_notice_channels = tuple(
        channel.strip()
        for channel in _read(environ, "SLACK_MANUAL_NOTICE_CHANNELS").split(",")
        if channel.strip()
    )
    invalid_manual_channels = [
        channel
        for channel in manual_notice_channels
        if SLACK_CHANNEL_ID_PATTERN.fullmatch(channel) is None
    ]
    if invalid_manual_channels:
        raise ConfigError(
            "SLACK_MANUAL_NOTICE_CHANNELS에는 C 또는 G로 시작하는 Slack 채널 ID만 허용합니다."
        )
    if set(notice_channels) & set(manual_notice_channels):
        raise ConfigError("SLACK_MANUAL_NOTICE_CHANNELS는 자동 공지 채널과 중복될 수 없습니다.")

    return SlackSettings(
        bot_token=_read(environ, "SLACK_BOT_TOKEN"),
        app_token=_read(environ, "SLACK_APP_TOKEN"),
        notice_channels=notice_channels,
        manual_notice_channels=manual_notice_channels,
    )


def load_oauth_settings(environ: Mapping[str, str] | None = None) -> SlackOAuthSettings:
    """외부 워크스페이스 Slack OAuth 설정을 읽고 공개 URL을 검증한다."""
    environ = _resolve_environ(environ)
    _raise_if_missing(
        environ,
        [
            "SLACK_CLIENT_ID",
            "SLACK_CLIENT_SECRET",
            "SLACK_SIGNING_SECRET",
            "SLACK_REDIRECT_URI",
        ],
    )

    redirect_uri = _read(environ, "SLACK_REDIRECT_URI")
    parsed_redirect_uri = urlsplit(redirect_uri)
    if (
        parsed_redirect_uri.scheme != "https"
        or not parsed_redirect_uri.netloc
        or parsed_redirect_uri.query
        or parsed_redirect_uri.fragment
        or parsed_redirect_uri.path != DEFAULT_SLACK_OAUTH_REDIRECT_PATH
    ):
        raise ConfigError(
            "SLACK_REDIRECT_URI는 쿼리·fragment가 없는 HTTPS 공개 URL이어야 하며 "
            f"'{DEFAULT_SLACK_OAUTH_REDIRECT_PATH}' 경로를 사용해야 합니다."
        )

    raw_scopes = _read(environ, "SLACK_OAUTH_SCOPES")
    scopes = tuple(
        scope.strip()
        for scope in (raw_scopes.split(",") if raw_scopes else DEFAULT_SLACK_OAUTH_SCOPES)
        if scope.strip()
    )
    if (
        not scopes
        or len(set(scopes)) != len(scopes)
        or any(SLACK_OAUTH_SCOPE_PATTERN.fullmatch(scope) is None for scope in scopes)
    ):
        raise ConfigError(
            "SLACK_OAUTH_SCOPES에는 중복 없는 Slack scope를 쉼표로 구분해 입력하세요."
        )

    raw_storage_dir = _read(environ, "SLACK_OAUTH_STORAGE_DIR")
    storage_dir = raw_storage_dir or str(PROJECT_ROOT / "data" / "oauth")
    port = _read_port(environ)
    return SlackOAuthSettings(
        client_id=_read(environ, "SLACK_CLIENT_ID"),
        client_secret=_read(environ, "SLACK_CLIENT_SECRET"),
        signing_secret=_read(environ, "SLACK_SIGNING_SECRET"),
        redirect_uri=redirect_uri,
        scopes=scopes,
        storage_dir=storage_dir,
        port=port,
    )


def load_ai_settings(environ: Mapping[str, str] | None = None) -> AiSettings | None:
    """AI 요약 설정을 읽는다. AI_PROVIDER가 비어 있으면 None을 반환한다.

    environ을 넘기면 .env와 실제 환경변수를 읽지 않는다(테스트용).
    """
    environ = _resolve_environ(environ)
    provider = _read(environ, "AI_PROVIDER").lower()
    if provider in ("", "none"):
        return None
    if provider not in AI_PROVIDERS:
        raise ConfigError(
            f"AI_PROVIDER는 {', '.join(AI_PROVIDERS)} 중 하나이거나 비워 둬야 합니다."
        )

    timeout_seconds = _read_timeout_seconds(environ)

    if provider == "nvidia":
        _raise_if_missing(environ, ["NVIDIA_API_KEY", "NVIDIA_MODEL"])
        return AiSettings(
            provider=provider,
            base_url=_read_base_url(environ, "NVIDIA_BASE_URL", DEFAULT_NVIDIA_BASE_URL),
            api_key=_read(environ, "NVIDIA_API_KEY"),
            model=_read(environ, "NVIDIA_MODEL"),
            timeout_seconds=timeout_seconds,
        )

    _raise_if_missing(environ, ["OLLAMA_MODEL"])
    return AiSettings(
        provider=provider,
        base_url=_read_base_url(environ, "OLLAMA_BASE_URL", DEFAULT_OLLAMA_BASE_URL),
        api_key=OLLAMA_PLACEHOLDER_API_KEY,
        model=_read(environ, "OLLAMA_MODEL"),
        timeout_seconds=timeout_seconds,
    )


def load_database_settings(environ: Mapping[str, str] | None = None) -> DatabaseSettings:
    """PostgreSQL 연결 URL을 읽고 Psycopg 3 형식인지 검증한다."""
    environ = _resolve_environ(environ)
    _raise_if_missing(environ, ["DATABASE_URL"])
    url = _read(environ, "DATABASE_URL")
    if not url.startswith("postgresql+psycopg://"):
        raise ConfigError("DATABASE_URL은 postgresql+psycopg:// 형식이어야 합니다.")
    return DatabaseSettings(url=url)


def _resolve_environ(environ: Mapping[str, str] | None) -> Mapping[str, str]:
    if environ is not None:
        return environ
    load_dotenv(PROJECT_ROOT / ".env")
    return os.environ


def _read(environ: Mapping[str, str], key: str) -> str:
    return (environ.get(key) or "").strip()


def _raise_if_missing(environ: Mapping[str, str], keys: list[str]) -> None:
    missing_keys = [key for key in keys if not _read(environ, key)]
    if missing_keys:
        raise ConfigError(
            f"필수 환경변수가 비어 있습니다: {', '.join(missing_keys)}. "
            ".env.example을 참고해 .env에 값을 채우세요."
        )


def _read_base_url(environ: Mapping[str, str], key: str, default: str) -> str:
    return (_read(environ, key) or default).rstrip("/")


def _read_timeout_seconds(environ: Mapping[str, str]) -> float:
    raw_value = _read(environ, "AI_TIMEOUT_SECONDS")
    if not raw_value:
        return DEFAULT_AI_TIMEOUT_SECONDS
    try:
        timeout_seconds = float(raw_value)
    except ValueError:
        timeout_seconds = math.nan
    if not math.isfinite(timeout_seconds) or timeout_seconds <= 0:
        raise ConfigError("AI_TIMEOUT_SECONDS는 0보다 큰 숫자여야 합니다.")
    return timeout_seconds


def _read_port(environ: Mapping[str, str]) -> int:
    raw_port = _read(environ, "SLACK_OAUTH_PORT") or "8080"
    try:
        port = int(raw_port)
    except ValueError:
        port = 0
    if not 1 <= port <= 65535:
        raise ConfigError("SLACK_OAUTH_PORT는 1~65535 정수여야 합니다.")
    return port
