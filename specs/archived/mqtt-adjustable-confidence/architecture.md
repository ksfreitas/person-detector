# Architecture: Adjustable detection confidence over MQTT

**Feature**: mqtt-adjustable-confidence **Date**: 2026-12-26 **Branch**: feat/mqtt-adjustable-confidence **Specs**: [spec.md](spec.md), [contracts.md](contracts.md)

## Summary

Each enabled camera gets a Home Assistant `number` entity. A command changes the value used by the detector at once and saves it in `config.yaml` by replacing only that value in the file text.

## Technical Context

**Language/Stack**: Python 3.12, single module. **Key Dependencies**: PyYAML, paho-mqtt 2 (no new ones). **Storage**: `config.yaml`. **Testing**: stdlib `unittest` (new). **Platform**: Raspberry Pi 4, Ubuntu 24.04, systemd.

## Technical Decisions

### Decision 1: The configuration moves to /etc/person-detector
**What**: `/etc/person-detector/config.yaml`, directory `root:person-detector` mode 0770, `ReadWritePaths=/etc/person-detector` in the unit, `DEFAULT_CONFIG` updated.
**Why**: atomic replacement needs write access to the directory. `/opt/person-detector` holds the code, which the service must not be able to replace (FR-011).
**Alternatives Considered**: making `/opt/person-detector` writable (breaks FR-011); writing the file in place (a power loss can truncate it, FR-008).
**Trade-offs**: existing installations need a one-time upgrade. Without it the service still runs, and changes are refused and logged (FR-009). After the first save the file owner is `person-detector`; group and mode are kept.

### Decision 2: Edit only the value in the file text
**What**: `yaml.compose()` gives the position of the camera's `confidence` scalar; only those characters are replaced. A missing key is inserted after the camera's `id`. The new text is accepted only if parsing it gives the old data with that single value changed.
**Why**: keeps comments, order, spacing and line endings byte for byte (FR-007, SC-005) with no new dependency.
**Alternatives Considered**: `yaml.safe_dump` (drops comments); `ruamel.yaml` (new dependency and may reindent the user's file).
**Trade-offs**: unusual YAML (for example an anchored or aliased confidence) fails the check and the change is refused.

### Decision 3: Atomic replacement
**What**: temporary file in the same directory (created with mode 0600), write, `fsync`, copy group and mode, `os.replace`, `fsync` of the directory. Symlinks are resolved first.
**Why**: FR-008, and the password is never exposed more than in the original file.

### Decision 4: MQTT number entity
**What**: state and command topics per camera (see contracts.md). Retained commands are ignored (FR-010). Availability follows only the application status (FR-012). `entity_category: config`.
**Why**: standard Home Assistant discovery, usable from automations.

### Decision 5: The value in force lives in CameraState
**What**: `CameraState.confidence` starts from the file; the detection thread reads it for each frame. `CameraConfig` stays frozen.
**Why**: a single float written by the MQTT thread and read by the detection thread needs no restart and no new queue.
**Trade-offs**: saving runs on the MQTT network thread, which is also the only writer of the file; commands are rare.

## Architecture Overview

Before: the confidence is fixed at startup. After: Home Assistant publishes a command, `Monitor` validates it, saves the file, updates `CameraState`, and publishes the value in force. If saving fails, the old value is published again.

### Component Structure
**New Files/Modules:**
- `tests/test_confidence.py` - unit tests

**Modified Files:**
- `person_detector.py` - `parse_confidence`, `replace_confidence`, `save_confidence`, command subscription in `MqttPublisher`, discovery and state in `CameraState`, command handling in `Monitor`, version 1.1.0
- `person-detector.service` - new `--config` path and `ReadWritePaths`
- `README.md`, `ARCHITECTURE.md`, `AGENTS.md`, `CHANGELOG.md`, `config.example.yaml`

### Component Relationships
`MqttPublisher` subscribes to the command topics it is given and forwards messages to a callback. `Monitor` owns the configuration path and connects the callback to `save_confidence` and `CameraState`.

### Data Flow
`number` entity -> `<base>/<id>/confidence/set` -> `MqttPublisher` -> `Monitor` -> `save_confidence` -> `CameraState` -> `<base>/<id>/confidence` (retained) -> entity.

## Implementation Approach

### User Story Mapping
**US1, US4: see and automate the value** - discovery and retained state. Tested by unit tests on the payloads.
**US2: change it live** - command handling and `CameraState`. Tested with a broker end to end.
**US3, US5: persistence** - `save_confidence`. Tested by unit tests on file contents and failure cases.

## Integration Points

Mosquitto and Home Assistant MQTT discovery; the systemd sandbox; the configuration file.

## Technical Constraints

PyYAML only; no per-frame logging; never log the password or the YAML error text.

## Risks & Mitigations
| Risk | Impact | Mitigation |
| --- | --- | --- |
| Edit corrupts the file | Service does not start | Re-parse and compare before replacing; atomic replace |
| Upgrade steps skipped | Changes not saved | Change refused, error logged, old value republished; README documents the steps |
| Anyone on the broker changes the value | Detection disabled | Broker credentials and ACL; every change is logged |
| Editor holds an old copy of the file | A change made over MQTT is overwritten | Documented in README |

## Open Questions

None.

## Next Steps
Run `/codeadvisor-dev:plan`.
