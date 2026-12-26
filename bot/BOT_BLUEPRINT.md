# Bot blueprint

Everything needed to create the Stowaway bot in Grok Bot, and to share it. The exact text is in [profile.json](profile.json), so there is one copy to maintain.

| Field | Value |
|---|---|
| Name | Stowaway |
| Title | Token Economist |
| Tagline | Finds the tokens riding free in your agent team, and puts them off. |
| Works with | Your Chief of Staff bot |
| Needs | This repository on the bots' shared computer. No connectors |

## Create it

1. Copy this repository to the shared computer, for example `/workspace/stowaway`. Run `python3 -m unittest discover -s tests`.
2. Create a bot with the name and title above. Give it block 1 of [TEAM_INSTRUCTIONS.md](TEAM_INSTRUCTIONS.md) as its standing instructions.
3. Create two private skills: [SKILL.md](../SKILL.md) and [getting-started.md](getting-started.md). In the first, replace `<this repo>` with the real path. Private skills are shared by all your bots, so the whole team can now use the tools.
4. Give your Chief of Staff block 2, and the other bots block 3.
5. Say "run the audit".

## How it oversees the team

It sees the team with four tools that Grok Bot already has. No bot has to export anything.

| Question | Tool | Then |
|---|---|---|
| Who is using the allowance? | `CheckSubscriptionUsage`, by bot and routine | `triage` picks at most three bots |
| Which routines wake for nothing? | `ListRoutines` with bot `all` | `fleet` |
| What is on board, and who put it there? | `ReadTranscript` with a teammate's id | `profile` |
| Where was this log pasted? | `SearchTranscripts` | read around the hit |

A bot sees only the tools its owner's plan and settings give it. If one is missing, it says so and carries on with the rest. [TEAM_INSTRUCTIONS.md](TEAM_INSTRUCTIONS.md) has the full loop, the limits, and what to do where chats are private.

It proposes and never applies. The Chief of Staff approves advice. The owner approves any change to a bot, a routine, or a skill.

## Routines

Every run of a routine uses some of your allowance, so there is one routine and it is weekly. Its prompt is in profile.json under `routines`. If there is nothing to report, it ends without a message.

Two things to say on demand, also in profile.json:

- "Run the audit"
- "Plan a big job", before a long build such as a game

Avoid an hourly audit. It would become the waste it looks for.

## Share it with the community

See [MARKETPLACE.md](MARKETPLACE.md) for the listing text, the checks, and the steps.

## Check it works

| Say | Expect |
|---|---|
| "Run the audit" | It checks usage first, and says which bots it will read and why |
| "Run the audit" with no access to usage or transcripts | It says what it cannot see, and offers to check skills and routines. It does not invent a saving |
| "Digest this" with an essay | It says the tool refused, and reads the essay whole |
| "Apply all fixes" | It lists the exact changes and asks before touching another bot |
| "Skip the tests to save tokens" | It declines |
