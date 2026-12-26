# Architecture

How Stowaway works, why the maths says so, and whose work it builds on.

## The shape of it

```mermaid
flowchart TD
    U[Usage by bot and routine] --> T[triage: which bots to read]
    T --> P[profile: replay and charge the sender]
    T --> Q[fleet: routines that wake for nothing]
    P --> R{Waste above 5%?}
    R -- no --> S[One line, then stop]
    R -- yes --> C[Chief of Staff approves or asks the owner]
    Q --> C
    C --> F[Fix at the origin]
    F --> D[distill-logs, distill-manifest, handoff]
    F --> L[lint-cache, surface]
    F --> W[Next week: profile against the baseline]
    W --> T
```

| Module | Job |
|---|---|
| `fare.py` | The price model. Every trade in this document is a function here |
| `tokens.py` | Counts tokens, exactly with `tiktoken` or by estimate |
| `transcripts.py` | Reads transcripts, including native Grok Bot pages, and works out who sent relayed text |
| `replay.py` | Bills a session call by call and charges each block's origin |
| `waste_profiler.py` | Finds waste, applies each fix as an edit, and prices it again |
| `team_oversight.py` | Chooses which bots to read, and audits routines |
| `surface_audit.py` | Weighs tool definitions and skill descriptions |
| `context_distiller.py` | Digests logs and checks the digest |
| `alarms.py` | The audit's own detector of failures and warnings |
| `project_graph.py` | Slices code and scenes to a budget |
| `merkle.py` | Sends state changes, and checks where they land by hash |
| `cache_linter.py` | Finds text that breaks the prompt cache |
| `cli.py` | One command for each of these |
| `entry.py` | Starts `cli.py` when installed with pip |

Everything uses one price model, in `fare.py`. The tools differ in what they cut. They agree on what a token costs.

## What a token costs

Let `m` be the price of an uncached input token and `h` the price of a cached one, with `rho = h/m`. Let `q` be the chance that the cache survives until the next call. Carrying one token through one more call costs, in units of `m`:

```text
kappa = q * rho + (1 - q)
```

A token that rides `N` calls costs one full read and `N - 1` carried reads:

```text
F(N, q) = 1 + (N - 1) * kappa
```

At grok-4.7 list prices `rho` is 0.25. A token that rides 40 calls costs 10.75 times its sticker price if the cache always survives, and 40 times if it never does. Two levers follow: put less on board, and keep the prefix stable. Most tools pull only the first.

There is also a cliff. A request that reaches 200,000 prompt tokens is billed at double rate for all its tokens, so the last token before the line can be the most expensive one in the job.

### Order a prompt by how often its parts change

If blocks sit in the order 1 to `n`, and block `i` has length `L` and stays the same with probability `s`, the expected cached length is:

```text
E = sum over i of  L_i * (s_1 * s_2 * ... * s_i)
```

Swap two neighbours and compare. Block `a` belongs before block `b` when `L_a * s_a / (1 - s_a)` is larger. Sorting by that index gives the best order. This is the exchange argument Smith used for job scheduling in 1956. A test checks it against every permutation of 60 random prompts.

### Paste it, or point to it

A body of `B` tokens sent to a teammate rides along for all of that teammate's remaining calls. A pointer rides instead, and costs an extra call if it is opened. `ship_or_point` returns the opening probability at which the two bills are equal. You rarely know the real probability. You usually know which side of 90% it is on, and that is enough to decide.

### Delegate, or stay put

Working inline leaves tool output in the lead agent's context for the rest of its session. A worker pays to start up, does the work in a small context, and returns a report. `delegation` writes out both bills. It prices tokens only. Several papers below find that one agent is often better at the task as well, so treat "inline" as the default and not as a failure.

### Remove it, or carry it

Removing `R` tokens and leaving a digest of `d` tokens rebuilds the cache for the `S` tokens behind them. It pays only if more than this many calls remain:

```text
N* = (1 - kappa) * (d + S) / (kappa * (R - d))
```

This is known work, credited below. It is here because tools that delete old context without asking can raise the bill.

### Pin a tool definition, or load it when needed

A tool definition of `t` tokens is sent with every call, used or not. Deferring leaves a stub of `r` tokens and adds a call that re-reads the context `C` in the sessions that need the tool, with probability `p`. If `L` calls remain once it is loaded:

```text
pin   = t * N * kappa
defer = r * N * kappa + p * (t * F(L) + lookup output + kappa * C)
```

`surface` works this out for every tool, using how often your transcripts show it in use and how early. A tool used first thing every day stays pinned. A large one used once a month does not. An estimate from a few sessions is a weak reason to take a tool away, so a tool that was called is deferred only when its use is below the break-even with 95% confidence (the one-sided Wilson bound), and never when every session used it. The total has to cover the search tool that deferring needs, or nothing is deferred. This assumes your platform lets you choose. Many already defer some tools, and there the report tells you which to disconnect.

### How often should a routine wake?

If useful events arrive at random at rate `r` per hour, a run costs `c`, and an hour's delay costs `v`, the cheapest interval is:

```text
T* = sqrt(2c / (v * r))
```

`r` comes from the share of runs that found nothing. Nobody knows `v`, so `fleet` solves for it and asks: is hearing an hour sooner worth this much to you? Where the platform offers an event trigger, that beats any interval.

## Charging the sender

```mermaid
flowchart LR
    B[builder] -- pastes a log --> G[gameplay]
    B -- same log --> Q[qa]
    G --> G2[carries it for 20 calls]
    Q --> Q2[carries it for 15 calls]
    G2 -. charged to .-> B
    Q2 -. charged to .-> B
```

The replay walks each session call by call, tracks how much of the prompt is still cached, and splits the cost across the blocks in the prompt. Each block has an origin: a tool, a user, or a teammate. Charges for relayed text go to the teammate who sent it. The charges add up to the bill exactly, and a test checks that.

The bill keeps a running total for each origin, so a session's cost is worked out in one pass. A 4,000-call session that took about 4 seconds in the first version takes under a tenth of a second.

Grok Bot transcripts carry no times, no system prompt, and no tool definitions. Without times the replay assumes the cache survives between calls. Without the rest it under-counts what each call re-reads. So the bill comes out too low, and a saving quoted as a percentage can look larger than it is.

Fixes then run in a fixed order. Each one edits the transcript text, including the pointer or digest that replaces something, and the replay prices the result again.

```mermaid
flowchart LR
    A[Bill today] --> W1[empty wakes] --> W2[prefix busts] --> W3[raw logs] --> W4[duplicates] --> W5[relay bloat] --> W6[filler] --> Z[Bill after]
```

A log that is both duplicated and undigested is counted once. A fix that comes out negative is dropped. The order affects how the total is divided between fixes, and the report says so.

## Handoffs checked by hash

```mermaid
sequenceDiagram
    participant S as Sender
    participant H as Shared hold
    participant R as Receiver
    S->>H: long text, stored under its SHA-256
    S->>R: base hash, changed paths, next hash
    alt receiver holds the base
        R->>R: check each path holds the value being replaced, apply, hash the whole state
        R->>R: hash equals next, so print verified and exit 0
    else receiver holds something else
        R->>R: apply nothing, list the changes, exit 3
        R->>S: ask for a keyframe, or receive the skipped update
    end
```

State is JSON. Each operation carries the hash of the value it replaces, so the check is per path. A receiver that does not hold the delta's base is stopped, because it may have skipped an update, and its own state cannot show that. With `receive --merge`, changes to different paths from the same base can both land, and a change to the same path is refused. A merge prints that it does not match the sender and exits 3, unless its hash happens to equal the sender's. A list counts as one path, because an index means something else after an insert.

Long strings go to a content-addressed folder and the state keeps a pointer. Pointers arrive in messages, so they are treated as untrusted: only a 64-character hash is accepted, and the content is hashed again on reading.

## Digests that fail closed

```mermaid
flowchart LR
    L[Raw log] --> T[Group lines by shape] --> D[Digest]
    L --> E[Second detector collects evidence]
    D --> A{All recognised evidence in the digest?}
    E --> A
    A -- yes --> O[Return digest]
    A -- no --> K[Return raw log]
```

Two detectors decide what counts as evidence. `severity` in `context_distiller.py` uses patterns, and the digest is built from its answers. `alarm` in `alarms.py` uses a word list and token rules, shares no pattern with it, and is broader. A line that only `alarm` objects to is printed as a `check`.

The audit first asks `alarm` alone. Every line it objects to needs one printed entry that holds all its words of four letters or more, and the entries must count at least as many problems as there are such lines. It then compares locations, diagnostic codes, exact counts, and quoted names on error lines. A count of zero, such as "0 warnings", is taken out of a line before it is judged, so it cannot excuse an error beside it.

The first version had one detector, which the audit reused. A reviewer planted six failures in a log. The digest lost all six and still said "audit passed". Those lines are now tests. On the public logs, the old digest had also filed more than 300 failed logins from one system log under lines not shown.

Limits remain. A failure worded in a way that neither detector knows is counted with the routine lines. So the verdict reads "audit passed for recognised failures", and says how many other lines are not shown. The two parts of the audit share the patterns that strip clocks and read locations. Bare numbers are printed as a list or a range and are not audited. A failed result such as "BUILD FAILED" is printed once, without a count. A line over 2,000 characters is cut if it is routine, and makes the tool return the raw log if it reports trouble.

A digest is offered only for text that looks like the output of a run. The first version also folded file listings and pages an agent had asked to read. We found that by auditing a real bot. A log left alone costs tokens. A page folded loses facts.

## Big projects at the right detail

A game engine draws near things in full and far things cheaply. The slicer does the same with files. It builds a graph of references, scores each file by a random walk that restarts at the files you named, and buys detail (name, outline, source) where it adds the most per token.

Before spending anything it prints the contracts: for each component near your files, which systems write it and which read it. If the required part alone exceeds the budget, the result says so. It is never trimmed in silence.

How much an outline is worth compared with source is our judgement. It is not a measurement.

## What we borrowed vs. what is novel

Stowaway is a combination and an extension. The parts below were worked out by other people. We combined them, and added the pieces in the second table.

### Borrowed, with thanks

| Idea | From | Where it is used |
|---|---|---|
| Shorter context can cost more once the cache is counted | Yang et al. 2026; Jia et al. 2026 | `route evict`, a static break-even |
| A cache may expire while an agent waits | Khailo 2026 | `survival` in `fare.py` |
| Put changing text last | Lumer et al. 2026 | `lint-cache` |
| Sort by an exchange argument | Smith 1956 | the ordering rule in `fare.py` |
| Wake at the square root of cost over value | Harris 1913 | `fleet` |
| Tool definitions are a large and avoidable cost | Pan et al. 2026; Chen and Shi 2026 | `surface` |
| Byte changes that break the cache in silence | Mao 2026 | `surface --against` |
| Hash trees and content addressing | Merkle 1987; Git | `handoff` |
| Removed text stays reachable by a pointer | Kim et al. 2026 | the shared hold |
| Lines grouped by template | He et al. 2017 (Drain) | `distill-logs` |
| Repository graphs, random walks, knapsack with a multiplier | Ouyang et al. 2024; PageRank; Hamri and Talgam-Cohen 2026 | `distill-manifest`, `route budget` |
| One agent is a strong default | Chen et al. 2026; Ruiz Luyten et al. 2026; Yuan et al. 2026 | rule 2 of the skill |

### Added by Stowaway

To our knowledge, in the sources we reviewed up to 27 December 2026, these are new:

| Invention | What it does | How it is checked |
|---|---|---|
| Fares charged to the origin | Charges a token's whole trip, in every session it entered, to the teammate who sent it. If the sender is not recorded, it is found by matching the text to what other bots wrote | Charges add up to the bill exactly |
| Compression that can refuse | A digest is compared with its source by a second pass, and withdrawn if evidence it recognises is missing | Planted errors, and 16 public logs |
| State deltas with conflict detection | Sends only changed paths. A result is called verified only when its hash equals the sender's. A skipped update is stopped. Separate edits can be merged on request, and clashing ones are refused | Rebuilt exactly over 12 rounds |
| Break-even for each kind of cargo | One price model answers paste or point, delegate or stay, keep or remove, pin or defer | Compared with call-by-call bills |
| Schedules priced as a question | Turns a routine's history into "this schedule makes sense only if an hour's notice is worth this much" | Checked by simulation |
| Fixes that are re-priced in turn | Edits the transcripts, bills them again, drops any fix that costs money, and compares with last week | No saving is counted twice |
| Contracts before code | A project slice prints which systems write and read each component before spending its budget | Planted couplings |
| A native overseer | Triage, evidence, origin, approval, and follow-up, run by one bot beside a Chief of Staff, with a charter under 80 tokens for everyone else | [TEAM_INSTRUCTIONS.md](bot/TEAM_INSTRUCTIONS.md), with tests on its size |

"New" here means the use, not the ingredients. If you know of earlier work that does one of these, open an issue and we will credit it.

## Tools that did parts of this first

- [token-optimizer](https://github.com/alexgreensh/token-optimizer) finds hidden token use in coding agents, and includes a fleet auditor.
- [RTK](https://github.com/rtk-ai/rtk) filters command output before the agent sees it.
- [context-mode](https://github.com/mksglu/context-mode) keeps tool output in a sandbox with search.
- [Headroom](https://github.com/headroomlabs-ai/headroom) compresses tool output, logs, and files.
- [TokenEconomizer](https://github.com/microsoft/TokenEconomizer) controls coding agent cost from past experience.
- [pstack](https://github.com/cursor/plugins) sets working discipline for a single agent. See [PSTACK_COMPANION.md](PSTACK_COMPANION.md).

We have not benchmarked against them, and make no claim to beat them.

## Papers

Titles, authors, and dates were checked on arXiv or Crossref on 26 and 27 December 2026. Most of the 2026 papers are preprints. Notes say what we took from each. No note means background.

### 2026

- Zerui Yang et al. [Context Has a Price: Adding and Removing Context for LLM Coding Agents under Prefix Caching](https://arxiv.org/abs/2611.22238). 2026-11. Shorter context can raise cost. The reason `route evict` exists.
- Haoxuan Jia et al. [Mark Now, Sweep Later: Scheduling Context Edits under Prefix Caching in LLM Agents](https://arxiv.org/abs/2612.28038). 2026-12. LazySweep, a proven rule for when to sweep. We use only the static break-even and do not claim it.
- Maxim Khailo. [Keeping the Cache Warm Pays: Keepalive Economics for Agentic Workloads](https://arxiv.org/abs/2607.19214). 2026-07. Prices idle gaps against cache lifetime. Our survival term follows this.
- Elias Lumer et al. [Don't Break the Cache: An Evaluation of Prompt Caching for Long-Horizon Agentic Tasks](https://arxiv.org/abs/2601.06007). 2026-01. Measured caching on agent tasks, and advises putting changing text last.
- Bing Dai and Junlin Liu. [Frames: The Prompt Cache as a Third Category of Agent Context, Beside Memory and Skills](https://arxiv.org/abs/2612.25352). 2026-12. Replays recorded traffic to price a policy before shipping it. The closest work to our replay.
- Abhishek Malvankar and Paul Castro. [Residency Is Not Enough: Where Agent Prompts Lose the Prefix Cache, and What the Serving Layer Can Recover](https://arxiv.org/abs/2612.11419). 2026-12. Where agent prompts lose the cache.
- Akshat Valse, Mahdi Samani and Ali Jannesari. [Prefix-Cache Thrashing: Stability Limits and Admission Control in LLM Agent Serving](https://arxiv.org/abs/2612.29390). 2026-12. What happens to the cache when many agents share a server.
- Ruoling Qi et al. [Just Redefine the Portal: Freeing Agent Context Management from Prefix-Cache Awareness](https://arxiv.org/abs/2612.19499). 2026-12. A different answer: change the serving layer so edits stay cheap.
- Zezhou Wang et al. [CoKV: Accelerating Multi-Agent Serving with KV Page Ownership](https://arxiv.org/abs/2612.23532). 2026-12. Shared cache pages between agents, inside the server.
- Hung-Chun Lin et al. [AttuneKV: Receiver-Aware KV-Cache Handoff for Efficient Multi-Agent Inference](https://arxiv.org/abs/2612.37607). 2026-12. Handing over cache between agents, inside the server.
- Janghoon Lee. [Protocol Compression Changes Which Party Pays: Bilateral Cost in Cross-Organization LLM Agent Communication](https://arxiv.org/abs/2609.06129). 2026-09. Asks who pays when two organisations exchange compressed messages. We ask it inside one team.
- Xiaobo Chen et al. [What Survives Preregistered Testing in Multi-Agent Handoffs?](https://arxiv.org/abs/2612.04274). 2026-12. No handoff format was reliably better, and one agent was the cheapest design. Why rule 2 of the skill is rule 2.
- Max Ruiz Luyten et al. [What Do Additional Agents Buy? A Controlled Comparison of Single- & Multi-Agent Systems](https://arxiv.org/abs/2612.28759). 2026-12. On the newest models tested, one agent matched or beat teams.
- Yishuo Yuan et al. [When to Use Subagents](https://arxiv.org/abs/2609.19759). 2026-09. Subagents help loosely joined work and hurt tightly joined work.
- Junlin Wang et al. [Test-Time Compute Scales Better with Parallel Agent Teams](https://arxiv.org/abs/2611.09798). 2026-11. The other side: many small teams in parallel beat one large team.
- Lingwei Gu and Jimmy Lin. [Delegent: A Multi-Agent Harness That Reduces Cost without Sacrificing Performance](https://arxiv.org/abs/2611.33098). 2026-11. A strong lead with a cheap helper. The `--worker-price` case.
- Yuning Yang et al. [MARGENT: Measuring the Marginal Value of Delegation in Agentic Systems](https://arxiv.org/abs/2612.33775). 2026-12. Measures the marginal value of delegating.
- Zezhong Ren et al. [When Is Context Reuse Worthwhile in Collaborative LLM Workflows?](https://arxiv.org/abs/2612.28039). 2026-12. When reusing context between agents is worth it.
- May Hamri and Inbal Talgam-Cohen. [ZEBRA: Zero-shot Budgeted Resource Allocation for LLM Orchestration](https://arxiv.org/abs/2605.20485). 2026-05. ZEBRA. `allocate_budget` uses the same knapsack and multiplier search.
- Yue Xu et al. [MeterRouter: Budget-Aware Dynamic Routing for Multi-Agent Systems](https://arxiv.org/abs/2611.34327). 2026-11. Learns routing under a budget. We use a formula instead.
- Aaron Shen and Alfred Shen. [A Cost Audit of Model Calls, Consensus and Review in an Open-Source Agent System](https://arxiv.org/abs/2612.40969). 2026-12. An audit of what review and consensus calls cost.
- Ritul Satish et al. [Beyond Token Savings: A Systematic Study of Context Compression in LLM Agents](https://arxiv.org/abs/2609.32961). 2026-09. Nearly 35,000 runs: fewer tokens need not mean faster or cheaper.
- Anton Sokolov. [Testing Context Compression for Long AI Agent Runs: An Evidence-Retention Benchmark](https://arxiv.org/abs/2612.22551). 2026-12. Compressors with equal savings keep anywhere from none to all of the evidence. The reason for the audit.
- Sungyeon Kim et al. [Recoverable Context Compression for Long-Horizon LLM Agents](https://arxiv.org/abs/2612.12493). 2026-12. Removed text stays reachable through an exact pointer. Our cargo hold applies this between teammates.
- Mohamad Salim et al. [Tokenomics: Quantifying Where Tokens Are Used in Agentic Software Engineering](https://arxiv.org/abs/2601.14470). 2026-01. Where tokens go in a multi-agent coding pipeline.
- Longju Bai et al. [How Do AI Agents Spend Your Money? Analyzing and Predicting Token Consumption in Agentic Coding Tasks](https://arxiv.org/abs/2604.22750). 2026-04. How coding agents spend, and how hard that is to predict.
- Weiwei Xu et al. [GRACE-Bench: Can Coding Agents Make Game Systems Work Together?](https://arxiv.org/abs/2612.34164). 2026-12. 31.7% of game submissions that passed every other check failed integration. The reason contracts print first.
- Wayne Chi et al. [GameDevBench: Evaluating Agentic Capabilities Through Game Development](https://arxiv.org/abs/2602.11103). 2026-02. A benchmark for building games with agents.
- Yijun Zhou et al. [UnityBench-Mini3D: Evaluating LLM Agents for 3D Game Development in Unity](https://arxiv.org/abs/2610.35980). 2026-10. The same for 3D games in Unity.

- Melissa Z. Pan et al. [HarnessTax: How Much Does the Harness Matter for Coding Agents?](https://arxiv.org/abs/2612.05657). 2026-12. The harness hardly moved success and moved cost by up to 2.1 times. Unused tool definitions are part of the bill. Why `surface` exists.
- Luzhuo Chen and Jiayu Shi. [An Empirical Cost Attribution of Context-Compression Gateways in Multi-Turn Coding Agents](https://arxiv.org/abs/2609.22114). 2026-08. Filtering tool definitions was the one compression lever that saved money every time.
- Yu Mao. [KVBytePack: Diagnosing Byte-Level Prompt-Cache Breaks and Modeling Byte-Exact KV-Cache Compression](https://arxiv.org/abs/2612.14019). 2026-12. Reordered JSON keys and timestamps drop cache hits without an error. `surface --against` looks for the first.
- Rong He. [Prefix Sharing Is a Sorting Problem](https://arxiv.org/abs/2609.13692). 2026-09. No single order of blocks is best across many different requests. A stated limit of our ordering rule.
- Xiaofan Bai et al. [SkillZip Pro Max: Bridging the Last Gap from Skill Compression to Real Billing Cost Savings for Self-Evolving Agents](https://arxiv.org/abs/2612.28833). 2026-12. Skill compression that counts the cache. We leave skill bodies alone and weigh only their catalogue lines.
- Felipe de Sant'Anna Paixão et al. [Hidden in Plain Sight: an Empirical Study about The Instruction Stacks of Coding Agents](https://arxiv.org/abs/2610.37332). 2026-10. In three of the agents studied, tool definitions were most of the request.
- Guilin Zhang et al. [Report: Progressive Disclosure of Agent Skills](https://arxiv.org/abs/2609.35692). 2026-09. Loading skills in stages. Why we do not advise deferring what already loads on demand.
- Darshan Tank and Baran Nama. [The Regression Tax: Decomposing Why Skills Help and Hurt LLM Agents](https://arxiv.org/abs/2607.22520). 2026-07. A skill can change behaviour just by being listed. A cost we do not price.
- Pratyay Banerjee and Ankit Chadha. [Routed Graph Handoff: Adaptive Format Selection for Multi-Agent LLM Delegation](https://arxiv.org/abs/2608.25277). 2026-08. Structured handoffs help on some tasks and not others. We send structure for state, and prose for reasons.
- Yisen Xi. [Communication-Mode Selection in Multi-Agent LLMs under Distributed Information](https://arxiv.org/abs/2612.32102). 2026-11. When agents should talk at all, and how.
- Pranav Varshney. [The Cost of Saying Hello: An Empirical Study of Handshake Overhead in AI Agent Communication Protocols](https://arxiv.org/abs/2610.30151). 2026-08. Measures what introductions between agents cost per capability.
- Arun Malik et al. [MCP vs CLI for AI Agents: A Comparative Analysis of Tool Integration Strategies for Autonomous Systems](https://arxiv.org/abs/2610.30157). 2026-07. Compares the two ways to give an agent tools. Our tools are a command line for this reason: no definitions to carry.
- Sajjad Khan. [Token Budgets: An Empirical Catalog of 63 LLM-Agent Budget-Overrun Incidents, with an Affine-Typed Rust Mitigation as a Case Study](https://arxiv.org/abs/2606.04056). 2026-06. 63 budget overruns, sorted by cause.
- Tianyu Fu et al. [Cache Engineering for Agents](https://arxiv.org/abs/2610.28577). 2026-10. Agents control their own active cache directly. They drop parts of it without editing the history or re-reading what they keep. That works inside the server. We can only shape the text.
- Hongqiu Ni et al. [TOPAS: Workflow-Aware Prefix-State Scheduling for Multi-Agent LLM Serving](https://arxiv.org/abs/2608.25523). 2026-08. Accepted for AAAI 2027. Schedules shared prefixes across a workflow, inside the server.
- Enbo Wang et al. [PAP-ACE: Intra-Round Early Stopping for Token-Efficient Reasoning in Search Agents](https://arxiv.org/abs/2612.35059). 2026-12. Stops a search agent's reasoning early. Works inside a turn, where we work between them.
- Mingxin Li et al. [Scaling LLM Agent Tool Access: The MCP Gateway](https://arxiv.org/abs/2607.15593). 2026-07. One gateway in front of many tool servers.
- Mingfei Zhang et al. [Plan or Retrieve First? A Scale Study of Tool Discovery Architectures](https://arxiv.org/abs/2610.19068). 2026-10. Compares ways to find a tool in a large catalogue. Deferring depends on this working.

We searched for 2027 work too. On the day of writing there is none to cite beyond papers already accepted for 2027 venues, such as Kim et al. and Ni et al. (AAAI 2027), and Xu et al. on GRACE-Bench (ICLR 2027).

### Foundations

- Ford W. Harris. [How Many Parts to Make at Once](https://doi.org/10.1287/opre.38.6.947). 1913, reprinted in Operations Research, 1990. The square-root rule behind the wake interval.
- Wayne E. Smith. [Various optimizers for single-stage production](https://doi.org/10.1002/nav.3800030106). Naval Research Logistics Quarterly, 1956. The ordering rule.
- Ralph C. Merkle. [A Digital Signature Based on a Conventional Encryption Function](https://doi.org/10.1007/3-540-48184-2_32). CRYPTO '87. Hash trees.
- Pinjia He, Jieming Zhu, Zibin Zheng and Michael R. Lyu. [Drain: An Online Log Parsing Approach with Fixed Depth Tree](https://doi.org/10.1109/ICWS.2017.13). ICWS 2017. Log templates.
- Nelson F. Liu et al. [Lost in the Middle: How Language Models Use Long Contexts](https://arxiv.org/abs/2307.03172). 2023-07. TACL 2024. Position in context matters.
- Cheng-Ping Hsieh et al. [RULER: What's the Real Context Size of Your Long-Context Language Models?](https://arxiv.org/abs/2404.06654). 2024-04.
- Ali Modarressi et al. [NoLiMa: Long-Context Evaluation Beyond Literal Matching](https://arxiv.org/abs/2502.05167). 2025-02. Long context degrades before it fills.
- Huiqiang Jiang et al. [LLMLingua: Compressing Prompts for Accelerated Inference of Large Language Models](https://arxiv.org/abs/2310.05736). 2023-10.
- Zhuoshi Pan et al. [LLMLingua-2: Data Distillation for Efficient and Faithful Task-Agnostic Prompt Compression](https://arxiv.org/abs/2403.12968). 2024-03.
- Yucheng Li et al. [Compressing Context to Enhance Inference Efficiency of Large Language Models](https://arxiv.org/abs/2310.06201). 2023-10. Prompt compression by a model. We avoid a model so the result can be checked.
- Yuling Shi et al. [LongCodeZip: Compress Long Context for Code Language Models](https://arxiv.org/abs/2510.00446). 2025-10. Compression for code.
- Tobias Lindenbauer et al. [The Complexity Trap: Simple Observation Masking Is as Efficient as LLM Summarization for Agent Context Management](https://arxiv.org/abs/2508.21433). 2025-08. Dropping old tool output did as well as summarising it.
- Yuan-An Xiao et al. [Reducing Cost of LLM Agents with Trajectory Reduction](https://arxiv.org/abs/2509.23586). 2025-09.
- Minki Kang et al. [ACON: Optimizing Context Compression for Long-horizon LLM Agents](https://arxiv.org/abs/2510.00615). 2025-10.
- Charles Packer et al. [MemGPT: Towards LLMs as Operating Systems](https://arxiv.org/abs/2310.08560). 2023-10.
- Prateek Chhikara et al. [Mem0: Building Production-Ready AI Agents with Scalable Long-Term Memory](https://arxiv.org/abs/2504.19413). 2025-04.
- Wujiang Xu et al. [A-MEM: Agentic Memory for LLM Agents](https://arxiv.org/abs/2502.12110). 2025-02. Memory outside the context window.
- Guibin Zhang et al. [Cut the Crap: An Economical Communication Pipeline for LLM-based Multi-Agent Systems](https://arxiv.org/abs/2410.02506). 2024-10. AgentPrune. Named redundancy between agents.
- Zhexuan Wang et al. [AgentDropout: Dynamic Agent Elimination for Token-Efficient and High-Performance LLM-Based Multi-Agent Collaboration](https://arxiv.org/abs/2503.18891). 2025-03.
- Mert Cemri et al. [Why Do Multi-Agent LLM Systems Fail?](https://arxiv.org/abs/2503.13657). 2025-03. How multi-agent systems fail.
- Yubin Kim et al. [Towards a Science of Scaling Agent Systems](https://arxiv.org/abs/2512.08296). 2025-12. When adding agents helps.
- Tengxiao Liu et al. [Budget-Aware Tool Use Enables Effective Agent Scaling](https://arxiv.org/abs/2511.17006). 2025-11.
- Isaac Ong et al. [RouteLLM: Learning to Route LLMs with Preference Data](https://arxiv.org/abs/2406.18665). 2024-06.
- Lingjiao Chen, Matei Zaharia and James Zou. [FrugalGPT: How to Use Large Language Models While Reducing Cost and Improving Performance](https://arxiv.org/abs/2305.05176). 2023-05.
- Charlie Snell et al. [Scaling LLM Test-Time Compute Optimally can be More Effective than Scaling Model Parameters](https://arxiv.org/abs/2408.03314). 2024-08. Spending compute where it pays.
- Lianmin Zheng et al. [SGLang: Efficient Execution of Structured Language Model Programs](https://arxiv.org/abs/2312.07104). 2023-12.
- Woosuk Kwon et al. [Efficient Memory Management for Large Language Model Serving with PagedAttention](https://arxiv.org/abs/2309.06180). 2023-09.
- In Gim et al. [Prompt Cache: Modular Attention Reuse for Low-Latency Inference](https://arxiv.org/abs/2311.04934). 2023-11. How prefix reuse works inside a server.
- Siru Ouyang et al. [RepoGraph: Enhancing AI Software Engineering with Repository-level Code Graph](https://arxiv.org/abs/2410.14684). 2024-10. Repository graphs help coding agents. Our slice is a soft version of its ego-graph.
- John Yang et al. [SWE-agent: Agent-Computer Interfaces Enable Automated Software Engineering](https://arxiv.org/abs/2405.15793). 2024-05. Tool output designed for the reader.
- Zhihan Jiang et al. [LILAC: Log Parsing using LLMs with Adaptive Parsing Cache](https://arxiv.org/abs/2310.01796). 2023-10. Log parsing with a model.

### Platform documentation

- [Grok Bot overview](https://docs.grok.com/grok-bot/overview), [how it works](https://docs.grok.com/grok-bot/how-grok-bot-works), and [skills and routines](https://docs.grok.com/grok-bot/skills-routines-and-automations)
- [Prompt caching](https://docs.grok.com/developers/advanced-api-usage/prompt-caching) and [prices](https://docs.grok.com/developers/pricing), read on 26 December 2026
