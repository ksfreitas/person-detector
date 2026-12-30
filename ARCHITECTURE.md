# Architecture

## Overview

A single long-running Python process that turns DVR camera streams into Home Assistant entities: person presence, person count, person events, and two adjustable settings per camera: the detection confidence and the frame rate (FPS). It recovers by itself from network drops, broker restarts and DVR outages.

## Stack

- Python 3.12, single module, no web server and no database
- `ffmpeg` subprocesses for RTSP decoding
- YOLO26n exported to NCNN (included in `models/`), on the CPU or on a Vulkan GPU
- MQTT (Mosquitto) through `paho-mqtt` 2, with Home Assistant MQTT discovery
- YAML configuration (also rewritten by the service), systemd service, logrotate

## Modules

Everything is in `person_detector.py`.

| Part | Responsibility |
| --- | --- |
| `load_config` and the `*Config` dataclasses | Read and validate the YAML; error messages never echo secrets |
| `parse_setting`, `replace_setting`, `save_setting` | Change one camera's confidence or FPS in the configuration file, atomically and without touching anything else |
| `CameraReader` | One thread per camera: runs ffmpeg, reads letterboxed RGB frames, reconnects with exponential backoff; a new FPS restarts ffmpeg as a planned restart, not an outage |
| `FrameQueue` | Keeps only the latest pending frame of each camera |
| `PersonDetector` | NCNN inference, person-class filtering and non-maximum suppression |
| `CameraState` | Per-camera detected/cleared state machine, values in force (confidence and FPS) and their MQTT publications |
| `MqttPublisher`, `discovery_messages` | Broker connection, command subscription, last will and Home Assistant discovery |
| `Monitor` | Wires the parts together, runs the detection worker and the supervisor loop, handles setting commands, shuts down cleanly |
| `main`, `run_test_image` | Command line: service (default), `--check-config`, `--test-image` |

## Main Flows

### Detection

1. Each `CameraReader` reads frames from its ffmpeg process at the camera's `fps` and puts them in the `FrameQueue`.
2. One detection thread takes at most one frame per camera in each pass, so a slow detector drops old frames instead of building a backlog.
3. `CameraState.update` reports `detected` after `detect_frames` consecutive frames with a person.
4. The supervisor reports `cleared` after `clear_after` seconds without a person.

### Supervision

Once per second `Monitor` marks a camera unavailable when no frame arrived for `stale_after` seconds, kills a stalled ffmpeg process (a new process gets the full `stale_after` to deliver a frame) and periodically logs statistics.

### MQTT connection

On every connection, and when Home Assistant announces `online` on its birth topic, the service publishes discovery and the current state of every camera. The last will marks the application `offline`.

### Setting change

A command on `<base>/<id>/confidence/set` or `<base>/<id>/fps/set` (retained ones are ignored) is validated, saved in `config.yaml` and only then applied: the confidence is used by the detection thread, and the FPS restarts that camera's ffmpeg process at the new rate. The values are published on `<base>/<id>/confidence` and `<base>/<id>/fps`. The file is the single source of truth: only that value is replaced in its text, and it lives in `/etc/person-detector`, the only configuration directory the service can write.

The confidence is read for every frame, but the FPS is part of the ffmpeg command (`-vf fps=...`), which only takes its rate at start. The restart is planned: it is not an outage, so there is no "stream lost" warning, no backoff delay and no effect on the other cameras.

## CodeAdvisor Conventions

- language: en-US
- docs_location: root
- project_skills_dir: none
- adr_policy: full
- issue_tracker: GitHub Issues
- branch_template: <type>/<short-description>
- commit_types: feat, bug, hotfix, chore
- sonarqube_mode: none

## mqtt-adjustable-confidence — 2026-12-26

Home Assistant can change each camera's confidence over MQTT. The service writes the value to `config.yaml`, which moved to `/etc/person-detector`. Public topics are in [api.md](api.md); the decision is recorded in [ADR-001](adr/001-mqtt-adjustable-confidence.md).

## mqtt-adjustable-fps — 2026-12-26

Home Assistant can also change each camera's frame rate over MQTT, through the same settings table, commands and file rewrite as the confidence. A new rate restarts only that camera's ffmpeg process as a planned restart. Public topics are in [api.md](api.md); the decision is recorded in [ADR-002](adr/002-fps-change-restarts-ffmpeg.md).

## lighter-detection-model — 2026-12-30

The model input no longer has to be square: `detector.input_size` is one number or `[width, height]`, the same for every camera, and it defines the ffmpeg letterbox, the frame size and the model files that fit. The repository includes YOLO26n exported to NCNN for 320x224 and 320x320 in `models/`; the service still loads its model from the paths in the configuration. The project is licensed under AGPL-3.0, like the models. The measurements and the decision are recorded in [ADR-003](adr/003-detection-model.md).
