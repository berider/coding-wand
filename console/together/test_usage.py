
from __future__ import annotations

from together.harness import PairCase
from together.pair import SRC

BOT_READS_USAGE = "def usage_now" in (SRC / "coding_wand" / "executor.py").read_text(encoding="utf-8")


class Usage(PairCase):
    PEOPLE = (("ada", "owner"), ("ben", "member"))

    def test_usage_is_asked_of_the_bot_for_the_owner_only(self) -> None:
        ada, ben = self.browser("ada"), self.browser("ben")
        status, answer = ben.json("GET", "/c/usage")
        self.assertEqual((status, answer["code"]), (403, "FORBIDDEN"))
        if not BOT_READS_USAGE:
            status, answer = ada.json("GET", "/c/usage")
            self.assertEqual((status, answer), (502, {"error": "this Bot cannot read its usage", "code": "BOT_ERROR"}),
                             self.explain("the Bot's sixth operation did not answer as a Bot without usage_now does"))
            return
        read = self.wait_for("a finished reading of the usage", lambda: (
            lambda got: got[1] if got[0] == 200 and not got[1]["pending"] else None)(ada.json("GET", "/c/usage")))
        self.assertEqual(sorted(read), ["at", "pending", "text"])
        self.assertTrue(read["text"].strip(), read)
        self.assertIsInstance(read["at"], float)
