# Using Stowaway with pstack

[pstack](https://github.com/cursor/plugins) is Lauren Tan's set of engineering skills for coding agents. This note was written against version 0.15.51. Stowaway is an independent project. It is not part of pstack, and is not endorsed by its author.

pstack decides how an agent works. Stowaway decides what is worth carrying between agents, and what that costs. Install either one alone, or both.

## Who does what

| Moment | pstack | Stowaway adds |
|---|---|---|
| Large output is coming | `principle-guard-the-context-window` sends it to a subagent | `route delegate` prices that choice. For a small job, staying put is cheaper |
| Fanning out | `swarm` runs the workers and merges one report | `handoff` sends each worker the change since last time, and checks by hash that it landed |
| A skill keeps growing | `no-prose` replaces prose with checks | `lint-cache` finds the lines that break the cache |
| Claiming a saving | `principle-explain-the-number` asks what the number means | `profile` re-prices the transcripts, with its assumptions printed |
| Finishing | `principle-prove-it-works` checks the real artifact | The digest audit and the state hash play that part for context, within their stated limits |
| Picking up later | `recall` rebuilds context from history | `handoff receive --full` prints exact state without rereading history |

## When they disagree

pstack wins on quality. If a pstack step wants a second reviewer, a test, or the full source of a file, spend the tokens. Stowaway removes repeated text. It does not remove checks.

## One way to combine them

1. Start the job in `poteto-mode`.
2. Before each fan-out, run `route delegate` with rough numbers.
3. Workers send `handoff` envelopes. Logs go through `distill-logs` first.
4. When the job ends, run `profile` on its transcripts and give the top fix to `reflect`.
