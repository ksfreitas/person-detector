# ADR-001: The configuration file stays the single source of truth for confidence set over MQTT

**Status:** Accepted
**Date:** 2026-12-26
**Feature:** mqtt-adjustable-confidence
**Spec:** [Archived spec](../specs/archived/mqtt-adjustable-confidence/spec.md)

## Context

Tuning a camera's detection confidence required connecting to the server, editing a root-owned file and restarting the service. It had to become adjustable from Home Assistant, and the chosen value had to survive restarts.

## Decision

- Each enabled camera has a Home Assistant `number` entity; retained command messages are ignored.
- An accepted value is saved in `config.yaml` before it is used.
- Only the value is replaced in the file text, located with PyYAML node positions; the result is parsed and compared with the original, then the file is replaced atomically.
- The configuration moved to `/etc/person-detector`, the only configuration directory the service can write.

## Alternatives Considered

- A state file or retained MQTT messages holding overrides: two sources of truth and a precedence rule.
- Rewriting with `yaml.safe_dump`: drops comments. `ruamel.yaml`: new dependency that may reindent the file.
- Making `/opt/person-detector` writable: the service could replace its own code.
- Writing the file in place: a power loss could truncate it.

## Consequences

- Upgrading from 1.0.x needs manual steps (move the configuration, install the new unit).
- After the first save the configuration file is owned by the service user; group and mode are kept.
- YAML that cannot be edited safely (for example an aliased confidence) makes a change be refused.
- The project now has unit tests.

## Non-Obvious Constraints

- A higher confidence means a less sensitive detector.
- Anyone allowed to publish on the broker can change the value, including to one that practically disables detection.
- The configuration file holds the DVR password: no copy of it may be more readable than the original.
