# Marketplace listing

Text and checks for sharing Stowaway as a Grok Bot template. Everything here is generic. It names no person, company, or project.

## Listing

| Field | Text |
|---|---|
| Name | Stowaway |
| Title | Token Economist |
| Tagline | Finds the tokens riding free in your agent team, and puts them off. |
| Category | Operations. Engineering also fits |
| Needs | Python 3.10+ on the bots' computer. No connectors, no keys |

**Description**

> Works beside your Chief of Staff to find where your agent team wastes context: pasted logs, repeated history, routines that wake for nothing, and prompts that break the cache. It checks usage first, reads only the bots that matter, and changes nothing without your yes. Open source.

**Try saying**

- "Run the audit"
- "Which of my routines wake for nothing?"
- "We are about to build a game. Plan the context"
- "Digest this build log"

**Honest limits to keep in the listing**

- Savings come from replays at list prices. Your plan's usage may fall by a different amount.
- The published figures are from synthetic workloads. Your team will differ.
- It asks before it changes anything, so nothing improves until you say yes.

## What travels with a template

| Included | Not included |
|---|---|
| Name, title, description, picture | Your computer and its files |
| Skills | Logins, keys, and connectors you added yourself |
| Routines | Conversations |
| Memories you leave in | The Python tools |

The tools do not travel, so the `getting-started-with-stowaway` skill asks to download them from the public repository. **Publish the repository first.** A template that points to a private repository cannot finish its setup.

## Before you publish

1. The repository is public, and its tests pass from a fresh clone. Release `v0.1.2` is tagged, because [getting-started.md](getting-started.md) clones that tag. Push the branch and the tag. Never upload the working folder with its `.git`.
2. `OWNER` is replaced with the real account in README.md and [getting-started.md](getting-started.md). The installed copies of the skills match.
3. The bot's instructions match [profile.json](profile.json).
4. The bot has no memory that names a person, company, project, private path, or chat. Remove any it has picked up.
5. The skill text has no private path. Use `<this repo>`, not the path on your computer.
6. The weekly routine is off, or you are content for each new owner to get it.
7. `getting-started-with-stowaway` is set as the getting-started skill.
8. `python3 -m unittest tests.test_docs` passes. It checks the repository for private paths, addresses, keys, and stray characters. To check for your own names too, list them one per line in a file outside the repository, and set `STOWAWAY_PRIVATE_TERMS` to its path.

## Publish

1. Ask the bot to "create a shareable copy of yourself". It uses the `export-bot-template` skill. Or open bot details, then Share, then Create a copy. On a phone the option is Share as Template.
2. Read the review card. Check every item in "Included" above.
3. Choose Publish, then Copy link. New template links are public.
4. Open the link from another account, add the bot, and finish its setup before you post the link.
5. To change it later, open the template's details and choose Update template.

## What we do not know

xAI's documentation covers sharing a template by link. We did not find a public description of how a template is chosen for the marketplace's own shelves, or a form to submit one. Reports from other sites are second-hand. Treat the link as the thing you publish, and ask xAI about a marketplace listing.

Sources, read on 27 December 2026: [Bots](https://docs.grok.com/grok-bot/bots) and [Templates for Grok Bot](https://x.ai/bot/guides/templates-for-grok-bot).
