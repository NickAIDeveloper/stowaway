"""Level of detail for context: show a large project the way an engine draws a large world.

A game engine does not draw a distant mountain at full resolution, and it does not delete
the mountain either. It swaps in a cheaper mesh. This module does that with a repository.
Files near the work get full source, files further out get an outline with line numbers, then
a name, and the far field becomes a count per folder. Nothing disappears without being counted.

How a slice is chosen
    1. Parse the project into a graph. Edges are references: a scene instancing a scene, a
       script naming a class, a prefab holding a GUID, a system querying a component.
    2. Score relevance by a random walk that restarts at the files in focus (personalised
       PageRank). RepoGraph (Ouyang et al. 2025) showed that repository graphs help coding
       agents, and its ego-graph is the hard-edged version of this walk.
    3. Spend the budget where it buys most, one detail upgrade at a time. This is the greedy
       rule for the multiple-choice knapsack problem.

Game work needs a fourth step. In GRACE-Bench (Xu et al. 2026), 31.7% of submissions that
passed every gate and behaviour check still failed integration: each part worked and the
parts did not work together. In an entity component system, parts meet through components
that one system writes and another reads. No import statement records that. So those contracts
are extracted, and the ones touching the focus are printed before any budget is spent.

Parsing is by pattern, not by compiler. It is fast, needs no toolchain, and can miss a
reference built at run time. Folders that are skipped, and code in a language not read here, are named
in notes(). Outlines carry line numbers so a reader can open the real file.
"""

from __future__ import annotations

import heapq
import os
import re
import stat
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Final, Literal
from collections.abc import Iterable

from tokens import TokenCounter

Detail = Literal["name", "outline", "source"]
DETAILS: Final[tuple[Detail, ...]] = ("name", "outline", "source")

# How much of a file's usefulness each level carries. A judgement, not a measurement. Only
# the order and rough spacing matter, because they set which upgrade is bought first.
_CODE_VALUE: Final[dict[Detail, float]] = {"name": 0.2, "outline": 0.7, "source": 1.0}
# Serialised scenes are the opposite of code: the tree is the meaning and the rest is numbers.
_SCENE_VALUE: Final[dict[Detail, float]] = {"name": 0.2, "outline": 0.95, "source": 1.0}


def detail_value(kind: str, detail: Detail) -> float:
    return (_SCENE_VALUE if kind in ("scene", "prefab") else _CODE_VALUE)[detail]


_SKIP: Final = {
    ".git",
    ".godot",
    ".import",
    ".vs",
    ".idea",
    ".stowaway",
    "Library",
    "Temp",
    "Logs",
    "obj",
    "bin",
    "node_modules",
    "target",
    "build",
    "dist",
    "__pycache__",
    "Intermediate",
    "Saved",
    "DerivedDataCache",
    "Binaries",
}
_KIND: Final = {
    ".tscn": "scene",
    ".unity": "scene",
    ".prefab": "prefab",
    ".gd": "script",
    ".cs": "script",
    ".ts": "script",
    ".tsx": "script",
    ".js": "script",
    ".py": "script",
    ".rs": "script",
    ".go": "script",
    ".cpp": "script",
    ".h": "script",
    ".hpp": "script",
    ".gdshader": "shader",
    ".shader": "shader",
    ".hlsl": "shader",
    ".glsl": "shader",
    ".wgsl": "shader",
    ".cginc": "shader",
    ".gdshaderinc": "shader",
    ".tres": "resource",
    ".mat": "resource",
    ".asset": "resource",
    ".godot": "config",
    ".json": "config",
    ".toml": "config",
    ".md": "document",
}
# Code this module cannot outline or link. Listing it as an "asset" without a word would mislead.
_UNREAD_CODE: Final = {
    *(".java", ".kt", ".kts", ".scala", ".swift", ".m", ".mm", ".c", ".cc", ".cxx", ".rb", ".php", ".lua", ".dart"),
    *(".ex", ".exs", ".erl", ".hs", ".ml", ".clj", ".jl", ".r", ".zig", ".nim", ".vue", ".svelte", ".jsx", ".mjs", ".sh"),
}
_TOOL_FOLDERS: Final = {".git", ".godot", ".import", ".vs", ".idea", ".stowaway", "__pycache__"}  # never worth a note
_MAX_TEXT: Final = 2_000_000


@dataclass(slots=True)
class Contract:
    """Shared state through which systems affect each other."""

    component: str
    path: str = ""
    writers: set[str] = field(default_factory=set)
    readers: set[str] = field(default_factory=set)
    files: set[str] = field(default_factory=set)

    @property
    def couples(self) -> bool:
        """True when a change here can break a system that never mentions the changed one."""
        return bool(self.writers) and len(self.writers | self.readers) > 1

    def __str__(self) -> str:
        parts = [self.component]
        if self.writers:
            parts.append("written by " + ", ".join(sorted(self.writers)))
        if self.readers - self.writers:
            parts.append("read by " + ", ".join(sorted(self.readers - self.writers)))
        return "; ".join(parts)


@dataclass(slots=True)
class Node:
    path: str
    kind: str
    size: int
    text: str | None = None
    outline: str = ""
    links: set[str] = field(default_factory=set)

    def render(self, detail: Detail) -> str:
        lines = f"{self.text.count(chr(10)) + 1} lines" if self.text is not None else f"{self.size} bytes"
        header = f"{self.path} [{self.kind}, {lines}]"
        if detail == "outline" and self.outline:
            return header + "\n" + self.outline
        if detail == "source" and self.text is not None:
            return f"{header}\n<<<\n{self.text.rstrip()}\n>>>"
        return header


# --- outlines: code ---------------------------------------------------------------------

_DECLARATION: Final = {
    ".gd": r"^\s*(?:@export.*|@onready.*|class_name .*|extends .*|signal .*|(?:static )?func .*|class .*|enum .*|const .*)",
    ".py": r"^\s*(?:async def .*|def .*|class .*)",
    ".rs": r"^\s*(?:pub(?:\([^)]*\))? )?(?:async )?(?:fn|struct|enum|trait|impl|mod|const|type)\b.*|^\s*#\[derive.*",
    ".go": r"^(?:func|type|const|var)\b.*",
    ".cs": r"^\s*(?:\[[^\]]+\]\s*)*(?:(?:public|private|protected|internal|static|sealed|abstract|partial|override|virtual|async|readonly|unsafe|extern|new)\s+)+[^=;]*[({;]?.*|^\s*(?:class|struct|interface|enum|namespace)\s.*",
}
_DECLARATION_DEFAULT: Final = (
    r"^[ \t]*(?:export\s+)?(?:default\s+)?(?:abstract\s+)?(?:async\s+)?(?:class|interface|type|enum|function|struct|namespace)\s.*"
    r"|^(?:export\s+)?(?:const|let|var)\s+\w+.*"
    r"|^\s+(?:(?:public|private|protected|static|async|readonly|override)\s+)*\w+\s*\([^)]*\)\s*(?::\s*[^{]+)?\{\s*$"
)
_CONTROL: Final = re.compile(r"^\s*(?:if|for|while|switch|catch|return|else|do|using)\b")
_DEFINES: Final = re.compile(
    r"^[ \t]*(?:export\s+|default\s+|public\s+|internal\s+|sealed\s+|abstract\s+|static\s+|partial\s+|readonly\s+|unsafe\s+|pub\s+)*"
    r"(?:class_name|class|struct|interface|enum|trait|type)\s+(\w+)",
    re.MULTILINE,
)


def _code_outline(text: str, suffix: str) -> str:
    pattern = re.compile(_DECLARATION.get(suffix, _DECLARATION_DEFAULT))
    rows = []
    for number, line in enumerate(text.splitlines(), 1):
        if pattern.match(line) and not _CONTROL.match(line):
            body = line.rstrip().rstrip("{").rstrip()
            indent = "  " * min(3, (len(body) - len(body.lstrip())) // (1 if body.startswith("\t") else 4))
            rows.append(f"  L{number} {indent}{body.strip()[:160]}")
    return "\n".join(rows)


_SHADER_LINE: Final = re.compile(
    r"^\s*(?:shader_type .*|render_mode .*|uniform .*|(?:global |instance )uniform .*|varying .*|#include .*|Shader \".*"
    r"|Tags\s*\{.*|Pass\b.*|Name \".*|#pragma .*|(?:void|half4?|float[234]?|fixed4|vec[234]|v2f|fn)\s+\w+\s*\(.*"
    r"|(?:\[[^\]]+\]\s*)*_\w+\s*\(\".*)"
)


def _shader_outline(text: str) -> str:
    return "\n".join(
        f"  L{n} {line.strip()[:160]}" for n, line in enumerate(text.splitlines(), 1) if _SHADER_LINE.match(line)
    )


# --- outlines: scenes ---------------------------------------------------------------------


@dataclass(slots=True)
class SceneNode:
    name: str
    label: str  # type plus script or instanced scene
    children: list[SceneNode] = field(default_factory=list)


def _signature(node: SceneNode) -> tuple[object, ...]:
    """Two siblings are interchangeable in an outline when their whole subtrees match."""
    return (re.sub(r"\d+|\(\d+\)", "", node.name).strip(" _"), node.label, tuple(_signature(c) for c in node.children))


def _draw(nodes: list[SceneNode], depth: int = 1) -> list[str]:
    """Print a tree with interchangeable siblings folded: 48 coins become one row, x48."""
    groups: dict[tuple[object, ...], list[SceneNode]] = {}
    for node in nodes:
        groups.setdefault(_signature(node), []).append(node)
    rows = []
    for members in groups.values():
        first = members[0]
        name = first.name if len(members) == 1 else f"{first.name}..{members[-1].name} x{len(members)}"
        rows.append(f"{'  ' * depth}{name}: {first.label}")
        rows += _draw(first.children, depth + 1)
    return rows


# These run on whole lines of files we did not write. The lookbehind stops a long word being tried
# again from each of its letters, and no two neighbouring parts can match the same character.
_ATTRIBUTE: Final = re.compile(
    r'(?<!\w)(\w+)=((?:Ext|Sub)Resource\([ \t]*"?[^\s")]+"?[ \t]*\)|"(?:[^"\\]|\\.)*"|[^\s\]]+)'
)
_RESOURCE_ID: Final = re.compile(r'ExtResource\([ \t]*"?([^\s")]+)"?[ \t]*\)')


def _godot_sections(text: str) -> Iterable[tuple[str, dict[str, str], list[str]]]:
    """Yield (tag, attributes, body lines).

    A multi-line string may hold a line that starts with '[', such as BBCode, so track whether
    a quote is open instead of trusting the bracket.
    """
    tag, in_string = "", False
    attributes: dict[str, str] = {}
    body: list[str] = []
    for line in text.splitlines():
        if not in_string and re.match(r"\[\w+", line):
            if tag:
                yield tag, attributes, body
            tag = re.match(r"\[(\w+)", line).group(1)  # type: ignore[union-attr]
            attributes = {k: v.strip('"') if v.startswith('"') else v for k, v in _ATTRIBUTE.findall(line)}
            body = []
            continue
        if len(re.findall(r'(?<!\\)"', line)) % 2:
            in_string = not in_string
        body.append(line)
    if tag:
        yield tag, attributes, body


def _godot_outline(text: str) -> str:
    external: dict[str, str] = {}
    by_path: dict[str, SceneNode] = {}
    roots: list[SceneNode] = []
    signals: list[str] = []
    embedded: Counter[str] = Counter()
    resource_rows: list[str] = []
    for tag, attributes, body in _godot_sections(text):
        if tag == "ext_resource":
            external[attributes.get("id", "")] = attributes.get("path", "?").removeprefix("res://")
        elif tag == "sub_resource":
            embedded[attributes.get("type", "?")] += 1
        elif tag == "node":
            label = attributes.get("type", "")
            if instance := _RESOURCE_ID.search(attributes.get("instance", "")):
                label = f"instance of {external.get(instance[1], '?')}"
            for line in body:
                if line.startswith("script = ") and (match := _RESOURCE_ID.search(line)):
                    label += f" script={external.get(match[1], '?')}"
            node = SceneNode(attributes.get("name", "?"), label.strip() or "inherited")
            parent = attributes.get("parent")
            path = node.name if parent in (None, ".") else f"{parent}/{node.name}"
            if parent is None:
                roots.append(node)
                by_path["."] = node
            else:
                by_path[path] = node
                # An inherited scene can parent a node to one defined in another file.
                by_path[parent].children.append(node) if parent in by_path else roots.append(node)
        elif tag == "connection":
            get = attributes.get
            signals.append(f"  signal {get('from')}.{get('signal')} -> {get('to')}.{get('method')}")
        elif tag in ("resource", "gd_resource"):
            for line in body:
                key, _, value = line.partition(" = ")
                if value and len(value) < 80:
                    resource_rows.append(f"  {key} = {value}")
    rows = []
    if embedded:
        rows.append("  embedded: " + ", ".join(f"{k} x{v}" if v > 1 else k for k, v in sorted(embedded.items())))
    if by_path:
        rows.append(f"  nodes: {sum(1 for t, _, _ in _godot_sections(text) if t == 'node')}")
    return "\n".join(rows + resource_rows[:24] + _draw(roots) + signals)


_UNITY_DOCUMENT: Final = re.compile(r"^--- !u!\d+ &(-?\d+)[^\n]*\n(\w+):\n(.*?)(?=^--- |\Z)", re.MULTILINE | re.DOTALL)
_GUID: Final = re.compile(r"guid: ([0-9a-f]{32})")


def _unity_outline(text: str, guid_to_path: dict[str, str]) -> str:
    documents = {m[1]: (m[2], m[3]) for m in _UNITY_DOCUMENT.finditer(text)}

    def reference(body: str, key: str) -> str:
        match = re.search(rf"^[ \t]*{key}: \{{fileID: (-?\d+)", body, re.MULTILINE)
        return match[1] if match else "0"

    def asset(body: str, key: str) -> str:
        match = re.search(rf"{key}: \{{[^}}]{{0,400}}guid: ([0-9a-f]{{32}})", body)
        return PurePosixPath(guid_to_path.get(match[1], f"guid:{match[1][:8]}")).name if match else "?"

    components: dict[str, list[str]] = defaultdict(list)
    transform_of: dict[str, str] = {}
    nodes: dict[str, SceneNode] = {}
    for identity, (kind, body) in documents.items():
        if kind == "GameObject":
            name = re.search(r"^[ \t]*m_Name: ?(.*)$", body, re.MULTILINE)
            nodes[identity] = SceneNode(name[1].strip() if name else "?", "")
        elif kind == "PrefabInstance":
            nodes[identity] = SceneNode("prefab", f"instance of {asset(body, 'm_SourcePrefab')}")
    for identity, (kind, body) in documents.items():
        owner = reference(body, "m_GameObject")
        if owner in nodes:
            if kind in ("Transform", "RectTransform"):
                transform_of[identity] = owner
            else:
                components[owner].append(asset(body, "m_Script") if kind == "MonoBehaviour" else kind)
    roots: list[SceneNode] = []
    for identity, node in nodes.items():
        if components[identity]:
            node.label = ", ".join(components[identity])
        node.label = node.label or "empty"
    parent_of = {
        owner: transform_of.get(reference(documents[transform][1], "m_Father"))
        for transform, owner in transform_of.items()
    }
    for identity, node in nodes.items():
        parent = parent_of.get(identity)
        (nodes[parent].children if parent and parent != identity else roots).append(node)
    return "\n".join([f"  objects: {len(nodes)}"] + _draw(roots)) if nodes else ""


# --- ECS contracts --------------------------------------------------------------------------

_COMPONENT: Final = re.compile(
    r"(?:struct|class)\s+(\w+)\s*(?::|extends)\s*[^{\n]{0,400}\b(?:IComponentData|IBufferElementData|ISharedComponentData|Component)\b"
    r"|#\[derive\([^)]{0,400}\b(?:Component|Resource)\b[^)]{0,400}\)\](?:\s*#\[[^\]]*\])*\s*(?:pub\s+)?(?:struct|enum)\s+(\w+)"
    r"|(?:const|let|var)\s+(\w+)\s*=\s*defineComponent\b"
)
_SYSTEM: Final = re.compile(
    r"(?:struct|class)\s+(\w+)\s*(?::|extends)\s*[^{\n]{0,400}\b(?:ISystem|SystemBase|IJobEntity|System)\b"
    r"|\bfn\s+(\w+)\s*(?:<[^>]*>)?\s*\((?=[^{]{0,2000}\b(?:Query|Res|ResMut)<)"
    r"|(?:const|let|var|function)\s+(\w*[sS]ystem)\b"
)


def _accesses(body: str, component: str) -> tuple[bool, bool]:
    """(writes, reads) of a component inside one system's source."""
    name = re.escape(component)
    writes = re.search(
        rf"\bRefRW<\s*{name}\s*>|\bref\s+{name}\b|&mut\s+{name}\b|\bResMut<\s*{name}\s*>"
        rf"|\bSetComponent(?:Data)?<\s*{name}\s*>|\b{name}\.\w+(?:\[[^\]]*\])?\s*(?:[-+*/|&^]?=(?!=)|\+\+|--)",
        body,
    )
    return bool(writes), bool(re.search(rf"\b{name}\b", body))


# --- the graph ---------------------------------------------------------------------------------


class ProjectGraph:
    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)
        if not self.root.is_dir():
            raise NotADirectoryError(str(root))
        self.nodes: dict[str, Node] = {}
        self.contracts: dict[str, Contract] = {}
        self.skipped: list[str] = []  # folders not read
        self.special: list[str] = []  # pipes, sockets and devices, which could block for ever
        self._load()
        self._link()

    # Loading and linking are separate because a reference can only be resolved once every
    # file that might define it has been seen.

    def _load(self) -> None:
        self._guids: dict[str, str] = {}
        for folder, folders, files in os.walk(self.root):  # os.walk does not follow symlinks
            self.skipped += [
                Path(folder, f).relative_to(self.root).as_posix() for f in sorted(folders) if f in _SKIP
            ]
            folders[:] = sorted(f for f in folders if f not in _SKIP)
            for name in sorted(files):
                full = Path(folder, name)
                if full.is_symlink():
                    continue
                path = full.relative_to(self.root).as_posix()
                info = full.stat()
                if not stat.S_ISREG(info.st_mode):
                    self.special.append(path)
                    continue
                suffix = full.suffix.lower()
                if suffix == ".meta":
                    if match := _GUID.search(full.read_text(encoding="utf-8", errors="replace")[:4000]):
                        self._guids[match[1]] = path.removesuffix(".meta")
                    continue
                if suffix in (".import", ".uid"):
                    continue  # generated beside every asset; adds nothing to the asset itself
                kind, size = _KIND.get(suffix, "asset"), info.st_size
                text = None
                if kind != "asset" and size <= _MAX_TEXT:
                    text = full.read_text(encoding="utf-8", errors="replace")
                self.nodes[path] = Node(path, kind, size, text)
        for node in self.nodes.values():
            node.outline = self._outline(node)

    def notes(self) -> list[str]:
        """What a reader of a slice should know was not read, or was read only in part."""
        notes = []
        suffixes = Counter(PurePosixPath(path).suffix.lower() for path in self.nodes)
        if suffixes[".go"]:
            notes.append(
                "note: Go files are outlined, but imports are not followed. They are linked only by the type names "
                "they share, so check the callers yourself."
            )
        if unread := {suffix: suffixes[suffix] for suffix in sorted(_UNREAD_CODE & set(suffixes))}:
            kinds = ", ".join(f"{times} {suffix}" for suffix, times in unread.items())
            notes.append(f"warning: code in languages this tool cannot read is listed by name only: {kinds}")
        if folders := [path for path in self.skipped if PurePosixPath(path).name not in _TOOL_FOLDERS]:
            more = f" and {len(folders) - 8} more" if len(folders) > 8 else ""
            notes.append(f"note: skipped as build output or dependencies: {', '.join(folders[:8])}{more}")
        if self.special:
            notes.append(f"warning: not regular files, so not read: {', '.join(self.special[:8])}")
        return notes

    def _outline(self, node: Node) -> str:
        if node.text is None:
            return ""
        suffix = PurePosixPath(node.path).suffix.lower()
        if suffix in (".tscn", ".tres"):
            return _godot_outline(node.text)
        if suffix in (".unity", ".prefab"):
            return _unity_outline(node.text, self._guids)
        if node.kind == "shader":
            return _shader_outline(node.text)
        return _code_outline(node.text, suffix) if node.kind == "script" else ""

    def _connect(self, a: str, b: str) -> None:
        if a != b and a in self.nodes and b in self.nodes:
            self.nodes[a].links.add(b)
            self.nodes[b].links.add(a)

    def _resolve(self, source: str, target: str) -> str | None:
        """Find the file a relative or project-rooted reference points at."""
        target = target.split("::")[0]
        base = PurePosixPath(source).parent
        # A Godot project may sit in a subfolder, so try res:// against each parent.
        starts = [*(p for p in [base, *base.parents])] if target.startswith("res://") else [base, PurePosixPath(".")]
        clean = target.removeprefix("res://")
        for start in starts:
            candidate = os.path.normpath((start / clean).as_posix()).replace(os.sep, "/")
            for ending in ("", ".ts", ".tsx", ".js", ".py", "/index.ts"):
                if candidate + ending in self.nodes:
                    return candidate + ending
            if candidate.endswith(".js") and candidate[:-3] + ".ts" in self.nodes:
                return candidate[:-3] + ".ts"  # TypeScript imports name the compiled file
        return None

    def _link(self) -> None:
        scripts = [n for n in self.nodes.values() if n.kind == "script" and n.text]
        owners: dict[str, set[str]] = defaultdict(set)
        for node in scripts:
            for name in _DEFINES.findall(node.text or ""):
                owners[name].add(node.path)
        # A name defined twice cannot be resolved by pattern, and a very short one would match
        # noise. A missing edge is better than a wrong one.
        unique = {name: next(iter(p)) for name, p in owners.items() if len(p) == 1 and len(name) >= 4}

        for node in self.nodes.values():
            if not node.text:
                continue
            for target in re.findall(r'(?:res://[^"\')\s]+)', node.text):
                if found := self._resolve(node.path, target):
                    self._connect(node.path, found)
            for guid in set(_GUID.findall(node.text)):
                self._connect(node.path, self._guids.get(guid, ""))
            for target in re.findall(
                r"(?:from|import|require\()\s*['\"](\.[^'\"]+)['\"]|#include\s+\"([^\"]+)\"", node.text
            ):
                if found := self._resolve(node.path, target[0] or target[1]):
                    self._connect(node.path, found)
            if node.path.endswith(".py"):
                for dots, module in re.findall(r"^[ \t]*(?:from|import)\s+(\.*)([\w.]+)", node.text, re.M):
                    # One leading dot is this package, and each further dot climbs one folder.
                    climb = "../" * max(0, len(dots) - 1)
                    if found := self._resolve(node.path, climb + module.replace(".", "/")):
                        self._connect(node.path, found)
            if node.kind == "script":
                for word in set(re.findall(r"\b[A-Z]\w{3,}\b", node.text)):
                    if word in unique:
                        self._connect(node.path, unique[word])
        self._find_contracts(scripts)

    def _find_contracts(self, scripts: list[Node]) -> None:
        for node in scripts:
            for match in _COMPONENT.finditer(node.text or ""):
                name = next(filter(None, match.groups()))
                self.contracts[name] = Contract(name, node.path, files={node.path})
        for node in scripts:
            text = node.text or ""
            systems = list(_SYSTEM.finditer(text))
            for index, match in enumerate(systems):
                system = next(filter(None, match.groups()))
                end = systems[index + 1].start() if index + 1 < len(systems) else len(text)
                body = text[match.start() : end]
                for name, contract in self.contracts.items():
                    if name not in body or name == system:
                        continue
                    writes, reads = _accesses(body, name)
                    if writes:
                        contract.writers.add(system)
                    if reads:
                        contract.readers.add(system)
                        contract.files.add(node.path)
                        self._connect(node.path, contract.path)

    # --- choosing a slice ----------------------------------------------------------------------

    def relevance(self, focus: Iterable[str], restart: float = 0.25, rounds: int = 40) -> dict[str, float]:
        """Random walk with restart: the share of time a wandering reader spends in each file."""
        seeds = sorted(set(focus))
        if not seeds:
            return dict.fromkeys(self.nodes, 1 / max(1, len(self.nodes)))
        home = {path: 1 / len(seeds) for path in seeds}
        score = dict(home)
        for _ in range(rounds):
            following: dict[str, float] = defaultdict(float)
            for path, mass in home.items():
                following[path] += restart * mass
            for path, mass in score.items():
                links = self.nodes[path].links
                for link in links:
                    following[link] += (1 - restart) * mass / len(links)
                if not links:  # nowhere to go, so go home; otherwise probability leaks away
                    for seed, share in home.items():
                        following[seed] += (1 - restart) * mass * share
            score = following
        return dict(score)

    def slice(self, focus: Iterable[str], budget: int, count: TokenCounter) -> Slice:
        """Choose a level of detail per file within ``budget`` tokens."""
        focus = [self._resolve_focus(f) for f in focus]
        relevance = self.relevance(focus)
        contracts = [c for c in self.contracts.values() if c.couples and (not focus or c.files & set(focus))]
        contracts.sort(key=lambda c: c.component)
        chosen: dict[str, Detail] = {}

        price: dict[tuple[str, Detail], int] = {}

        def cost(path: str, detail: Detail) -> int:
            if (path, detail) not in price:
                price[path, detail] = count(self.nodes[path].render(detail) + "\n")
            return price[path, detail]

        # Required: the contracts, an outline of every focus file, and the folder summary at
        # its largest. If that alone breaks the budget the result says so. It is not trimmed.
        spent = count(Slice(self, {}, contracts, focus, budget, 0).text)
        for path in focus:
            chosen[path] = "outline" if self.nodes[path].outline else "name"
            # The agent will open the file it is editing anyway, so include it whole when that
            # leaves at least half the remaining budget for its surroundings.
            if self.nodes[path].text is not None and cost(path, "source") <= (budget - spent) / 2:
                chosen[path] = "source"
            spent += cost(path, chosen[path])

        def best_upgrade(path: str) -> tuple[float, str, Detail] | None:
            """The upgrade with the most value per token, allowed to skip a poor middle level."""
            have = chosen.get(path)
            node = self.nodes[path]
            options: list[tuple[float, str, Detail, int]] = []
            had_value, had_cost = (detail_value(node.kind, have), cost(path, have)) if have else (0.0, 0)
            for detail in DETAILS:
                value = detail_value(node.kind, detail)
                if value <= had_value:
                    continue
                if (detail == "outline" and not node.outline) or (detail == "source" and node.text is None):
                    continue
                extra = max(1, cost(path, detail) - had_cost)
                options.append((-(value - had_value) * relevance[path] / extra, path, detail, extra))
            affordable = [(o[0], o[1], o[2]) for o in options if spent + o[3] <= budget]
            return min(affordable) if affordable else None

        heap = [u for path in relevance if relevance[path] > 0 and (u := best_upgrade(path))]
        heapq.heapify(heap)
        while heap:
            entry = heapq.heappop(heap)
            current = best_upgrade(entry[1])
            if current is None:
                continue
            if current != entry:  # priced against an older budget, so queue it again
                heapq.heappush(heap, current)
                continue
            _, path, detail = current
            spent += cost(path, detail) - (cost(path, chosen[path]) if path in chosen else 0)
            chosen[path] = detail
            if (following := best_upgrade(path)) is not None:
                heapq.heappush(heap, following)
        result = Slice(self, chosen, contracts, focus, budget, 0)
        return Slice(self, chosen, contracts, focus, budget, count(result.text))

    def _resolve_focus(self, path: str) -> str:
        clean = path.removeprefix("res://").removeprefix("./")
        if clean in self.nodes:
            return clean
        near = sorted(p for p in self.nodes if p.endswith("/" + clean))
        if len(near) == 1:
            return near[0]
        if not near and (folder := next((f for f in self.skipped if clean.startswith(f + "/")), "")):
            raise FileNotFoundError(f"{path} is in {folder}/, which is skipped as build output or dependencies")
        raise FileNotFoundError(f"{path} is {'ambiguous: ' + ', '.join(near[:5]) if near else 'not in the project'}")


@dataclass(frozen=True, slots=True)
class Slice:
    graph: ProjectGraph
    detail: dict[str, Detail]
    contracts: list[Contract]
    focus: list[str]
    budget: int
    tokens: int

    @property
    def over_budget(self) -> bool:
        return self.tokens > self.budget

    @property
    def text(self) -> str:
        """Render in path order. Sorting by relevance would reorder everything after a small
        change of focus, and that would throw away the reader's cached prefix."""
        nodes = self.graph.nodes
        rows = [f"[project slice] {len(nodes)} files, focus: {', '.join(self.focus) or 'whole project'}"]
        if self.contracts:
            rows.append("Shared state. Changing a writer can break its readers:")
            rows += [f"  {contract}" for contract in self.contracts]
        rows += [nodes[path].render(self.detail[path]) for path in sorted(self.detail)]
        hidden: dict[str, Counter[str]] = defaultdict(Counter)
        for path, node in nodes.items():
            if path not in self.detail:
                parts = PurePosixPath(path).parts
                hidden["/".join(parts[:-1][:2]) or "."][node.kind] += 1
        if hidden:
            rows.append("Not shown, by folder:")
            rows += [
                f"  {folder}/ " + ", ".join(f"{n} {kind}" for kind, n in sorted(kinds.items()))
                for folder, kinds in sorted(hidden.items())
            ]
        return "\n".join(rows) + "\n"
