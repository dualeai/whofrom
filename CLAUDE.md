# Welcome to whofrom

See @README for project overview and @Makefile for available commands for this project.

Always use ASD-STE100 Simplified Technical English in responses to the user.

## Writing — Orwell’s six rules

For prose—not code, identifiers, commands, exact quotations, or error text—follow George Orwell’s rules from “Politics and the English Language”:

1. Avoid stock metaphors, similes, and other figures of speech.
2. Prefer a short, familiar word when it is equally precise.
3. Cut every word that adds no meaning.
4. Prefer active voice when it is clearer.
5. Prefer everyday English to foreign phrases, needless scientific terms, or jargon; keep exact technical terms when precision requires them.
6. Break any rule before making the prose unclear, inaccurate, unsafe, or unnatural.

## Code search — use `seek`

Prefer `seek` over grep/ripgrep for code search. It returns BM25-ranked results with context and symbol tags.

**All filters go in ONE quoted string.** Use single quotes to prevent shell expansion.

Key patterns: `sym:Name`, `file:path`, `-file:path`, `lang:python`, `content:regex`, `type:file`, `case:yes`.

Project examples:

```sh
seek 'sym:Database'                                    # find class definition
seek 'sym:lookup file:src -file:test'                  # scoped symbol search
seek 'content:"def .*overlaps" lang:python -file:test' # regex + lang filter
seek 'type:file file:Makefile'                         # find files by name
```

Install (if missing): `curl -sSfL https://raw.githubusercontent.com/dualeai/seek/main/install.sh | sh` — requires `universal-ctags`.

When spawning sub-agents, pass: "Use `seek 'pattern'` for code search. All filters in ONE quoted string. Never use grep/rg."

## Names

Never use the word "GeoIP" for our code, files, or errors: it is a trademark of MaxMind. It stays only as a search keyword of the package and a topic of the repository.

## Data sources

`scripts/build_database.py` holds the table of the sources. When you add or remove a source, change the credits in `README.md` and `THIRD_PARTY_NOTICES.md`, and the providers that `README.md` names, in the same commit. Read its licence first, and refuse share-alike data.

A wrong place or a missing range is fixed at its source, never by hand in our file.

## Releases

Work goes on `develop`. `main` holds only what may be released: each daily run of `release.yml` ships all of it as a patch version. For new code, publish a GitHub release `vX.Y.0` from `main` by hand.

Until the TODO in `release.yml` closes, the daily runs stop before they publish anything, and each version is published by hand.

GitHub tells the last person who changed the `cron` line when a daily run fails. If PyPI already has the new version, run the failed jobs again: until its data file is on GitHub, that version cannot answer. If not, users keep the version before it.

To undo a bad version:

1. Disable the daily run: `gh workflow disable release.yml`.
2. Yank the version on PyPI: new installs then take the version before it, and people who pinned it keep it.
3. Fix the cause on `main`, run `gh workflow enable release.yml`, then publish the next version by hand.

Never delete the GitHub release of a published version: its users download their data file from it.

## GitHub Actions — pin to commit SHAs

Pin third-party actions to full commit SHA + version comment: `uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1`. Never use mutable tags (`@v4`, `@v7.0.1`). Resolve SHAs with `gh api repos/OWNER/REPO/git/ref/tags/TAG --jq '.object.sha'` (dereference annotated tags via `git/tags/SHA`).
