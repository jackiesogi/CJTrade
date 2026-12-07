# Contributing to CJTrade

Thanks for helping. This is a short guide; `AGENTS.md` §11 has the full
rules and `ref/TOOLS.md` lists every command.

## Set up

```sh
git clone https://github.com/jackiesogi/CJTrade
cd CJTrade
uv sync
uv run pre-commit install
uv run pytest            # unit and integration tests; no broker account needed
```

Python 3.12 or newer, and [uv](https://docs.astral.sh/uv/). The tests run on
ArenaX with recorded prices, so they need no network and no credentials.

**Never run a test or command that places real orders** (for example
`--cjshell-broker=sinopac`) unless you mean to. Set `SINOPAC_SIMULATION=y` to
use Sinopac's sandbox.

## Before you open a pull request

- Open an issue first for anything large, so we can agree on the approach.
- Add or update tests for what you change. A bug fix comes with a test that
  fails without it.
- Run `uv run pytest` and `uv run pre-commit run --all-files`.
- If you change a command, a flag or a behaviour, update the docs in `doc/`
  and any README example. `uv run python scripts/check_readme_examples.py`
  checks that the README commands still start.
- Use inclusive language in code and docs (allowlist, denylist, primary,
  replica).

## Branches, commits and pull requests

- **Branch**: `type/short-desc` from the latest `master`, with `type` one of
  `feat`, `fix`, `docs`, `chore`, `refactor`, `test`, `poc`. One topic per
  branch.
- **Commit message**: an imperative subject of about 5 to 12 words with no
  trailing period and no `type:` prefix. A body of at most 3 lines, wrapped at
  72 columns, that says what changed and why.
- **Pull request title**: `[type]: Sentence in plain English`, for example
  `[fix]: Print --help before arenaxd sets anything up`.
- **Pull request description**: the template asks for a short summary, then
  `### Changes`, `### Notes` and `### Before merging`.
- PRs are merged with a merge commit (no squash, no rebase).
- [CodeRabbit](https://coderabbit.ai) reviews pull requests. While the repository has
  fewer than 10 stars it does not start by itself: comment `@coderabbitai review`
  on your PR. Its comments are suggestions; a maintainer makes the call.

## Reporting bugs and security issues

Use the issue templates for bugs and feature requests. Report a
vulnerability privately, as described in [SECURITY.md](SECURITY.md).

By contributing you agree that your work is released under the
[MIT license](LICENSE) and that you follow the
[Code of Conduct](CODE_OF_CONDUCT.md).
