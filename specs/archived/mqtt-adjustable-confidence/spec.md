# Feature Specification: Adjustable detection confidence over MQTT

**Feature Branch**: `feat/mqtt-adjustable-confidence`
**Input**: Direct request: change the `confidence` detection setting from Home Assistant, over MQTT, without editing the configuration on the server or restarting the service.

## Context and Understanding

`confidence` is the minimum person score (0 to 1) for a detection: lower values detect more and raise more false alarms, higher values are stricter. Today it is read once at startup from `config.yaml` (`defaults`, overridable per camera, with `detector.confidence` as the fallback). Tuning it means connecting to the server, editing a root-owned file and restarting the service, which interrupts detection on every camera. Finding a good value usually takes several attempts, at different times of day, so each attempt is expensive.

## Feature Description

Home Assistant shows a "Confidence" control for each enabled camera, on the same device as its person entities, created automatically by MQTT discovery. Changing it takes effect on the running service, is saved to `config.yaml`, can be automated (for example, a stricter value at night), and does not require access to the server. `config.yaml` stays the single source of truth.

## Requirements *(mandatory)*

### Proposed solution

- **US-001**: As a Home Assistant user, I see the current confidence of each camera next to its person entities.
- **US-002**: As a Home Assistant user, I change a camera's confidence and the next analyzed frames use the new value.
- **US-003**: As a Home Assistant user, the value I chose is still in force after the service, the broker or Home Assistant restarts.
- **US-004**: As a Home Assistant user, I can change the value from automations.
- **US-005**: As the administrator, I open `config.yaml` and see the values actually in force.

### Functional Requirements

- **FR-001**: System MUST publish, through MQTT discovery, an adjustable numeric entity named "Confidence" for each enabled camera, on the same scale as the configuration file.
- **FR-002**: System MUST publish the value in force for each camera, retained, on every MQTT connection and whenever Home Assistant announces itself.
- **FR-003**: System MUST apply a new value received over MQTT without restarting the service or reconnecting camera streams.
- **FR-004**: System MUST accept numbers from 0.01 to 0.99 (control step 0.01); anything else MUST be ignored, logged as a warning, and answered by publishing the value in force again.
- **FR-005**: System MUST log every accepted change, with the camera, the old value and the new value.
- **FR-006**: System MUST save an accepted value in the camera's entry of `config.yaml`, adding the key when the camera was inheriting it from `defaults`.
- **FR-007**: Saving MUST change only that value: comments, key order, other settings (including manual edits made since startup) and file permissions are preserved.
- **FR-008**: Saving MUST never leave a truncated or invalid configuration file, even on power loss.
- **FR-009**: If the file cannot be saved, System MUST keep the previous value, log an error and publish the previous value again.
- **FR-010**: System MUST ignore retained command messages, so that an old message cannot override the file.
- **FR-011**: The service MUST be able to write its configuration without gaining write access to its own code or model files.
- **FR-012**: The confidence control MUST stay usable while the camera stream is unavailable, as long as the service is online.
- **FR-013**: Without any command received over MQTT, detection MUST behave exactly as it does today.

### Out of scope

- Adjusting other settings (`fps`, `detect_frames`, `clear_after`, `stale_after`, `nms_iou`).
- A control that changes all cameras at once.
- Reloading manual edits of `config.yaml` without a restart.
- Adding, removing or disabling cameras at runtime.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: A change made in Home Assistant is in force within 2 seconds, with no server access and no restart.
- **SC-002**: No camera stream is interrupted by a change.
- **SC-003**: After restarting the service or the broker, every camera reports the last value chosen.
- **SC-004**: An existing installation upgraded with an unchanged `config.yaml` detects as before until a value is changed.
- **SC-005**: After a change, the only difference in `config.yaml` is that camera's confidence.

## Decisions

1. One control per camera.
2. Values changed in Home Assistant survive restarts.
3. They are saved in `config.yaml`; there is no separate state file and therefore no precedence rule.
4. The control is named "Confidence" and uses the number as written in the file.
5. Step of 0.01. The range is 0.01 to 0.99, so that any two-decimal value valid in the file can be shown.

## Clarification Needed

None.

## Notes

- Today the service cannot write `config.yaml`: the file is `root:person-detector` with mode 640 and the systemd unit uses `ProtectSystem=strict`. File location, ownership and the unit have to change, and existing installations need an upgrade step.
- The current YAML library (PyYAML) discards comments when writing a file; FR-007 needs another approach.
- The configuration file holds the DVR password: any temporary or replaced file must not be more readable than the original.
- Any client allowed to publish on the broker will be able to change the value, including to one high enough to practically disable detection, and the change persists. Broker credentials and access control are the protection.
- `--test-image` keeps using the values from `config.yaml`.
- The project has no automated tests. Verification should cover valid and invalid commands, a failed save, preservation of the file content, restarts of the service and of the broker, and the control in a real Home Assistant.
- `README.md`, `config.example.yaml` (if it gains keys), `ARCHITECTURE.md`, `AGENTS.md`, `CHANGELOG.md` and `VERSION` have to be updated with the implementation.
