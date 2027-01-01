
from __future__ import annotations

from together.harness import PairCase


class Link(PairCase):
    def attach_a_session_that_was_closed(self, backend: str) -> None:
        ada = self.browser("ada")
        old = self.conversation(ada, "ada", backend, f"原来的 {backend}")
        self.ask(ada, old, f"第一轮 {backend}")
        session = ada.get(f"/c/info?conversation={old}")["session_id"]
        self.assertTrue(session)
        listed = self.wait_for("the session in the list", lambda: next(
            (s for s in ada.get(f"/c/sessions?backend={backend}")["sessions"] if s["session_id"] == session), None))
        self.assertEqual((listed["backend"], listed["topic"], listed["conversation"]), (backend, f"原来的 {backend}", old))
        self.assertEqual(listed["cwd"], None if backend == "antigravity" else self.project("ada"))
        _, said = self.ask(ada, old, "/bot close")
        self.assertFalse(ada.get(f"/c/info?conversation={old}")["bound"], said["content"])
        free = self.wait_for("the session free in the list", lambda: next(
            (s for s in ada.get(f"/c/sessions?backend={backend}&q=")["sessions"]
             if s["session_id"] == session and s["topic"] is None), None))
        self.assertIsNone(free["conversation"])

        made = ada.post("/c/attach", {"backend": backend, "session_id": session, "title": f"接上的 {backend}"})["conversation"]
        cid = made["id"]
        self.assertEqual((made["backend"], made["cwd"]), (backend, None))
        line = ada.messages(cid)[0]
        self.assertEqual((line["kind"], line["action"], line["content"]), ("action", "attach", f"/bot attach {backend} {session}"))
        info = self.wait_for("the session bound to the new conversation", lambda: (
            lambda i: i if i["bound"] else None)(ada.get(f"/c/info?conversation={cid}")))
        self.assertEqual((info["backend"], info["session_id"]), (backend, session))
        turns = ada.get(f"/c/history?conversation={cid}")["turns"]
        self.assertEqual([t["user"] for t in turns], [f"第一轮 {backend}"])
        self.assertIn(f"完成：第一轮 {backend}", turns[0]["answer"])
        sent = ada.send(cid, f"接着聊 {backend}")
        self.bot_message(ada, cid, f"完成：接着聊 {backend}", after=sent)
        self.assertEqual(ada.get(f"/c/info?conversation={cid}")["session_id"], session)
        turns = self.wait_for("the new turn in the same record", lambda: (
            lambda t: t if len(t) == 2 else None)(ada.get(f"/c/history?conversation={cid}")["turns"]))
        self.assertEqual(turns[1]["user"], f"接着聊 {backend}")
        page = ada.get(f"/c/history?conversation={cid}&limit=1")
        self.assertEqual([t["user"] for t in page["turns"]], [f"接着聊 {backend}"])
        older = ada.get(f"/c/history?conversation={cid}&limit=1&before={page['before']}")
        self.assertEqual(([t["user"] for t in older["turns"]], older["before"]), ([f"第一轮 {backend}"], None))
        listed = next(s for s in ada.get(f"/c/sessions?backend={backend}")["sessions"] if s["session_id"] == session)
        self.assertEqual(listed["conversation"], cid)

    def test_attach_claude(self) -> None:
        self.attach_a_session_that_was_closed("claude")

    def test_attach_codex(self) -> None:
        self.attach_a_session_that_was_closed("codex")

    def test_attach_antigravity(self) -> None:
        self.attach_a_session_that_was_closed("antigravity")

    def test_the_command_list_is_each_clis_own(self) -> None:
        ada = self.browser("ada")
        lists = {}
        for backend in ("claude", "codex", "antigravity"):
            cid = self.conversation(ada, "ada", backend, f"命令表 {backend}")
            self.assertEqual(ada.get(f"/c/commands?conversation={cid}"),
                             {"commands": [], "source": "none", "empty": "not_reported"})
            self.ask(ada, cid, "先来一轮")
            lists[backend] = self.wait_for("the command list after a turn", lambda: (
                lambda c: c if c["source"] != "none" else None)(ada.get(f"/c/commands?conversation={cid}")))
            for command in lists[backend]["commands"]:
                self.assertEqual(sorted(command), ["description", "hint", "name"])
                self.assertFalse(command["name"].startswith("/"))
        self.assertEqual((lists["claude"]["source"], lists["antigravity"]["source"]), ("cli", "cli"))
        self.assertEqual([c["name"] for c in lists["claude"]["commands"]], ["code-review", "tidy", "config"])
        names = [c["name"] for c in lists["antigravity"]["commands"]]
        self.assertIn("goal", names)
        self.assertFalse({"compact", "review", "context", "model", "help", "status"} & set(names), names)
        self.assertEqual((lists["codex"]["source"], lists["codex"]["commands"]), ("table", []))
        self.assertEqual((lists["codex"]["empty"], lists["claude"]["empty"]), ("none_to_offer", None))

    def test_choices_and_a_model_for_a_new_conversation(self) -> None:
        ada = self.browser("ada")
        choices = self.wait_for("the model lists (read off the link's thread, so empty at first)", lambda: (
            lambda c: c if all(b["models"] for b in c["backends"]) else None)(ada.get("/c/choices")))
        self.assertEqual([b["id"] for b in choices["backends"]], ["claude", "codex", "antigravity"])
        self.assertEqual(choices["workspace_roots"], [str(self.pair.work / "ada")])
        model = next(b for b in choices["backends"] if b["id"] == "claude")["models"][1]["id"]
        made = ada.new(self.project("ada"), "claude", title="选了模型", model=model)
        self.bot_message(ada, made["id"], "已新建")
        lines = [(m["action"], m["content"]) for m in ada.messages(made["id"]) if m["kind"] == "action"]
        self.assertEqual(lines, [("new", f"/bot new claude {self.project('ada')}"), ("model", f"/bot model {model}")])
        info = self.wait_for("the model on the session", lambda: (
            lambda i: i if i["model"] and model in i["model"] else None)(ada.get(f"/c/info?conversation={made['id']}")))
        self.assertTrue(info["bound"])

    def test_a_rename_reaches_the_bots_session_and_the_clis_record(self) -> None:
        ada = self.browser("ada")
        cid = self.conversation(ada, "ada", "claude", "旧名字")
        self.ask(ada, cid, "先来一轮")
        session = ada.get(f"/c/info?conversation={cid}")["session_id"]
        renamed = ada.post("/c/rename", {"conversation": cid, "title": "新名字 2031"})["conversation"]
        self.assertEqual(renamed["title"], "新名字 2031")
        line = next(m for m in ada.messages(cid) if m["action"] == "rename")
        self.assertEqual(line["content"], "/bot rename 新名字 2031")
        self.wait_for("the CLI session's own title", lambda: next(
            (s for s in ada.get("/c/sessions?backend=claude")["sessions"]
             if s["session_id"] == session and s["title"] == "新名字 2031"), None))
        self.bot_message(ada, cid, "会话已改名为「新名字 2031」", after=line["id"])
        sent = ada.send(cid, "改名以后")
        self.bot_message(ada, cid, "完成：改名以后", after=sent)
        self.assertEqual(ada.get(f"/c/info?conversation={cid}")["session_id"], session)
