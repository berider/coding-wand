
from __future__ import annotations

import unittest
import uuid

import test_executor as base
from test_console_link import LinkCase
from coding_wand import console_link
from coding_wand.attachments import AttachmentFetcher, is_recording
from coding_wand.backends import BACKENDS, HEARS_AUDIO, hears_audio

VOICE = "voice-20261225-133205.webm"
VOICE_OGG = "voice-20261225-133205.ogg"
HEARD = ("其中的录音（{}）是他说的话：先用读文件的工具把它打开听完，再照他说的办。"
         "回答的第一行写「我听到你说：……」；听不清的地方直说，请他再说一遍或打字，不要猜。")
NOT_HEARD = ("其中有录音（{}）：这个后端的模型听不了音频。不要假装听过，也不要去猜内容；"
             "告诉他这一家听不了语音，请他打字，或到 Antigravity 的会话里说。")
HEARD_EN = ("The recording among them ({}) is what the user says to you: first open it with your file-reading tool and "
            "listen to all of it, then do what it asks.")
NOT_HEARD_EN = "There is a recording among them ({}): this backend's model cannot hear audio."


def row(name: str, status: str = "ready") -> dict:
    return {"original_name": name, "local_path": f"/data/in/7/{name}", "status": status, "size_bytes": 5,
            "error": None if status == "ready" else "HTTP_404: gone"}


def files(*names: str) -> str:
    return "\n\n用户随消息发来的附件（已保存在本机，可直接读取）：" + "".join(
        f"\n- /data/in/7/{name}（原名 {name}，5 B）" for name in names)


class TableTests(unittest.TestCase):
    def test_antigravity_hears_the_others_do_not_nor_does_an_unknown_one(self) -> None:
        self.assertEqual([hears_audio(name) for name in BACKENDS], [False, False, True])
        self.assertLessEqual(HEARS_AUDIO, set(BACKENDS))
        for name in (None, "", "someday"):
            self.assertFalse(hears_audio(name))

    def test_what_a_recording_is(self) -> None:
        for name in ("a.wav", "a.mp3", "a.aiff", "a.aif", "a.aac", "a.ogg", "a.flac", "a.m4a", "a.opus", "录音 3.M4A",
                     VOICE, VOICE_OGG, "voice-20261225-133205.m4a"):
            self.assertTrue(is_recording(name), name)
        for name in ("a.webm", "voice-over.webm", "my-" + VOICE, "a.mp4", "voice-20261225-133205.mp4", "a.mov",
                     "a.png", "a.pdf", "mp3", "a.mp3.txt", ""):
            self.assertFalse(is_recording(name), name)


class BlockTests(unittest.TestCase):
    def test_no_recording_the_block_is_what_it_was(self) -> None:
        for backend in (None, *BACKENDS):
            self.assertEqual(AttachmentFetcher.prompt_block([], "zh", backend), "")
            self.assertEqual(AttachmentFetcher.prompt_block([row("a.png"), row("b.webm")], "zh", backend), files("a.png", "b.webm"))
            self.assertEqual(AttachmentFetcher.prompt_block([row("a.png")], "en", backend),
                             "\n\nAttachments the user sent with the message (saved on this machine, readable directly):"
                             "\n- /data/in/7/a.png (originally a.png, 5 B)")

    def test_the_paragraph_of_each_backend_in_both_languages(self) -> None:
        for backend, chinese, english in (("antigravity", HEARD, HEARD_EN), ("claude", NOT_HEARD, NOT_HEARD_EN),
                                          ("codex", NOT_HEARD, NOT_HEARD_EN), (None, NOT_HEARD, NOT_HEARD_EN)):
            with self.subTest(backend=backend):
                for name in (VOICE, VOICE_OGG):
                    self.assertEqual(AttachmentFetcher.prompt_block([row(name)], "zh", backend),
                                     files(name) + "\n\n" + chinese.format(name))
                block = AttachmentFetcher.prompt_block([row(VOICE)], "en", backend)
                self.assertEqual(block.count("\n\n"), 2)
                self.assertTrue(block.rsplit("\n\n", 1)[1].startswith(english.format(VOICE)), block)

    def test_several_recordings_beside_a_picture_and_a_document(self) -> None:
        names = ("a.png", VOICE, "b.pdf", "c.m4a")
        rows = [row(name) for name in names]
        self.assertEqual(AttachmentFetcher.prompt_block(rows, "zh", "antigravity"),
                         files(*names) + "\n\n" + HEARD.format(f"{VOICE}、c.m4a"))
        self.assertIn(HEARD_EN.format(f"{VOICE}, c.m4a"), AttachmentFetcher.prompt_block(rows, "en", "antigravity"))

    def test_a_recording_that_did_not_arrive_is_only_listed_as_failed(self) -> None:
        block = AttachmentFetcher.prompt_block([row(VOICE, "failed")], "zh", "antigravity")
        self.assertIn(f"- {VOICE}：下载失败", block)
        self.assertNotIn("录音", block)


class TurnTests(unittest.TestCase):

    setUp = base.ExecutorTests.setUp
    deliver = base.ExecutorTests.deliver
    run_until_idle = base.ExecutorTests.run_until_idle
    new_antigravity_session = base.ExecutorTests.new_antigravity_session
    wait_agy_started = base.ExecutorTests.wait_agy_started
    session = base.ExecutorTests.session

    def say(self, name: str = VOICE) -> tuple[dict, str]:
        path = f"/user_uploads/2/ab/x/{name}"
        self.uploads[path] = b"sound"
        self.deliver(f"（语音消息）\n[{name}]({path})")
        return self.session(), str(self.settings.attachments_dir / "inbound" / self.session()["id"] / str(self.message_id) / name)

    def answer(self) -> str:
        turn = self.state.list_turns(self.session()["id"])[-1]
        self.assertEqual(turn["status"], "done", dict(turn))
        return str(turn["final_text"])

    def test_what_each_cli_is_given(self) -> None:
        for backend, paragraph in (("claude", NOT_HEARD), ("codex", NOT_HEARD), ("antigravity", HEARD)):
            with self.subTest(backend=backend):
                self.deliver("/close")
                if backend == "antigravity":
                    self.new_antigravity_session()
                else:
                    self.deliver(f"/new {backend} proj")
                _session, local = self.say()
                self.run_until_idle()
                self.assertIn("（语音消息）\n\n用户随消息发来的附件（已保存在本机，可直接读取）：\n"
                              f"- {local}（原名 {VOICE}，5 B）\n\n" + paragraph.format(VOICE), self.answer())

    def test_in_an_english_session(self) -> None:
        self.new_antigravity_session()
        self.deliver("/language en")
        self.say()
        self.run_until_idle()
        self.assertIn(f"(originally {VOICE}, 5 B)\n\n" + HEARD_EN.format(VOICE), self.answer())

    def test_said_while_a_task_runs(self) -> None:
        self.new_antigravity_session()
        (queued,) = self.deliver("sleep 3")
        self.executor.run_once()
        self.wait_agy_started(queued.turn["id"])
        _session, local = self.say()
        self.assertTrue(self.executor.wait_idle(30))
        self.executor.run_once()
        given = " ".join(str(item["text"]) for item in self.state.turn_inputs_for(queued.turn["id"]))
        self.assertIn("（语音消息）", given)
        answers = "\n".join(str(turn["final_text"]) for turn in self.state.list_turns(self.session()["id"]))
        self.assertIn(f"- {local}（原名 {VOICE}，5 B）\n\n" + HEARD.format(VOICE), answers)


class SessionInfoTests(LinkCase):

    def test_only_a_session_that_hears_says_so(self) -> None:
        for topic, backend in (("报表", "codex"), ("登录页", "claude"), ("架构图", "antigravity")):
            self.bind(topic, backend, cli_id=str(uuid.uuid4()))
            info = console_link.session_info({"topic": topic}, settings=self.settings, state=self.state)
            self.assertEqual(info.get("hears_audio"), True if backend == "antigravity" else None, topic)


if __name__ == "__main__":
    unittest.main()
