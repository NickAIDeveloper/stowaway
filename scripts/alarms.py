"""The audit's own answer to one question: does this line report trouble?

The digest is built by ``context_distiller.severity``, a set of patterns. This module answers the
same question another way, with a word list and token rules, and shares no pattern with it. The
two are kept apart on purpose. An audit that asks the code it is checking learns nothing.

It is also broader and errs towards yes. A false alarm costs one printed line. A missed one costs
the evidence. It knows only the words below, so a failure worded some other way passes unseen.
"""

from __future__ import annotations

import re
from typing import Final

_PLURAL: Final = frozenset({"errors", "warnings", "failures", "exceptions"})
_COUNTED: Final = _PLURAL | {"error", "warning", "failure", "failed"}
_WORDS: Final = _COUNTED | frozenset(
    """
    err errno fatal fatals critical crit emerg emergency alert severe panic panicked panicking
    fail fails failing exception traceback abort aborts aborted aborting assertion
    crash crashed crashes crashing segfault sigsegv sigabrt sigbus sigill sigfpe sigkill sigterm
    killed oom corrupt corrupted corruption undefined unresolved unhandled uncaught
    cannot unable denied refused deadlock warn errored terminate terminated evicted crashloopbackoff
    sanitizer violation
    oomkilled deadlineexceeded imagepullbackoff errimagepull backoff timedout
    mismatch mismatched mismatches expired exceeded exceeds rejected unauthorized forbidden
    unreachable unavailable unhealthy preempted invalid assert
    """.split()
)
_ENDINGS: Final = ("error", "exception", "failure", "sanitizer")
_PHRASES: Final = re.compile(
    r"core dumped|segmentation fault|bus error|illegal instruction|access violation|general protection"
    r"|double free|stack overflow|stack smashing|out of memory|no space left|timed out|not ok\b"
    r"|no such file|command not found|module not found|could not|can't|invalid pointer|race detected|signal sig"
    r"|\be(?:conn[a-z]{3,}|timedout|noent|acces|perm|addrinuse|pipe|nospc|mfile|notfound|hostunreach)\b|multiple definition|ld returned|non-?zero exit"
    r"|(?<!\w)ld(?:\.(?:lld|gold|bfd))?: |\*\*\* |\berr!"
    r"|\bexit(?:ed|s)?(?: with)?(?: (?:code|status|value))? ?[:=]? ?(?:-?0*[1-9]|0x0*[1-9a-f])"
    r"|\bsignal:? ?[1-9]|[\u2717\u2718\u2716\u2715\u274c]"
    # Production failures: the network, the cluster, and the gateway in front of it.
    r"|connection (?:was |is |has been )?(?:reset|closed by|lost|dropped)|reset by peer|broken pipe|socket hang up"
    r"|bad gateway|internal server error|too many (?:requests|open files)|read-only file system|quota exceeded"
    r"|\bstatus(?: code)?[\"']?\s?[:=]?\s?5\d\d\b|\bhttp/\d(?:\.\d)?\"? 5\d\d\b|back-off (?:restarting|pulling)"
    r"|\b(?:did not|didn't|does not|doesn't|do not|don't) (?:pass|complete|finish|start|respond|match|exist|converge|succeed)\b"
    # "Request timeout after 30 s" is a failure. "timeout: 30", "--timeout 30" and "no timeout" are not.
    r"|(?<![\w-])(?<!\bno )(?<!\b0 )time-?out(?![\w-])(?![\"']?\s{0,4}(?:[:=]|is|of|set to|set)?\s{0,4}[\"']?\d)"
)
# Formats that give the level as one letter: pytest, glog and klog, and both logcat layouts.
_LETTER: Final = re.compile(
    r"E {2,}\S|[EFW]\d{4} \d\d:\d\d:\d\d|[EFW]/[\w.-]{1,80} *\(|\d\d-\d\d \d\d:\d\d:\d\d\.\d+ +\d+ +\d+ [EFW] "
)
# Cheap test first, because nearly every line of a long log is routine.
_HINT: Final = re.compile(
    "|".join(sorted({"err", "exception", "fail", "warn", *(w for w in _WORDS if "err" not in w and "fail" not in w)}))
)
_TOKEN: Final = re.compile(r"[^\W\d]+|\d+|\S")
_FILE_ENDINGS: Final = frozenset(
    """
    a asset bat c cc cjs class cpp cs css cxx dll exe gd gif glsl go h hlsl hpp html java jpeg jpg js json jsx
    kt lib log lua map mat md meta mjs mp3 o obj ogg php png prefab py rb rs scss sh shader so svelte svg swift
    toml tres ts tscn tsx txt unity vue wav webp xml yaml yml
    """.split()
)
_ENDING: Final = re.compile(r"[\w-]{0,80}\.([a-z][a-z0-9]{0,6})(?!\w)")
_BEFORE_ZERO: Final = frozenset({"with", "and", "passed", "had", "found", ",", ";", "(", "|"})
_CLOSERS: Final = frozenset({",", ";", ")", "|", "]"})


def _names_a_file(text: str, start: int, end: int) -> bool:
    """True for error-page.tsx and /srv/error/index, which mention trouble without reporting it."""
    ending = _ENDING.match(text, end)
    if ending and ending[1] in _FILE_ENDINGS:
        return True
    if text[start - 1 : start] not in ("/", "\\") or text[end : end + 1] == ":":
        return False
    lead = text[max(0, start - 200) : start].split()[-1]
    return lead.startswith(("/", ".", "http")) or lead.count("/") + lead.count("\\") > 1


def _counts_zero(tokens: list[str], at: int) -> bool:
    """True for "0 errors", "no warnings", "errors: 0" and "failed=0".

    "worker 0 failed" and "connect failed: 0 bytes read" are failures, so a bare zero is not enough.
    """
    word = tokens[at]
    if word not in _COUNTED:
        return False
    after = tokens[at + 1 : at + 8]
    plural = word in _PLURAL
    if after[:3] == ["(", "s", ")"]:
        plural, after = True, after[3:]
    before = tokens[max(0, at - 3) : at]
    if before and before[-1] in ("fatal", "critical"):
        before.pop()
    if before and before[-1] in ("no", "zero", "without"):
        return True
    if before and before[-1] == "0":
        lead = before[-2] if len(before) > 1 else ","
        if lead in _BEFORE_ZERO or (plural and lead != "."):
            return True
    if len(after) < 2 or after[0] not in (":", "=") or after[1] != "0":
        return False
    rest = after[2] if len(after) > 2 else ","
    if rest in _CLOSERS:
        return True
    decimal = rest == "." and len(after) > 3 and after[3].isdigit()
    return (plural or after[0] == "=") and not decimal and not rest.startswith("x")  # not 0.5, not 0x80


def alarm(line: str) -> bool:
    """Does this line report a failure or a warning, as far as this list can tell?"""
    if _LETTER.match(line):
        return True
    text = line.lower()
    if _PHRASES.search(text):
        return True
    if not _HINT.search(text):
        return False
    matches = list(_TOKEN.finditer(text))
    tokens = [match.group() for match in matches]
    return any(
        any(part in _WORDS or part.endswith(_ENDINGS) for part in token.split("_"))
        and not _counts_zero(tokens, at)
        and not _names_a_file(text, *matches[at].span())
        for at, token in enumerate(tokens)
    )
