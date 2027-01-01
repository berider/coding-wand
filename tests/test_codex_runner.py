import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

from coding_wand import codex_runner as cr
from coding_wand.claude_runner import spawn_kwargs
from coding_wand.codex_runner import cache_usage, BUSY_THREAD_HINT, added_files, friendly_error, CodexRunner

from fakes import alive, fake_bin, gone_within


class FriendlyErrorTests(unittest.TestCase):
    def test_strips_ansi_and_explains_busy_thread(self) -> None:
        raw = (
            "RpcError: thread/resume: thread 01a0 already has an active writer\n"
            "\x1b[2m2026-09-07T04:03:45Z\x1b[0m \x1b[31mERROR\x1b[0m thread-store conflict"
        )
        text = friendly_error(raw)
        assert text is not None
        self.assertTrue(text.startswith(BUSY_THREAD_HINT))
        self.assertNotIn("\x1b", text)
        self.assertIn("2026-09-07T04:03:45Z ERROR thread-store conflict", text)

    def test_passthrough_for_other_errors_and_none(self) -> None:
        self.assertIsNone(friendly_error(None))
        self.assertEqual(friendly_error("模拟失败：配额用尽"), "模拟失败：配额用尽")


class TurnErrorTests(unittest.TestCase):
    def test_the_reason_comes_first_and_whole_however_long_the_stderr(self) -> None:
        from coding_wand.claude_runner import TOTAL_LIMIT, joined_error, timeout_reason
        reason = timeout_reason(TimeoutError(TOTAL_LIMIT), 3 * 3600)
        self.assertTrue(reason.startswith("这一轮跑满了单轮 3 小时的上限"), reason)
        self.assertIn("发一句「继续」", reason)
        self.assertIn("不是因为没有输出被判卡住", reason)
        self.assertTrue(timeout_reason(TimeoutError("no output from Codex for 600 seconds"), 3600)
                        .startswith("Codex 已经 10 分钟没有任何输出，Bot 判它卡住"))
        self.assertEqual(timeout_reason(TimeoutError("something else"), 3600), "something else")
        log = "\x1b[2m2026-10-25T04:17:15Z\x1b[0m ERROR codex_core::util: Orphan …\n\n" * 2000
        text = joined_error([reason, None, "turn error"], log)
        assert text is not None
        head, _, rest = text.partition("\n\n")
        self.assertEqual(head, reason + "\nturn error")
        self.assertNotIn("\n\n", rest)
        self.assertNotIn("\x1b", rest)
        self.assertTrue(rest.startswith("2026-10-25T04:17:15Z ERROR"), rest[:40])
        self.assertLessEqual(len(text), 8000)
        self.assertEqual(len(joined_error(["x" * 9000], "tail") or ""), 8000)
        self.assertEqual(joined_error([None, ""], ""), None)
        self.assertEqual(joined_error([], "only\n\nstderr"), "only\nstderr")


class AddedFilesTests(unittest.TestCase):
    def item(self, item: dict, method: str = "item/completed", **more: str) -> list[str]:
        return added_files({"method": method, "params": {"item": item}}, "/work", **more)

    def test_files_only_changed_are_asked_for_by_themselves(self) -> None:
        change = {"type": "fileChange", "changes": [
            {"kind": {"type": "add"}, "path": "a.txt"}, {"kind": {"type": "update"}, "path": "b.txt"},
            {"kind": "update", "path": "/else/c.txt"}, {"kind": "delete", "path": "d.txt"}]}
        self.assertEqual(self.item(change, kind_wanted="update"), ["/work/b.txt", "/else/c.txt"])
        self.assertEqual(self.item(change), ["/work/a.txt"])
        self.assertEqual(self.item({"type": "imageGeneration", "savedPath": "/x.png"}, kind_wanted="update"), [])

    def test_new_files_and_finished_generated_images_count(self) -> None:
        self.assertEqual(
            self.item({"type": "fileChange", "changes": [
                {"kind": {"type": "add"}, "path": "out/a.txt"},
                {"kind": "update", "path": "out/b.txt"},
            ]}),
            ["/work/out/a.txt"],
        )
        saved = "/home/u/.codex/generated_images/t1/image.png"
        self.assertEqual(
            self.item({"type": "imageGeneration", "status": "completed", "failure": None, "savedPath": saved}),
            [saved],
        )
        self.assertEqual(self.item({"type": "imageGeneration", "status": "inProgress", "savedPath": saved}), [])
        self.assertEqual(
            self.item({"type": "imageGeneration", "status": "completed", "failure": "safety", "savedPath": saved}), []
        )
        self.assertEqual(self.item({"type": "imageGeneration", "savedPath": saved}, "item/started"), [])


class AsyncMessageTests(unittest.TestCase):
    def test_a_question_is_read_and_ordinary_answers_are_not(self) -> None:
        from coding_wand.codex_runner import async_message, agent_text
        item = {"type": "agentMessage", "id": "call_T", "phase": "final_answer", "delivery": "async",
                "text": "你要的是哪一种？\n- 方案 A\n- 方案 B",
                "questions": [{"title": "你要的是哪一种？", "options": ["方案 A", "方案 B"]}]}
        event = {"method": "item/completed", "params": {"item": item}}
        self.assertEqual(async_message(event)[1], (("你要的是哪一种？", ("方案 A", "方案 B")),))
        self.assertIsNone(async_message({"method": "item/started", "params": {"item": item}}))
        plain = {**item, "delivery": None, "questions": None}
        self.assertIsNone(async_message({"method": "item/completed", "params": {"item": plain}}))
        self.assertIsNotNone(agent_text({"method": "item/completed", "params": {"item": plain}}))
        bare = {**item, "questions": [{"title": "说一下？", "options": None}]}
        self.assertEqual(async_message({"method": "item/completed", "params": {"item": bare}})[1], (("说一下？", ()),))


class RateLimitFlagsTests(unittest.TestCase):
    def test_a_full_window_with_null_reached_type_is_still_limited(self) -> None:
        from coding_wand.codex_runner import account_status, is_rate_limited
        payload = {"ordinaryUsageAllowed": False, "rateLimits": {
            "planType": "pro", "rateLimitReachedType": None,
            "primary": {"usedPercent": 100, "windowDurationMins": 10080, "resetsAt": 1790550000},
            "individualLimit": {"limit": "1000", "used": "600.00", "remainingPercent": 40, "resetsAt": 1790820000},
            "credits": {"hasCredits": True, "unlimited": False, "balance": None}}}
        self.assertTrue(is_rate_limited(payload))
        status = account_status(payload)
        self.assertIs(status["ordinary_usage_allowed"], False)
        self.assertEqual((status["monthly_used"], status["monthly_limit"], status["monthly_remaining_percent"]), (600.0, 1000.0, 40.0))
        payload["ordinaryUsageAllowed"] = True
        payload["rateLimits"]["primary"]["usedPercent"] = 40
        self.assertFalse(is_rate_limited(payload))
        self.assertIsNone(account_status({"rateLimits": {}}).get("monthly_limit"))


class CacheUsageTests(unittest.TestCase):

    def notification(self, last: dict) -> dict:
        return {"method": "thread/tokenUsage/updated",
                "params": {"threadId": "t1", "tokenUsage": {"last": last}}}

    def test_a_full_notification_yields_the_cached_input(self) -> None:
        self.assertEqual(
            cache_usage(self.notification({
                "totalTokens": 706473, "inputTokens": 705195,
                "cachedInputTokens": 686720, "cacheWriteInputTokens": 0,
            })),
            (686720, None, 705195),
        )

    def test_a_zero_write_is_reported_as_unknown_not_as_zero(self) -> None:
        self.assertIsNone(cache_usage(self.notification(
            {"cachedInputTokens": 5, "cacheWriteInputTokens": 0}
        ))[1])
        self.assertEqual(cache_usage(self.notification(
            {"cachedInputTokens": 5, "cacheWriteInputTokens": 900}
        ))[1], 900)

    def test_other_events_and_missing_fields_say_nothing(self) -> None:
        self.assertIsNone(cache_usage({"method": "turn/completed", "params": {}}))
        self.assertIsNone(cache_usage(self.notification({"totalTokens": 10})))
        self.assertIsNone(cache_usage({"method": "thread/tokenUsage/updated", "params": {}}))


class CodexRunnerTurnTests(unittest.TestCase):

    def setUp(self) -> None:
        self.addCleanup(setattr, cr, "STOP_GRACE_SECONDS", cr.STOP_GRACE_SECONDS)
        cr.STOP_GRACE_SECONDS = 1.0
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        self.cwd = root / "proj"
        self.cwd.mkdir()
        codex_home = root / "codex"
        codex_home.mkdir()
        self.runner = CodexRunner(
            codex_bin=fake_bin("fake_codex.py"), codex_home=codex_home, logs_dir=root / "logs",
            idle_timeout=30.0, total_timeout=60.0,
            base_env={"HOME": str(root), "PATH": os.environ.get("PATH", "/usr/bin:/bin")},
        )
        original = self.runner.build_env
        self.runner.build_env = lambda: {**original(), "FAKE_CODEX_HOME": str(codex_home),
                                         "PYTHONPATH": os.pathsep.join(sys.path)}

    def run_turn(self, prompt: str):
        return self.runner.run_turn(turn_id="turn-1", cwd=str(self.cwd), prompt=prompt, cli_session_id=None)

    def test_other_clis_agents_started_from_the_shell_reach_the_status(self) -> None:
        from coding_wand.claude_runner import TurnCallbacks

        statuses: list = []
        result = self.runner.run_turn(
            turn_id="turn-1", cwd=str(self.cwd), cli_session_id=None,
            prompt="SHELLRUN[claude -p 'x' | tee out.log] SHELLRUN[echo codex exec] SHELLRUN[declined:agy -p y]",
            callbacks=TurnCallbacks(on_status=statuses.append))
        self.assertEqual(result.status, "done", result.error)
        seen = [status.shell_agents for status in statuses if status.shell_agents is not None]
        self.assertEqual((seen[0].counts, seen[0].running), ((("claude", 1),), 1), seen)
        self.assertTrue(any(summary.counts == (("antigravity", 1), ("claude", 1)) for summary in seen), seen)
        last = statuses[-1].shell_agents
        self.assertEqual((last.counts, last.running), ((("claude", 1),), 0))

    def test_a_turn_at_persistent_has_no_idle_limit_and_every_other_level_has(self) -> None:
        self.runner.idle_timeout = 1.0

        def turn(effort: str | None, prompt: str = "sleep 3", session: str | None = None):
            return self.runner.run_turn(turn_id="turn-1", cwd=str(self.cwd), prompt=prompt, cli_session_id=session,
                                        effort=effort)

        for effort in ("high", "xhigh", None):
            result = turn(effort)
            self.assertEqual(result.status, "failed", (effort, result.error))
            self.assertIn("没有任何输出", result.error or "", effort)
        began = time.monotonic()
        result = turn("persistent")
        self.assertEqual((result.status, result.error), ("done", None))
        self.assertGreater(time.monotonic() - began, 2.5, "it was silent for longer than the idle limit")
        self.runner.total_timeout = 1.5
        late = turn("persistent", prompt="sleep 30")
        self.assertEqual(late.status, "failed")
        self.assertIn("上限", late.error or "")
        self.assertNotIn("没有任何输出", late.error or "")
        self.runner.total_timeout = 60.0
        holder: list = []
        thread = threading.Thread(target=lambda: holder.append(turn("persistent", prompt="sleep 40")), daemon=True)
        thread.start()
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline and not self.runner.turn_started("turn-1"):
            time.sleep(0.05)
        self.assertTrue(self.runner.turn_started("turn-1"))
        time.sleep(1.5)
        with self.runner._lock:
            server = self.runner._servers["turn-1"]
        with self.assertLogs("coding_wand.claude_runner", "WARNING"):
            os.kill(server.process.pid, 9)
            thread.join(15)
        self.assertFalse(thread.is_alive(), "the turn did not notice that its process was gone")
        self.assertEqual(holder[0].status, "failed", holder[0].error)

    def test_an_accepted_interrupt_that_does_not_end_the_turn_is_followed_by_a_kill(self) -> None:
        holder: list = []
        thread = threading.Thread(target=lambda: holder.append(self.run_turn("stuck 20")), daemon=True)
        thread.start()
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline and not self.runner.turn_started("turn-1"):
            time.sleep(0.05)
        self.assertTrue(self.runner.turn_started("turn-1"))
        self.assertTrue(self.runner.stop("turn-1"))
        thread.join(cr.STOP_GRACE_SECONDS + 8)
        self.assertFalse(thread.is_alive(), "the turn outlived its stop")
        self.assertEqual(holder[0].status, "interrupted", holder[0].error)

    def test_an_app_server_that_exits_at_once_says_how_it_ended_and_what_to_check(self) -> None:
        original = self.runner.build_env
        for code, shown in (("3", "3"), ("-9", "-9 (SIGKILL)")):
            with self.subTest(code=code):
                self.runner.build_env = lambda code=code: {**original(), "FAKE_EXIT_AT_ONCE": code}
                with self.assertLogs("coding_wand.claude_runner", "WARNING"):
                    result = self.run_turn("hello")
                self.assertEqual(result.status, "failed")
                self.assertTrue((result.error or "").startswith(
                    f"Codex 没有给出结果就退出了（退出码 {shown}）。请在终端里运行 `{self.runner.codex_bin} --version`"), result.error)
                reason, _, detail = (result.error or "").partition("\n\n")
                self.assertNotIn("\n", reason)
                self.assertIn("app-server exited", detail)
        self.runner.build_env = original
        self.assertNotIn("退出码", self.run_turn("endstatus=failed").error or "")

    def test_an_app_server_killed_in_the_middle_of_a_turn_is_not_told_to_check_its_program(self) -> None:
        holder: list = []
        thread = threading.Thread(target=lambda: holder.append(self.run_turn("sleep 20")), daemon=True)
        thread.start()
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline and not self.runner.turn_started("turn-1"):
            time.sleep(0.05)
        self.assertTrue(self.runner.turn_started("turn-1"))
        with self.runner._lock:
            server = self.runner._servers["turn-1"]
        with self.assertLogs("coding_wand.claude_runner", "WARNING"):
            os.kill(server.process.pid, 9)
            thread.join(20)
        self.assertFalse(thread.is_alive())
        self.assertEqual(holder[0].status, "failed")
        self.assertTrue((holder[0].error or "").startswith("Codex 没有给出结果就退出了（退出码 -9 (SIGKILL)）。\n\n"), holder[0].error)
        self.assertNotIn("--version", holder[0].error or "")

    def test_a_mid_turn_compaction_is_counted_once_and_only_on_our_thread(self) -> None:
        result = self.run_turn("midcompact please")
        self.assertEqual((result.status, result.auto_compactions), ("done", 1), result.error)
        self.assertEqual(self.run_turn("hello").auto_compactions, 0)

    def test_a_turn_that_ends_failed_without_a_reason_is_not_done(self) -> None:
        result = self.run_turn("endstatus=failed")
        self.assertEqual(result.status, "failed")
        self.assertIn("failed", result.error or "")
        unknown = self.run_turn("endstatus=paused")
        self.assertEqual(unknown.status, "failed")
        self.assertIn("paused", unknown.error or "")
        self.assertEqual(self.run_turn("endstatus=completed").status, "done")
        self.assertEqual(self.run_turn("endstatus=none").status, "done")

    def test_a_request_on_a_closed_stdin_is_an_rpc_error_that_stop_and_follow_ups_handle(self) -> None:
        server = cr._AppServer([sys.executable, "-c", "import time; time.sleep(30)"], cwd=str(self.cwd), env=dict(os.environ))
        self.addCleanup(lambda: server.process.poll() is None and server.process.kill())
        server.process.stdin.close()
        with self.assertRaises(cr.RpcError):
            server.request("turn/steer", {}, timeout=1)
        self.assertEqual(server._pending, {})
        self.runner._servers["turn-1"] = server
        self.runner._turns["turn-1"] = ("thread-1", "turn-x")
        self.assertFalse(self.runner.send_input("turn-1", "补充"))
        self.assertTrue(self.runner.stop("turn-1"))

    def test_before_the_turn_has_an_id_nothing_goes_out_with_an_empty_one(self) -> None:
        process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], **spawn_kwargs())
        self.addCleanup(lambda: process.poll() is None and process.kill())
        sent: list[str] = []
        self.runner._servers["turn-1"] = SimpleNamespace(
            process=process, request=lambda method, params, timeout=30.0: sent.append(method) or {})
        self.runner._turns["turn-1"] = ("thread-1", "")
        self.assertFalse(self.runner.turn_started("turn-1"))
        self.assertFalse(self.runner.send_input("turn-1", "补充"))
        self.assertTrue(self.runner.stop("turn-1"))
        self.assertEqual(sent, [])
        self.assertIsNotNone(process.poll(), "a turn with nothing to interrupt by is ended at once")

    def test_a_message_after_stop_is_not_steered_into_the_stopping_turn(self) -> None:
        holder: list = []
        thread = threading.Thread(target=lambda: holder.append(self.run_turn("stuck 3")), daemon=True)
        thread.start()
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline and not self.runner.turn_started("turn-1"):
            time.sleep(0.05)
        self.assertTrue(self.runner.stop("turn-1"))
        self.assertFalse(self.runner.send_input("turn-1", "再加一条"))
        thread.join(cr.STOP_GRACE_SECONDS + 8)
        self.assertEqual(holder[0].status, "interrupted", holder[0].error)
        self.assertNotIn("再加一条", holder[0].final_text or "")

    def test_what_was_said_before_the_bots_reminder_is_shown_and_not_dropped(self) -> None:
        said: list[str] = []
        holder: list = []
        thread = threading.Thread(target=lambda: holder.append(self.runner.run_turn(
            turn_id="turn-1", cwd=str(self.cwd), prompt="steersaid sleep 2", cli_session_id=None,
            callbacks=cr.TurnCallbacks(on_progress=said.append))), daemon=True)
        thread.start()
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline and not self.runner.turn_started("turn-1"):
            time.sleep(0.05)
        self.assertTrue(self.runner.send_input("turn-1", "提醒", nudge=True))
        thread.join(20)
        self.assertEqual(holder[0].status, "done", holder[0].error)
        self.assertEqual(said, ["先说一句。"])
        self.assertTrue(holder[0].final_text.startswith("完成：steersaid"), holder[0].final_text)

    def test_steers_sent_together_keep_the_numbers_codex_took_them_in(self) -> None:
        holder: list = []
        thread = threading.Thread(target=lambda: holder.append(self.run_turn("sleep 3")), daemon=True)
        thread.start()
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline and not self.runner.turn_started("turn-1"):
            time.sleep(0.05)
        server = self.runner._servers["turn-1"]
        request, order, inside = server.request, [], threading.Event()

        def slow(method, params, timeout=30.0):
            if method == "turn/steer":
                text = params["input"][0]["text"]
                order.append(("in", text))
                if text == "第一条":
                    inside.set()
                    time.sleep(0.4)
                result = request(method, params, timeout=timeout)
                order.append(("out", text))
                return result
            return request(method, params, timeout=timeout)

        server.request = slow
        read: list[str] = []
        first = threading.Thread(target=lambda: self.runner.send_input("turn-1", "第一条", on_read=lambda: read.append("第一条")))
        first.start()
        self.assertTrue(inside.wait(5))
        self.assertTrue(self.runner.send_input("turn-1", "第二条", on_read=lambda: read.append("第二条")))
        first.join(5)
        thread.join(20)
        self.assertEqual(order, [("in", "第一条"), ("out", "第一条"), ("in", "第二条"), ("out", "第二条")])
        self.assertEqual(read, ["第一条", "第二条"])
        self.assertEqual(holder[0].status, "done", holder[0].error)
        self.assertEqual(self.runner._steer_locks, {})

    def test_a_steer_in_one_topic_does_not_wait_for_another_topics(self) -> None:
        holders: dict[str, list] = {"turn-1": [], "turn-2": []}
        threads = [threading.Thread(target=lambda t=turn_id: holders[t].append(self.runner.run_turn(
            turn_id=t, cwd=str(self.cwd), prompt="sleep 3", cli_session_id=None)), daemon=True) for turn_id in holders]
        for thread in threads:
            thread.start()
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline and not all(self.runner.turn_started(t) for t in holders):
            time.sleep(0.05)
        server = self.runner._servers["turn-1"]
        request, inside, release = server.request, threading.Event(), threading.Event()

        def stuck(method, params, timeout=30.0):
            if method == "turn/steer":
                inside.set()
                release.wait(5)
            return request(method, params, timeout=timeout)

        server.request = stuck
        first = threading.Thread(target=lambda: self.runner.send_input("turn-1", "第一条"))
        first.start()
        self.assertTrue(inside.wait(5))
        started = time.monotonic()
        self.assertTrue(self.runner.send_input("turn-2", "另一个话题"))
        self.assertLess(time.monotonic() - started, 2.0)
        release.set()
        first.join(5)
        for thread in threads:
            thread.join(20)
        for turn_id, holder in holders.items():
            self.assertEqual(holder[0].status, "done", (turn_id, holder[0].error))

    def test_a_stopped_turn_is_interrupted_whatever_status_it_ends_with(self) -> None:
        for status in ("failed", "cancelled"):
            holder: list = []
            thread = threading.Thread(target=lambda: holder.append(self.run_turn(f"sleep 10 stopstatus={status}")), daemon=True)
            thread.start()
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline and not self.runner.turn_started("turn-1"):
                time.sleep(0.05)
            self.assertTrue(self.runner.stop("turn-1"))
            thread.join(cr.STOP_GRACE_SECONDS + 8)
            self.assertEqual(holder[0].status, "interrupted", holder[0].error)
            self.assertNotIn(status, holder[0].error or "")

    @unittest.skipUnless(Path("/proc/self/stat").exists(), "process groups and /proc")
    def test_what_the_cli_leaves_in_its_process_group_does_not_outlive_the_turn(self) -> None:
        pids = self.cwd.parent / "leftover.pids"
        wrapped = self.runner.build_env
        self.runner.build_env = lambda: {**wrapped(), "FAKE_LEFTOVER": str(pids)}
        result = self.run_turn("你好")
        leftovers = [int(pid) for pid in pids.read_text().split()]
        for pid in leftovers:
            self.addCleanup(lambda pid=pid: alive(pid) and os.kill(pid, 9))
        self.assertEqual(result.status, "done", result.error)
        self.assertTrue(leftovers)
        for pid in leftovers:
            self.assertTrue(gone_within(pid, 3), "a process the CLI left in its group outlived the turn")

    @unittest.skipIf(os.name == "nt", "a process of another session holding the pipes (POSIX)")
    def test_a_process_of_another_session_holding_the_pipes_does_not_hold_the_turn(self) -> None:
        baseline = self.run_turn("你好")
        pids = self.cwd.parent / "holder.pids"
        wrapped = self.runner.build_env
        self.runner.build_env = lambda: {**wrapped(), "FAKE_PIPE_HOLDER": str(pids)}
        holder: list = []
        started = time.monotonic()
        thread = threading.Thread(target=lambda: holder.append(self.run_turn("你好")), daemon=True)
        thread.start()
        thread.join(15)
        seconds = time.monotonic() - started
        leftovers = [int(pid) for pid in pids.read_text().split()] if pids.exists() else []
        for pid in leftovers:
            self.addCleanup(lambda pid=pid: alive(pid) and os.kill(pid, 9))
        self.assertTrue(holder, f"the turn had not returned after {seconds:.1f} s")
        self.assertLess(seconds, 8, "the turn waited for the process holding its pipes")
        result = holder[0]
        self.assertEqual((result.status, result.final_text, result.error),
                         (baseline.status, baseline.final_text, baseline.error))
        self.assertEqual(len(leftovers), 1)
        self.assertTrue(alive(leftovers[0]), "a process of another session was killed; only the CLI's group may be")


class CodexQuestionTests(unittest.TestCase):

    setUp = CodexRunnerTurnTests.setUp
    run_turn = CodexRunnerTurnTests.run_turn

    def test_every_question_gets_the_sentence_in_the_sessions_language(self) -> None:
        import json
        from coding_wand import i18n
        from coding_wand.claude_runner import PLAIN_QUESTION
        result = self.run_turn("userinput2")
        self.assertEqual(result.status, "done", result.error)
        expected = {"answers": {"colour": {"answers": [PLAIN_QUESTION["zh"]]}, "size": {"answers": [PLAIN_QUESTION["zh"]]}}}
        self.assertIn("[answers " + json.dumps(expected, ensure_ascii=False, sort_keys=True) + "]", result.final_text)
        self.assertIn("❓", PLAIN_QUESTION["zh"])
        with i18n.use("en"):
            result = self.run_turn("userinput")
        self.assertIn('"colour": {"answers": [' + json.dumps(PLAIN_QUESTION["en"], ensure_ascii=False) + "]}", result.final_text)

    def test_a_secret_gets_the_secret_sentence_and_another_threads_question_is_refused(self) -> None:
        import json
        from coding_wand.claude_runner import SECRET_QUESTION
        result = self.run_turn("userinputsecret")
        self.assertIn('"colour": {"answers": [' + json.dumps(SECRET_QUESTION["zh"], ensure_ascii=False) + "]}", result.final_text)
        result = self.run_turn("userinputother")
        self.assertEqual(result.status, "done", result.error)
        self.assertIn('[answers {"answers": {}}]', result.final_text)


if __name__ == "__main__":
    unittest.main()
