
from __future__ import annotations

from typing import Any

from . import cards
from .store import Store

_OPEN = (
    "SELECT m.conversation_id AS id, m.content FROM messages m JOIN conversations c ON c.id = m.conversation_id "
    "WHERE c.user_id = ? AND m.kind = 'ask' {one}"
    "AND NOT EXISTS (SELECT 1 FROM machines x WHERE x.id = c.machine_id AND x.removed IS NOT NULL) "
    "AND NOT EXISTS (SELECT 1 FROM messages n WHERE n.conversation_id = m.conversation_id AND n.kind = 'ask' "
    "AND n.id > m.id) "
    "AND NOT EXISTS (SELECT 1 FROM messages p WHERE p.conversation_id = m.conversation_id AND p.id > m.id "
    "AND p.sender_id = c.user_id AND p.kind = '')"
)

TURN_CARDS_MOST = 50


def open_counts(store: Store, person_id: int, conversation_id: int | None = None) -> dict[int, int]:
    if conversation_id is None:
        rows = store.all(_OPEN.format(one=""), person_id)
    else:
        rows = store.all(_OPEN.format(one="AND c.id = ? "), person_id, conversation_id)
    counts = {}
    for row in rows:
        card = cards.parse_ask(row["content"])
        if card is not None:
            counts[row["id"]] = len(card["items"])
    return counts


def changes_count(store: Store, conversation: dict[str, Any], row: dict[str, Any]) -> bool:
    if row["kind"] == "ask":
        return True
    if row["kind"] != "" or row["sender_id"] != conversation["user_id"]:
        return False
    newest = store.one(
        "SELECT (SELECT COUNT(*) FROM messages p WHERE p.conversation_id = m.conversation_id AND p.id > m.id "
        "AND p.sender_id = ? AND p.kind = '') AS said FROM messages m "
        "WHERE m.conversation_id = ? AND m.kind = 'ask' ORDER BY m.id DESC LIMIT 1",
        conversation["user_id"], conversation["id"])
    return newest is not None and newest["said"] == 1


def edit_changes_count(store: Store, before: dict[str, Any], row: dict[str, Any]) -> bool:
    if before["kind"] == row["kind"] or "ask" not in (before["kind"], row["kind"]):
        return False
    return store.one("SELECT 1 AS newer FROM messages WHERE conversation_id = ? AND kind = 'ask' AND id > ? LIMIT 1",
                     row["conversation_id"], row["id"]) is None


def _said_in_turn(store: Store, conversation_id: int, ref: str) -> dict[int, tuple[int, str]]:
    said: dict[int, tuple[int, str]] = {}
    rows = store.all("SELECT id, content FROM messages WHERE conversation_id = ? AND kind = 'progress' "
                     "AND instr(content, ?) > 0 ORDER BY id DESC LIMIT ?", conversation_id, ref, TURN_CARDS_MOST)
    for row in reversed(rows):
        card = cards.parse_progress(row["content"])
        if card["ref"] == ref:
            for entry in card["entries"]:
                said[entry["n"]] = (row["id"], entry["text"])
    return said


def card_view(store: Store, row: dict[str, Any]) -> dict[str, Any] | None:
    if row["kind"] == "progress":
        return cards.parse_progress(row["content"])
    if row["kind"] != "ask":
        return None
    card = cards.parse_ask(row["content"])
    if card is None:
        return None
    said = {}
    if card["ref"] and row["conversation_id"] is not None and any(item["entry"] for item in card["items"]):
        said = _said_in_turn(store, row["conversation_id"], card["ref"])
    for item in card["items"]:
        message, text = said.get(item["entry"], (None, ""))
        if item["background"] is None:
            item["background"] = cards.background(text) if text else None
        item["message"] = message
    return card


def card_field(store: Store, row: dict[str, Any]) -> dict[str, Any]:
    card = card_view(store, row)
    return {} if card is None else {"card": card}


def card_to_refresh(store: Store, conversation_id: int, before: str, row: dict[str, Any]) -> dict[str, Any] | None:
    ask = store.one("SELECT * FROM messages WHERE conversation_id = ? AND kind = 'ask' ORDER BY id DESC LIMIT 1",
                    conversation_id)
    if ask is None:
        return None
    card = cards.parse_ask(ask["content"])
    if card is None or not card["ref"] or card["ref"] not in row["content"]:
        return None
    wanted = {item["entry"] for item in card["items"] if item["entry"]}
    now = cards.parse_progress(row["content"])
    if not wanted or now["ref"] != card["ref"]:
        return None

    def said(parsed: dict[str, Any]) -> dict[int, str]:
        return {entry["n"]: entry["text"] for entry in parsed["entries"] if entry["n"] in wanted}

    return ask if said(now) != (said(cards.parse_progress(before)) if before else {}) else None


def follow(chat: Any, conversation: dict[str, Any] | None, before: dict[str, Any] | None, row: dict[str, Any]) -> None:
    if conversation is None:
        return
    owner = conversation["user_id"]
    if row["kind"] == "progress":
        ask = card_to_refresh(chat.store, conversation["id"], before["content"] if before else "", row)
        if ask is not None:
            view = chat.message_view(ask, owner)
            chat.hub.publish_phone(owner, "update", {key: view[key] for key in (
                "id", "conversation", "content", "edited", "kind", "uploads", "card")})
    if before is not None and edit_changes_count(chat.store, before, row):
        now = chat.store.conversation(conversation["id"])
        chat.hub.publish_phone(owner, "conversation", chat.conversation_view(now))
