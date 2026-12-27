# ADR-0010: `flow_mode` says who it speaks for (`control_by`), and the flow card names Home Assistant when only its own control is off

Status: accepted
Date: 2026-12-27

## Context

The flow card shows „Sterowanie wyłączone” („plan nie jest teraz wykonywany”) for the `flow_mode` state `control_off`.
Two producers write that state:

| Producer | Meaning | Where |
|---|---|---|
| Home Assistant control mode: no controller, or its mode is `Off` or `Simulation` | the integration does not control the inverter; something else may | `flow_sensors.py` `_mode` |
| EMS device mode: the device reports `off` or `stopping` | the device itself does not control the inverter | `ems_device.py` `flow_mode` |

In a home where an EMS device controls the inverter and the **EMS device** switch is not set up in Home Assistant, the
first producer applies and the card says that control is off, which is false (T-2202, T-2228). The integration cannot
detect the device, so it must only state what it knows: its own control is off. The card cannot tell the two producers
apart today, because the sensor publishes the same state and attributes for both.

## Decision

### Contract

1. `sensor.<name>_flow_mode` gets a third attribute, always present:

   | `control_by` | When |
   |---|---|
   | `home_assistant` | the EMS device mode is off (every `flow_mode` state of that branch) |
   | `ems_device` | the EMS device mode is on, also when the device gives no control block |

   The enum options, the states, `balance` and `failsafe_reason` do not change.
2. The card reads it only with the state `control_off`:

   | `flow_mode` | `control_by` | Mode row | Line under it |
   |---|---|---|---|
   | `control_off` | `home_assistant` | ◆ `card.control_off_ha` „Sterowanie z HA wyłączone” | `card.not_executed_ha` „plan z Home Assistant nie jest teraz wykonywany” |
   | `control_off` | `ems_device`, missing or any other value | ◆ „Sterowanie wyłączone” (as today) | „plan nie jest teraz wykonywany” (as today) |
   | any other state | any | as today | as today |

3. The vendored view (`frontend/flow/`, checked by `SHA256SUMS`) does not change. The card passes it a copy of `LABELS`
   with the slots `control.off` and `not_executed` replaced, and mounts the view again when the choice changes
   (as it does for the theme). `modeOf` keeps returning `{ state: "off" }`. `LABELS` itself keeps the panel's words.
4. Entity state names stay „Control off” / „Sterowanie wyłączone”: a state has one name for both producers. The
   attribute is translated instead: name „Control source” / „Źródło sterowania”, values „Home Assistant” and
   „EMS device” / „Urządzenie EMS”.
5. The guides say that a home controlled by an EMS device shows the real mode only with the
   [EMS device mode](../guide.en.md#ems-device-mode) on.

### Consumers of `control_by`

| Consumer | Change |
|---|---|
| `flow_sensors.py` `FlowModeSensor.extra_state_attributes` | producer |
| `frontend/energy-compass-flow-adapter.js`, `-card.js`, `-texts.js` | chooses the two slots; new texts |
| `strings.json`, `translations/en.json`, `translations/pl.json` | attribute name and value names |
| `docs/guide.en.md`, `docs/guide.pl.md`, `docs/index.html` (`flow_mode` rows) and the generated guides | documentation |
| `docs/design/S-067.md` §3.4, §6, D5, D13 and ADR-0052 §3 (repository ems) | specification |
| cloud panel and widget | none: they do not read this sensor |

Contract test: every value the sensor can publish for `control_by` has a value name in the three translation files and
a row in the card test.

### Failure modes

| Case | Behaviour |
|---|---|
| Card and integration of different versions (browser cache) | attribute missing → today's words |
| The EMS device mode is switched while the dashboard is open | the sensor publishes a new state object; the card mounts the view with the other words |
| `failsafe` in EMS device mode | never uses the Home Assistant words: the choice needs the state `control_off` |

## Alternatives rejected

1. **Replace the label for every `control_off`** (one line in `LABELS`): false in EMS device mode, where the device's own
   control is off and Home Assistant's was not in use.
2. **A new enum state, e.g. `ha_control_off`**: owners' automations and history that test `control_off` stop matching
   without an error. An added attribute breaks nothing.
3. **The card reads `switch.<name>_ems_device`**: a second entity to find and follow, outside the flow sensors that are
   the card's only inputs (ADR-0052 of ems), and it can be disabled or unavailable by itself.
4. **Detect the external device** (for example from inverter register changes): a guess. Other automations and the
   inverter's own program change the same registers.
5. **Leave it and only document the EMS device mode**: the card would keep stating something false until the owner finds
   the option.

## Consequences

- One additive attribute; removing it later would be a breaking change for templates that use it.
- „Sterowanie z HA wyłączone” does not say that a device is in control, only that Home Assistant is not.
- The card has two more texts that differ from the panel's words, both listed in the S-067 specification.
