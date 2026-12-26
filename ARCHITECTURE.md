# Architecture

## Overview

A single long-running Python process that turns DVR camera streams into Home Assistant entities: person presence, person count and person events. It recovers by itself from network drops, broker restarts and DVR outages.

## Stack

- Python 3.12, single module, no web server and no database
- `ffmpeg` subprocesses for RTSP decoding
- YOLO11n exported to NCNN, on the CPU or on a Vulkan GPU
- MQTT (Mosquitto) through `paho-mqtt` 2, with Home Assistant MQTT discovery
- YAML configuration, systemd service, logrotate

## Modules

Everything is in `person_detector.py`.

| Part | Responsibility |
| --- | --- |
| `load_config` and the `*Config` dataclasses | Read and validate the YAML; error messages never echo secrets |
| `CameraReader` | One thread per camera: runs ffmpeg, reads letterboxed RGB frames, reconnects with exponential backoff |
| `FrameQueue` | Keeps only the latest pending frame of each camera |
| `PersonDetector` | NCNN inference, person-class filtering and non-maximum suppression |
| `CameraState` | Per-camera detected/cleared state machine and its MQTT publications |
| `MqttPublisher`, `discovery_messages` | Broker connection, last will and Home Assistant discovery |
| `Monitor` | Wires the parts together, runs the detection worker and the supervisor loop, shuts down cleanly |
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

## CodeAdvisor Conventions

- language: en-US
- docs_location: root
- project_skills_dir: none
- adr_policy: full
- issue_tracker: GitHub Issues
- branch_template: <type>/<short-description>
- commit_types: feat, bug, hotfix, chore
- sonarqube_mode: none
