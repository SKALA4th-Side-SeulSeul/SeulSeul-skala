"""운영 봇 실행 경계와 로그 시간대 정책을 검증한다."""

import logging
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock

import pytest
from slack_sdk.oauth.installation_store import FileInstallationStore
from slack_sdk.oauth.state_store import FileOAuthStateStore

from seulseul.ai.client import AiClientError
from seulseul.ai.model import NoticeAnalysis
from seulseul.config import AiSettings, SlackSettings
from seulseul.logging_setup import SEOUL_TIMEZONE, SeoulFormatter, configure_logging
from seulseul.main import create_app
from seulseul.notices.repository import InMemoryNoticeRepository
from seulseul.notices.service import NoticeService

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "run_bot.sh"


def test_main_connects_manual_retries_to_admin_result_notifications(monkeypatch):
    from seulseul import main as runtime

    settings = SlackSettings("xoxb-test", "xapp-test", ("CAUTO",), ("CMANUAL",))
    repository = InMemoryNoticeRepository(10)
    analyzer = Mock()
    analyzer.analyze.side_effect = AiClientError("timeout", auto_retryable=True)
    event = {
        "type": "message",
        "channel": "CMANUAL",
        "channel_type": "channel",
        "user": "UTEST",
        "ts": "1789344000.000100",
        "text": "9월 30일까지 https://forms.gle/test",
    }
    manual = NoticeService(
        {"CMANUAL"},
        repository=repository,
        analyzer=analyzer,
        clock=lambda: datetime(2000, 1, 1, tzinfo=timezone.utc),
    )
    original = manual.record_channel_message(
        event,
        workspace_id="TTEST",
        source_permalink="https://workspace.slack.com/archives/CMANUAL/p1789344000000100",
    )[0]
    analyzer.analyze.side_effect = None
    analyzer.analyze.return_value = NoticeAnalysis(
        "설문",
        "설문을 제출해 주세요.",
        datetime(2026, 9, 30, 23, 59, tzinfo=SEOUL_TIMEZONE),
        "9월 30일까지",
    )
    for name in (
        "configure_logging",
        "load_database_settings",
        "create_database_engine",
        "create_session_factory",
        "SqlAlchemyStudentRepository",
        "SqlAlchemyChecklistRepository",
        "DailyChecklistService",
        "StudentService",
        "create_app",
        "register_checklist_handlers",
        "ChecklistScheduler",
        "SocketModeHandler",
        "OpenAICompatibleChatClient",
        "SlackWebApiClient",
    ):
        monkeypatch.setattr(runtime, name, Mock())
    monkeypatch.setattr(runtime, "load_slack_settings", lambda: settings)
    monkeypatch.setattr(
        runtime,
        "load_ai_settings",
        lambda: AiSettings(
            "ollama",
            "http://unused.test",
            "unused",
            "test-model",
            45,
        ),
    )
    monkeypatch.setattr(
        runtime, "load_notice_targets", Mock(return_value={"CAUTO": None, "CMANUAL": 1})
    )
    monkeypatch.setattr(runtime, "SqlAlchemyNoticeRepository", Mock(return_value=repository))
    monkeypatch.setattr(runtime, "NoticeAnalyzer", Mock(return_value=analyzer))
    messenger = Mock()
    messenger.workspace_id.return_value = "TTEST"
    monkeypatch.setattr(runtime, "SlackChecklistClient", Mock())
    runtime.SlackChecklistClient.from_token.return_value = messenger

    runtime.main()
    bot = runtime.create_app.call_args.args[1]
    assert bot.parse_event(event, None) is None
    bot.run_retries("TTEST")
    stored = repository.get("TTEST", original.canonical_url)
    assert stored.processing_status == "processed"
    messenger.notify_notice_result.assert_called_once_with(stored)
    runtime.create_app.return_value.action.assert_called_once_with("notice_result_close")


@pytest.mark.parametrize("oauth_value", [None, "", "oauth-credential"])
@pytest.mark.parametrize("auth_fails", [False, True])
def test_local_bot_keeps_static_auth_and_restores_oauth_environment(
    monkeypatch, tmp_path, oauth_value, auth_fails
):
    for key in ("SLACK_CLIENT_ID", "SLACK_CLIENT_SECRET"):
        if oauth_value is None:
            monkeypatch.delenv(key, raising=False)
        else:
            monkeypatch.setenv(key, oauth_value)
    # Failing implementations must not create Bolt's default stores in the user's home.
    monkeypatch.setattr(
        "slack_bolt.oauth.oauth_settings.get_or_create_default_installation_store",
        lambda *_: FileInstallationStore(base_dir=str(tmp_path / "installations")),
    )
    monkeypatch.setattr(
        "slack_bolt.oauth.oauth_settings.FileOAuthStateStore",
        lambda **_: FileOAuthStateStore(expiration_seconds=600, base_dir=str(tmp_path / "states")),
    )
    auth_test = Mock(
        return_value={"ok": True, "team_id": "TTEST", "user_id": "UBOT", "bot_id": "BBOT"},
        side_effect=RuntimeError("authentication failed") if auth_fails else None,
    )
    monkeypatch.setattr("slack_sdk.WebClient.auth_test", auth_test)
    settings = SlackSettings("xoxb-test-bot", "xapp-test-app", ("CTEST",))

    if auth_fails:
        with pytest.raises(RuntimeError, match="authentication failed"):
            create_app(settings, Mock(), Mock())
    else:
        app = create_app(settings, Mock(), Mock())
        assert app.oauth_flow is None
        assert app.installation_store is None
        assert app.client.token == settings.bot_token
    auth_test.assert_called_once_with(token=settings.bot_token)

    condition = (
        'test -z "${SLACK_CLIENT_ID+x}" && test -z "${SLACK_CLIENT_SECRET+x}"'
        if oauth_value is None
        else 'test "${SLACK_CLIENT_ID+x}" = x && test "${SLACK_CLIENT_SECRET+x}" = x '
        '&& test "$SLACK_CLIENT_ID" = "$1" && test "$SLACK_CLIENT_SECRET" = "$1"'
    )
    restored = subprocess.run(
        ["bash", "-c", condition, "check-oauth-env", oauth_value or ""], check=False
    )
    assert restored.returncode == 0


def test_local_oauth_credentials_are_excluded_from_git_and_docker():
    credential_path = "data/oauth/installations/bot-latest"
    ignored = subprocess.run(
        ["git", "check-ignore", "--no-index", credential_path],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert ignored.returncode == 0
    assert "/data/oauth/" in (ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()


def test_bot_entrypoint_disables_bolt_auto_oauth_without_affecting_other_env(monkeypatch):
    assert SCRIPT.is_file()
    monkeypatch.setenv("SLACK_CLIENT_ID", "client-id")
    monkeypatch.setenv("SLACK_CLIENT_SECRET", "client-secret")
    monkeypatch.setenv("SLACK_BOT_TOKEN", "xoxb-production")

    result = subprocess.run(
        [
            "bash",
            str(SCRIPT),
            "bash",
            "-c",
            'test -z "${SLACK_CLIENT_ID+x}" && '
            'test -z "${SLACK_CLIENT_SECRET+x}" && '
            'test "$SLACK_BOT_TOKEN" = xoxb-production',
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr


def test_production_bot_uses_the_static_token_entrypoint():
    compose = (ROOT / "compose.prod.yaml").read_text(encoding="utf-8")
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")

    assert 'entrypoint: ["/app/scripts/run_bot.sh"]' in compose
    assert 'command: ["python", "-m", "seulseul.main"]' in compose
    assert "COPY scripts/run_bot.sh ./scripts/run_bot.sh" in dockerfile


def test_production_app_containers_use_seoul_timezone_for_library_logs():
    compose = (ROOT / "compose.prod.yaml").read_text(encoding="utf-8")

    assert "TZ: Asia/Seoul" in compose


def test_seoul_formatter_converts_utc_record_time_to_korean_time():
    formatter = SeoulFormatter("%(asctime)s %(message)s")
    record = logging.LogRecord(
        name="test",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="작업 완료",
        args=(),
        exc_info=None,
    )
    record.created = datetime(2026, 9, 27, 23, 40, 7, tzinfo=timezone.utc).timestamp()
    record.msecs = 0

    assert formatter.formatTime(record) == "2026-09-28 08:40:07,000"
    assert SEOUL_TIMEZONE.key == "Asia/Seoul"


def test_configure_logging_installs_seoul_formatter():
    root_logger = logging.getLogger()
    original_handlers = root_logger.handlers[:]
    original_level = root_logger.level

    try:
        configure_logging()
        assert root_logger.handlers
        assert all(
            isinstance(handler.formatter, SeoulFormatter) for handler in root_logger.handlers
        )
    finally:
        root_logger.handlers[:] = original_handlers
        root_logger.setLevel(original_level)
