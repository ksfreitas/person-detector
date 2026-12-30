# ADR-003: YOLO26n with a rectangular input, included in the repository

**Status:** Accepted
**Date:** 2026-12-30
**Feature:** lighter-detection-model
**Spec:** [Archived spec](../specs/archived/lighter-detection-model/plan.md)

## Context

On a Raspberry Pi 4 with five cameras, the detector (YOLO11n at 320x320) was saturated and dropped frames. The detections turn lights on, so a late or missed person matters more than CPU use. Landscape cameras fill only about 70% of a square input. Users also had to install PyTorch just to export the model.

## Decision

- `detector.input_size` accepts `[width, height]`, with one fixed size for all cameras.
- YOLO26n is the documented model: at 320x224 for landscape cameras and at 320x320 otherwise.
- Both exports are stored in `models/`, in git.
- The project is licensed under AGPL-3.0, like the models.

**Measured on the Raspberry Pi 4, live, five cameras, 2 threads**

| Model | Inference | CPU per frame |
| --- | --- | --- |
| YOLO11n 320x320 | 181 ms | 328 ms |
| YOLO11n 320x224 | 132 ms | 238 ms |
| YOLO26n 320x224 | 120 ms | 218 ms |

## Alternatives Considered

- Smaller inputs (256x192, 224x160): 30 to 50% less CPU, but about 10 points fewer people found in simulated night photos.
- PP-PicoDet-S: about 7% less CPU than YOLO26n, fewer people found by day, and it needs another decoder.
- NanoDet-m and FastestDet: lighter, but they lose too many people at night.
- A size per camera or an automatic size: needs one loaded model per shape for a small gain.
- Publishing the models as GitHub Release assets: keeps the git history small, but adds a download step to the installation.

## Consequences

- Every clone downloads about 17 MB more, and each new model version adds to the history.
- YOLO26n scores are lower: with an unchanged confidence it finds about 1 to 4 points fewer people, with fewer false alarms. The confidence settings are not changed with the model; lowering a value by 0.05 to 0.07 gives back the sensitivity of YOLO11n.
- The accuracy was compared on public photos, with a simulated night, not on images from the cameras.

## Non-Obvious Constraints

- The model files and `input_size` must be changed together.
- `imgsz` in the export is height, width; `input_size` is width, height.
- More than 2 CPU threads made the detection slower on a busy Raspberry Pi 4.
