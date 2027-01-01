import unittest

from coding_wand.keepalive import streak_text


class StreakTextTests(unittest.TestCase):
    def test_span_runs_from_first_tick_to_last_tick_not_to_now(self) -> None:
        text = streak_text(15, 2.33, "2026-09-22T12:30:00+00:00", "2026-09-23T01:02:00+00:00")
        self.assertEqual(text, "这次已连续保温 15 次（约 12.5 小时），花了 $2.33。")
        self.assertEqual(streak_text(1, 0.004, "2026-09-23T01:00:00+00:00", "2026-09-23T01:00:05+00:00"),
                         "这次已连续保温 1 次（约 1 分钟），花了 $0.0040。")
        self.assertEqual(streak_text(3, 0.5, None, None, past=True), "上一段连续保温 3 次，花了 $0.50。")

    def test_the_stretch_says_what_it_wrote_and_what_it_cannot_count(self) -> None:
        self.assertEqual(streak_text(3, 0.5, None, None, written=1214, unknown=0),
                         "这次已连续保温 3 次，花了 $0.50，累计新写 1,214 token。")
        self.assertEqual(streak_text(3, 0.5, None, None, written=0, unknown=0),
                         "这次已连续保温 3 次，花了 $0.50，累计新写 0 token。")
        self.assertEqual(streak_text(3, 0.5, None, None, written=190, unknown=2),
                         "这次已连续保温 3 次，花了 $0.50，累计新写 190 token（2 次没有记录）。")
        self.assertEqual(streak_text(3, 0.5, None, None, written=0, unknown=3), "这次已连续保温 3 次，花了 $0.50。")

from coding_wand import keepalive
from coding_wand.claude_runner import cache_usage


class ScheduleTests(unittest.TestCase):
    def test_the_tick_lands_inside_the_ttl_with_the_margin_to_spare(self) -> None:
        for backend in ("claude", "codex", "antigravity"):
            ttl, margin = keepalive.window(backend)
            with self.subTest(backend=backend):
                self.assertEqual(keepalive.tick_due_at(backend, 1000.0), 1000.0 + ttl - margin)
                self.assertLess(keepalive.tick_due_at(backend, 1000.0), 1000.0 + ttl)

    def test_each_backend_keeps_its_own_cache_lifetime(self) -> None:
        self.assertEqual(keepalive.window("claude")[0], 3600.0)
        self.assertEqual(keepalive.window("codex")[0], 1800.0)
        self.assertEqual(keepalive.window("antigravity")[0], 600.0)
        self.assertEqual(keepalive.window("something-new"), keepalive.DEFAULT_WINDOW)
        self.assertTrue(keepalive.due("codex", 0.0, 1500.0))
        self.assertFalse(keepalive.due("claude", 0.0, 1500.0))

    def test_the_anchor_is_pulled_back_from_the_end_of_a_turn(self) -> None:
        slack = keepalive.ANCHOR_SLACK_SECONDS
        self.assertEqual(keepalive.anchor(1000.0, 1060.0), 1000.0)
        self.assertEqual(keepalive.anchor(0.0, 10_000.0), 10_000.0 - slack)
        self.assertEqual(keepalive.anchor(None, 500.0), 500.0)
        self.assertEqual(keepalive.anchor(500.0, None), 500.0)
        self.assertIsNone(keepalive.anchor(None, None))

    def test_the_window_opens_at_the_margin_and_shuts_at_the_ttl(self) -> None:
        ttl, margin = keepalive.window("claude")
        for idle, expected in (
            (0.0, False),
            (ttl - margin - 1, False),
            (ttl - margin, True),
            (ttl - 1, True),
            (ttl, False),
            (ttl * 10, False),
        ):
            with self.subTest(idle=idle):
                self.assertIs(keepalive.due("claude", 1000.0, 1000.0 + idle), expected)

    def test_the_optional_budget_runs_from_the_user_not_from_our_ticks(self) -> None:
        self.assertEqual(keepalive.expires_at(0.0, 2.0), 7200.0)

    def test_hours_are_clamped_to_something_worth_doing(self) -> None:
        self.assertEqual(keepalive.clamp_hours(0.01), 0.5)
        self.assertEqual(keepalive.clamp_hours(9999), keepalive.MAX_HOURS)
        self.assertEqual(keepalive.clamp_hours(3), 3)

    def test_warming_wins_per_return_not_per_day(self) -> None:
        warm = 19 * 0.1
        cold = 4 * 1.9
        self.assertLess(warm, cold)


class MissTests(unittest.TestCase):
    def test_a_low_hit_ratio_is_soft_and_the_tier_is_hard(self) -> None:
        reason, hard = keepalive.miss(read=300_000, written=250_000, ttl="1h", total=560_000)
        self.assertIn("命中率", reason)
        self.assertFalse(hard)
        self.assertTrue(keepalive.miss(read=84_000, written=400, ttl="5m")[1])
        self.assertTrue(keepalive.miss(read=None, written=None, ttl=None)[1])
        self.assertIsNone(keepalive.miss(read=84_000, written=400, ttl="1h"))
        self.assertEqual(keepalive.MAX_MISSES, 2)

    def test_resuming_needs_usage_but_not_a_hit(self) -> None:
        self.assertTrue(keepalive.resumable(read=0, written=84_000, ttl="1h"))
        self.assertTrue(keepalive.resumable(read=12_000, written=None, ttl=None))
        self.assertFalse(keepalive.resumable(read=None, written=None, ttl=None))
        self.assertFalse(keepalive.resumable(read=0, written=84_000, ttl="5m"))

    def test_an_antigravity_tick_has_no_tier_and_is_judged_by_its_hit_ratio_alone(self) -> None:
        self.assertIsNone(keepalive.miss(read=800, written=None, ttl=None, total=1000))
        reason, hard = keepalive.miss(read=700, written=None, ttl=None, total=1000)
        self.assertFalse(hard)
        self.assertIn("命中率只有 70%", reason)
        self.assertTrue(keepalive.resumable(read=800, written=None, ttl=None))


def stop_reason(**usage):
    verdict = keepalive.miss(**usage)
    return verdict[0] if verdict else None


class StopReasonTests(unittest.TestCase):
    def test_a_hit_keeps_it_running(self) -> None:
        self.assertIsNone(stop_reason(read=84_000, written=400, ttl="1h"))

    def test_a_half_rewritten_prefix_stops_it_too(self) -> None:
        reason = stop_reason(read=300_000, written=250_000, ttl="1h", total=560_000)
        assert reason is not None
        self.assertIn("命中率只有 54%", reason)
        self.assertIsNone(
            stop_reason(read=550_135, written=1_189, ttl="1h", total=551_326)
        )

    def test_a_miss_stops_it(self) -> None:
        reason = stop_reason(read=0, written=84_000, ttl="1h")
        assert reason is not None
        self.assertIn("没命中", reason)

    def test_the_five_minute_tier_stops_it(self) -> None:
        reason = stop_reason(read=84_000, written=400, ttl="5m")
        assert reason is not None
        self.assertIn("5 分钟", reason)

    def test_not_being_able_to_measure_stops_it_too(self) -> None:
        self.assertIsNotNone(stop_reason(read=None, written=None, ttl=None))


class CacheUsageTests(unittest.TestCase):

    def event(self, usage: dict) -> dict:
        return {"type": "assistant", "message": {"role": "assistant", "usage": usage}}

    def test_the_bucket_names_the_tier(self) -> None:
        self.assertEqual(
            cache_usage(self.event({
                "input_tokens": 2, "cache_creation_input_tokens": 27152,
                "cache_read_input_tokens": 14094,
                "cache_creation": {
                    "ephemeral_5m_input_tokens": 0, "ephemeral_1h_input_tokens": 27152,
                },
            })),
            (14094, 27152, 14094 + 27152 + 2, "1h"),
        )

    def test_a_five_minute_write_is_reported_as_such(self) -> None:
        self.assertEqual(
            cache_usage(self.event({
                "cache_creation_input_tokens": 500, "cache_read_input_tokens": 90,
                "cache_creation": {
                    "ephemeral_5m_input_tokens": 500, "ephemeral_1h_input_tokens": 0,
                },
            })),
            (90, 500, 590, "5m"),
        )

    def test_a_write_of_nothing_names_no_tier(self) -> None:
        self.assertEqual(
            cache_usage(self.event({
                "cache_creation_input_tokens": 0, "cache_read_input_tokens": 9,
                "cache_creation": {
                    "ephemeral_5m_input_tokens": 0, "ephemeral_1h_input_tokens": 0,
                },
            })),
            (9, 0, 9, None),
        )

    def test_events_that_say_nothing_are_ignored(self) -> None:
        self.assertIsNone(cache_usage({"type": "result", "usage": {"cache_read_input_tokens": 1}}))
        self.assertIsNone(cache_usage(self.event({"input_tokens": 5})))
        self.assertIsNone(cache_usage({"type": "assistant", "message": None}))


if __name__ == "__main__":
    unittest.main()


class SettingsFingerprintTests(unittest.TestCase):
    def test_only_settings_that_change_the_request_count(self) -> None:
        import json, tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as root:
            home, project = Path(root) / ".claude", Path(root) / "proj"
            (project / ".claude").mkdir(parents=True)
            home.mkdir()
            user = home / "settings.json"
            user.write_text(json.dumps({"theme": "dark", "cleanupPeriodDays": 3650,
                                        "permissions": {"allow": ["Bash(sed:*)"], "deny": ["Bash(rm:*)"]}}))
            gone = Path(root) / "no-managed.json"
            before = keepalive.settings_fingerprint(project, home, permission_mode="auto", managed=gone)
            self.assertEqual(list(before), ["bot:permission-mode"])
            user.write_text(json.dumps({"theme": "light", "permissions": {"allow": [], "deny": ["Bash(git push:*)"]}}))
            self.assertEqual(keepalive.settings_fingerprint(project, home, permission_mode="auto", managed=gone), before)
            user.write_text(json.dumps({"alwaysThinkingEnabled": False, "permissions": {"deny": ["WebFetch"]}}))
            (project / ".claude" / "settings.local.json").write_text(json.dumps({"outputStyle": "Concise"}))
            (project / ".mcp.json").write_text(json.dumps({"mcpServers": {"x": {"command": "x", "env": {"TOKEN": "s3cret"}}}}))
            after = keepalive.settings_fingerprint(project, home, permission_mode="auto", managed=gone)
            self.assertEqual(
                keepalive.changed_settings(before, after),
                [".mcp.json", "alwaysThinkingEnabled", "outputStyle", "permissions.deny"],
            )
            self.assertNotIn("s3cret", json.dumps(after))
            self.assertEqual(keepalive.changed_settings(after, after), [])
            (Path(root) / ".claude.json").write_text('{"mcpServers": {"x"')
            self.assertIsNone(keepalive.settings_fingerprint(project, home, permission_mode="auto", managed=gone))
