# person-detector

Watches one or more RTSP camera streams, from a Dahua-style DVR or other RTSP
sources, detects people with a YOLO26n model (NCNN runtime, CPU only) and reports
the result to Home Assistant through the Mosquitto MQTT broker, using MQTT discovery.

Target: Raspberry Pi 4, Ubuntu 24.04, Python 3.12.

For every camera Home Assistant gets five entities:

- `binary_sensor` "Person" (device class `occupancy`)
- `sensor` "Person count"
- `event` "Person event" (event types `detected` and `cleared`)
- `number` "Confidence" (under the device's configuration): detection sensitivity, adjustable
- `number` "FPS" (under the device's configuration): frames analyzed per second, adjustable

The service recovers by itself from network drops, broker restarts and DVR outages.

## Layout in /opt/person-detector

- `person_detector.py` - the application
- `requirements.txt` - Python dependencies
- `model/` - `model.ncnn.param` and `model.ncnn.bin`, copied from one of the folders in `models/`
- `venv/` - Python virtual environment

The configuration is `/etc/person-detector/config.yaml` (copied from `config.example.yaml`). It lives outside `/opt` because the service writes to it and must not be able to write to its own code.

## Model

The repository includes YOLO26n, exported to NCNN in two input sizes:

| Folder | `detector.input_size` | Use it for |
| --- | --- | --- |
| `models/yolo26n-320x224` | `[320, 224]` | landscape cameras, such as 16:9 or 704x480 (recommended) |
| `models/yolo26n-320x320` | `320` | portrait or square cameras, or a mix of shapes |

Cameras are letterboxed to the model input, and the gray bars cost as much CPU as the picture. For landscape cameras 320x224 shows the same picture at the same scale as 320x320 with 30% fewer pixels. One model serves all cameras. Always change the model files and `input_size` together.

YOLO26n gives slightly lower scores than YOLO11n, which earlier versions used. Your `confidence` settings can stay as they are; if a camera starts to miss people, lower its value by 0.05 to 0.07.

To use another size or another YOLO model, export it on any machine with Python (the export needs `ultralytics` and PyTorch, the service does not):

```bash
python3 -m venv /tmp/export && /tmp/export/bin/pip install ultralytics
/tmp/export/bin/yolo export model=yolo26n.pt format=ncnn imgsz=224,320
# copy yolo26n_ncnn_model/model.ncnn.param and model.ncnn.bin to /opt/person-detector/model/
```

Mind the order: `imgsz` is height, width, while `input_size` is `[width, height]`. Both must be multiples of 32. YOLO11n and YOLO26n work without code changes.

## Install

Needs `ffmpeg` and `python3-venv`, and a running Mosquitto broker that Home Assistant uses.

```bash
sudo apt install ffmpeg python3-venv
sudo useradd --system --no-create-home --shell /usr/sbin/nologin person-detector
sudo mkdir -p /opt/person-detector/model
sudo cp person_detector.py requirements.txt /opt/person-detector/
sudo cp models/yolo26n-320x224/model.ncnn.* /opt/person-detector/model/   # must match detector.input_size
sudo python3 -m venv /opt/person-detector/venv
sudo /opt/person-detector/venv/bin/pip install -r /opt/person-detector/requirements.txt
sudo install -d -o root -g person-detector -m 0770 /etc/person-detector
sudo install -o root -g person-detector -m 0640 config.example.yaml /etc/person-detector/config.yaml
sudoedit /etc/person-detector/config.yaml     # DVR password and cameras
sudo cp person-detector.service /etc/systemd/system/
sudo cp person-detector.logrotate /etc/logrotate.d/person-detector
sudo systemctl daemon-reload
sudo systemctl enable --now person-detector
```

If the DVR password contains URL-reserved characters (`@ : / ? # %`), write them
percent-encoded in the `password` value. The systemd unit creates
`/var/log/person-detector` itself.

### Upgrading from 1.x

Version 2.0.0 replaces the top-level `dvr` section with `video_sources`, a list of
video sources whose first item is the default for every camera.

1. Copy the new `person_detector.py` to `/opt/person-detector/`, as in Install.
2. In `/etc/person-detector/config.yaml`, rename `dvr:` to `video_sources:`, turn the section into a list item and add `id: dvr` as its first key, for example:

```yaml
video_sources:
  - id: dvr
    host: 192.168.0.2
    username: admin
    password: "CHANGE_ME"
    rtsp_transport: tcp
```

Keep the other keys, such as a custom `rtsp_url`. The cameras need no change: they use the first source.
3. Check the file with `--check-config` (see Command line), then run `sudo systemctl restart person-detector`.

Until step 2 is done, the service refuses to start and `--check-config` reports the `dvr` section.

### Upgrading from 1.0.x

The configuration moved from `/opt/person-detector` to `/etc/person-detector`. From the new source directory:

```bash
sudo install -d -o root -g person-detector -m 0770 /etc/person-detector
sudo mv /opt/person-detector/config.yaml /etc/person-detector/config.yaml
sudo cp person_detector.py /opt/person-detector/
sudo cp person-detector.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl restart person-detector
```

If `/opt/person-detector` is a git clone, run `sudo git -C /opt/person-detector pull --ff-only` instead of the `cp person_detector.py` line. The other steps are still needed: pulling does not update the installed unit.

Without these steps a change of confidence or FPS in Home Assistant is refused and logged.

## Configuration

`config.yaml` sections:

| Key | Meaning |
| --- | --- |
| `video_sources` | list of RTSP sources; the first one is the default. Each has `id` (lowercase letters, digits, underscores; unique), `rtsp_url` template (default: the Dahua-style path), `host`, `username`, `password` (each required only if the template uses it), `rtsp_transport` (`tcp`/`udp`, default `tcp`), `subtype` (0 main, 1 sub, default 1) |
| `mqtt` | `host`, `port`, `username`, `password`, `client_id`, `base_topic`, `discovery_prefix`, `ha_status_topic` |
| `detector` | `model_param`, `model_bin`, `input_size` (must match the model: one number for a square, or `[width, height]`; multiples of 32), `threads`, `device` (`cpu`, `auto`, `vulkan`, `vulkan:N`), `confidence`, `nms_iou` |
| `defaults` | per-camera defaults: `source`, `fps`, `confidence`, `detect_frames`, `clear_after`, `stale_after` |
| `cameras` | list of `id` (lowercase, digits, underscores), `name`, `source` (an `id` from `video_sources`, default the first), `channel` (from 1, per camera only; required if the source's `rtsp_url` has `{channel}`), optional `enabled: false` and any default |
| `logging` | `file`, `level`, `stats_interval` (seconds, 0 disables the statistics line) |

Each camera may override any value from `defaults`. The shipped example monitors
channel 7 at 2 fps and channels 6 and 8 at 1 fps.

The `rtsp_url` template of a source takes `{username}`, `{password}`, `{host}`, `{channel}` and `{subtype}`. Any other placeholder, or a broken template, is refused at startup. A camera reads the first source unless it sets `source`. A source whose template has no `{channel}`, such as a camera or RTSP server with its own paths, serves cameras that have no `channel`:

```yaml
video_sources:
  - id: dvr
    # ...
  - id: doorbell
    host: "127.0.0.1:8654"
    username: allo
    password: "CHANGE_ME"
    rtsp_url: "rtsp://{username}:{password}@{host}/sd"
cameras:
  - id: front_door
    source: doorbell
```

A `channel` set on a camera whose source has no `{channel}` is not used in the URL; it is only reported in the attributes and the logs. Each source has its own `rtsp_transport`, used by the cameras that read it. Percent-encode reserved characters in a password. The configuration file holds every source password, so protect the file.

`confidence` is the detection sensitivity, a minimum person score from 0 to 1: lower values detect more (and raise more false alarms), higher values are stricter. Set it under `defaults` or per camera.

### Changing the confidence and FPS from Home Assistant

Each camera has a "Confidence" slider (0.01 to 0.99) and an "FPS" slider (0.5 to 10, in steps of 0.5). A new confidence applies to the next analyzed frames, without a restart. A new FPS reconnects that camera's stream, so that camera goes a few seconds without analysis; the other cameras are not affected. Both values are saved in the camera's entry of `config.yaml`, adding the key if the camera was using the default. Only that value changes in the file; comments and layout are kept. After the first save the file owner is `person-detector`.

- If the file cannot be saved, the value does not change and the error is logged.
- An FPS below 0.5 set in the file is shown as 0.5 in Home Assistant; the camera keeps using the value from the file.
- Retained command messages are ignored.
- Other edits made to the file while the service runs are kept, but still need a restart to apply. If an editor already had the file open, saving it overwrites a value changed from Home Assistant in the meantime.
- Anyone allowed to publish on the broker can change either value, including to one that practically disables detection or to a frame rate that overloads the CPU: protect the broker with credentials and access control.

To choose the FPS, remember that all cameras share one detector: at about 0.12 s per detection with the 320x224 model, a Raspberry Pi 4 analyzes about 8 frames per second in total at most, and frames beyond that are dropped. Keep `1 / fps` well below `stale_after` and `clear_after`.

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

Measured on a Raspberry Pi 4 with YOLO11n at 320x320: about 0.2 s per detection on the CPU and about 1.5 s on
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
| `<base>/<id>/attributes` | JSON: camera, name, source, channel (`null` when the source's `rtsp_url` has no `{channel}`), fps, last_detected, last_cleared, last_score | yes |
| `<base>/<id>/confidence` | confidence in force, for example `0.5` | yes |
| `<base>/<id>/confidence/set` | command: number from 0.01 to 0.99 (retained messages are ignored) | no |
| `<base>/<id>/fps` | frame rate in force, limited to 0.5 to 10 (the real rate is in the attributes), for example `2` | yes |
| `<base>/<id>/fps/set` | command: number from 0.5 to 10 (retained messages are ignored) | no |
| `<base>/<id>/event` | JSON: event_type (`detected`/`cleared`), camera, name, count, score, timestamp | no |

Discovery messages are published under `homeassistant/` on every connection and
whenever Home Assistant announces `online` on `homeassistant/status`.

## Command line

```bash
sudo /opt/person-detector/venv/bin/python /opt/person-detector/person_detector.py --check-config
sudo /opt/person-detector/venv/bin/python /opt/person-detector/person_detector.py --test-image frame.jpg
```

- `--check-config` validates the file and prints one line per video source and one per camera.
- `--test-image PATH` decodes one image like a camera frame, prints the number
  of people and each score and box (in the pixels of the model input), and exits. It uses `detector.confidence`, not the per-camera values.
- `--config PATH` selects another configuration file.

## Tests

```bash
python -m unittest discover -s tests
```

They need the packages of `requirements.txt` (`ncnn` may be missing) and no camera, broker or model.

## Logs

- Log file: `/var/log/person-detector/person-detector.log`, rotated weekly
  (or at 5 MB) and kept for four compressed copies by `person-detector.logrotate`.
- Logging is quiet: person detected and cleared transitions, stream lost and
  restored (with the outage duration), MQTT connection changes, confidence and FPS changes, start and stop,
  and one statistics line per camera every `stats_interval` seconds.
- Nothing is logged per frame. The RTSP URL and password are never logged.

## Service

`person-detector.service` runs the app as the `person-detector` user with
`Restart=always`. It starts after the network is online and after Mosquitto.
Stream and broker failures are retried with a backoff of 2 s doubling up to 60 s,
and a stalled stream is restarted by the watchdog. The unit also adds the `render` and `video` groups (GPU access) and keeps the GPU shader cache in `/var/cache/person-detector`. The unit lets the service write only to `/etc/person-detector`, its log and its shader cache.

## Support

If person-detector is useful to you, you can support its development through
[GitHub Sponsors](https://github.com/sponsors/ksfreitas).

## License

person-detector is licensed under the [GNU Affero General Public License v3.0](LICENSE). The YOLO26n model in `models/` is by [Ultralytics](https://github.com/ultralytics/ultralytics), also under AGPL-3.0; see [models/README.md](models/README.md).
