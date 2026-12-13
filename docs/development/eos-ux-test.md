# Combined EOSdash usability candidate

This branch combines the dashboard usability, localization, mobile layout and
related reliability changes previously developed against EOS 0.4.0rc6. It is a
community contribution, not an official release or a preconfigured household
installation. Existing server APIs and device identifiers retain their English
names. German is a presentation layer, not a configuration migration.

## What changes

- Overview becomes the entry page: current recommendations, plan validity and
  operating mode, with connectivity, measurement freshness and physical execution
  explicitly separated. No invented savings or execution confirmations.
- Everyday navigation exposes Overview, Plan and Setup. Forecasts, profiles,
  administration and advanced configuration remain under Expert tools.
- Browser-local German/English preference, including request-local HTMX fragments,
  German getting-started documentation and untranslated technical identifiers.
- Setup has simple location, provider, annual-consumption and fixed-price forms,
  decimal-comma input, examples and concrete next-step links. Technical settings
  remain available in expandable sections.
- Changes follow **stage → review → apply → persist**. Applying activates settings;
  saving persists according to EOS save mode. Expert configuration still writes
  immediately and is not part of this draft transaction.
- Connection fields explain optional outputs, inactive adapters, expected meter
  units and alternative measurement-key assignments. Assignments are not proof
  of incoming measurements. Configuration search uses localized labels and hides
  empty categories, with an explicit no-results state.
- Mobile plan/forecast charts use readable external legends and HTML headings;
  forecast timestamps use the configured time zone. Admin controls, filenames,
  profile/advanced fields and keyboard scrolling remain usable on narrow views.
- Cache actions retain feedback and forecast connection errors render a message.
  Ingress does not expose an unusable second-port API link.
- EMS reuses predictions only after a successful refresh in the same locked run;
  standalone planning and failed-refresh paths retain their refresh behavior.
  Compatibility requests accept the same flag. Never-run retention jobs are due
  immediately even shortly after host boot.

## Draft semantics and limitations

Drafts are held in bounded server memory keyed by an opaque browser session ID;
contents and secrets are not serialized into session cookies. Up to 128 drafts
are kept, with one-hour idle expiry. Restarting EOSdash discards drafts; this is
not a durable multi-worker draft database.

Review masks credential-like keys. Apply checks the original values for external
changes, validates the combined candidate, writes individual fields and reads
back each result. This is **not atomic**: a timeout can leave a partial update.
The UI stops and reports uncertainty rather than claiming rollback. Concurrent
external writers can still race after the initial conflict check. Inspect current
settings before retrying. No new authentication or actuator isolation is provided.

The fixed-price shortcut replaces the price schedule with one all-day final rate
and avoids adding purchase fees twice. Feed-in terms are preserved. External fee
providers require the detailed tariff settings. Device capacities, limits, sensor
units and control automations still require installation-specific setup.

## Try the source branch

Use an isolated checkout and an external Python environment as described in
`CONTRIBUTING.md` and `ai/skills/python-environment/SKILL.md`:

```sh
git clone --branch feat/eos-accessible-setup https://github.com/Wiesel1885/EOS.git
cd EOS
export UV_PROJECT_ENVIRONMENT="$HOME/.cache/eos-ux-evaluation"
uv sync --frozen --extra dev
make run
```

Back up existing EOS settings before adopting the candidate. A checkout does not
replace or update an installed Home Assistant add-on. Build/install through the
normal EOS deployment workflow; no household-specific image, host address,
credentials, measurement history or device mappings are supplied here.

For an isolated test instance `EOSDASH_TEST_INSTANCE=1` labels simulation data.
It is a **label only**, not a safety switch. Independently disable automatic EMS
operation and remove physical actuator mappings/control credentials in test setups.
Never apply copied example settings to live equipment without adapting them.

## Home Assistant dashboard

`contrib/homeassistant` contains a minimal read-only example card and a generic
server-side status reader. The separately released
[EOS Overview Card](https://github.com/Wiesel1885/eos-overview-card) adds a visual
editor and optional solar/grid/battery/price metrics via a HACS custom repository.
HACS installs only its frontend. Neither card enables physical control, discovers
all sensors automatically or proves measurement freshness. Keep credentials on
the server, never in the browser/card configuration.

## Verification

The focused publication regression set is reproducible with:

```sh
export PYTHONPATH="$PWD/src"
uv run --frozen pytest -q \
  tests/test_eosdashconfig.py tests/test_eosdashcomponents.py \
  tests/test_eosdashtranslation.py tests/test_eosdashwizard.py \
  tests/test_eosdashoverview.py tests/test_eosdashprediction.py \
  tests/test_eosdashprofile.py tests/test_eosdashserver.py \
  tests/test_retentionmanager.py tests/test_ohmrakel42ems.py
uv run --frozen python -m mypy --config-file pyproject.toml
uv run --frozen python scripts/lint_filenames.py
```

Use an absolute `PYTHONPATH` when using a non-editable external environment: test
server processes can have a different working directory. Browser tests additionally
need Playwright/Chromium and the repository's `--browser-test` option. Test servers
use fixed local ports and must not run beside an unrelated server on those ports.

Manual acceptance exercises: switch DE/EN and reload; navigate setup by keyboard;
stage, reload, discard and apply a harmless test setting; verify it did not write
before Apply; restore the original; test conflicting edits and invalid values;
check missing/future/expired/malformed plans, adapter explanations, localized search
and no-results state. Exercise 360/390/768/1366px, light/dark and 200% zoom.
Viewport tests are not physical-phone certification. The complete upstream suite,
every provider and every hardware adapter are not claimed as exhaustively verified.
