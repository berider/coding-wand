
from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path

from together.harness import PairCase

SOUND = b"\x1aE\xdf\xa3 a made-up recording"
NAME = datetime(2031, 2, 3, 9, 5, 7).strftime("voice-%Y%m%d-%H%M%S.ogg")
AS_RECORDED = NAME.replace(".ogg", ".webm")


class Voice(PairCase):
    def say(self, backend: str, name: str = NAME, kind: str = "audio/ogg") -> tuple[dict, str]:
        ada = self.browser("ada")
        cid = self.conversation(ada, "ada", backend, f"语音 {backend} {kind[6:]}")
        upload = ada.upload(name, SOUND)
        self.assertEqual((upload["name"], upload["type"]), (name, kind))
        _, answer = self.ask(ada, cid, "（语音消息）", uploads=[upload["id"]])
        return ada.get(f"/c/info?conversation={cid}"), answer["content"]

    def test_antigravity_is_told_to_listen_to_its_copy(self) -> None:
        for name, kind in ((NAME, "audio/ogg"), (AS_RECORDED, "audio/webm")):
            with self.subTest(name=name):
                info, answer = self.say("antigravity", name, kind)
                self.assertIs(info["hears_audio"], True)
                told = re.search(rf"- (/\S+)（原名 {re.escape(name)}，", answer)
                self.assertIsNotNone(told, self.explain(f"no attachment in the prompt: {answer[:400]}"))
                self.assertEqual(Path(told.group(1)).read_bytes(), SOUND)
                self.assertIn(f"其中的录音（{name}）是他说的话：先用读文件的工具把它打开听完", answer)

    def test_claude_and_codex_are_told_that_they_cannot(self) -> None:
        for backend in ("claude", "codex"):
            with self.subTest(backend=backend):
                info, answer = self.say(backend)
                self.assertNotIn("hears_audio", info)
                self.assertIn(f"其中有录音（{NAME}）：这个后端的模型听不了音频。", answer)
