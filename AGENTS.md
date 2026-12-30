# AGENTS.md

## Purpose

`person-detector` watches RTSP camera streams from one or more video sources (a Dahua-style DVR or other RTSP sources), detects people with YOLO26n (NCNN runtime) and reports to Home Assistant over MQTT discovery. Target: Raspberry Pi 4, Ubuntu 24.04.

User-facing documentation (install, configuration, MQTT topics) is in [README.md](README.md). Design and project conventions are in [ARCHITECTURE.md](ARCHITECTURE.md).

## Stack

Python 3.12, `ncnn`, `numpy`, `paho-mqtt` (>= 2.0), `PyYAML`, and the `ffmpeg` binary. Runs as a systemd service.

## Key files

- `person_detector.py`: the whole application
- `config.example.yaml`: documented configuration template (`config.yaml` is local and git-ignored)
- `tests/`: `unittest` tests
- `models/`: the YOLO26n model exported to NCNN, one folder per input size (AGPL-3.0, from Ultralytics)
- `person-detector.service`, `person-detector.logrotate`: deployment files
- `adr/`: Architecture Decision Records

## Checking a change

Run `python -m unittest discover -s tests` (no camera, broker or model needed). There is no linter configured. With the model files available:

```bash
python person_detector.py --config config.yaml --check-config
python person_detector.py --config config.yaml --test-image frame.jpg
```

## Gotchas

- Never log an RTSP URL or a video source password; pass ffmpeg output through `redact()`.
- For the CPU, `use_vulkan_compute` must be set to `False` explicitly (NCNN's default segfaults on the Raspberry Pi). Vulkan options must be set before `load_param()`.
- On a Raspberry Pi 4 the V3D GPU is much slower than the CPU: keep `device: cpu` as the default.
- `detector.input_size` must match the `imgsz` used to export the model; it is `[width, height]`, while `imgsz` is height, width. Only the models in `models/` are versioned; the installed `model/` folder is not.
- Logging is deliberately quiet: nothing is logged per frame.
- A change to behaviour, configuration keys or MQTT topics must also update `README.md`, `config.example.yaml` and `CHANGELOG.md`.
- `VERSION` in `person_detector.py` is published to Home Assistant as `sw_version`.
- The service rewrites `config.yaml` (`save_setting`): keep the edit limited to the value, and never give the service write access to `/opt/person-detector`.
- A change of `fps` restarts ffmpeg through `CameraReader.set_fps` and must not be logged as an outage.

## Conventions

- Code, comments, documentation and commit messages are in English (en-US).
- Commit subjects are imperative sentences, without a type prefix.
- Branches are `<type>/<short-description>`, with type `feat`, `bug`, `hotfix` or `chore`.
- Issues are tracked in GitHub Issues.
