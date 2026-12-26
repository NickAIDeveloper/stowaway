# Security policy

## Reporting a vulnerability

Please do not open a public issue for a security problem.

Report it privately with GitHub Security Advisories:

[Report a vulnerability](https://github.com/NickAIDeveloper/stowaway/security/advisories/new)

Include what you found, the version or commit, and the smallest input that shows it. Remove secrets and private data from anything you attach.

We will acknowledge the report, say whether we can reproduce it, and credit you in the advisory if you want that. Please give us time to publish a fix before you disclose it.

## Scope

In scope:

- The command line tools in `scripts/`
- The skill, the bot instructions, and the setup notes in this repository
- The GitHub Actions workflow

Out of scope:

- Findings that need a file you already control to be hostile in a way the tools document, such as a log that is not a log. The tools treat logs, transcripts, and saved state as untrusted data, and they say so.
- The separate project [ph4ntonn/Stowaway](https://github.com/ph4ntonn/Stowaway), which is not this repository.

## Supported versions

Security fixes go to the latest release. Older tags are not patched separately.
