# Tasks: Code review — feat-mqtt-adjustable-fps

**Branch**: feat/mqtt-adjustable-fps **Context**: user request and `specs/mqtt-adjustable-fps.md` **Target**: working tree (uncommitted), 10 files **Base**: main @ c2b7dc0 **Head**: c2b7dc0 + uncommitted changes **Reviewed**: 2026-12-26 **Status**: Fixed ✅ (82 tests passing, 2026-12-26)

## Summary

Ship after fixes. The change does what was asked and every acceptance criterion of the plan is met. No Critical or High finding. One gap in availability during a planned restart, missing tests for two design decisions, and two small documentation items.

| Severity | Count |
|---|---|
| Critical | 0 |
| High | 0 |
| Medium | 1 |
| Low | 4 |
| Info | 10 |

Requirement fit:

| Criterion | Status | file:line |
|---|---|---|
| "FPS" number, 0.5 to 10 step 0.5, usable while the stream is down | Met | person_detector.py:873 |
| Retained state topic, command topic, retained commands ignored | Met | person_detector.py:1025 |
| Saved first and only then applied; a failed save keeps the value | Met | person_detector.py:1079 |
| Invalid or unchanged value writes nothing and republishes | Met | person_detector.py:1075 |
| `fps` attribute shows the value in force | Met | person_detector.py:996 |
| Disabled camera loses its "FPS" control | Met | person_detector.py:1060 |
| Planned restart is not an outage | Partial: availability can drop (T001) | person_detector.py:1116 |
| Confidence behaviour, topics and payload unchanged | Met | person_detector.py:873 |

All checks ran. Nothing was checked against a real ffmpeg, DVR, broker or Home Assistant.

## Phase 3: Low and conventions ✅

- [x] T001 [Low] Keep the camera available during a planned restart in person_detector.py.
  - Problem: availability counts silence only from the last frame, so a reconnection slower than `stale_after` publishes `offline`.
  - Why (trace): `set_fps` kills ffmpeg (person_detector.py:600); `_supervise` computes `silent_for` from `last_frame_time` (person_detector.py:1116).
  - Fix direction: a grace of one `stale_after`, set by `set_fps` only when the stream was delivering frames.
  - Verify: test T006.
- [x] T002 [P] [Low] Spell "analyzed" in the `fps` comment of config.example.yaml.
  - Problem: en-GB spelling on a line this change rewrote.
  - Why (trace): AGENTS.md requires en-US.
  - Fix direction: one word.
  - Verify: `grep -n analysed config.example.yaml` prints nothing.

**Checkpoint**: ✋ Run the unit tests.

## Phase 4: Tests and docs ✅

- [x] T003 [Medium] Add tests in tests/test_camera_settings.py showing that `set_fps` keeps the outage state.
  - Problem: adding `self._outage_since = None` or `self._backoff = BACKOFF_MIN` to `set_fps` leaves every test passing.
  - Why (trace): plan step 4 and ADR-002 record this as a design decision (person_detector.py:600).
  - Fix direction: assert both attributes are unchanged after `set_fps`.
  - Verify: each of the two mutations makes a test fail.
- [x] T004 [Low] Add tests in tests/test_camera_settings.py for the other two missing-key insert branches with `fps`.
  - Problem: hard-coding `confidence` in the first-key or flow-style branch leaves every test passing.
  - Why (trace): person_detector.py:331 and person_detector.py:334.
  - Fix direction: a flow-style entry, and an entry whose `id` comes from a merge key.
  - Verify: each mutation makes a test fail.
- [x] T005 [P] [Low] Say in api.md and README.md that the `fps` state topic is limited to the control's range.
  - Problem: both say "frame rate in force", but 0.2 is published as 0.5.
  - Why (trace): person_detector.py:988.
  - Fix direction: mention the limit and that `attributes.fps` holds the real rate.
  - Verify: read against `_publish_value`.
- [x] T006 [Low] Add tests in tests/test_camera_settings.py for the availability grace of T001.
  - Problem: new behaviour.
  - Why (trace): T001.
  - Fix direction: drive one supervisor pass with an old `last_frame_time`, with and without a preceding `set_fps`.
  - Verify: removing the grace makes a test fail.

**Checkpoint**: ✋ Run the unit tests.

## Needs Verification

- On the Raspberry Pi, after moving the slider: the reconnection time, the availability topic, and whether the DVR accepts repeated reconnections (ffmpeg is killed, so no RTSP TEARDOWN is sent).

## Diagnostics Coverage

| Source | Status (ran, failed or skipped) | Notes |
|---|---|---|
| SonarLint | ran | Only config.example.yaml was analyzed: clean. The collector does not cover Python. |
| TypeScript | skipped | Python project |
| IntelliJ | ran | No errors. No Python SDK configured, so its Python warnings are of little value. |

Files not covered by any source: none.

## Not Flagged

- No RTSP URL or password reaches a log, topic or test.
- `set_fps` against start, exit, backoff and stop: the new rate is never lost and no process leaks.
- A real failure that coincides with a change is warned one attempt later; no action.
- A change during an outage backoff reaches ffmpeg when the wait ends; intended.
- No debounce of commands; one slider gesture is one command, and broker access is already covered by the README.
- ADR-002 links the spec; the link must be updated when the spec is archived.

## Dependencies & Execution Order

- T006 depends on T001.

## Progress Tracking

| Phase | Tasks | Done |
|---|---|---|
| 3: Low and conventions | 2 | 2 |
| 4: Tests and docs | 4 | 4 |
| Total | 6 | 6 |

---

_Generated by /ks-codereview. Read-only review; nothing implemented. Next step: `/codeadvisor-dev:implement specs/codereview/codereview-feat-mqtt-adjustable-fps.md`_
