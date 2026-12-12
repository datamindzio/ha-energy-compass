# PRD — Energy Compass for Home Assistant 1.0: thin API client, legacy local engine

Status: draft for the owner (T-134, 2026-12-12). Scope: this public repository (`datamindzio/ha-energy-compass`).
Owner decisions this PRD implements are final and are not reopened here: D19 = B, D20 = B, D20a = A
(energy-compass spec `docs/specs/2026-12-12-raport-efektywnosci-pv.md` §7.11 and §15, private repository).
Open points are recorded as **BA defaults** (§8) with a recommendation; they are not sent to the owner as a
separate question (task instruction).

Note: this file is public. It states requirements towards the API, never its design, prices or internals.
The API contract is designed in energy-compass (architect task T-1193, open); stories S-004…S-009 depend on it.

## 1. Problem & goal

**Problem.** Today the integration plans the battery locally: SciPy/HiGHS (`scipy==1.18.1` in
`manifest.json`) runs the optimizer in `custom_components/energy_compass/engine/` inside Home Assistant,
offline, every 15 minutes. The owner has closed the engine (D19/D20): new engine versions are written only in
private repositories (energy-compass Worker, energy-compass-ems core). HACS requires a public repository, so
the integration can no longer carry the engine (D20a). Without a change the HACS channel either stops
receiving improvements or leaks the closed engine.

**Goal.** Release 1.0 of the integration as a **thin client**: it reads the same Home Assistant sources,
sends a planning request to an API (Energy Compass cloud, or a local Energy Compass EMS device), receives the
plan and publishes it on the same entities, so dashboards, automations and the Deye controller keep working.
The engine as of the last 0.1.x release stays in the repository history and in the released versions under
Apache-2.0, marked **legacy**, with no further development.

**Success (measured 90 days after the 1.0 release):**

| Metric | Target |
|---|---|
| Engine code added to this repository after the PRD is accepted | 0 commits touching the optimizer (guarded by CI, S-003) |
| Active installations on 1.0 that publish a plan at least once per hour on ≥ 95 % of hours | ≥ 60 % of installations that reported 0.1.x before (Energy Atlas opt-in sites and HACS analytics as the proxy) |
| Upgrade incidents: 1.0 upgrade causing an inverter write the user did not plan for | 0 reported |
| Issues labelled `migration` open longer than 14 days | ≤ 5 |

## 2. Users & context

| User | Today | What changes for them |
|---|---|---|
| **Existing HACS user, advisory only** (plan sensors, dashboards, automations, notifications) | Local plan, works with no internet | Needs network + credential on 1.0; may stay on legacy 0.1.x |
| **Existing HACS user with the Deye controller** (native engine or blueprint writing to the inverter) | Local plan executed locally | Plan comes from the API; inverter writes stay local; a missing plan must never cause an unsafe write |
| **Energy Atlas opt-in user** | Already sends telemetry and solves to Datamindz (off by default, `docs/guide.en.md` § Energy Atlas) | Unchanged; Atlas stays a separate, independent opt-in |
| **New user** (installs after 1.0) | — | Creates/pairs a credential during setup |
| **Owner of an Energy Compass EMS device** | — | Can point the integration at the device on the LAN instead of the cloud |
| **Fork maintainer / tinkerer** | Can read and change the engine | Legacy engine stays available under Apache-2.0 at tag `v0.1.x`; no new engine code appears |

Context facts (from the code, v0.1.50):
- Inputs read from HA: buy/sell prices, PV forecast, load (forecast, recorder history or daily estimate),
  battery SOC/BMS SOC, battery parameters, tariff settings, numeric settings (`config_models.py:247-257`).
  Recorder history of load and SOC is personal data. Home coordinates are not a planner input.
- Outputs: sensors `plan`, `energy_compass`, `optimizer_status`, `expected_net_cost`, …; plan attributes
  `intervals`, `dispatch_policy`, `generated_at`, `valid_until`, `plan_retained`, `refreshing`, …; binary
  sensor `alert` with `code`/`reason`; select `strategy` (`sensor.py:28-44`, `runtime.py:1441-1505`).
- The Deye controller consumes `intervals`, `dispatch_policy`, `generated_at`, `valid_until`, `refreshing`,
  `plan_retained`, per-row `balance_hold` and the battery keys (`controller.py:43-50`, `:319-367`).
- Plan retention already exists: on a failed calculation the last plan stays published until its coverage
  ends (`docs/model.md` § Plan retention and alerts).

## 3. Scope (v1)

1. **Legacy marking (0.1.51, last legacy release):** README EN/PL, guide, `docs/index.html` and release notes
   say "engine legacy, no development"; a dismissible Home Assistant repair issue announces 1.0 and links the
   migration section. No behaviour change.
2. **Engine guard:** from PRD acceptance no optimizer change lands on `main`; 1.0 ships without
   `engine/` optimizer modules and without SciPy.
3. **API connection** in the config/options flow: endpoint type (cloud / local EMS device), credential,
   connection test, re-authentication.
4. **Planning via API:** the client builds the request from the existing sources and settings, calls the API
   at the existing cadence, and publishes the response on the existing entities and attributes.
5. **Failure behaviour:** network, authentication, quota and API errors map to Alert codes; the last plan is
   retained by the existing retention rules; no plan → no recommendation and no controller write from a plan.
6. **Deye controller unchanged in role:** keeps executing locally, now from an API plan.
7. **Migration 0.1.x → 1.0:** entity IDs, sources, settings and controller options carried over; engine-only
   settings handled explicitly.
8. **Privacy and transparency:** data minimisation, a consent step listing data categories, diagnostics
   showing the last payload.
9. **Quota visibility:** the user sees the remaining request allowance.
10. **Documentation:** migration guide (EN/PL), offline matrix, downgrade path, privacy section.

## 4. Non-goals

- Designing the API, its authentication protocol, payload schema or hosting (architect T-1193 in energy-compass).
- Any new engine feature, strategy, mode or solver change — in either track.
- Deleting the repository, rewriting git history, changing the licence of released versions or removing old
  releases from HACS. Apache-2.0 of published code is irrevocable; deletion is not protection.
- A local "fallback engine" inside 1.0 (it would put the engine back into the public client).
- Shipping the closed engine as a binary, obfuscated wheel or private download (rejected option D20a-C).
- Changing Energy Atlas (opt-in telemetry) or merging it with the planning API.
- Sending any command from the API to the inverter; the API returns a plan, writes stay local.
- Moving the cost card, dashboards, blueprints, notifications or tariff helper to the API; they stay client side.
- Billing, payment or account UI inside Home Assistant (account management lives outside HA).
- New inverter brands in the controller.
- Bug fixes in the legacy engine (see BA default D-B for what legacy still receives).

## 5. User stories

### S-001 Legacy notice before the switch
As an existing HACS user, I want to learn before 1.0 that the local engine becomes legacy and what 1.0
requires, so that I can decide to migrate or stay.
**Acceptance**
- Given release 0.1.51 is installed, When Home Assistant starts, Then a repair issue `engine_legacy_notice`
  is shown with text in the HA language (EN or PL) that names: network required from 1.0, credential
  required, legacy stays usable, link to `docs/guide.*.md#migrating-to-1-0`; And dismissing it keeps it
  dismissed after restart.
- Given 0.1.51 with the same configuration as 0.1.50, When the same inputs are planned, Then the published
  `intervals` are identical to 0.1.50 (no behaviour change).
- Given README.md and README.pl.md on `main` after 0.1.51, When read, Then both state in the first
  section that the local engine is legacy with no further development and link the migration section.
- Given the 0.1.51 GitHub release, When read, Then its notes contain the 1.0 date, the offline matrix
  (§7.3) and the downgrade path.
- Given 1.0 is released, When `git tag` is listed, Then every `v0.1.*` tag published before still exists.

### S-002 Legacy keeps working offline
As a user who stays on legacy, I want 0.1.x to keep planning locally with no network and no account,
so that my installation is not broken by the change.
**Acceptance**
- Given 0.1.51 installed with Energy Atlas off and the host's internet blocked, When a refresh runs, Then a
  plan is published (`optimizer_status` = `ready`) and no outbound connection is attempted.
- Given 0.1.51 and a system date 5 years after the 1.0 release, When a refresh runs, Then a plan is published
  (no expiry date, no kill switch, no licence check).
- Given HACS, When the user picks "Redownload → v0.1.51" on a 1.0 installation, Then HACS installs it (the
  legacy releases stay listed).

### S-003 No engine in the public client
As the owner, I want CI to prove the public repository carries no new engine code and that 1.0 carries
none at all, so that D20 holds.
**Acceptance**
- Given `main` after the PRD is accepted, When a pull request changes any file under
  `custom_components/energy_compass/engine/` (or a successor optimizer path the architect lists), Then a CI
  check fails with a message naming D20, unless the change only deletes files.
- Given the 1.0 release artefact, When `manifest.json` is read, Then `requirements` contains no `scipy`
  or `highspy`; And `import scipy` appears in no file of `custom_components/energy_compass/`.
- Given the 1.0 release artefact, When searched, Then it contains no MILP model, no dispatch-policy
  optimizer and no solver call (the architect names the forbidden modules; the CI check enforces the list).

### S-004 Connect the integration to a planning endpoint
As a user, I want to choose the Energy Compass cloud or my local EMS device and enter my credential during
setup, so that the integration can plan.
**Acceptance**
- Given the config flow, When the user picks "Energy Compass cloud" and enters a valid credential, Then the
  connection test succeeds within 10 s and the entry is created.
- Given an invalid or revoked credential, When the connection test runs, Then the flow shows the error
  `invalid_auth` and no entry is created.
- Given "Local EMS device" with a host on the LAN and a valid pairing, When the test runs with the host's
  internet blocked, Then the entry is created (the local path needs no internet).
- Given the endpoint is unreachable, When the test runs, Then the flow shows `cannot_connect` within 15 s.
- Given a running entry whose credential is revoked, When the next request returns an authentication
  error, Then HA starts the re-authentication flow and Alert `code` = `api_auth_failed`.
- Given any flow step, When the credential is saved, Then it is stored only in the config entry and is
  redacted (`**REDACTED**`) in diagnostics and logs.

### S-005 Plan from the API on the existing entities
As a user, I want the plan from the API published exactly where the local plan was, so that my dashboards,
automations, notifications and the Deye controller keep working without edits.
**Acceptance**
- Given a configured entry and valid sources, When a refresh is due (`refresh_minutes`, SOC trigger,
  `minimum_replan_seconds` — same rules as 0.1.x), Then one API request is sent and, on success,
  `sensor.<name>_plan` changes its state to the new `generated_at` and `optimizer_status` = `ready`.
- Given a successful response, When the plan attributes are read, Then every attribute listed in the
  entity contract of 0.1.51 (`intervals`, `dispatch_policy`, `generated_at`, `valid_until`, `windows`,
  `outlook`, `expected_net_cost`, `strategy`, …) is present with the same type and unit; attributes the API
  cannot provide are listed in the migration guide and are absent, never filled with placeholders.
- Given the `strategy` select set to a strategy, When the plan is requested, Then the request carries that
  strategy and the published plan's `strategy` attribute equals it.
- Given the API returns a plan, When it is published, Then `valid_until` is not later than the coverage end
  the API returned.
- Given a request in flight, When the user changes options, Then the published plan stays with
  `refreshing: true` until the new response is published (as in 0.1.x).

### S-006 Behaviour without network, credential or quota
As a user, I want a clear state and safe behaviour when the API cannot plan, so that a cloud problem never
makes my house worse off than having no plan.
**Acceptance**
- Given a published plan and the API unreachable (timeout, DNS, TLS or 5xx), When a refresh fails, Then the
  last plan stays published with `plan_retained: true`, Alert turns on with `code` = `api_unreachable`, and
  the client retries with backoff (first retry ≤ 60 s, then doubling, capped at `refresh_minutes`).
- Given the API answers "quota exceeded" with a retry time, When that happens, Then Alert `code` =
  `api_quota_exceeded`, no request is sent before the retry time, and the last plan is retained.
- Given a retained plan whose coverage has ended, When a boundary passes, Then recommendation entities
  become unavailable and Alert stays on (same rule as 0.1.x).
- Given no plan (coverage ended or never received) and the Deye controller in Auto, When the controller
  runs, Then it takes the existing no-plan path (`plan_reason` other than `ok`; no plan-driven write) and
  the inverter is left in, or returned to, the base settings it restores today.
- Given the API recovers, When the next request succeeds, Then Alert turns off and `plan_retained` is false.
- Given the API returns a response that fails validation (schema, horizon, non-contiguous slots, battery
  limits violated), When it is received, Then it is not published, Alert `code` = `api_invalid_response`,
  and the last plan is retained.

### S-007 Deye controller executes the API plan locally
As a Deye controller user, I want the controller to follow the API plan with every local safety gate it has
today, so that moving the planner does not change how my inverter is protected.
**Acceptance**
- Given a valid API plan and the controller in Auto, When an interval starts, Then the controller writes the
  same registers it writes for an equal plan in 0.1.51 (same `reason_code` and runtime codes).
- Given the API plan and stale telemetry (older than 30 s), pack voltage outside 400–610 V, another writer
  detected or a grid outage, When the controller decides, Then it applies the same gate as 0.1.51
  (no write / `BACKUP`), whatever the plan says.
- Given any API response, When the client processes it, Then no field of it is sent to the inverter except
  through the controller's plan acceptance (the API never addresses a register, entity or service).
- Given the controller in Simulation, When API plans arrive, Then nothing is written to the inverter.

### S-008 Upgrade from legacy to 1.0
As an existing user, I want the upgrade to 1.0 to keep my configuration and make the missing credential
obvious, so that I do not lose entities or get surprise inverter writes.
**Acceptance**
- Given a 0.1.51 entry, When 1.0 is installed and HA restarts, Then every entity ID that 1.0 still provides
  keeps its ID, history and area, and sources, settings and controller options are preserved.
- Given an upgraded entry with no credential, When it loads, Then it loads without error, raises the repair
  issue `api_credential_missing`, publishes no plan, Alert `code` = `api_credential_missing`, and the Deye
  controller makes no plan-driven write.
- Given a setting used only by the legacy engine (e.g. solver time limits), When the entry is migrated, Then
  it is removed from the options, and the migration guide lists every removed key and why.
- Given a 1.0 entry, When the user downgrades to 0.1.51 following the documented path, Then the integration
  loads (either from the restored backup or after re-adding the entry, as the guide states); the guide
  states which of the two applies.

### S-009 Know and control what leaves Home Assistant
As a user, I want to see what data the integration sends and agree to it before the first request, so that
I can judge the privacy trade-off.
**Acceptance**
- Given a new entry or an upgraded one, When the user first connects an endpoint, Then a consent step lists
  the data categories sent (prices, PV forecast, load forecast/history, SOC, battery and tariff parameters,
  strategy and settings) and the retention rule of the endpoint; no request is sent before the user
  confirms.
- Given any request, When its payload is inspected (diagnostics download), Then it contains no HA entity IDs,
  device IDs, user names, installation name, IP address of the inverter, or coordinates.
- Given diagnostics are downloaded, When opened, Then they contain the last request payload and the last
  response (credential redacted), so the user sees exactly what was sent.
- Given the cloud endpoint, When a request is answered, Then the endpoint's published policy states that
  inputs and results are processed in memory and not stored (D8 rule, energy-compass spec §7.1); the
  consent text links that policy.

### S-010 See my allowance
As a user, I want to see how many plan requests I have left, so that I can set the cadence within it.
**Acceptance**
- Given the API reports a quota, When a response arrives, Then a diagnostic sensor `api_quota_remaining`
  shows the remaining requests of the current period and an attribute `period_resets_at`.
- Given the configured `refresh_minutes` would exceed the quota of the period, When options are saved, Then
  the options flow shows a warning with the computed requests per day and the allowance.

## 6. Non-functional requirements (numbers only)

| Area | Requirement |
|---|---|
| Latency (cloud) | Request sent → plan published: p95 ≤ 15 s, p99 ≤ 30 s, for a 192-slot (48 h × 15 min) request; client timeout 45 s (legacy total budget was 60 s) |
| Latency (local EMS) | p95 ≤ 10 s on the LAN |
| Request volume | Default cadence ≤ 96 scheduled requests per installation per day plus SOC-triggered ones, all capped by `minimum_replan_seconds` (default 900 s) → ≤ 96/day at defaults; retries count and are capped at 4 per failed refresh |
| Payload | Request ≤ 200 kB uncompressed at 192 slots; response ≤ 300 kB |
| Availability (cloud API) | ≥ 99.5 % monthly success rate for valid requests; a single outage up to the retained plan's coverage end (≤ 48 h) leaves current-interval advice available |
| Client resilience | 0 unhandled exceptions in HA logs over a 24 h API outage test; HA startup with the API down ≤ 5 s added by the integration |
| Server retention | 0 bytes of request inputs or plan results stored after the response (no DB, KV, logs); only per-credential request counters, kept ≤ 30 days |
| Transport | TLS 1.2+ to the cloud; credential never in a URL or query string |
| Credential revocation | Effective ≤ 5 min after revocation |
| Client footprint | 1.0 installs with no compiled dependency (no SciPy/NumPy); integration install size ≤ 2 MB |
| Cost ceiling (server) | ≤ 0.50 USD per installation per month at default cadence (BA default D-C; owner to confirm) |
| Legacy support window | 0.1.x installable from HACS indefinitely; HA-compatibility fixes for 6 months after 1.0 (BA default D-B) |
| Announcement lead time | 0.1.51 with the legacy notice published ≥ 30 days before 1.0 |

## 7. Constraints (from brief)

### 7.1 Hard constraints
- Engine development only in private repositories; zero new engine commits here from now on (D20 = B).
- HACS requires a public repository; the client is public and contains no engine (D20a = A).
- Released versions and their history stay Apache-2.0; the repository and history are not deleted.
- The API contract is owned by energy-compass (T-1193); this PRD only states what the client needs from it.
- No code change in T-134 (this document only).
- Docs stay mirrored EN/PL (AGENTS.md documentation sweep).

### 7.2 Requirements towards the API (input for T-1193, not a design)
1. Accepts everything the 0.1.x planner reads (prices, PV forecast, load, SOC, battery parameters, tariff and
   numeric settings, strategy, carried commitment state) for a horizon up to 48 h at 15-min slots.
2. Returns a plan the client can publish on the 0.1.51 entity contract (§S-005), including the fields the
   Deye controller needs (`intervals`, `dispatch_policy`, per-row `balance_hold`, battery keys,
   `generated_at`, coverage end).
3. Versioned contract; the client sends its version and the API returns its engine version (shown in the
   `plan` attributes); a breaking contract change is announced ≥ 90 days ahead.
4. Distinct, machine-readable errors for: auth failed, quota exceeded (with retry time), invalid request
   (with field), temporary failure.
5. Same contract served by the cloud Worker and the local EMS device, so the client has one code path.
6. Quota and period reported in each response.
7. Inputs and results processed in memory, not stored (cloud); the local device keeps data on the LAN.

### 7.3 What works offline (for README / release notes)

| Function | 0.1.x legacy | 1.0 cloud | 1.0 local EMS device |
|---|---|---|---|
| New plan | yes | no — needs internet + credential | yes (LAN only) |
| Last plan until its coverage ends | yes | yes (retained) | yes |
| Deye controller executing a plan | yes | yes while a plan is valid | yes |
| Controller safety gates (telemetry, voltage, outage, writer guard) | yes | yes | yes |
| Cost card, dashboards, notifications on existing plan | yes | yes while a plan is valid | yes |
| Energy Atlas | opt-in, needs internet | unchanged | unchanged |

### 7.4 Risks

| Risk | Likelihood | Impact | Mitigation (requirement) |
|---|---|---|---|
| Privacy: load/SOC history of a household leaves HA | certain (cloud) | trust, GDPR | S-009 consent + minimisation; in-memory rule; local EMS option; policy before 1.0 |
| API availability: house loses planning during an outage | medium | lost savings, not safety | retention ≤ coverage end (S-006); controller no-plan path; 99.5 % NFR |
| Users press "update" in HACS without reading | high | setup breaks until credential added | S-008 safe load without credential; repair issue; 30-day notice (S-001); downgrade path |
| Server cost per installation exceeds value | medium | channel unprofitable | quota (S-010), cost ceiling NFR, D-C |
| Planning in the cloud cannot meet 15 s p95 (solver runtime limits) | medium | stale plans | NFR is an input to T-1193; client timeout 45 s; retention covers misses |
| Fork of legacy engine competes | certain (Apache-2.0) | low | accepted (D20); advantage is engine v2, data and calibration |
| Engine code slips into the public client | low | breaks D20 | S-003 CI guard |
| Plan contract drift breaks the Deye controller | medium | wrong inverter writes | S-005/S-007 contract tests on the client; API response validation (S-006) |
| This public PRD reveals business details | low | competitive | no prices, no internals, no private links beyond the spec name |

## 8. Decisions log

| Question | Decision | Date |
|---|---|---|
| D19: where the pricing engine runs | B — only in the private Worker (owner) | 2026-12-12 |
| D20: open source of the engine / EMS core | B — closed; public version stays Apache-2.0 as legacy, no new engine commits here (owner) | 2026-12-12 |
| D20a: HA integration model | A — thin public API client, no engine (owner) | 2026-12-12 |
| **D-A (BA default)**: authentication model | Recommend: a per-installation API token created in the Energy Compass account (cloud) or a one-time pairing code shown by the EMS device (local); pasted in the config flow, revocable, no username/password stored in HA. Alternative: OAuth2 account linking via HA application credentials — better UX, more work; revisit when an account UI exists. **Owner may override.** | 2026-12-12 |
| **D-B (BA default)**: does legacy keep working locally | Recommend: yes, indefinitely — 0.1.51 has no expiry or kill switch and stays installable from HACS; HA-compatibility fixes (non-engine code only) for 6 months after 1.0, then none. Alternative: no fixes at all after 0.1.51 — cheaper, but a HA release can break legacy users with no path. **Owner may override.** | 2026-12-12 |
| **D-C (BA default)**: pricing / limits for HA users | Recommend: free tier at the default cadence (≤ 96 requests/day per installation, ≤ 1 installation per credential) for at least 6 months after 1.0, consistent with "free EC results stay free" (spec §7.11); paid tier decided later in energy-compass. Server cost ceiling 0.50 USD/installation/month. Local EMS device: no request limit. **Owner may override.** | 2026-12-12 |
| D-D (BA default): same repository and domain for 1.0 | Same repo `ha-energy-compass`, same domain `energy_compass`, major version 1.0 — keeps entity IDs and HACS update path; legacy = tags `v0.1.*` (+ branch for D-B fixes) | 2026-12-12 |
| D-E (BA default): Deye controller location | Stays in the public client and runs locally; it executes a plan and enforces safety gates, it does not plan | 2026-12-12 |
| D-F (BA default): local fallback engine in 1.0 | None (would reintroduce the engine); offline = retained plan or local EMS device | 2026-12-12 |
