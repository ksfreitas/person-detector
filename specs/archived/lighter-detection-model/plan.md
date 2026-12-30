# Chore: Lighter detection model for the Raspberry Pi 4

## Chore Description

Test detection models that use less CPU than the current YOLO11n at 320x320 on the production Raspberry Pi 4, and adopt the best one if it detects people as well as the current model.

The detections turn lights on, so the priorities are, in this order:

1. Do not miss people, above all at night.
2. Shortest time from a person appearing to the detection.
3. Lowest CPU use.

If no candidate passes the acceptance criteria, the outcome is "keep YOLO11n at 320x320 with 2 threads", recorded with the measurements. That is a valid result.

### Baseline (measured on 2026-12-30)

Five cameras request 6 frames per second in total (1.5 + 1 + 1 + 1 + 1.5) and share one detector. The Pi runs at 1.5 GHz next to Home Assistant, UniFi and five `ffmpeg` processes.

Live service, 30 s per row:

| `threads` | Inference | Frames analyzed | Detector CPU (100% = one core) |
| --- | --- | --- | --- |
| 4 (before) | 220 ms | 4.4/s | 177% |
| 2 (in production now) | 195 ms | 4.9/s | 169% |

Service stopped, random input, 12 frames per row:

| `threads` | Wall time per frame | CPU time per frame |
| --- | --- | --- |
| 4 | 164 ms | 517 ms |
| 2 | 143 ms | 282 ms |
| 1 | 217 ms | 218 ms |

What this means:

- The detector is saturated: it still drops about 18% of the requested frames, and one pass over the five cameras takes about 1 s. A slightly lighter model would first analyze more frames and barely lower the CPU use, so a candidate is judged on CPU per frame **and** on the live CPU use with every frame analyzed.
- Isolated numbers are optimistic: 2 threads saved 45% of the CPU per frame in isolation and about 15% live. The final decision needs a live measurement.
- `use_bf16_storage` saved only 5 to 7% with 2 or 4 threads and changed the output; `openmp_blocktime` gave no consistent gain. Neither is pursued.

### Main idea: stop computing the letterbox bars

The DVR sub streams are 704x480 (four cameras) and the doorbell is 1920x1080. Letterboxed to 320x320, they fill only 320x218 and 320x180 pixels; the rest is gray. A 320x224 input shows the network the same picture at the same scale with 30% fewer pixels.

### Candidates

"Pixels" is relative to 320x320. For the same model the cost should follow it approximately; this is an estimate until measured.

| Group | Model | Input (width x height) | Pixels | Code change |
| --- | --- | --- | --- | --- |
| A | YOLO11n | 320x224 | 70% | input size only |
| A | YOLO11n | 256x192 | 48% | input size only |
| A | YOLO11n | 224x160 | 35% | input size only |
| A | YOLO26n | 320x224, 256x192, 224x160 | as above | input size only, if the output is `(84, N)` as expected |
| B | PP-PicoDet-S | 320x320 | - | new decoder |
| B | NanoDet-m | 320x320 | - | new decoder |
| B | FastestDet | 352x352 | - | new decoder |
| B | YOLOX-Nano | 416x416 | - | new decoder |

Published numbers behind the choice (COCO mAP50-95; not all at the same input size):

- YOLO11n: 2.6 M parameters, 6.5 GFLOPs, 39.5 mAP at 640. YOLO26n: 2.4 M, 5.5 GFLOPs, 40.9 mAP at 640. Cost at 320x224 is about 17.5% of the 640x640 cost.
- PP-PicoDet-S: 0.97 GFLOPs, 29.1 mAP at 320. By FLOPs it is close to YOLO11n at 320x224 (about 1.1), so it may gain little.
- NanoDet-m: 0.72 GFLOPs, 20.6 mAP at 320. YOLOX-Nano: 1.08 GFLOPs, 25.8 mAP at 416.
- FastestDet: 13.0 mAP at 352. It is the cheapest and by far the least accurate.
- No published Raspberry Pi 4 timing was found for YOLO11n or YOLO26n with NCNN.

Group B is timed, but reaches the accuracy test only through the gate in step 6.

Left out: YOLO-FastestV2 (accuracy like FastestDet, upstream licence not found), SSD MobileNet (slower than NanoDet-m in the NCNN benchmark), YOLOv5nu and YOLOv8n (heavier than YOLO11n), INT8 (see Notes), and training a custom model.

### First timing of group A (2026-12-30, on the Pi, service stopped)

Ten frames per row through `PersonDetector.detect`. The reference is the mean of a run at the start and one at the end.

| Model | Input | 2 threads: wall / CPU per frame | 1 thread: wall / CPU per frame |
| --- | --- | --- | --- |
| YOLO11n (reference) | 320x320 | 151 / 286 ms | 216 / 216 ms |
| YOLO26n | 320x320 | 140 / 268 ms | 206 / 207 ms |
| YOLO11n | 320x224 | 104 / 204 ms | 155 / 156 ms |
| YOLO26n | 320x224 | 96 / 190 ms | 148 / 149 ms |
| YOLO11n | 256x192 | 72 / 143 ms | 107 / 108 ms |
| YOLO26n | 256x192 | 73 / 137 ms | 102 / 103 ms |
| YOLO11n | 224x160 | 59 / 116 ms | 82 / 83 ms |
| YOLO26n | 224x160 | 53 / 102 ms | 78 / 78 ms |

- YOLO26n needs only about 5 to 10% less CPU than YOLO11n at the same size; the input size matters far more.
- Every model exported with `in0`, `out0` and 84 rows, and runs in the current `PersonDetector` without changes.
- On two public sample photos all of them found the main people. This only proves that the exports work; it says nothing about accuracy on these cameras.
- Exported with ultralytics 8.4.267. Steps 5 and 6 are done for group A.

### Live result of 320x224 (2026-12-30, 11:54)

YOLO11n, 2 threads, all five cameras, back to back (30 s and 45 s):

| Input | Inference | Frames analyzed (6/s requested) | Detector CPU | CPU per frame |
| --- | --- | --- | --- | --- |
| 320x320 | 181 ms | 5.3/s | 175% | 328 ms |
| 320x224 | 131 ms | 6.0/s | 141% | 234 ms |

- The user asked for one fixed size for all cameras: no automatic or per-camera size. Steps 1 and 2 are done (not committed).
- Version 2.1.0 with YOLO11n at 320x224 has been in production since then. Detection by night has not been checked yet.
- The previous model is untouched in `/opt/person-detector/model`; the new one is in `/opt/person-detector/model-320x224`. To roll back, set `model_param`, `model_bin` and `input_size: 320` back in `config.yaml` and restart. Version 2.1.0 runs both.
- The 120% CPU limit is not met. Only 256x192 or smaller is likely to meet it, and that needs the accuracy comparison (steps 3, 4 and 7).

### Accuracy on public photos and live test of YOLO26n (2026-12-30)

765 COCO val2017 photos with proportions from 1.42 to 1.80, 407 with a person. "Found" is the share of the photos with a person that the model reports, at the threshold where it has as many false alarms as YOLO11n 320x320 at 0.35. "Night" is a simulation (gray, dark, noisy), not real night images. "Small" means that the largest person is below 30% of the photo's height (114 photos). Differences of 2 to 3 points are within the noise.

| Model | Day: found / small | Night: found / small | Threshold day / night | Pi, isolated, 2 threads: wall / CPU |
| --- | --- | --- | --- | --- |
| YOLO11n 320x320 | 86.5% / 57.9% | 69.3% / 32.5% | 0.35 / 0.35 | 151 / 286 ms |
| YOLO11n 320x224 | 86.0% / 58.8% | 70.3% / 36.0% | 0.34 / 0.34 | 98 / 200 ms |
| YOLO26n 320x224 | 87.0% / 61.4% | 70.8% / 35.1% | 0.27 / 0.29 | 93 / 187 ms |
| PP-PicoDet-S 320x224 | 82.1% / 56.1% | 70.3% / 36.8% | 0.44 / 0.41 | 90 / 173 ms |
| YOLO11n 256x192 | 83.0% / 53.5% | 59.7% / 18.4% | 0.33 / 0.34 | 72 / 143 ms |
| YOLO26n 256x192 | 85.3% / 57.0% | 61.7% / 21.9% | 0.25 / 0.31 | 73 / 137 ms |
| NanoDet-m 320x224 | 83.5% / 57.9% | 56.5% / 28.1% | 0.46 / 0.44 | 65 / 129 ms |
| YOLO11n 224x160 | 80.8% / 48.2% | 59.2% / 18.4% | 0.25 / 0.31 | 59 / 116 ms |
| YOLO26n 224x160 | 79.4% / 43.9% | 59.2% / 20.2% | 0.26 / 0.27 | 53 / 102 ms |
| FastestDet 352x256 | 77.6% / 40.4% | 46.4% / 14.9% | 0.73 / 0.78 | not measured |

Live, five cameras, 2 threads, two alternating runs of 30 s each:

| Model | Inference | CPU per frame |
| --- | --- | --- |
| YOLO11n 320x224 (in production) | 132 ms | 238 ms |
| YOLO26n 320x224 | 120 ms | 218 ms |

- YOLO26n at 320x224 is the best candidate: as accurate as the current model and about 8 to 10% cheaper. Its scores are lower: with the same confidence it finds about 1 to 4 points fewer people, with fewer false alarms. With the confidence lowered by 0.07 it found at least as many people as YOLO11n at each confidence in use (0.30 to 0.50), by day and in the simulated night, with false alarms within one point.
- Inputs smaller than 320x224 lose about 10 points at night: rejected, because the lights matter most at night.
- PP-PicoDet-S saves about 7% more CPU, finds fewer people by day and needs a new decoder: rejected. NanoDet-m and FastestDet lose too much at night.
- YOLOX-Nano was dropped: the file uses a custom layer (`YoloV5Focus`) that the Python `ncnn` package does not have.
- After the test the Pi went back to YOLO11n at 320x224.

### Acceptance criteria

The reference is YOLO11n at 320x320 on the same images. A candidate is adopted only if it passes all of them:

| Criterion | Limit |
| --- | --- |
| Frames with a person that are detected (recall) | at most 2 percentage points below the reference, overall and in the night subset |
| Walk test (step 4) | every pass detected by the reference is also detected |
| Frames without a person reported as person | not above the reference, at the chosen confidence |
| Live inference time | at most 130 ms (now 195 ms) |
| Live frames analyzed | at least 95% of the frames requested |
| Live detector CPU | at most 120% (now 169%) |

Among those that pass, take the lowest live CPU use; if two are within 10%, take the one with the higher night recall. If a candidate passes everything except the CPU limit, report the numbers and let the user decide.

## Relevant Files

- `person_detector.py`: the application. Affected parts:
  - `DetectorConfig.input_size` and `load_config`: a single integer today, so only square inputs are possible
  - `scale_filter(size, fps)`: builds `scale` and `pad` with the same value for both sides
  - `CameraReader.__init__` (`_size`, `_frame_bytes`) and `_read_frames` (`reshape`)
  - `PersonDetector`: `detect` already accepts any height, width and number of candidates; it expects blobs `in0` and `out0` and 84 output rows
  - `run_test_image`: expected byte count and `reshape`
  - `main` (`--check-config` output), `discovery_messages` (`"model": "YOLO11n NCNN"`), module docstring, `VERSION`
- `tests/test_camera_settings.py`: `ConstantsTests` asserts the version; `CameraReaderTests` passes a square `FRAME_SIZE` to `CameraReader` and `scale_filter`.
- `config.example.yaml`: `input_size` and its comment, `threads` comment.
- `README.md`: Layout, Model (export command), Configuration table, "To choose the FPS" paragraph, Hardware acceleration timing, `--test-image` description.
- `ARCHITECTURE.md`: Stack line that names the model.
- `AGENTS.md`: Purpose line and the `detector.input_size` gotcha.
- `person-detector.service`: `Description` names YOLO11n (only if another model wins).
- `CHANGELOG.md`: `Unreleased` section.

Do not change `specs/archived/` or the existing ADRs.

### New Files

- `tools/capture_frames.py`: saves sample frames from every enabled camera.
- `tools/compare_models.py`: `time` and `score` subcommands.
- `adr/003-detection-model.md`: decision record (`adr_policy: full`), also if the current model stays.

## Progress (2026-12-30)

- [x] 1. Branch `chore/lighter-detection-model`.
- [x] 2. Rectangular `input_size`, with tests.
- [ ] 3. Versioned tools: **replaced.** Temporary scripts did the timing and the comparison; nothing was added in `tools/`.
- [ ] 4. Images from the cameras: **not done.** The user has not approved the 24 h capture. The walk test needs the user.
- [x] 5. Models exported and downloaded.
- [x] 6. Timing on the Pi, except YOLOX-Nano (custom layer) and FastestDet (not measured).
- [x] 7. Comparison, **changed:** 765 public COCO photos and a simulated night instead of images from the cameras.
- [x] 8. Live comparison, **changed:** two runs of 30 s per model, with 2 threads only, all around midday.
- [x] 9. Adoption: YOLO26n at 320x224 is in production since 2026-12-30 12:28, with the camera confidences unchanged, as the user decided. The night walk test and the check after 24 h are still open; they do not change the repository.
- [x] 10. Documentation, ADR-003 and version 2.1.0. Added at the user's request: the YOLO26n files in `models/` and the AGPL-3.0 license.
- [ ] 11. Clean-up: after the adoption. The temporary folders and the configuration backup are still there.
- [ ] 12. Validation: the repository commands pass (108 tests). The Pi commands passed after the adoption.

The live CPU limit of 120% is not met: about 143% with YOLO11n at 320x224, and 125 to 131% with YOLO26n. The lighter options miss too many people in the simulated night, so the choice between them is the user's.

## Step by Step Tasks

### 1. Create the branch

- `git switch -c chore/lighter-detection-model` from an up-to-date `main`.

### 2. Accept a rectangular input size (`person_detector.py`)

- `detector.input_size` accepts an integer (square, as today) or a list `[width, height]`. Existing configuration files keep working; the default stays 320.
- Store it in `DetectorConfig.input_size` as a `(width, height)` tuple. Every side must be an integer (not a boolean), at least 32 and a multiple of 32; otherwise raise `'detector.input_size' must be a multiple of 32, or [width, height] with multiples of 32`.
- Pass the tuple to `scale_filter`, `CameraReader`, `PersonDetector` and `run_test_image`. Frame bytes are `width * height * 3`; frames are reshaped to `(height, width, 3)`.
- `scale_filter` produces `scale=W:H:force_original_aspect_ratio=decrease,pad=W:H:(ow-iw)/2:(oh-ih)/2:color=0x727272`. For a square size the text must be identical to today's.
- `--check-config` prints the size: `detector: device=cpu threads=2 input=320x224`.
- Replace the hard-coded `"model": "YOLO11n NCNN"` in `discovery_messages` only if another model wins (step 9).

Tests to add or adapt:

- integer, `[320, 224]`, and rejected values: `300`, `[320]`, `[320, 224, 3]`, `[320, "224"]`, `true`, `0`
- `scale_filter((320, 320), 1)` equals the current string, and the rectangular form
- `CameraReader` with a non-square size delivers frames of shape `(height, width, 3)`; use different sides so that swapped dimensions fail

### 3. Write the tools

`tools/capture_frames.py`

- Reads the cameras through `load_config` and `build_rtsp_url`. Never prints a URL; passes ffmpeg errors through `redact()` with `camera_secrets()`.
- One ffmpeg per camera, decoding key frames only (`-skip_frame nokey`), one image every 10 s, at most 704 pixels wide, JPEG, named `<camera>/<YYYYMMDD-HHMMSS>.jpg`.
- Arguments: `--config`, `--output`, `--hours`, `--interval` (seconds, default 10). With an interval below 5 s it decodes every frame instead of key frames only. Stops by itself at the end, when free disk space drops below 5 GB, or on SIGTERM. Restarts a stream that fails, with a delay.

`tools/compare_models.py time`

- Takes models as `name:param:bin:WxH[:input_blob:output_blob]` and a list of thread counts.
- For each combination: 2 warm-up runs, then 12 timed runs with a 0.1 s pause between them, using `use_vulkan_compute = False`. Prints the median wall time and the CPU time per frame (`time.process_time()`), plus the output shape.
- Uses the same random input for every model of the same size. No decoder is needed, so it works for groups A and B.

`tools/compare_models.py score`

- Runs `PersonDetector.detect` on a folder of images prepared with `scale_filter`, one model per process, and writes the best person score per image to a CSV file.
- Compares the CSV files with the labels: recall and false alarms per camera, day and night, over a range of confidence values.

Both tools import `person_detector` from the repository root and add no dependency to `requirements.txt`.

### 4. Collect the test images

Everything stays on the Pi and on the user's computer. The images show people and the street: never commit or upload them.

- Copy the branch's `person_detector.py` and `tools/` to `/var/lib/person-detector-eval/app/` on the Pi. Do not touch `/opt/person-detector` yet.
- Run the capture for 24 h, so that it covers a full night, as a transient unit with the service's own user and low priority:

  ```bash
  systemd-run --unit=pd-capture --uid=person-detector --gid=person-detector --nice=15 \
    --property=RuntimeMaxSec=25h --property=StateDirectory=person-detector-eval \
    /opt/person-detector/venv/bin/python /var/lib/person-detector-eval/app/tools/capture_frames.py \
    --config /etc/person-detector/config.yaml --output /var/lib/person-detector-eval/frames --hours 24
  ```

- After 2 minutes, check that all five cameras produce files, that the capture uses less than 30% of one core in total, and that the service log shows no new "stream lost". If the DVR refuses the extra connections or the load is higher, stop it and capture one camera at a time.
- **Walk test, needs the user:** during the capture, by day and again at night, walk past each camera that controls lights, once near and once at the farthest point that should turn the light on. Write down the times. For these minutes run the capture with `--interval 1`.

### 5. Export the models

On the user's computer in WSL (`Ubuntu-26.04`), in a temporary folder. The export needs PyTorch and does not run on the Pi. WSL has no `pip`: bootstrap it from the PyPI wheel.

- Install the CPU build of `torch`, `ultralytics` and `pnnx`. The `pnnx` release 20260704 has a known crash and must not be used.
- Export, noting that `imgsz` takes **height, width**:

  ```bash
  yolo export model=yolo11n.pt format=ncnn imgsz=224,320
  yolo export model=yolo11n.pt format=ncnn imgsz=192,256
  yolo export model=yolo11n.pt format=ncnn imgsz=160,224
  # the same three sizes with model=yolo26n.pt
  ```

- Move each result to its own folder before the next export: the output folder name does not include the size.
- Check each model: input `in0`, output `out0`, shape `(84, N)` with N = 1470, 1008 and 735 for the three sizes. If YOLO26n differs, record it and drop YOLO26n unless the difference is only a blob name.
- Correctness check: YOLO11n at 320x224 and at 320x320 must give nearly the same scores on a few of the captured images.
- Download group B, each model into its own folder:
  - PP-PicoDet-S: `picodet_s_320_coco_lcnet-opt.{param,bin}` from `Qengineering/PP-PicoDet-ncnn-Jeston-Nano`
  - NanoDet-m: `models/nanodet_m.{param,bin}` from `nihui/ncnn-assets`
  - FastestDet: `example/ncnn/FastestDet.{param,bin}` from `dog-qiuqiu/FastestDet`
  - YOLOX-Nano: `yoloxN.{param,bin}` from `Qengineering/YoloX-ncnn-Raspberry-Pi-4`
- Record the source, SHA-256 and licence of every file.

### 6. Time the models on the Pi

- The user authorized stopping `person-detector` temporarily for the tests. Follow the pause procedure in Notes.
- Run `compare_models.py time` with 1 and 2 threads, in two batches of about a minute each: the reference with group A, then the reference with group B. Restart the service between batches. Never run two measurements at the same time.
- Do not run it during the evening or night hours when the lights depend on the detection.
- **Gate for group B:** a group B model goes on to step 7 only if its CPU per frame is at least 25% lower than that of the cheapest group A model that passes the recall criterion. Otherwise record its timing and drop it.

### 7. Compare the detections

Run on the user's computer, where it does not load the Pi.

- Copy the captured images from the Pi.
- Select the images to label: every image where any model finds a person with a score of at least 0.10, plus 500 random images from the rest. If there are more than 1,500, take a random sample balanced by camera and by day and night. Always keep all the walk test images.
- Label them with YOLO11x at 1280 pixels, then have the images where it disagrees with the reference or a candidate checked by eye. The user settles the doubtful ones.
- Minimum for a decision: 200 images with a person, at least 80 of them at night. If there are fewer, extend the capture instead of deciding.
- Each model has its own score scale. For every camera, start from its current confidence (0.3 to 0.5) and find the value at which the candidate has no more false alarms than the reference; compare recall at that point. Report that value, because the camera confidences may have to change with the model.
- For a group B model that passed the gate, write its decoder in `compare_models.py` only. Adopting it in the application is a separate feature (see Notes).

### 8. Compare live on the Pi

For the best two candidates at most:

- Deploy the branch's `person_detector.py` first with the current model and square size, and confirm that inference time and detections are unchanged.
- Then switch model, `input_size` and `threads`, and measure with the temporary `stats_interval: 15`: skip the first 15 s and use the next 60 s. Measure the reference again right before each candidate. Compute milliseconds per frame, frames per second and process CPU from `/proc/<pid>/stat`.
- Try 1 and 2 threads for each candidate.
- Repeat the best configuration once, at a different time of day, before deciding.
- Afterwards restore `stats_interval: 3600`.

### 9. Adopt the result

If a candidate passes the acceptance criteria:

- Show the user the table of results and get the approval to switch production.
- Keep the current model: copy `/opt/person-detector/model` to `/opt/person-detector/model.yolo11n-320` before replacing the files.
- Install the new model files, and set `input_size`, `threads` and any changed confidence in `/etc/person-detector/config.yaml`, editing only those values. Run `--check-config`, restart, and confirm that the five cameras are streaming.
- Repeat the night walk test on the live system: the lights must turn on.
- After 24 h check the hourly statistics lines and the log. Roll back by restoring the model folder and the previous values.

If none passes, restore the reference and go on with step 10. Keep the rectangular input support only if a rectangular model is adopted or the user wants it; otherwise revert it so that no unused option remains.

### 10. Update the documentation

- `adr/003-detection-model.md`, in the format of ADR-002: the decision, the measured table, the alternatives with the reason each was rejected, and the consequences.
- `README.md`: model and export command (with the height, width order), `input_size` forms, the "To choose the FPS" paragraph and the timing with the new numbers, and an upgrade note that the model files and `input_size` change together.
- `config.example.yaml`: `input_size`, and `threads` with the measured reason.
- `ARCHITECTURE.md`, `AGENTS.md`, the service description, the module and class docstrings, and the discovery `model` value, wherever they name a model that is no longer used.
- `CHANGELOG.md` under `Unreleased`; `VERSION` 2.1.0 in `person_detector.py` and in `ConstantsTests` if the application changed.

### 11. Clean up

- Confirm that `pd-capture` and any `pd-bench-restore` timer are gone and that the service is active.
- Delete `/var/lib/person-detector-eval`, the copied images and the WSL export folder. Ask the user first whether to keep the labelled images for a future comparison.
- Delete the configuration backup made before the change of threads, once the user confirms that it is no longer needed: it contains the camera passwords.

### 12. Run the Validation Commands

- Run every command below and compare the live numbers with the acceptance criteria.

## Validation Commands

In the repository (on Windows, run the tests in WSL; there is no Python on Windows):

```bash
python -m unittest discover -s tests
python -m py_compile person_detector.py tools/capture_frames.py tools/compare_models.py
python person_detector.py --config config.example.yaml --check-config
git diff --check
git status --short    # no image, model file or config.yaml
```

On the Pi:

```bash
/opt/person-detector/venv/bin/python /opt/person-detector/person_detector.py --check-config
/opt/person-detector/venv/bin/python /opt/person-detector/person_detector.py --test-image <captured image with a person>
systemctl is-active person-detector
systemctl list-timers --all | grep pd-bench        # must print nothing
grep -E "WARNING|ERROR" /var/log/person-detector/person-detector.log | tail
grep "stats " /var/log/person-detector/person-detector.log | tail -5
```

The chore is done when the unit tests pass, the live numbers meet the acceptance criteria (or the ADR records that nothing did), and the service runs with all five cameras streaming.

## Notes

- **Pause procedure.** Before stopping the service, start a safety timer: `systemd-run --collect --unit=pd-bench-restore --on-active=6min systemctl start person-detector`. Restart the service from a shell `trap` on `EXIT`, then stop the timer and check that the cameras are streaming. While the service is stopped, the lights do not react. A restart also republishes "no person", which may turn a light off.
- **Scripts sent from PowerShell.** A script piped to `ssh ... "bash -s"` gets a carriage return after its last line. End it with a comment line (`#`), and remove the others with `-replace "`r",""`.
- **Configuration edits.** The service rewrites `config.yaml` when Home Assistant changes a value. Edit single values with `sed`; do not restore an old copy of the whole file. Keep owner `person-detector:person-detector` and mode 0640.
- **Smaller inputs.** 256x192 and 224x160 lose detail, unlike 320x224: distant people may disappear. The farthest point of the walk test is what decides.
- **Expected gain.** By pixel count alone, analyzing all 6 frames per second would need about 145% CPU at 320x224, 100% at 256x192 and 70% at 224x160 (live cost of 343 ms per frame today). So 320x224 alone would mostly buy speed, not less CPU. These are estimates, not measurements.
- **INT8.** The Cortex-A72 has no dot product instructions. The NCNN benchmark shows gains between 1.1x and 1.8x on a Raspberry Pi 4 for classification and SSD models, with nothing for YOLO models. It also needs calibration and tools that must probably be built from source. Consider it only if no candidate reaches the CPU limit.
- **Group B adoption.** These models need another decoder and other input normalization in the service. If one wins, plan it separately with `/codeadvisor-dev:fast:feature` and the measurements from this chore.
- **Licences.** YOLO11n and YOLO26n weights are AGPL-3.0, as today. PP-PicoDet, NanoDet and YOLOX are Apache-2.0, FastestDet is BSD-3-Clause.
- **Related saving, out of scope.** The doorbell sends 1920x1080, and its `ffmpeg` alone uses about 21% of a core, three times as much as each DVR camera. A lower resolution stream from its RTSP server would cut that without touching detection.
- **Sources.** [NCNN benchmark](https://github.com/Tencent/ncnn/blob/master/benchmark/README.md), [Ultralytics NCNN export](https://docs.ultralytics.com/integrations/ncnn/), [YOLO11](https://docs.ultralytics.com/models/yolo11/), [YOLO26](https://docs.ultralytics.com/models/yolo26/), [PP-PicoDet](https://github.com/PaddlePaddle/PaddleDetection/blob/release/2.6/configs/picodet/README.md), [NanoDet](https://github.com/RangiLyu/nanodet), [YOLOX](https://github.com/Megvii-BaseDetection/YOLOX), [FastestDet](https://github.com/dog-qiuqiu/FastestDet).
