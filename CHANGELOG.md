# Changelog

## Unreleased

### Added

- An "FPS" number per camera in Home Assistant: changes apply without a service restart and are saved in `config.yaml`.
- Several video sources: `video_sources` replaces `dvr` and lists RTSP sources (the DVR, and for example a camera with its own paths). A camera picks one with `source`, and `channel` is required only where the source's `rtsp_url` uses `{channel}`.
- `detector.input_size` also accepts `[width, height]`, for models exported with a rectangular input. Landscape cameras then need less CPU per frame, with the same picture.
- The YOLO26n model, exported to NCNN at 320x224 and 320x320, in `models/`.
- License: AGPL-3.0.

### Changed

- **Upgrade step required:** the top-level `dvr` section is now `video_sources`, a list whose first item is the default source. Rename `dvr:` to `video_sources:`, turn it into a list item and add `id: dvr`. The service refuses to start with the old key. See "Upgrading from 1.x" in the README.
- Version 2.0.0, because the configuration format changed; 2.1.0 adds the rectangular input.
- RTSP decoding uses one thread and skips the loop filter: less CPU per camera, and no start delay on cameras that send frames seldom.
- `detector.input_size` must be a multiple of 32, as the models already require.
- The documented model is YOLO26n instead of YOLO11n: about 8% less CPU per frame on a Raspberry Pi 4 with similar accuracy. Existing installations keep working with their model; if you switch, the `confidence` settings can stay, but YOLO26n scores are slightly lower.

## 1.1.0 - 2026-12-26

### Added

- A "Confidence" number per camera in Home Assistant: changes apply without a restart and are saved in `config.yaml`.
- Unit tests.

### Changed

- **Upgrade step required:** the configuration moved to `/etc/person-detector/config.yaml`, which is also the new default of `--config`. See "Upgrading from 1.0.x" in the README.
