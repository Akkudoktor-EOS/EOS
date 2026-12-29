# Security Policy

## Report a vulnerability

Please report vulnerabilities privately, not in an issue, a pull request or the forum:
[report a vulnerability](https://github.com/Akkudoktor-EOS/EOS/security/advisories/new). You need a
GitHub account. The report is not public. You can write in English or German.

Helpful are:

- the version of EOS and how it is installed (Home Assistant add-on, Docker or from source),
- what an attacker can do, and what they need for it,
- the steps to reproduce it.

Leave out your own passwords, tokens and location.

Please do not publish details before a release with the fix is available. When we publish the
advisory, we name you in it if you want.

## Supported versions

Security fixes are part of the next release. Older versions do not get them, so please keep EOS
up to date: [latest release](https://github.com/Akkudoktor-EOS/EOS/releases/latest).

## Run EOS safely

EOS and EOSdash have no login of their own. Everyone who can reach them can change the settings. Use
them only in a network you trust, and do not make their ports (8503 and 8504 by default) reachable
from the internet.
