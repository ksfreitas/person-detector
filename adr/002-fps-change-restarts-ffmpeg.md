# ADR-002: An FPS change restarts only that camera's ffmpeg

**Status:** Accepted
**Date:** 2026-12-26
**Feature:** mqtt-adjustable-fps
**Spec:** [Archived spec](../specs/archived/mqtt-adjustable-fps/plan.md)

## Context

The frame rate of each camera has to be adjustable from Home Assistant, like the confidence. Unlike the confidence, which is read for every frame, the frame rate is part of the ffmpeg command (`-vf fps=...`), and the filter only takes its rate when ffmpeg starts. A new rate therefore needs a new ffmpeg process, and that planned restart must not look like a DVR outage.

## Decision

- A change of FPS restarts only that camera's ffmpeg process, at the new rate. The other cameras are not touched.
- The restart is planned: no "stream lost" warning and no backoff delay.
- A change made during a real outage does not reset the outage or the backoff, so the outage is still reported and no false "stream restored" is logged.
- The value is saved in `config.yaml` before it is applied, as for the confidence (ADR-001).

## Alternatives Considered

- Running ffmpeg at the maximum rate (10 frames per second) and dropping frames in Python: it scales and copies up to 10 frames per second per camera all the time on a Raspberry Pi.
- Restarting the whole service: it interrupts every camera.

## Consequences

- A change of FPS stops the analysis of that camera for a few seconds while its stream reconnects.
- While the new process connects, the camera stays available for up to `stale_after`, but only if the stream was delivering frames when the change arrived; a stream that was already down stays unavailable.
- A gap longer than `clear_after` while a person is present is followed by a `cleared` event and then a new `detected`. If the DVR does not answer, the usual outage handling applies.
- The control stops at 0.5 FPS because slower rates get close to `stale_after` (15 s) and `clear_after` (10 s). The configuration file still accepts lower values.

## Non-Obvious Constraints

- A rate above the camera's own rate makes ffmpeg repeat frames: it costs CPU and detects nothing new.
- Anyone allowed to publish on the broker can change the FPS, for example to overload the CPU.
- Keep `1 / fps` well below `stale_after` and `clear_after`.
