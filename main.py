#!/usr/bin/env python3
"""
Weasley - A magic clock that tells you where your family is.

Desktop agent: polls Apple's Find My via iCloud web and publishes
raw location events to SQS. All geocoding, display updates, and
place management are handled by the cloud pipeline.
"""

import argparse
import logging
import random
import sys
import time
from datetime import datetime
from zoneinfo import ZoneInfo

from config import Config

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger("weasley")


def _is_quiet_hours(local_hour: int, start_hour: int, end_hour: int) -> bool:
    if start_hour == end_hour:
        return False
    if start_hour < end_hour:
        return start_hour <= local_hour < end_hour
    return local_hour >= start_hour or local_hour < end_hour


def resolve_poll_interval(
    config: Config, now: datetime | None = None
) -> tuple[int, str, datetime]:
    tz = ZoneInfo(config.display_timezone)
    if now is None:
        local_now = datetime.now(tz)
    elif now.tzinfo is None:
        local_now = now.replace(tzinfo=tz)
    else:
        local_now = now.astimezone(tz)

    if _is_quiet_hours(
        local_now.hour,
        config.quiet_hours_start_hour,
        config.quiet_hours_end_hour,
    ):
        return config.quiet_hours_poll_interval, "quiet hours", local_now

    return config.poll_interval, "active hours", local_now


def compute_sleep_duration(
    config: Config, now: datetime | None = None, jitter: float | None = None
) -> tuple[int, int, str, datetime]:
    base_interval, interval_label, local_now = resolve_poll_interval(config, now)
    if jitter is None:
        jitter = random.uniform(-1 / 6, 1 / 6)
    sleep_time = max(1, int(base_interval * (1 + jitter)))
    return sleep_time, base_interval, interval_label, local_now


def run_once(config: Config) -> bool:
    """Fetch locations and publish to SQS. Returns True on success."""
    from auth import WeasleyAuth
    from scraper import WeasleyScraper

    auth = WeasleyAuth(config)

    if not auth.ensure_session():
        log.error("Could not establish a valid session.")
        return False

    scraper = WeasleyScraper(config, auth)
    locations = scraper.fetch_locations()

    if locations is None:
        log.error("Failed to fetch locations.")
        return False

    log.info(f"Fetched {len(locations)} family members.")
    for member in locations:
        log.info(f"  {member['name']}: ({member.get('lat')}, {member.get('lon')})")

    from publisher import publish_locations

    publish_locations(config, locations)

    return True


def run_daemon(config: Config):
    """Poll on a schedule, aborting after repeated consecutive failures."""
    from notifier import send_pushover

    initial_interval, initial_label, local_now = resolve_poll_interval(config)
    log.info(
        "Starting Weasley daemon. Active interval=%ss; quiet-hours interval=%ss "
        "(%02d:00-%02d:00 in %s). Current interval=%ss (%s at %s).",
        config.poll_interval,
        config.quiet_hours_poll_interval,
        config.quiet_hours_start_hour,
        config.quiet_hours_end_hour,
        config.display_timezone,
        initial_interval,
        initial_label,
        local_now.strftime("%H:%M"),
    )
    consecutive_failures = 0

    while True:
        try:
            success = run_once(config)
        except Exception as e:
            log.error(f"Unexpected error: {e}", exc_info=True)
            success = False

        if success:
            consecutive_failures = 0
        else:
            consecutive_failures += 1
            log.warning(
                "Consecutive failure %d/%d",
                consecutive_failures,
                config.max_consecutive_failures,
            )

            if consecutive_failures >= config.max_consecutive_failures:
                msg = (
                    f"Weasley daemon aborting after {consecutive_failures} "
                    f"consecutive failures. Manual re-auth likely required. "
                    f"Run: python main.py auth"
                )
                log.error(msg)
                send_pushover(
                    config,
                    "Weasley: Auth Failure",
                    msg,
                    priority=1,
                )
                sys.exit(1)

        sleep_time, base_interval, interval_label, local_now = compute_sleep_duration(
            config
        )
        log.info(
            "Sleeping %ss (base %ss ± jitter, %s, local time %s)...",
            sleep_time,
            base_interval,
            interval_label,
            local_now.strftime("%H:%M"),
        )
        time.sleep(sleep_time)


def run_auth(config: Config):
    """Interactive auth setup only — establish and save a browser session."""
    from auth import WeasleyAuth

    log.info("Running interactive authentication setup...")
    auth = WeasleyAuth(config)
    if auth.interactive_login():
        log.info("Session saved. You can now run Weasley in daemon mode.")
    else:
        log.error("Authentication completed but session validation failed.")


def main():
    parser = argparse.ArgumentParser(
        description="Weasley: a magic clock showing where your family is."
    )
    parser.add_argument(
        "command",
        choices=["once", "daemon", "auth", "store-credentials"],
        help=(
            "once: fetch and publish a single update; "
            "daemon: poll continuously; "
            "auth: run interactive browser login to set up session; "
            "store-credentials: save iCloud credentials in macOS Keychain"
        ),
    )
    parser.add_argument(
        "--config",
        default="config.json",
        help="Path to config file (default: config.json)",
    )
    parser.add_argument(
        "--env",
        default=".env",
        help="Path to .env file for secrets (default: .env)",
    )
    args = parser.parse_args()

    config = Config.load(args.config, args.env)

    if args.command == "store-credentials":
        from credentials import store_credentials

        success = store_credentials()
        sys.exit(0 if success else 1)
    elif args.command == "auth":
        run_auth(config)
    elif args.command == "once":
        success = run_once(config)
        sys.exit(0 if success else 1)
    elif args.command == "daemon":
        run_daemon(config)


if __name__ == "__main__":
    main()
