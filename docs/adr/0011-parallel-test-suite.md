# ADR-0011: the full test suite runs on four parallel workers

Status: accepted
Date: 2026-12-27

## Context

The full pytest run takes 816 s in one process (5823 tests, T-2227). Test evidence is killed after 900 s
(`test_timeout_seconds`, one value for the whole project), so a busy machine turned a green suite red at about
99 % (T-2262). The suite grows with every ticket.

## Decision

The full suite runs as

```sh
docker run --rm -v "$PWD:/workspace:ro" ha-energy-compass-test:2026.9.1 -m pytest -p no:cacheprovider -q -n 4 --dist worksteal
```

in CI, locally and as `test:` evidence. `pytest-xdist` was already in the test image, pinned to 3.8.0 by
`pytest-homeassistant-custom-component`; it is now declared next to `pytest-timeout`, because the gate uses it directly.

- **Four workers, not `auto`:** the Docker VM has 6 CPUs and several tasks test at once; `auto` would take all of them.
- **`worksteal`:** a few tests take 10-20 s, so idle workers take over queued tests.
- **Not in `addopts`:** a run of one file stays in one process, without worker start-up and usable with a debugger.
- **Per-test timeout 45 s to 90 s:** the slowest test without its own marker took 21 s under parallel load.

Measured on 2026-12-27, with two other containers running: 263 s, 5823 passed and 5 skipped, the same counts as the
serial run. The four files with wall-clock assertions passed three more times on four workers.

## Alternatives rejected

1. Two halves by file name (`tests/test_[a-d]*.py` and the rest) - rejected because it takes as long in total, every
   ticket has to list both, and the halves drift apart until one reaches the limit again.
2. A higher `test_timeout_seconds` - rejected because it is the owner's setting for all repositories, hides real hangs
   for longer and leaves every ticket waiting 14 minutes or more.
3. Moving slow tests out of the gate - rejected because the ten slowest take about two minutes in total, and they are
   the solver sweeps that found real defects.

## Consequences

- Evidence needs about 30 % of the limit. If the full run passes 600 s again, look at the slowest tests
  (`--durations=25`) before touching the limit.
- Tests must not depend on order or share state outside `tmp_path`.
- Tests with wall-clock assertions (`test_atlas_lifecycle.py`, `test_atlas_sink_stop.py`,
  `test_s226_municipality_lookup.py`) are the first suspects if a run turns red only under load.
