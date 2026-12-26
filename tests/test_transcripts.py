"""Transcripts arrive in odd shapes. None of them may lose a tool result or a sender."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "benchmarks")]

import json
import tempfile
import unittest

from fare import GROK_4_7
from replay import Pricing, charges_by_origin, replay
from tokens import TokenCounter
from transcripts import Event, Session, infer_senders, load

COUNT = TokenCounter("estimate")
BODY = "\n".join(f"Finding {n}: module_{n} leaks a handle when the level unloads early." for n in range(12))


def message(position: int, role: str, *content: dict[str, object]) -> dict[str, object]:
    return {"position": position, "role": role, "content": list(content)}


class NativePageTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)
        self.newest = {
            "label": 'agent "Builder" (abc-1)',
            "messages": [
                message(2, "tool", {"type": "tool_result", "tool_use_id": "1", "name": "Shell", "result": "ok 42"}),
                message(3, "assistant", {"type": "text", "text": "Done."}),
            ],
        }
        self.oldest = {
            "label": 'agent "Builder" (abc-1)',
            "messages": [
                message(0, "user", {"type": "text", "text": "Build it"}),
                message(
                    1,
                    "assistant",
                    {"type": "thinking", "thinking": "private"},
                    {"type": "tool_use", "name": "Shell", "input": {"command": "make"}},
                ),
                message(2, "tool", {"type": "tool_result", "tool_use_id": "1", "name": "Shell", "result": "ok 42"}),
            ],
        }

    def check(self, session: Session) -> None:
        self.assertEqual((session.agent, session.id, session.calls), ("Builder", "abc-1", 2))
        self.assertEqual([e.kind for e in session.events], ["user", "assistant", "tool", "assistant"])
        self.assertEqual((session.events[2].tool, session.events[2].text), ("Shell", "ok 42"))
        self.assertNotIn("private", session.events[1].text)

    def test_pages_saved_newest_first_with_an_overlap(self) -> None:
        path = self.folder / "builder.jsonl"
        path.write_text("\n".join(json.dumps(page) for page in (self.newest, self.oldest)), encoding="utf-8")
        (session,) = load([path])
        self.check(session)

    def test_an_indented_json_page(self) -> None:
        merged = {**self.oldest, "messages": [*self.oldest["messages"][:2], *self.newest["messages"]]}  # type: ignore[index, misc]
        (self.folder / "page.json").write_text(json.dumps(merged, indent=2), encoding="utf-8")
        (session,) = load([self.folder])
        self.check(session)

    def test_a_structured_result_is_not_dropped(self) -> None:
        page = {"messages": [message(0, "tool", {"type": "tool_result", "name": "api", "result": {"rows": [1, 2]}})]}
        (self.folder / "p.jsonl").write_text(json.dumps(page), encoding="utf-8")
        (session,) = load([self.folder])
        self.assertIn('"rows"', session.events[0].text)

    def test_two_bots_in_one_file_stay_apart(self) -> None:
        other = {**self.oldest, "label": 'agent "Tester" (abc-2)'}
        (self.folder / "all.jsonl").write_text(f"{json.dumps(self.oldest)}\n{json.dumps(other)}", encoding="utf-8")
        self.assertEqual({s.agent for s in load([self.folder])}, {"Builder", "Tester"})


class FolderTests(unittest.TestCase):
    def test_links_out_of_the_folder_are_ignored(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            inside, outside = Path(temporary, "in"), Path(temporary, "out")
            inside.mkdir()
            outside.mkdir()
            line = '{"session": "%s", "agent": "a", "kind": "user", "text": "hello"}\n'
            (inside / "mine.jsonl").write_text(line % "mine", encoding="utf-8")
            (outside / "secret.jsonl").write_text(line % "secret", encoding="utf-8")
            (inside / "link.jsonl").symlink_to(outside / "secret.jsonl")
            (inside / "linked").symlink_to(outside, target_is_directory=True)
            (inside / "gone.jsonl").symlink_to(outside / "missing.jsonl")
            self.assertEqual([session.id for session in load([inside])], ["mine"])


class SenderTests(unittest.TestCase):
    def test_a_message_sent_through_a_tool_is_charged_to_its_author(self) -> None:
        call = f"SendMessage({json.dumps({'to': 'qa', 'message': BODY})})"
        scout = Session("1", "scout", (Event("user", "look"), Event("assistant", call)))
        qa = Session("2", "qa", (Event("user", BODY), Event("assistant", "ok"), Event("assistant", "done")))
        sessions, found = infer_senders([scout, qa])
        self.assertEqual(found, 1)
        self.assertEqual(sessions[1].events[0].origin, "bot:scout")
        charged = [who for who, _, _ in charges_by_origin(replay(sessions, Pricing(GROK_4_7, COUNT)))]
        self.assertIn("scout (messages to teammates)", charged)

    def test_text_a_person_pasted_to_two_bots_stays_theirs(self) -> None:
        both = [Session(n, n, (Event("user", BODY), Event("assistant", "ok"))) for n in ("a", "b")]
        self.assertEqual(infer_senders(both), (both, 0))

    def test_quoting_one_line_does_not_make_a_sender(self) -> None:
        first = BODY.split("\n")[0]
        a = Session("1", "a", (Event("user", "hi"), Event("assistant", first)))
        b = Session("2", "b", (Event("user", BODY), Event("assistant", "ok")))
        self.assertEqual(infer_senders([a, b])[1], 0)


class LongSessionTests(unittest.TestCase):
    def test_running_totals_match_a_plain_sum(self) -> None:
        """The fast replay keeps running totals. Recompute the bill the slow way and compare."""
        events: list[Event] = [Event("system", "rule " * 300, 0.0)]
        for n in range(120):
            events.append(Event("tool" if n % 3 else "user", f"row {n} " * (n % 17 + 1), n * 40.0, tool=f"t{n % 4}"))
            if n == 60:
                events.append(Event("system", "rule " * 200 + "new " * 100, n * 40.0))
            gap = 900.0 if n % 25 == 0 else 1.0  # sometimes long enough to lose the cache
            events.append(Event("assistant", "ok " * (n % 5 + 1), n * 40.0 + gap))
        session = Session("s", "a", tuple(sorted(events, key=lambda e: e.ts or 0.0)))
        bill = replay([session], Pricing(GROK_4_7, COUNT))

        blocks: list[int] = []
        warm, dollars, last, system = 0.0, 0.0, None, 0
        for event in session.events:
            size = COUNT(event.text)
            if event.kind == "system" and blocks:
                shared = 0
                while event.text[: shared + 1] == session.events[0].text[: shared + 1]:
                    shared += 1
                warm, blocks[system] = min(warm, COUNT(event.text[:shared])), size
                continue
            if event.kind == "assistant":
                assert event.ts is not None
                warm = 0.0 if last is not None and event.ts - last > 300 else warm
                total = sum(blocks)
                cached = min(warm, total)
                dollars += (cached * 0.5 + (total - cached) * 2.0 + size * 6.0) / 1e6
                last = event.ts
            blocks.append(size)
            if event.kind == "assistant":
                warm = sum(blocks)
        self.assertAlmostEqual(bill.dollars, dollars, places=10)
        self.assertAlmostEqual(sum(bill.by_origin.values()), dollars, places=10)


if __name__ == "__main__":
    unittest.main()
