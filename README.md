# person-detector

Watches one or more RTSP cameras of a Dahua-style DVR, detects people with a
YOLO11n model (NCNN runtime, CPU only) and reports the result to Home Assistant
through the Mosquitto MQTT broker, using MQTT discovery.

Target: Raspberry Pi 4, Ubuntu 24.04, Python 3.12.

For every camera Home Assistant gets three entities:

- `binary_sensor` "Person" (device class `occupancy`)
- `sensor` "Person count"
- `event` "Person event" (event types `detected` and `cleared`)

The service recovers by itself from network drops, broker restarts and DVR outages.

## Layout in /opt/person-detector

- `person_detector.py` - the application
- `requirements.txt` - Python dependencies
- `config.yaml` - your configuration (copied from `config.example.yaml`)
- `model/` - `model.ncnn.param` and `model.ncnn.bin` (YOLO11n exported to NCNN, input size 320)
- `venv/` - Python virtual environment

## Model

The model files are not stored in this repository. Export YOLO11n to NCNN once,
on any machine with Python (the export needs `ultralytics` and PyTorch, the
service does not):

```bash
python3 -m venv /tmp/export && /tmp/export/bin/pip install ultralytics
/tmp/export/bin/yolo export model=yolo11n.pt format=ncnn imgsz=320
# copy yolo11n_ncnn_model/model.ncnn.param and model.ncnn.bin to /opt/person-detector/model/
```

`imgsz` must match `detector.input_size` (320 by default). The YOLO11n weights
are published by Ultralytics under the AGPL-3.0 license.

## Install

Needs `ffmpeg` and `python3-venv`, and a running Mosquitto broker that Home Assistant uses.

```bash
sudo apt install ffmpeg python3-venv
sudo useradd --system --no-create-home --shell /usr/sbin/nologin person-detector
sudo mkdir -p /opt/person-detector/model
sudo cp person_detector.py requirements.txt /opt/person-detector/
sudo cp model.ncnn.param model.ncnn.bin /opt/person-detector/model/
sudo python3 -m venv /opt/person-detector/venv
sudo /opt/person-detector/venv/bin/pip install -r /opt/person-detector/requirements.txt
sudo cp config.example.yaml /opt/person-detector/config.yaml
sudo chown root:person-detector /opt/person-detector/config.yaml
sudo chmod 640 /opt/person-detector/config.yaml
sudoedit /opt/person-detector/config.yaml      # DVR password and cameras
sudo cp person-detector.service /etc/systemd/system/
sudo cp person-detector.logrotate /etc/logrotate.d/person-detector
sudo systemctl daemon-reload
sudo systemctl enable --now person-detector
```

If the DVR password contains URL-reserved characters (`@ : / ? # %`), write them
percent-encoded in the `password` value. The systemd unit creates
`/var/log/person-detector` itself.

## Configuration

`config.yaml` sections:

| Key | Meaning |
| --- | --- |
| `dvr` | `host`, `username`, `password`, `rtsp_url` template, `rtsp_transport` (`tcp`/`udp`), `subtype` (0 main, 1 sub) |
| `mqtt` | `host`, `port`, `username`, `password`, `client_id`, `base_topic`, `discovery_prefix`, `ha_status_topic` |
| `detector` | `model_param`, `model_bin`, `input_size` (must match the model), `threads`, `device` (`cpu`, `auto`, `vulkan`, `vulkan:N`), `confidence`, `nms_iou` |
| `defaults` | per-camera defaults: `fps`, `confidence`, `detect_frames`, `clear_after`, `stale_after` |
| `cameras` | list of `id` (lowercase, digits, underscores), `name`, `channel` (from 1), optional `enabled: false` and any default |
| `logging` | `file`, `level`, `stats_interval` (seconds, 0 disables the statistics line) |

Each camera may override any value from `defaults`. The shipped example monitors
channel 7 at 2 fps and channels 6 and 8 at 1 fps.

`confidence` is the detection sensitivity, a minimum person score from 0 to 1: lower values detect more (and raise more false alarms), higher values are stricter. Set it under `defaults` or per camera.

## Hardware acceleration

NCNN can run the model on a GPU through Vulkan. Choose it with `detector.device`:

| Value | Meaning |
| --- | --- |
| `cpu` | CPU only (default) |
| `auto` | first hardware Vulkan GPU, otherwise the CPU; CPU-emulated devices such as llvmpipe are skipped |
| `vulkan` / `vulkan:N` | Vulkan device 0 / N; falls back to the CPU with a warning if it does not exist |

Requirements: a Vulkan driver (`mesa-vulkan-drivers` on Ubuntu), a GPU render node in
`/dev/dri` (on a Raspberry Pi this needs `dtoverlay=vc4-kms-v3d` in
`/boot/firmware/config.txt`) and access to it, which the systemd unit grants through the
`render` and `video` groups. The log and `--test-image` show the device in use.

The first start on a GPU compiles its shaders, which can take minutes on small GPUs;
Mesa caches them in `/var/cache/person-detector` for the next starts.

Measured on a Raspberry Pi 4: about 0.2 s per detection on the CPU and about 1.5 s on
the V3D GPU, so keep `cpu` there. A GPU helps on machines with a capable GPU, such as
a mini PC with Intel or AMD graphics. NPUs such as Hailo or Coral are not supported by
NCNN and would need another backend.

## MQTT topics

`<base>` is `mqtt.base_topic` (default `person_detector`), `<id>` the camera id.

| Topic | Payload | Retained |
| --- | --- | --- |
| `<base>/status` | `online` / `offline` (app availability, also the last will) | yes |
| `<base>/<id>/availability` | `online` / `offline` (camera stream) | yes |
| `<base>/<id>/person` | `ON` / `OFF` | yes |
| `<base>/<id>/count` | number of people in the frame | yes |
| `<base>/<id>/attributes` | JSON: camera, name, channel, fps, last_detected, last_cleared, last_score | yes |
| `<base>/<id>/event` | JSON: event_type (`detected`/`cleared`), camera, name, count, score, timestamp | no |

Discovery messages are published under `homeassistant/` on every connection and
whenever Home Assistant announces `online` on `homeassistant/status`.

## Command line

```bash
/opt/person-detector/venv/bin/python person_detector.py --check-config
/opt/person-detector/venv/bin/python person_detector.py --test-image frame.jpg
```

- `--check-config` validates the file and prints one summary line per camera.
- `--test-image PATH` decodes one image like a camera frame, prints the number
  of people and each score and box (in the 320x320 input space), and exits.
- `--config PATH` selects another configuration file.

## Logs

- Log file: `/var/log/person-detector/person-detector.log`, rotated weekly
  (or at 5 MB) and kept for four compressed copies by `person-detector.logrotate`.
- Logging is quiet: person detected and cleared transitions, stream lost and
  restored (with the outage duration), MQTT connection changes, start and stop,
  and one statistics line per camera every `stats_interval` seconds.
- Nothing is logged per frame. The RTSP URL and password are never logged.

## Service

`person-detector.service` runs the app as the `person-detector` user with
`Restart=always`. It starts after the network is online and after Mosquitto.
Stream and broker failures are retried with a backoff of 2 s doubling up to 60 s,
and a stalled stream is restarted by the watchdog. The unit also adds the `render` and `video` groups (GPU access) and keeps the GPU shader cache in `/var/cache/person-detector`.
