# Tasks: Adjustable detection confidence over MQTT

**Branch**: feat/mqtt-adjustable-confidence **Specs**: [spec.md](spec.md) **Architecture**: [architecture.md](architecture.md) **Status**: Completed ✅

## Phase 1: Saving the value ✅ (~1h) [US3, US5]
**Goal**: change one camera's confidence in the file text, safely. **Independent Test**: unit tests on file contents.

- [x] T001 Add `parse_confidence`, `replace_confidence` and `save_confidence` to `person_detector.py`

**Checkpoint**: ✋ file rewriting complete

## Phase 2: Home Assistant control ✅ (~1h) 🎯 MVP [US1, US2, US4]
**Goal**: see and change the value in Home Assistant. **Independent Test**: publish a command to a broker and read the state and the file.

- [x] T002 Add command subscription to `MqttPublisher` in `person_detector.py`, ignoring retained commands
- [x] T003 Add the `number` discovery entry and the confidence state to `person_detector.py`
- [x] T004 Handle commands in `Monitor`, use the current value for detection, set version 1.1.0 in `person_detector.py`

**Checkpoint**: ✋ feature complete in code

## Final Phase: Deployment, tests and docs ✅ (~1h)

- [x] T005 [P] Move the configuration path and add `ReadWritePaths` in `person-detector.service`; comment in `config.example.yaml`
- [x] T006 [P] Add `tests/test_confidence.py`
- [x] T007 [P] Update `README.md` (usage, topics, install, upgrade)
- [x] T008 [P] Update `ARCHITECTURE.md`, `AGENTS.md` and `CHANGELOG.md`
- [x] T009 Run the unit tests and an end-to-end check with a real broker

## Dependencies & Execution Order
T001 to T004 are sequential (same file). T005 to T008 are independent of each other. T009 comes last.

## Implementation Strategy
One delivery: the upgrade steps, the unit file and the code must ship together.

## Progress Tracking
⏳ Not Started · ⏰ In Progress · ✅ Completed
