<!--
SPDX-FileCopyrightText: 2026 Yiannis Papadopoulos <2738325+ipapadop@users.noreply.github.com>
SPDX-License-Identifier: MIT
-->

# Security Policy

## Supported versions

Only the latest release gets security fixes. Until the first release, that is
the `main` branch.

## Report a vulnerability

Report it privately through a
[security advisory](https://github.com/ipapadop/vauxhall/security/advisories/new),
not in a public issue. Include:

- the version or commit, and the operating system;
- the steps that show the problem;
- what an attacker needs, and what they gain.

Remove prompts, commands, and passwords from any telemetry or log you attach.

## What to report

These are examples of vulnerabilities:

- Telemetry that runs as a command, or as code in the dashboard's window.
- A way to type into a launched agent without control of its terminal tab.
- Hooks or a dashboard that send more than [docs/privacy.md](docs/privacy.md)
  lists.
- A repository that changes what the hooks or their installer run.

These are known limits, not vulnerabilities:

- By default, MQTT has no authentication, so anyone who can connect to the
  broker can read telemetry and publish false events.
  [docs/remote-deployment.md](docs/remote-deployment.md) tells how to restrict
  access.
- A publisher on the broker can link a launched agent's terminal to another
  card.
