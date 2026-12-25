"""Tests for daemon failure tracking and abort behavior."""

from datetime import datetime
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pytest

from config import Config
from main import compute_sleep_duration, resolve_poll_interval, run_daemon


@pytest.fixture
def config():
    cfg = Config()
    cfg.poll_interval = 1
    cfg.quiet_hours_poll_interval = 10
    cfg.quiet_hours_start_hour = 23
    cfg.quiet_hours_end_hour = 7
    cfg.display_timezone = "America/New_York"
    cfg.max_consecutive_failures = 3
    cfg.pushover_user_key = "test-user"
    cfg.pushover_app_token = "test-token"
    return cfg


class TestRunDaemon:
    def test_resolve_poll_interval_uses_active_hours(self, config):
        now = datetime(2026, 5, 5, 14, 0, tzinfo=ZoneInfo(config.display_timezone))

        interval, label, local_now = resolve_poll_interval(config, now)

        assert interval == config.poll_interval
        assert label == "active hours"
        assert local_now.hour == 14

    def test_resolve_poll_interval_uses_quiet_hours(self, config):
        now = datetime(2026, 5, 5, 2, 0, tzinfo=ZoneInfo(config.display_timezone))

        interval, label, local_now = resolve_poll_interval(config, now)

        assert interval == config.quiet_hours_poll_interval
        assert label == "quiet hours"
        assert local_now.hour == 2

    def test_compute_sleep_duration_uses_active_interval(self, config):
        now = datetime(2026, 5, 5, 14, 0, tzinfo=ZoneInfo(config.display_timezone))

        sleep_time, base_interval, label, _ = compute_sleep_duration(
            config, now=now, jitter=0
        )

        assert sleep_time == config.poll_interval
        assert base_interval == config.poll_interval
        assert label == "active hours"

    def test_compute_sleep_duration_uses_quiet_hours_interval(self, config):
        now = datetime(2026, 5, 5, 2, 0, tzinfo=ZoneInfo(config.display_timezone))

        sleep_time, base_interval, label, _ = compute_sleep_duration(
            config, now=now, jitter=0
        )

        assert sleep_time == config.quiet_hours_poll_interval
        assert base_interval == config.quiet_hours_poll_interval
        assert label == "quiet hours"

    @patch("main.time.sleep", side_effect=InterruptedError)
    @patch("main.run_once", return_value=True)
    def test_success_resets_counter(self, mock_run_once, mock_sleep, config):
        """Successful run should not trigger abort."""
        with pytest.raises(InterruptedError):
            run_daemon(config)

        mock_run_once.assert_called_once()

    @patch("main.time.sleep")
    @patch("main.run_once")
    @patch("notifier.send_pushover", return_value=True)
    def test_aborts_after_max_failures(
        self, mock_pushover, mock_run_once, mock_sleep, config
    ):
        """Daemon should exit after max_consecutive_failures."""
        mock_run_once.return_value = False

        with pytest.raises(SystemExit) as exc_info:
            run_daemon(config)

        assert exc_info.value.code == 1
        assert mock_run_once.call_count == 3
        mock_pushover.assert_called_once()
        assert "Auth Failure" in mock_pushover.call_args[0][1]

    @patch("main.time.sleep")
    @patch("main.run_once")
    @patch("notifier.send_pushover", return_value=True)
    def test_success_resets_failure_count(
        self, mock_pushover, mock_run_once, mock_sleep, config
    ):
        """A success in the middle resets the consecutive failure counter."""
        # Fail twice, succeed, fail twice, succeed, then KeyboardInterrupt
        call_count = 0
        results = [False, False, True, False, False, True]

        def side_effect_run_once(_config):
            nonlocal call_count
            idx = call_count
            call_count += 1
            if idx < len(results):
                return results[idx]
            raise KeyboardInterrupt

        mock_run_once.side_effect = side_effect_run_once

        with pytest.raises(KeyboardInterrupt):
            run_daemon(config)

        # Should never have hit the abort threshold
        mock_pushover.assert_not_called()

    @patch("main.time.sleep")
    @patch("main.run_once", side_effect=RuntimeError("boom"))
    @patch("notifier.send_pushover", return_value=True)
    def test_exceptions_count_as_failures(
        self, mock_pushover, mock_run_once, mock_sleep, config
    ):
        """Unhandled exceptions in run_once should count as failures."""
        with pytest.raises(SystemExit) as exc_info:
            run_daemon(config)

        assert exc_info.value.code == 1
        assert mock_run_once.call_count == 3
        mock_pushover.assert_called_once()
