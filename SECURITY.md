# Security policy

CJTrade can place real orders on a real brokerage account, so a security bug
here can cost money. Please report it privately first.

## Reporting a vulnerability

Email **tuxsogi@gmail.com** with "CJTrade security" in the subject. Do not
open a public issue or pull request for it. Please include:

- what you found and where (file, command or endpoint),
- steps to reproduce, and the version (`pip show cjtrade` or the commit),
- what an attacker could do with it.

You should get a reply within 7 days. This is a one-maintainer project, so a
fix may take longer; I will tell you where it stands.

## Supported versions

Only the latest release gets fixes. CJTrade is below 1.0, and a fix may
change behaviour.

## What counts

- Credentials or tokens written to logs, files or the network.
- ArenaX, FinHub or the trading engine reachable from outside the machine
  when they should listen on loopback only, or accepting requests without
  authentication.
- A way for an input (strategy file, config file, request) to run code or
  place an order it should not.

Not in scope: losses from a strategy you wrote, from a broker's own API, or
from running the Fubon and Yuanta adapters on a live account before they are
marked stable.

## If you use CJTrade

- Keep broker credentials in environment variables or a config file outside
  the repository; never commit them.
- Test on ArenaX, then on a broker's sandbox, before a live account.
- Do not expose `arenaxd` or `finhub` to a network you do not control.
