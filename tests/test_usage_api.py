from __future__ import annotations

import json
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from coding_wand import usage_api

LIVE = {
    "limits": [
        {"kind": "session", "group": "session", "percent": 40, "severity": "normal",
         "resets_at": "2026-09-12T10:00:00.100000+00:00", "scope": None, "is_active": False},
        {"kind": "weekly_all", "group": "weekly", "percent": 60, "severity": "normal",
         "resets_at": "2026-09-17T00:00:00.100000+00:00", "scope": None, "is_active": False},
        {"kind": "weekly_scoped", "group": "weekly", "percent": 100, "severity": "critical",
         "resets_at": "2026-09-17T00:00:00.200000+00:00",
         "scope": {"model": {"id": None, "display_name": "Fable"}, "surface": None}, "is_active": True},
        {"kind": "some_future_kind", "group": "weekly", "percent": 12, "resets_at": None},
    ],
    "five_hour": {"utilization": 40.0, "resets_at": "2026-09-12T10:00:00+00:00", "limit_dollars": None},
    "seven_day": {"utilization": 60.0, "resets_at": "2026-09-17T00:00:00+00:00"},
    "seven_day_opus": None, "seven_day_breakdown": None, "amber_ladder": None, "tangelo": None,
}


class ParseWindowsTests(unittest.TestCase):
    def test_limits_give_all_three_windows_including_the_model_scoped_one(self) -> None:
        windows = usage_api.parse_windows(LIVE)
        self.assertEqual(set(windows), {"five_hour", "seven_day", "seven_day_overage_included"})
        self.assertEqual(windows["five_hour"]["utilization"], 0.4)
        from datetime import datetime
        self.assertEqual(
            windows["seven_day"]["resetsAt"],
            int(datetime.fromisoformat("2026-09-17T00:00:00.100000+00:00").timestamp()),
        )
        scoped = windows["seven_day_overage_included"]
        self.assertEqual((scoped["utilization"], scoped["model"]), (1.0, "Fable"))
        self.assertNotIn("some_future_kind", windows)

    def test_paid_spend_rides_along_as_a_window_and_is_skipped_when_off(self) -> None:
        payload = dict(LIVE, spend={
            "used": {"amount_minor": 525, "currency": "USD", "exponent": 2},
            "limit": {"amount_minor": 500, "currency": "USD", "exponent": 2},
            "percent": 100, "severity": "critical", "enabled": True,
        })
        spend = usage_api.parse_windows(payload)["extra_usage"]
        self.assertEqual((spend["utilization"], spend["model"], spend["resetsAt"]), (1.0, "$5.25 / $5.00", None))
        self.assertNotIn("extra_usage", usage_api.parse_windows(dict(LIVE, spend={"percent": 0, "enabled": False})))
        self.assertNotIn("extra_usage", usage_api.parse_windows(LIVE))

    def test_top_level_blocks_are_the_fallback_when_limits_is_missing(self) -> None:
        windows = usage_api.parse_windows({k: v for k, v in LIVE.items() if k != "limits"})
        self.assertEqual(
            [(n, w["utilization"], w["model"]) for n, w in sorted(windows.items())],
            [("five_hour", 0.4, None), ("seven_day", 0.6, None)],
        )
        self.assertEqual(usage_api.parse_windows({}), {})
        self.assertEqual(usage_api.parse_windows({"limits": "nonsense"}), {})
        self.assertEqual(usage_api.parse_windows({"limits": [{"kind": "session"}]}), {})

    def test_bad_timestamps_degrade_to_no_reset_time(self) -> None:
        windows = usage_api.parse_windows(
            {"limits": [{"kind": "session", "percent": 5, "resets_at": "next tuesday"}]}
        )
        self.assertEqual(windows["five_hour"]["resetsAt"], None)


class TokenAndFetchTests(unittest.TestCase):
    def test_login_token_is_read_fresh_from_the_credentials_file(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary)
            self.assertIsNone(usage_api.login_token(home))
            (home / ".credentials.json").write_text('{"claudeAiOauth": {"accessToken": "sk-ant-oat01-x"}}')
            self.assertEqual(usage_api.login_token(home), "sk-ant-oat01-x")
            (home / ".credentials.json").write_text("not json")
            self.assertIsNone(usage_api.login_token(home))
            (home / ".credentials.json").write_text('{"claudeAiOauth": {}}')
            self.assertIsNone(usage_api.login_token(home))

    def test_fetch_sends_the_oauth_headers_and_parses_the_body(self) -> None:
        seen = {}

        def opener(request, timeout):
            seen["url"] = request.full_url
            seen["headers"] = {k.lower(): v for k, v in request.headers.items()}
            return json.dumps(LIVE).encode()

        windows = usage_api.fetch_windows("sk-ant-oat01-x", opener=opener)
        self.assertEqual(seen["url"], usage_api.USAGE_URL)
        self.assertEqual(seen["headers"]["Authorization".lower()], "Bearer sk-ant-oat01-x")
        self.assertEqual(seen["headers"]["Anthropic-beta".lower()], usage_api.OAUTH_BETA)
        self.assertIn("seven_day_overage_included", windows)

    def test_token_and_expiry_come_from_the_config_dir(self) -> None:
        import json
        import tempfile
        from pathlib import Path

        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        home = Path(temporary.name)
        self.assertIsNone(usage_api.login_token(home))
        self.assertIsNone(usage_api.token_expiry(home))
        (home / ".credentials.json").write_text(json.dumps(
            {"claudeAiOauth": {"accessToken": "sk-ant-oat01-x", "expiresAt": 1789400000000,
                               "scopes": ["user:profile"]}}), encoding="utf-8")
        self.assertEqual(usage_api.login_token(home), "sk-ant-oat01-x")
        self.assertEqual(usage_api.token_expiry(home), 1789400000.0)
        (home / ".credentials.json").write_text("not json", encoding="utf-8")
        self.assertIsNone(usage_api.login_token(home))

    def test_http_and_body_errors_propagate(self) -> None:
        def refuse(request, timeout):
            raise urllib.error.HTTPError(usage_api.USAGE_URL, 401, "Unauthorized", {}, None)

        with self.assertRaises(urllib.error.HTTPError):
            usage_api.fetch_windows("expired", opener=refuse)
        with self.assertRaises(ValueError):
            usage_api.fetch_windows("x", opener=lambda request, timeout: b"[]")


if __name__ == "__main__":
    unittest.main()
