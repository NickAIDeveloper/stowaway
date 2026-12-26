"""Deterministic synthetic workloads, each with its ground truth.

Everything here is generated. No real transcript, person, or company is involved. A generator
knows exactly which facts it planted, so a benchmark can ask "is this fact still there?"
without relying on the pattern code it is testing.
"""

from __future__ import annotations

import json
import random
from dataclasses import dataclass, field
from pathlib import Path

BLOCK = "\n\n"


@dataclass(slots=True)
class Fact:
    """One planted piece of evidence. Every needle must survive."""

    needles: tuple[str, ...]
    place: tuple[str, int] | None = None


@dataclass(slots=True)
class GameLog:
    text: str
    facts: list[Fact] = field(default_factory=list)


_NOUNS = [
    "Health",
    "Velocity",
    "Damage",
    "Shield",
    "Stamina",
    "Mana",
    "Ammo",
    "Armor",
    "Aggro",
    "Loot",
    "Quest",
    "Dialogue",
    "Weather",
    "Tide",
    "Fuel",
    "Heat",
    "Oxygen",
    "Morale",
    "Reputation",
    "Hunger",
    "Thirst",
    "Poison",
    "Burn",
    "Freeze",
    "Stun",
    "Dash",
    "Jump",
    "Climb",
    "Swim",
    "Glide",
    "Grapple",
    "Inventory",
    "Craft",
    "Recipe",
    "Vendor",
    "Currency",
    "Spawn",
    "Wave",
    "Boss",
    "Minion",
]
_VERBS = ["Apply", "Regen", "Decay", "Sync", "Spawn", "Resolve", "Update", "Render", "Predict", "Reconcile"]


def game_log(seed: int = 7) -> GameLog:
    """A failed Unity-style player build: 3,000+ lines of progress around 44 real problems."""
    rng = random.Random(seed)
    lines: list[str] = []
    facts: list[Fact] = []
    second = 0

    def say(text: str) -> None:
        nonlocal second
        second += rng.randint(0, 1)
        lines.append(f"[{9 + second // 3600:02}:{second // 60 % 60:02}:{second % 60:02}] {text}")

    say("Build player for StandaloneLinux64 started")
    planted: list[tuple[int, list[str], Fact]] = []
    for index in range(26):  # compile errors: three codes, few names, many places
        name, path, line = (
            rng.choice(_NOUNS[:6]) + "Component",
            f"Assets/Scripts/Systems/{rng.choice(_VERBS)}{_NOUNS[index]}System.cs",
            rng.randint(8, 400),
        )
        code, message = [
            (
                "CS0246",
                f"The type or namespace name '{name}' could not be found (are you missing a using directive or an assembly reference?)",
            ),
            ("CS1061", f"'{name}' does not contain a definition for 'Max{_NOUNS[index % 5]}'"),
            ("CS0103", f"The name '{name}Lookup' does not exist in the current context"),
        ][index % 3]
        planted.append(
            (
                rng.randint(200, 1500),
                [f"{path}({line},{rng.randint(5, 60)}): error {code}: {message}"],
                Fact((code, name), (path, line)),
            )
        )
    for index in range(10):  # shader errors, repeated for each graphics API
        shader, line, identifier = f"Custom/{_NOUNS[index]}Glow", rng.randint(20, 220), f"_{_NOUNS[index]}Ramp"
        path = f"Assets/Shaders/{_NOUNS[index]}Glow.shader"
        rows = [
            f"Shader error in '{shader}': undeclared identifier '{identifier}' at {path}({line}) (on {api})"
            for api in ("vulkan", "glcore", "d3d11")
        ]
        planted.append((rng.randint(1500, 2400), rows, Fact((shader, identifier), (path, line))))
    for index in range(8):  # null references with stacks, each thrown many times
        path, line = f"Assets/Scripts/Systems/{_VERBS[index]}{_NOUNS[index + 20]}System.cs", rng.randint(30, 300)
        block = [
            "NullReferenceException: Object reference not set to an instance of an object",
            f"  at {_VERBS[index]}{_NOUNS[index + 20]}System.OnUpdate () [0x0001f] in {path}:{line}",
            "  at Unity.Entities.SystemBase.Update () [0x00050] in ./Library/PackageCache/com.unity.entities/SystemBase.cs:418",
            "  at Unity.Entities.ComponentSystemGroup.UpdateAllSystems () [0x000e2] in ./Library/PackageCache/com.unity.entities/ComponentSystemGroup.cs:703",
        ]
        planted.append(
            (rng.randint(2400, 2900), block * rng.randint(5, 14), Fact(("NullReferenceException",), (path, line)))
        )
    schedule = sorted(planted, key=lambda item: item[0])
    for step in range(3000):
        while schedule and schedule[0][0] <= step:
            _, rows, fact = schedule.pop(0)
            for row in rows:
                lines.append(row)
            facts.append(fact)
        kind = rng.random()
        noun = rng.choice(_NOUNS)
        if kind < 0.45:
            say(
                f"[{step}/3000] Importing Assets/Art/{noun}/{noun.lower()}_{rng.randint(1, 400):03}.png ({rng.randint(12, 4096)} KB) in {rng.randint(2, 90)} ms"
            )
        elif kind < 0.75:
            say(
                f"[{step}/3000] Compiling shader variant Custom/{noun}Glow pass {rng.randint(0, 3)} keywords {rng.randint(1, 512)} in {rng.random():.3f} s"
            )
        elif kind < 0.97:
            say(f"[{step}/3000] CopyFiles Library/Bee/artifacts/{rng.getrandbits(64):016x}.o")
        else:
            say(
                f"Refreshing native plugins compatible for Editor in {rng.random() * 9:.2f} ms, found {rng.randint(1, 9)} plugins."
            )
    say("Build failed with 36 errors")
    say("Exiting batchmode with exit code 1")
    return GameLog("\n".join(lines) + "\n", facts)


@dataclass(slots=True)
class GameProject:
    focus: str
    # component -> (writers, readers); the integration knowledge a slice must keep
    contracts: dict[str, tuple[set[str], set[str]]]


def game_project(root: Path, seed: int = 11) -> GameProject:
    """Write a Unity ECS project: components, systems, prefabs, a scene, shaders, and art."""
    rng = random.Random(seed)

    def put(path: str, text: str) -> str:
        full = root / path
        full.parent.mkdir(parents=True, exist_ok=True)
        full.write_text(text, encoding="utf-8")
        guid = f"{rng.getrandbits(128):032x}"
        (root / (path + ".meta")).write_text(f"fileFormatVersion: 2\nguid: {guid}\n", encoding="utf-8")
        return guid

    components = [f"{noun}State" for noun in _NOUNS]
    contracts: dict[str, tuple[set[str], set[str]]] = {c: (set(), set()) for c in components}
    for component in components:
        fields = "\n".join(
            f"    /// <summary>Tuning value {n} for {component}.</summary>\n    public float Value{n};"
            for n in range(6)
        )
        put(
            f"Assets/Scripts/Components/{component}.cs",
            f"using Unity.Entities;\n\npublic struct {component} : IComponentData\n{{\n    public float Current;\n{fields}\n}}\n",
        )
    guids = {}
    for index in range(48):
        # The last eight give their component a second writer, the case that breaks builds.
        system = f"{_VERBS[(index + 3 * (index >= 40)) % 10]}{_NOUNS[index % 40]}System"
        path = f"Assets/Scripts/Systems/{system}.cs"
        writes = components[index % 40]
        reads = rng.sample([c for c in components if c != writes], 2)
        contracts[writes][0].add(system)
        for component in reads:
            contracts[component][1].add(system)
        helpers = "\n\n".join(
            f"    private static float Curve{n}(float t)\n    {{\n        // Designer-tuned response curve {n}.\n        float a = math.saturate(t * {rng.random():.4f}f);\n        float b = math.smoothstep({rng.random():.3f}f, 1f, a);\n        return math.lerp(a, b, {rng.random():.3f}f);\n    }}"
            for n in range(6)
        )
        guids[system] = put(
            path,
            f"""using Unity.Burst;
using Unity.Entities;
using Unity.Mathematics;

[BurstCompile]
public partial struct {system} : ISystem
{{
    [BurstCompile]
    public void OnUpdate(ref SystemState state)
    {{
        float dt = SystemAPI.Time.DeltaTime;
        foreach (var (target, first, second) in
                 SystemAPI.Query<RefRW<{writes}>, RefRO<{reads[0]}>, RefRO<{reads[1]}>>())
        {{
            float drive = Curve0(first.ValueRO.Current) - Curve1(second.ValueRO.Current);
            target.ValueRW.Current = math.max(0f, target.ValueRO.Current + drive * dt);
        }}
    }}

{helpers}
}}
""",
        )
    prefabs = []
    for noun in _NOUNS[:24]:
        script = guids[f"{_VERBS[_NOUNS.index(noun) % 10]}{noun}System"]
        prefabs.append(put(f"Assets/Prefabs/{noun}.prefab", _unity_objects([(noun, script)], rng)))
    objects = [(f"Crate ({n})", None) for n in range(160)] + [
        (f"SpawnPoint_{n}", rng.choice(list(guids.values()))) for n in range(40)
    ]
    put("Assets/Scenes/Arena.unity", _unity_objects(objects, rng))
    for noun in _NOUNS[:20]:
        body = "\n".join(
            f"            float4 layer{n} = tex2D(_MainTex, i.uv * {rng.random():.3f}) * _{noun}Ramp;"
            for n in range(30)
        )
        put(
            f"Assets/Shaders/{noun}Glow.shader",
            f"""Shader "Custom/{noun}Glow"
{{
    Properties
    {{
        _MainTex ("Base", 2D) = "white" {{}}
        _{noun}Ramp ("Ramp", Float) = 1.0
    }}
    SubShader
    {{
        Pass
        {{
            CGPROGRAM
            #pragma vertex vert
            #pragma fragment frag
            sampler2D _MainTex; float _{noun}Ramp;
            float4 frag(v2f i) : SV_Target
            {{
{body}
                return layer0;
            }}
            ENDCG
        }}
    }}
}}
""",
        )
    for noun in _NOUNS:
        for n in range(8):
            full = root / f"Assets/Art/{noun}/{noun.lower()}_{n:03}.png"
            full.parent.mkdir(parents=True, exist_ok=True)
            full.write_bytes(b"\x89PNG" + bytes(rng.getrandbits(8) for _ in range(60)))
    return GameProject("Assets/Scripts/Systems/ApplyHealthSystem.cs", contracts)


def _unity_objects(objects: list[tuple[str, str | None]], rng: random.Random) -> str:
    out = ["%YAML 1.1", "%TAG !u! tag:unity3d.com,2011:"]
    for index, (name, script) in enumerate(objects):
        go, transform, behaviour = 1000 + index * 10, 1001 + index * 10, 1002 + index * 10
        parts = [f"  - component: {{fileID: {transform}}}"] + (
            [f"  - component: {{fileID: {behaviour}}}"] if script else []
        )
        out.append(
            f"--- !u!1 &{go}\nGameObject:\n  m_ObjectHideFlags: 0\n  serializedVersion: 6\n  m_Component:\n"
            + "\n".join(parts)
            + f"\n  m_Layer: 0\n  m_Name: {name}\n  m_TagString: Untagged\n  m_IsActive: 1"
        )
        out.append(
            f"--- !u!4 &{transform}\nTransform:\n  m_ObjectHideFlags: 0\n  m_GameObject: {{fileID: {go}}}\n  m_LocalRotation: {{x: 0, y: {rng.random():.6f}, z: 0, w: 1}}\n  m_LocalPosition: {{x: {rng.uniform(-90, 90):.4f}, y: 0, z: {rng.uniform(-90, 90):.4f}}}\n  m_LocalScale: {{x: 1, y: 1, z: 1}}\n  m_Children: []\n  m_Father: {{fileID: 0}}"
        )
        if script:
            out.append(
                f"--- !u!114 &{behaviour}\nMonoBehaviour:\n  m_ObjectHideFlags: 0\n  m_GameObject: {{fileID: {go}}}\n  m_Enabled: 1\n  m_Script: {{fileID: 11500000, guid: {script}, type: 3}}\n  m_Name:"
            )
    return "\n".join(out) + "\n"


def refactor_states(rounds: int = 12, seed: int = 5) -> list[dict[str, object]]:
    """A twelve-round refactor. Each state is what the lead needs the next teammate to know."""
    rng = random.Random(seed)
    tasks: dict[str, dict[str, object]] = {
        f"T{n:02}": {
            "title": f"Move {_NOUNS[n]} update into {_VERBS[n % 10]}{_NOUNS[n]}System",
            "status": "todo",
            "owner": rng.choice(["gameplay", "render", "tools"]),
            "files": [f"Assets/Scripts/Systems/{_VERBS[n % 10]}{_NOUNS[n]}System.cs"],
        }
        for n in range(24)
    }
    state: dict[str, object] = {
        "goal": "Split the monolithic GameLoop into ECS systems without changing behaviour.",
        "invariants": [
            "Determinism: fixed step 1/60",
            "No managed allocation in OnUpdate",
            "Save files from 0.9 must load",
        ],
        "tasks": tasks,
        "decisions": [],
        "build": {"status": "unknown", "errors": 0},
        "design_note": "\n".join(
            f"{n}. {_NOUNS[n % 40]} is owned by exactly one writer system; other systems read it through RefRO."
            for n in range(60)
        ),
    }
    states = [json.loads(json.dumps(state))]
    for number in range(1, rounds):
        for key in rng.sample(sorted(tasks), 2):
            tasks[key]["status"] = rng.choice(["doing", "done"])
        state["decisions"].append(
            {
                "round": number,
                "choice": f"{_NOUNS[number]} writes happen before reads",
                "why": "one-frame lag broke the replay test",
            }
        )  # type: ignore[union-attr]
        state["build"] = {"status": rng.choice(["green", "red"]), "errors": rng.randint(0, 9)}
        states.append(json.loads(json.dumps(state)))
    return states


def routine_prompt(render: int) -> str:
    """One rendering of a badly laid out routine prompt. Only the live values differ."""
    rules = "\n".join(
        f"- Rule {n}: when a {_NOUNS[n % 40].lower()} report lacks a repro, ask for {_NOUNS[(n * 7) % 40].lower()} logs before assigning it."
        for n in range(60)
    )
    return f"""# Bug triage routine
Current time: 2026-03-{1 + render // 24:02} {render % 24:02}:00:00
Run id: r-{100 + render}
Unread reports: {(render * 7) % 23}

You triage incoming bug reports for the studio.

## Rules
{rules}

## Output
Post one line per report: id, severity, owner, next step. If nothing is new, say "Nothing new".
"""


@dataclass(frozen=True)
class ToolWorld:
    """A catalogue, and how likely a session is to need each tool. The audit never sees the odds."""

    catalog: list[dict[str, object]]
    odds: dict[str, float]


def tool_world(seed: int = 21) -> ToolWorld:
    """Six servers and 72 tools: a few used daily, some now and then, most hardly ever."""
    rng = random.Random(seed)
    catalog: list[dict[str, object]] = []
    odds: dict[str, float] = {}
    for server in ("files", "tickets", "calendar", "analytics", "assets", "deploy"):
        for n in range(12):
            name = f"{server}_{_VERBS[n % 10].lower()}_{_NOUNS[(n * 7 + len(server)) % 40].lower()}"
            fields = {
                f"{_NOUNS[(n + k) % 40].lower()}_{k}": {
                    "type": rng.choice(["string", "number", "boolean"]),
                    "description": f"The {_NOUNS[(n + k) % 40].lower()} to use. Leave empty for the default.",
                }
                for k in range(rng.randint(2, 14))
            }
            catalog.append(
                {
                    "name": name,
                    "server": server,
                    "description": f"{_VERBS[n % 10]} the {_NOUNS[(n * 7 + len(server)) % 40].lower()} in {server}. "
                    "Returns the changed record. Fails if the record is locked by another user.",
                    "inputSchema": {"type": "object", "properties": fields},
                }
            )
            odds[name] = (
                0.85 if n == 0 and server in ("files", "tickets") else 0.25 if n < 2 else rng.uniform(0.0, 0.04)
            )
    return ToolWorld(catalog, odds)


def team_transcript(seed: int = 3, log_lines: int = 600) -> list[dict[str, object]]:
    """A working day for two routine bots and five builders, with habits that waste tokens.

    ``log_lines`` sets how much raw log the builder pastes. A small value models a team that
    already trims its logs, which removes the easiest saving.
    """
    rng = random.Random(seed)
    events: list[dict[str, object]] = []
    base = 1_772_400_000  # an arbitrary fixed Monday

    def add(session: str, agent: str, kind: str, text: str, ts: float, **extra: object) -> None:
        events.append({"session": session, "agent": agent, "kind": kind, "text": text, "ts": ts, **extra})

    # Hourly triage: 24 wakes, 19 of which find nothing.
    for hour in range(24):
        ts, session = base + hour * 3600, f"triage-{hour:02}"
        add(session, "triage", "system", routine_prompt(hour), ts, routine="triage")
        add(session, "triage", "assistant", "list_reports(since=last_run)", ts + 2, routine="triage")
        busy = hour % 5 == 4
        add(
            session,
            "triage",
            "tool",
            json.dumps([{"id": hour, "title": "Crash when loading save"}]) if busy else "[]",
            ts + 4,
            tool="tracker",
            routine="triage",
        )
        add(
            session,
            "triage",
            "assistant",
            f"Report {hour}: high, gameplay, needs a save file from the reporter." if busy else "Nothing new.",
            ts + 6,
            routine="triage",
        )

    # A burst of player feedback: 30 event-triggered runs, 60 seconds apart, all with work to do.
    for number in range(30):
        ts, session = base + 200_000 + number * 60, f"feedback-{number:02}"
        add(session, "feedback", "system", routine_prompt(number * 5 + 1), ts, routine="feedback")
        add(
            session,
            "feedback",
            "user",
            f"Player report {number}: the {_NOUNS[number]} bar flickers after a reload.",
            ts,
            routine="feedback",
        )
        add(
            session,
            "feedback",
            "assistant",
            f"Filed as {_NOUNS[number].lower()}-ui-{number}, medium, owner render.",
            ts + 5,
            routine="feedback",
        )

    log = game_log().text
    log_excerpt = "\n".join(log.split("\n")[1400 : 1400 + log_lines])
    source = "\n".join(
        f"public float Tune{n}(float x) => x * {rng.random():.5f}f + {rng.random():.5f}f; // {_NOUNS[n % 40]} response"
        for n in range(180)
    )
    bots = ["builder", "gameplay", "render", "tools", "qa"]
    system = "You are the {} bot on a game team. Work in small steps, verify, and report.\n" + "\n".join(
        f"Policy {n}: {_NOUNS[n % 40]} changes need a test and a reviewer." for n in range(50)
    )
    for offset, bot in enumerate(bots):
        session, ts = f"{bot}-main", float(base + 90_000 + offset)
        step = 0

        def tick(ts: float = ts) -> float:
            nonlocal step
            step += 1
            return ts + step * 20

        add(session, bot, "system", system.format(bot), tick())
        add(session, bot, "user", "Split GameLoop into systems. Keep behaviour identical.", tick())
        if bot == "builder":
            add(session, bot, "assistant", "shell(build.sh)", tick())
            add(session, bot, "tool", log_excerpt, tick(), tool="shell")
        else:
            # The builder pastes its raw log to every teammate.
            add(session, bot, "relay", "Build output from my last run:\n" + log_excerpt, tick(), sender="builder")
        own = source.replace("Tune", f"{bot.title()}Tune")
        for turn in range(14):
            add(
                session,
                bot,
                "assistant",
                f"Certainly, I'd be happy to help with that. Step {turn}: edit {_NOUNS[turn]} and run the {bot} checks.",
                tick(),
            )
            if turn in (1, 6, 11):  # re-reads one large file, with one line changed
                add(session, bot, "tool", own.replace(f"Tune{turn}(", f"Tune{turn}v{turn}("), tick(), tool="read_file")
            elif turn % 4 == 0:
                peer = bots[(offset + turn // 4 + 1) % 5]
                status = f"Status from {peer}, step {turn}:\n" + "\n".join(
                    f"- {_NOUNS[(turn + n) % 40]}: {'done' if n % 2 else 'in progress'}, owner {bots[n % 5]}, next: verify {_VERBS[n % 10].lower()} path"
                    for n in range(24)
                )
                add(session, bot, "relay", status, tick(), sender=peer)
            else:
                add(
                    session,
                    bot,
                    "tool",
                    f"{rng.randint(3, 40)} checks passed for {bot} step {turn}",
                    tick(),
                    tool="shell",
                )
        add(session, bot, "assistant", f"{bot} finished its part. All checks pass.", tick())
    return events
