<!--
SPDX-FileCopyrightText: 2026 Yiannis Papadopoulos <2738325+ipapadop@users.noreply.github.com>
SPDX-License-Identifier: MIT
-->

# Contributing

This page explains how to set up Vauxhall, check a change, and submit it.
[AGENTS.md](AGENTS.md) describes the design and holds the full
[development rules](AGENTS.md#development-and-maintenance-rules).

## Set up

Install [uv](https://docs.astral.sh/uv/), and Node.js 22.8 or newer for the
frontend. Then install the locked dependencies:

```bash
uv sync --locked
npm ci
```

The pre-commit hooks are optional. They run Ruff, Pyright, and codespell, but
not the tests, and the format hook rewrites files. To install them:

```bash
uvx pre-commit install
```

## Checks

Every change must pass these checks, which CI runs too:

```bash
uv run ruff check .
uv run ruff format --check .
uv run pyright
uv run codespell
uv run zizmor --offline .
uv run pytest --cov
npm run lint
npm run test:coverage
```

CI also runs the Python tests on every supported Python version and operating
system, and with the lowest supported version of each dependency. It starts the
packaged dashboard on Linux, macOS, and Windows.

## Branches and commits

- Work on a topic branch, never on `main`.
- Write commit messages that follow
  [Conventional Commits](https://www.conventionalcommits.org/): `feat:`,
  `fix:`, `docs:`, `refactor:`, `test:`, `build:`, `ci:`, or `chore:`, with
  an optional scope, such as `fix(dashboard):`.
- Don't commit design specs, plans, or notes that a tool generated. Put the
  reasons that matter in the commit message or in code comments.

## Pull requests

- Open the pull request against `main`, and keep it to one purpose.
- Write the title as a Conventional Commit. It becomes the subject of the
  commit on `main`.
- Start the description with what changes and why. Point out any decision that
  the reviewer should check.
- Say what you tested and where, and what you did not test, such as an operating
  system or an agent.
- Close the issue that the change resolves with `Closes #<number>`.
- Update the description when the change does, so that it stays true.
- Complete the checklist of the
  [template](.github/pull_request_template.md).

## Changelog

[CHANGELOG.md](CHANGELOG.md) follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

- If a user would notice the change, add an entry under `## [Unreleased]` in the
  same pull request. Leave out refactoring, tests, and CI.
- Use the **Added**, **Changed**, **Deprecated**, **Removed**, **Fixed**, or
  **Security** group.
- Describe what the user sees, not how the code changed. For a fix, say what
  happened before. Mark a breaking change, and say what the user must do.
- Link to the page that has the details. Use absolute URLs, such as
  `https://github.com/ipapadop/vauxhall/blob/main/docs/privacy.md`, because the
  entry becomes the GitHub release notes, where relative links don't resolve.
- Don't change the entry of a released version, except to correct it.
