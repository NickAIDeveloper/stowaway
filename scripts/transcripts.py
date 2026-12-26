"""Read what a team said, from whatever format its platform keeps.

Three formats are accepted, and they can be mixed in one folder.

One event per line, for exports you write yourself:

    {"session": "s1", "agent": "builder", "kind": "tool", "tool": "shell", "text": "...",
     "ts": "2026-01-05T09:00:00Z"}

``kind`` is system, user, assistant, tool, or relay. A relay is a message from a teammate and
carries ``sender``. ``routine`` marks a scheduled run.

Pages from Grok Bot's ReadTranscript, saved as they came, in any order:

    {"label": "agent \"Builder\" (id)", "messages": [{"role": "...", "position": 4, ...}]}

Chat-style {"role", "content"} lines, and Markdown logs with role headings: "## User",
"## Assistant", "## Tool: shell". A Markdown file with no assistant heading is taken for a document.

Files that name the same session and agent are pages of one session and are joined.

Each assistant message is one model call. Hidden reasoning is skipped, because a transcript does
not say whether the platform sent it again. A platform's own transcript also leaves out the
system prompt and tool definitions, so price those with ``surface_audit``.
"""

from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Final, Literal

Kind = Literal["system", "user", "assistant", "tool", "relay"]
_KINDS: Final = {"system", "user", "assistant", "tool", "relay"}


@dataclass(frozen=True, slots=True)
class Event:
    kind: Kind
    text: str
    ts: float | None = None
    tool: str = ""
    sender: str = ""
    # Set when the platform logged billed usage for this call. Used to check the replay.
    billed_input: int | None = None
    billed_cached: int | None = None

    @property
    def origin(self) -> str:
        if self.kind == "relay":
            return f"bot:{self.sender or 'unknown'}"
        return f"tool:{self.tool or 'unnamed'}" if self.kind == "tool" else self.kind


@dataclass(frozen=True, slots=True)
class Session:
    id: str
    agent: str
    events: tuple[Event, ...]
    routine: str = ""

    @property
    def start(self) -> float:
        return next((e.ts for e in self.events if e.ts is not None), float("inf"))

    @property
    def calls(self) -> int:
        return sum(e.kind == "assistant" for e in self.events)

    def with_texts(self, texts: dict[int, str]) -> Session:
        """A copy with some event texts replaced."""
        if not texts:
            return self
        return replace(
            self, events=tuple(replace(e, text=texts[i]) if i in texts else e for i, e in enumerate(self.events))
        )


# --- loading ----------------------------------------------------------------------------------


class TranscriptError(ValueError):
    """A transcript could not be read. The message names the file and line."""


def _timestamp(value: object) -> float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return value / 1000 if value > 1e11 else float(value)  # milliseconds are common
    if isinstance(value, str) and value:
        try:
            moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
        return (moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)).timestamp()
    return None


def _flatten(content: object) -> Iterable[tuple[str | None, str, str]]:
    """Yield (kind override, tool name, text) from plain or block-structured content."""
    if isinstance(content, str):
        yield None, "", content
    elif isinstance(content, dict):
        yield from _flatten([content])
    elif isinstance(content, list):
        for block in content:
            if isinstance(block, str):
                yield None, "", block
            elif isinstance(block, dict):
                kind = block.get("type")
                if kind == "tool_result":
                    # Chat APIs call the body "content". Grok Bot's ReadTranscript calls it "result".
                    body = block.get("content", block.get("result"))
                    parts = [text for _, _, text in _flatten(body)]
                    if not parts and body is not None:
                        parts = [json.dumps(body, ensure_ascii=False)]
                    yield "tool", str(block.get("name") or ""), "\n".join(parts)
                elif kind == "tool_use":
                    arguments = json.dumps(block.get("input", {}), ensure_ascii=False)
                    yield None, "", f"{block.get('name', 'tool')}({arguments})"
                elif isinstance(block.get("text"), str):
                    yield None, "", block["text"]


_ALIASES: Final = {
    "human": "user",
    "developer": "system",
    "tool_result": "tool",
    "function": "tool",
    "ai": "assistant",
}


def _events_from(record: dict[str, object], unread: Counter[str]) -> list[Event]:
    """The events in one record. A record that cannot be read is counted in unread, by kind."""
    nested = record.get("message")
    message: dict[str, Any] = nested if isinstance(nested, dict) else record
    named = str(record.get("kind") or message.get("role") or record.get("type") or "")
    kind = _ALIASES.get(named, named)
    content = record.get("text", message.get("content"))
    if kind not in _KINDS:
        unread[named[:40] or "no kind"] += 1
        return []
    if content is None:
        unread[f"{kind} without text"] += 1
        return []
    usage = message.get("usage") or record.get("usage") or {}
    ts = _timestamp(record.get("ts") or record.get("timestamp"))
    events: list[Event] = []
    for override, tool, text in _flatten(content):
        this = override or kind
        # Several blocks in one assistant message are one model call, so join them.
        if this == "assistant" and events and events[-1].kind == "assistant":
            events[-1] = replace(events[-1], text=events[-1].text + "\n" + text)
            continue
        events.append(
            Event(
                kind=this,  # type: ignore[arg-type]
                text=text,
                ts=ts,
                tool=tool or str(record.get("tool") or record.get("name") or ""),
                sender=str(record.get("sender") or record.get("from") or ""),
            )
        )
    if events and events[-1].kind == "assistant" and isinstance(usage, dict):
        details = usage.get("input_tokens_details") or usage.get("prompt_tokens_details") or {}
        billed = usage.get("input_tokens", usage.get("prompt_tokens"))
        cached = details.get("cached_tokens") if isinstance(details, dict) else None
        if isinstance(billed, int):
            events[-1] = replace(
                events[-1], billed_input=billed, billed_cached=cached if isinstance(cached, int) else None
            )
    return events


# The role stands alone or is set off from its label, so "## System requirements" and "## User guide"
# are headings in a document. A tool or a relay may be followed by one bare name.
_ROLE_HEADING: Final = re.compile(
    r"^#{1,4}[ \t]+(?:(system|user|assistant|tool|relay)[ \t]*(?:[:(\[|-][ \t]*(.*))?"
    r"|(tool|relay)[ \t]+([\w./-]+)[ \t]*)$",
    re.MULTILINE | re.IGNORECASE,
)


def _load_markdown(path: Path) -> list[Event]:
    parts = _ROLE_HEADING.split(path.read_text(encoding="utf-8-sig", errors="replace").replace("\r\n", "\n"))
    events = []
    for role, tag, named, name, body in zip(*(parts[start::5] for start in range(1, 6)), strict=True):
        kind, label = (role or named).lower(), (tag or name or "").strip()
        events.append(
            Event(
                kind=kind,
                text=body.strip(),
                tool=label if kind == "tool" else "",
                sender=label if kind == "relay" else "",
            )
        )
    # Without a word from a bot this is a document that happens to use a role's name.
    return events if any(event.kind == "assistant" for event in events) else []


_LABEL: Final = re.compile(r'agent "(?P<name>[^"]+)" \((?P<id>[^)]+)\)')


def _unpack(record: dict[str, Any]) -> Iterator[dict[str, Any]]:
    """Turn one saved ReadTranscript page into its messages. Other records pass through."""
    messages = record.get("messages")
    if not isinstance(messages, list):
        yield record
        return
    label = _LABEL.search(str(record.get("label", "")))
    # Labels the exporter added win over ones we can only read out of a sentence.
    defaults = {"agent": label["name"], "session": label["id"]} if label else {}
    defaults |= {key: record[key] for key in ("agent", "session", "routine") if record.get(key)}
    for message in messages:
        if isinstance(message, dict):
            yield {**defaults, **message}


def _records(file: Path) -> Iterator[dict[str, Any]]:
    if file.suffix == ".json":
        # A single page, saved with or without indentation.
        chunks: Iterable[tuple[int, str]] = [(1, file.read_text(encoding="utf-8-sig", errors="replace"))]
    else:
        chunks = enumerate(file.read_text(encoding="utf-8-sig", errors="replace").split("\n"), 1)
    for number, chunk in chunks:
        if not chunk.strip():
            continue
        try:
            record = json.loads(chunk)
        except json.JSONDecodeError as error:
            raise TranscriptError(f"{file}:{number}: not JSON ({error.msg})") from error
        if not isinstance(record, dict):
            raise TranscriptError(f"{file}:{number}: expected an object")
        yield from _unpack(record)


def _in_order(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Sort by position where every record has one, and drop messages that two pages share.

    ReadTranscript pages backwards from the newest message, so saved pages arrive out of order
    and can overlap at the seams.
    """
    if not all(isinstance(record.get("position"), int) for record in records):
        return records
    return [record for _, record in sorted({record["position"]: record for record in records}.items())]


def _join(pages: list[list[dict[str, Any]]]) -> list[dict[str, Any]]:
    """Put the pages of one session together, in order and without what they share."""
    if len(pages) == 1:
        return _in_order(pages[0])
    records = [record for page in pages for record in page]
    if all(isinstance(record.get("position"), int) for record in records):
        return _in_order(records)
    stamps = [_timestamp(record.get("ts") or record.get("timestamp")) for record in records]
    if any(stamp is None for stamp in stamps):
        return records  # nothing to order them by but the file names
    # Repeats within one page are real. A record that an earlier page already holds is an overlap.
    joined: list[tuple[float, dict[str, Any]]] = []
    seen: set[str] = set()
    at = 0
    for page in pages:
        texts = [json.dumps(record, sort_keys=True) for record in page]
        joined += [
            (stamp or 0.0, record)
            for stamp, record, text in zip(stamps[at : at + len(page)], page, texts, strict=True)
            if text not in seen
        ]
        seen.update(texts)
        at += len(page)
    return [record for _, record in sorted(joined, key=lambda pair: pair[0])]


def load(paths: Iterable[str | Path], note: Callable[[str], None] = lambda text: None) -> list[Session]:
    """Read .jsonl, .json and .md transcripts from files or folders, oldest session first.

    note is told about anything that was left out.
    """
    files: list[Path] = []
    for item in map(Path, paths):
        if item.is_dir():
            # A link inside the folder could point at any file on the computer, so skip them all.
            files += sorted(
                p
                for p in item.rglob("*")
                if p.suffix in (".jsonl", ".json", ".md") and p.is_file() and not p.is_symlink()
            )
        elif item.is_file():
            files.append(item)
        else:
            raise TranscriptError(f"{item}: no such file or folder")

    sessions: list[Session] = []
    unread: Counter[str] = Counter()
    documents = 0
    # Two bots can both call a session "s1", so a session is known by its name and its agent. A file
    # that names no session is a session of its own.
    pages: dict[tuple[str, str, str], list[list[dict[str, Any]]]] = defaultdict(list)
    for file in dict.fromkeys(files):
        if file.suffix == ".md":
            if events := _load_markdown(file):
                sessions.append(Session(file.stem, file.stem, tuple(events)))
            else:
                documents += 1
            continue
        grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for record in _records(file):
            grouped[str(record.get("session") or record.get("sessionId") or "")].append(record)
        for name, records in grouped.items():
            agent = next((str(r["agent"]) for r in records if r.get("agent")), "")
            pages[(name, agent, "") if name else (file.stem, agent, str(file))].append(records)
    for key in [key for key in pages if not key[1] and not key[2]]:
        # A page that leaves out the agent belongs with the only agent that has a session of that name.
        named = [other for other in pages if other[0] == key[0] and other[1] and not other[2]]
        if len(named) == 1:
            pages[named[0]] += pages.pop(key)
    for (name, agent, _), parts in pages.items():
        records = _join(parts)
        if events := [event for record in records for event in _events_from(record, unread)]:
            routine = next((str(r["routine"]) for r in records if r.get("routine")), "")
            sessions.append(Session(name, agent or name, tuple(events), routine))
    if unread:
        kinds = ", ".join(f"{kind} x{times}" for kind, times in unread.most_common(5))
        note(f"warning: {sum(unread.values())} records were not understood and are not counted: {kinds}")
    if documents:
        note(f"skipped {documents} Markdown files without an assistant heading")
    # Order matters, because one session can find its opening cached by the one before it.
    return sorted(sessions, key=lambda s: s.start)


# --- who sent it --------------------------------------------------------------------------------

_LONG_LINE: Final = 40  # characters. Shorter lines turn up in unrelated places by chance.


def _long_lines(text: str) -> set[str]:
    # A message sent through a tool sits in the transcript as escaped JSON, on one line.
    plain = text.replace("\\n", "\n").replace('\\"', '"').replace("\\t", "\t")
    return {line.strip() for line in plain.split("\n") if len(line.strip()) >= _LONG_LINE}


def infer_senders(sessions: Sequence[Session], *, overlap: float = 0.6) -> tuple[list[Session], int]:
    """Relabel incoming messages that another bot wrote, and count them.

    Most platforms store a teammate's message as plain user text, which hides who sent it. The
    words give it away. If most of a message's long lines appear in one other bot's own output,
    that bot sent it. Text a person pasted to two bots stays with the person, because neither
    bot wrote it.
    """
    authors: dict[str, set[str]] = defaultdict(set)
    for session in sessions:
        for event in session.events:
            if event.kind == "assistant":
                for line in _long_lines(event.text):
                    authors[line].add(session.agent)

    found, result = 0, []
    for session in sessions:
        events = list(session.events)
        for index, event in enumerate(events):
            lines = _long_lines(event.text) if event.kind == "user" else set()
            votes: dict[str, int] = defaultdict(int)
            for line in lines:
                for author in authors.get(line, set()) - {session.agent}:
                    votes[author] += 1
            if votes:
                sender = max(sorted(votes), key=votes.__getitem__)
                if votes[sender] >= overlap * len(lines):
                    events[index] = replace(event, kind="relay", sender=sender)
                    found += 1
        result.append(replace(session, events=tuple(events)))
    return result, found
