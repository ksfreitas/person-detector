# Chore: Adjustable FPS over MQTT

## Chore Description

Each camera already has a "Confidence" number in Home Assistant: a change applies without a service restart and is saved in `config.yaml`. Do the same for `fps` (frames analyzed per second), so both settings can be tuned from Home Assistant.

Expected behaviour, for each enabled camera:

- A `number` entity "FPS" under the device's configuration, a slider from 0.5 to 10 in steps of 0.5, usable while the camera stream is down.
- State on `<base>/<id>/fps` (retained), command on `<base>/<id>/fps/set` (retained commands are ignored).
- A valid command is saved in the camera's entry of `config.yaml` first and only then applied. If the save fails, the value does not change and the error is logged.
- An invalid or unchanged value writes nothing and republishes the value in force.
- The `fps` field of `<base>/<id>/attributes` shows the value in force, not the one read at startup.
- Disabling a camera removes its "FPS" control on the next connection, as already happens with "Confidence".

One thing differs from confidence. Confidence is read for every frame, but `fps` is part of the ffmpeg command (`-vf fps=...`) and the filter only takes its rate at start. Applying a new value means restarting that camera's ffmpeg process. This planned restart must not look like an outage: no "stream lost" warning, no backoff delay, no effect on the other cameras.

The confidence code is generalized to serve both settings instead of being duplicated. The behaviour, topics, `unique_id` and discovery payload of "Confidence" stay exactly as they are.

## Relevant Files

- `person_detector.py`: the whole application. Affected parts:
  - constants, `VERSION` and the module docstring
  - `parse_confidence`, `_write_confidence`, `replace_confidence`, `save_confidence`: hard-coded to the `confidence` key
  - `CameraReader`: builds the ffmpeg command once in `__init__` from `camera.fps`; treats every ffmpeg exit as a failure
  - `discovery_messages`: the `number` entity
  - `CameraState`: value in force, its publication and the `fps` attribute (`_publish_attributes` uses `self.camera.fps`)
  - `Monitor`: command topics, `_set_confidence`, `_publish_all` (clean-up for disabled cameras), `_analyse`
- `tests/test_confidence.py`: existing tests; they call the functions being renamed and assert `VERSION == "1.1.0"` and four discovery messages.
- `README.md`: entity list, "Changing the confidence from Home Assistant", topics table, "Upgrading from 1.0.x", "Logs".
- `config.example.yaml`: header comment about what the service rewrites; `fps` comment.
- `person-detector.service`: comment above `ReadWritePaths` (comment only).
- `ARCHITECTURE.md`: overview, module table, "Confidence change" flow.
- `AGENTS.md`: the gotcha that names `save_confidence`.
- `api.md`: public MQTT topics.
- `CHANGELOG.md`: release notes.

Do not change `specs/archived/` or `adr/001-mqtt-adjustable-confidence.md`: they are historical records.

### New Files

- `tests/test_camera_settings.py`: `tests/test_confidence.py` renamed with `git mv`, because it now covers both settings.
- `adr/002-fps-change-restarts-ffmpeg.md`: decision record (`adr_policy: full`).

## Step by Step Tasks

### 1. Create the branch

- `git switch -c feat/mqtt-adjustable-fps` from an up-to-date `main`.

### 2. Describe the adjustable settings in one table (`person_detector.py`)

Replace `CONFIDENCE_MIN` and `CONFIDENCE_MAX` with a table next to the dataclasses:

```python
@dataclass(frozen=True)
class NumberSetting:
    """A camera setting that Home Assistant can change through a "number" entity."""
    key: str        # key in the configuration file, CameraConfig attribute and MQTT topic
    name: str
    minimum: float
    maximum: float
    step: float
    icon: str


NUMBER_SETTINGS = (
    NumberSetting("confidence", "Confidence", 0.01, 0.99, 0.01, "mdi:tune"),
    NumberSetting("fps", "FPS", 0.5, 10, 0.5, "mdi:speedometer"),
)
```

- Keep the validation in `_camera` unchanged: the file still accepts any `fps` greater than 0 and at most 10.
- Set `VERSION = "1.2.0"`.
- Update the module docstring: the confidence and the frame rate can be changed from Home Assistant.

### 3. Generalize parsing and saving (`person_detector.py`)

| Now | Becomes |
| --- | --- |
| `parse_confidence(payload)` | `parse_setting(setting, payload)`: same logic with `setting.minimum` and `setting.maximum`, still rounded to two decimals, still rejecting NaN |
| `_write_confidence(text, entry, number)` | `_write_setting(text, entry, key, number)` |
| `replace_confidence(text, camera_id, value)` | `replace_setting(text, camera_id, key, value)` |
| `save_confidence(path, camera_id, value)` | `save_setting(path, camera_id, key, value)` |

- Replace every literal `"confidence"` / `confidence:` in these functions with `key`, including the three places in `_write_setting` that insert a missing key.
- The error message becomes `cannot set '{key}' of camera '{camera_id}' without changing other settings`.
- Keep the rest as is: node-based edit, comparison with the original, atomic replace, group and mode preserved, errors that never quote the file.

### 4. Let `CameraReader` change its frame rate (`person_detector.py`)

- In `__init__`, add `self._fps = camera.fps` and `self._restart_requested = False`, both guarded by `self._lock`. Keep `url` and `transport` in private attributes and drop `self._cmd`.
- Add `_command(self, fps: float) -> list[str]`, returning exactly today's command with `scale_filter(self._size, fps)`. The command contains the RTSP URL: never log it.
- Add the public method:

```python
def set_fps(self, fps: float) -> None:
    """Use a new frame rate. ffmpeg only takes it at start, so the current process is replaced."""
    with self._lock:
        self._fps = fps
        self._restart_requested = True
        proc = self._proc
    if proc is not None:
        _kill_quietly(proc)
```

- In `_start_process`, before `Popen`, take the rate and clear the request under the lock:

```python
with self._lock:
    fps = self._fps
    self._restart_requested = False
```

- In the existing locked block that registers the process, also kill it when `self._restart_requested` is set. This covers a `set_fps` that ran between reading the rate and registering the process.
- In `run`, after `_finish_process()` and the `_stop_event` check, and before `_on_stream_failed()`:

```python
with self._lock:
    restarting = self._restart_requested
if restarting:  # planned restart for a new frame rate: not an outage, no backoff
    continue
```

- Only `_start_process` clears the request. Do not reset `_outage_since` or `_backoff` in `set_fps`: a change made during a real outage must not hide it or log a false "stream restored".
- In `run`, log the starting rate from `self._fps`.

### 5. Publish both settings (`person_detector.py`)

- `discovery_messages`: build the `number` entries in a loop over `NUMBER_SETTINGS`, after the three existing entities. Topic `{prefix}/number/{object_id}/{key}/config`, `unique_id` `{object_id}_{key}`, state `{base}/{cid}/{key}`, command `{base}/{cid}/{key}/set`; `mode`, `retain`, `entity_category` and `availability` as today.
- `CameraState`:
  - Replace `self.confidence` with `self.values: dict[str, float] = {s.key: getattr(camera, s.key) for s in NUMBER_SETTINGS}` (values in force).
  - Replace `set_confidence`, `publish_confidence` and `_publish_confidence` with `set_value(setting, value)`, `publish_value(setting)` and `_publish_value(setting)`, keeping the lock use and the clamping of the shown value to the control's range.
  - `_publish_attributes` uses `self.values["fps"]`. `set_value` also publishes the attributes when the key is `fps`.
  - `publish_snapshot` publishes every setting.

### 6. Handle the commands (`person_detector.py`)

- `Monitor.__init__`: replace `_confidence_commands` with `self._commands`, mapping each command topic to `(camera_id, setting)` for every enabled camera and every setting.
- Rename `_set_confidence` to `_handle_command`, with the same flow: validate, save, log, apply; otherwise republish the value in force. Log messages name the setting, for example `camera garage_1: fps changed from 1 to 2`. Keep the `# NOSONAR` comment on the error line.
- After a successful save, call `state.set_value(setting, value)` and, for `fps`, `self.readers[camera_id].set_fps(value)`. Never call `set_fps` when the value is unchanged, invalid or was not saved.
- `_analyse` uses `self.states[camera.id].values["confidence"]`.
- `_publish_all`: for disabled cameras, clear the discovery topic of every setting in `NUMBER_SETTINGS`.
- Confirm nothing still refers to the old names: `grep -nE "CONFIDENCE_M|(parse|replace|save|write|set|publish)_confidence|_confidence_commands" person_detector.py` prints nothing.

### 7. Update and extend the tests

- `git mv tests/test_confidence.py tests/test_camera_settings.py`; update its docstring, the renamed calls and the constants test (`1.2.0`, limits of both settings). Expect five discovery messages. Do not weaken any existing confidence assertion.
- Add tests for `fps`:
  - `parse_setting`: accepts `0.5`, `1`, `2.5`, `10`; rejects empty, `abc`, `nan`, `inf`, `0`, `0.4`, `10.5`, `-1`.
  - `replace_setting`: on `config.example.yaml`, changes only the `fps` line of the chosen camera, not the one in `defaults`; adds a missing key below `id`; writes `2`, not `2.0`.
  - Discovery: topic, `unique_id`, state and command topics, 0.5 / 10 / 0.5 and application-only availability.
  - `CameraState`: the snapshot publishes `fps`; a file value of `0.2` is shown as `0.5` while the value in force stays `0.2`; `set_value` publishes attributes with the new `fps`.
  - `Monitor`: a valid command received through `mqtt._handle_message` is saved, published and passed to the reader's `set_fps`; invalid, unchanged and failed-save commands never call `set_fps`; a `fps` command leaves confidence alone and the reverse; the other camera's reader is not touched.
  - Disabled camera: both `number` discovery topics are cleared.
- Add `CameraReaderTests`, which need neither ffmpeg nor a camera. Use a tiny frame size and patch `_command` to return `[sys.executable, "-c", <script that writes frames until killed>]`, recording the requested rates. Use events with timeouts instead of fixed sleeps, and stop and join the reader in `addCleanup`:
  - `_command` places `fps=` first in the filter chain with the given value.
  - `set_fps` on a running reader: frames resume from a new process with the new rate, no WARNING is logged and the backoff wait is not used (patch `BACKOFF_MIN` to a value longer than the test's timeout).
  - `set_fps` before `start()`: the first process uses the new rate.
  - `set_fps` called while `Popen` is running (patched `Popen` that calls it): that process is killed and the next one uses the new rate.
  - An ffmpeg exit without `set_fps` still logs "stream lost" (regression guard).

### 8. Update the documentation

- `README.md`:
  - Five entities per camera; add `number` "FPS".
  - Rename the section to "Changing the confidence and FPS from Home Assistant" and cover both ranges. Explain that an FPS change reconnects that camera's stream, so it goes a few seconds without analysis, and that a value set in the file below 0.5 is shown as 0.5.
  - Say how to choose the FPS: all cameras share one detector, so at about 0.2 s per detection a Raspberry Pi 4 analyzes about 5 frames per second in total, and frames beyond that are dropped. Keep `1 / fps` well below `stale_after` and `clear_after`.
  - Topics table: `<base>/<id>/fps` and `<base>/<id>/fps/set`.
  - "Upgrading from 1.0.x": the closing sentence applies to changes of confidence or FPS.
  - "Logs": confidence and FPS changes.
- `config.example.yaml`: the header comment names `confidence` and `fps`; the `fps` default comment gives the accepted range (greater than 0, at most 10).
- `person-detector.service`: comment mentions both settings. No directive changes.
- `ARCHITECTURE.md`: overview, function names in the module table, `CameraReader` (planned restart), and the "Confidence change" flow renamed to "Setting change" with the FPS difference.
- `AGENTS.md`: `save_confidence` becomes `save_setting`. Add a gotcha: a change of `fps` restarts ffmpeg through `CameraReader.set_fps` and must not be logged as an outage.
- `api.md`: section `mqtt-adjustable-fps` with the two topics and the discovery topic.
- `CHANGELOG.md`: version 1.1.0 is already in production, so rename its block from `Unreleased` to `1.1.0 - 2026-12-26` and drop its "Version 1.1.0." line. Add a new `Unreleased` block on top: the "FPS" number under Added; "Version 1.2.0. No upgrade step from 1.1.0." under Changed.
- `adr/002-fps-change-restarts-ffmpeg.md`, in the format of ADR-001. Decision: restart only that camera's ffmpeg. Rejected alternatives: running ffmpeg at the maximum rate and dropping frames in Python (scales and copies up to 10 frames per second per camera all the time on a Raspberry Pi), and restarting the whole service (interrupts every camera).

### 9. Run the validation commands

- Run everything below and fix any failure. Review `git diff` to confirm that no password or RTSP URL reaches a log or a test.

## Validation Commands

The system Python has no dependencies installed, so use a temporary virtual environment. `ncnn` is not needed: the tests replace it with a stub.

```bash
python3 -m venv /tmp/person-detector-venv
/tmp/person-detector-venv/bin/pip install -q numpy "paho-mqtt>=2.0" PyYAML

# All tests; the baseline before the chore is 54 passing
/tmp/person-detector-venv/bin/python -m unittest discover -s tests -v

# The new reader tests are threaded: repeat the suite to expose timing problems
for i in $(seq 1 20); do /tmp/person-detector-venv/bin/python -m unittest discover -s tests 2>&1 | tail -1; done | sort | uniq -c

# No leftover names outside the historical records (must print nothing)
grep -rnE "CONFIDENCE_M(IN|AX)|(parse|replace|save|_write|_set|_publish)_confidence|_confidence_commands" \
  person_detector.py tests README.md ARCHITECTURE.md AGENTS.md api.md

git diff --check
rm -rf /tmp/person-detector-venv
```

On a machine with `ncnn` installed (the Raspberry Pi), also run:

```bash
python person_detector.py --config config.yaml --check-config
```

Manual check after deployment, since the tests use neither a real ffmpeg nor a DVR: move the "FPS" slider of one camera and confirm that

- the log shows `fps changed from X to Y` and no "stream lost" for that camera;
- the camera does not become unavailable;
- `config.yaml` changed only in that value;
- the next statistics line has a frame count that matches the new rate.

## Notes

- **Range.** The control stops at 0.5 because slower rates get close to `stale_after` (15 s) and `clear_after` (10 s), and a camera slower than `stale_after` is reported unavailable and restarted by the watchdog. The file still accepts lower values.
- **Gap during a change.** The reconnection normally takes a few seconds. If it lasts longer than `clear_after` while a person is present, a `cleared` event is followed by a new `detected`. If the DVR does not answer, the usual outage handling applies.
- **Rates above the camera's own.** ffmpeg repeats frames to reach the requested rate, which costs CPU and detects nothing new.
- **Security.** Anyone allowed to publish on the broker can change the FPS too, for example to overload the CPU. The existing README advice on broker credentials and access control covers both settings.
- **Deployment.** From 1.1.0, updating the code and restarting the service is enough. The unit file changes only in a comment. Deployment is not part of this chore.
