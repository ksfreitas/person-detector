# Tasks: Code review — feat-mqtt-adjustable-confidence

**Branch**: feat/mqtt-adjustable-confidence **Context**: specs/mqtt-adjustable-confidence/spec.md **Target**: working tree vs main, 19 files **Base**: main @ 2342694 **Head**: 223aa3e plus uncommitted changes **Reviewed**: 2026-12-26 **Status**: Completed ✅

## Summary

Verdict: ship after fixes. The change does what the spec asks: every requirement in the table below is Met, and the review raised no Critical or High finding. The three Medium findings are test gaps: the 32 existing tests still pass when the connection-time wiring, the cleanup of a failed save or the `ValueError` path of a failed save is broken. The Low items are edge cases in the config rewrite, a disabled camera that keeps an available slider in Home Assistant, two SonarLint items, and small naming and documentation fixes.

| Severity | Count |
|---|---|
| Critical | 0 |
| High | 0 |
| Medium | 3 |
| Low | 13 |
| Info | 9 |

Requirement fit:

| Criterion | Status | file:line |
|---|---|---|
| US-001, FR-001: "Confidence" number per enabled camera via discovery, same scale as the file | Met (edge case F-A01) | person_detector.py:811-817 |
| FR-002: retained value on every connection and on the HA birth message | Met | person_detector.py:767-770, :985-990, :918-920 |
| US-002, FR-003, SC-001: applied without restart or reconnection | Met | person_detector.py:881-885, :1022 |
| FR-004: 0.01 to 0.99; invalid values warned and republished | Met, per contracts.md (extra decimals are rounded) | person_detector.py:260-268, :999-1001, :1011 |
| FR-005: every accepted change logged with old and new value | Met | person_detector.py:1008 |
| US-003, US-005, FR-006, SC-003: saved in the camera entry, key added when inherited | Met (edge case F-A02) | person_detector.py:302-322, :1004 |
| FR-007, SC-005: only that value changes; permissions kept | Met for content, mode and group; owner changes (F-A05) | person_detector.py:324-331, :354-356 |
| FR-008: never a truncated or invalid file | Met | person_detector.py:349-369 |
| FR-009: failed save keeps and republishes the previous value | Met | person_detector.py:1003-1011 |
| FR-010: retained commands ignored | Met | person_detector.py:771-773 |
| FR-011: config writable without write access to code or model | Met | person-detector.service:22 |
| US-004, FR-012: usable from automations and while the stream is down | Met | person_detector.py:813, :816-817 |
| FR-013, SC-004: unchanged behaviour without a command | Met (given the documented upgrade steps) | person_detector.py:828 |
| SC-002: no stream interrupted by a change | Met | person_detector.py:992-1011 |
| Decisions: one control per camera, persisted in config.yaml, name "Confidence", step 0.01, range 0.01-0.99 | Met | person_detector.py:812-814, :953, :1004 |

Units or checks that could not be completed, and why:

- Real Home Assistant, Mosquitto and systemd behaviour: not available in this review.
- The unit tests were not re-run by the review; the baseline run reports 32 passing on Python 3.15.3 (no Python 3.12 on the review machine).
- Exotic YAML forms (CR-only or U+2028 line breaks, explicit `?` keys, block scalar id) were refused by the workers but not re-run.
- Side effect of the review: a worker's first import wrote the git-ignored `__pycache__/person_detector.cpython-315.pyc` in the repo root; it was left in place.

## Phase 1: Low and conventions ✅

- [x] T001 [Low] Make the confidence values accepted at load time in `person_detector.py` (around lines 184, 230 and 1002) match the 0.01-0.99, two-decimal range that the command path and the Home Assistant entity use.
  - Problem (F-A01): The file accepts any confidence in (0, 1) with any number of decimals, while the command path and the Home Assistant entity only handle 0.01 to 0.99 with two decimals.
  - Why (trace): `load_config` accepts `0.995`, `0.005` or `0.505` (person_detector.py:184, :230); `CameraState` starts with it (:828) and publishes it unchanged (:920) to an entity declared min 0.01, max 0.99 (:814), so Home Assistant is expected to reject an out-of-range state and show the control as unknown. With `0.505`, a command `0.505` is rounded to `0.51` (:268), differs from the value in force (:1002) and rewrites the file to `confidence: 0.51`.
  - Fix direction: Decide one rule first. Either document that the control covers 0.01-0.99 with two decimals and clamp or round only what is published, or tighten validation at load time. Tightening changes behaviour for existing files, against FR-013, so it needs that decision before the code changes.
  - Verify: Unit test with a configured `0.995` asserting the published state; in a real Home Assistant, check how the number entity shows it.

- [x] T002 [Low] Select the camera entry by its index in the loaded `cameras` list inside `replace_confidence` in `person_detector.py` (lines 271-300), not by the raw scalar text of its id.
  - Problem (F-A02): A camera that `load_config` accepts can be reported as "not in the configuration file" on save, when its `id` comes from a merge key or is written in a form that YAML resolves to a different string.
  - Why (trace): `load_config` uses the resolved id (person_detector.py:171, :180), but `replace_confidence` reads only direct keys (:271-278, :296) and compares the raw scalar text (:297). `cameras: [{<<: *cam}]` with `id` inside `*cam`, or `id: 007` (resolved to `7`), loads and publishes a slider, but every change raises ValueError at :300, is logged at :1006 and the old value is republished. No file damage. Both cases were reproduced.
  - Fix direction: Use the index of the entry in the loaded `cameras` list (resolved ids, as `load_config` does) and use that index in the composed node list.
  - Verify: Add both cases to `ReplaceConfidenceTests` in `tests/test_confidence.py`, then run `python -m unittest discover -s tests`.

- [x] T003 [Low] Clear the retained "Confidence" discovery of disabled cameras in `person_detector.py`, on connect in `_publish_all` (around line 953).
  - Problem (F-A03): A camera that was enabled before and is then disabled keeps an available "Confidence" slider in Home Assistant whose changes are silently dropped.
  - Why (trace): The retained discovery of the earlier run is never cleared. Disabled cameras are excluded from `self.cameras` (person_detector.py:953), so there is no command subscription (:956-959) and no state (:963), while the slider's availability depends only on `<base>/status` (:816-817), which is `online`. A change in Home Assistant produces no file write, no log line and no state answer.
  - Fix direction: On connect, publish an empty retained payload to the number discovery topic of each disabled camera (and possibly the other three entities, which already stay behind today).
  - Verify: Unit test on `_publish_all` with one disabled camera; manually disable a camera and restart with Mosquitto and Home Assistant.

- [x] T004 [Low] Build the confidence command topic in `person_detector.py` (`Monitor` constructor, lines 953-959) with the existing `MqttPublisher.topic()` helper, instead of an f-string on `config.mqtt.base_topic`.
  - Problem (F-C01): The command topic is built with an f-string on `config.mqtt.base_topic` instead of the existing `MqttPublisher.topic()` helper.
  - Why (trace): `Monitor` and `CameraState` build runtime topics through `topic()` (person_detector.py:726, :843, :1063). `_set_confidence` finds the camera by exact string match on this dict (:956-957, :994), and `discovery_messages` writes the same topic again (:813), so the copies must stay identical by hand. There is no failure today.
  - Fix direction: Use `topic(camera.id, "confidence", "set")`. `self.mqtt` is constructed with `command_topics=self._confidence_commands` (:958-959), so `self.mqtt.topic()` cannot be called before the dict exists without restructuring. Move the dict below the creation of `self.mqtt`, or compute the topics first; a small shared topic function is the simplest option. The f-strings inside `discovery_messages` follow its existing pattern.
  - Verify: `python -m unittest discover -s tests` (MonitorTests, DiscoveryTests).

- [x] T005 [Low] Change "analysed" to "analyzed" in the two lines this change adds to `person_detector.py` (the first is at line 882).
  - Problem (F-C02): New text uses the en-GB spelling "analysed", while the project rule is en-US.
  - Why (trace): AGENTS.md:43 says code, comments and documentation are in English (en-US). The same spelling is in the new `specs/mqtt-adjustable-confidence/spec.md:19`, and the new README.md:102 already writes "analyzed". Older lines (person_detector.py:832, :846, config.example.yaml:33) already use en-GB and are not part of this change.
  - Fix direction: Use "analyzed" in the two new lines. Leave the `_analyse` method name and the tests named after it. The same spelling in spec.md:19 is outside this task.
  - Verify: `git diff -U0 HEAD | grep -i '^+.*analys'`.

- [x] T006 [Low] Split `replace_confidence` in `person_detector.py` (lines 281-332) into private helpers placed next to `_mapping_pair`: one for the camera-entry lookup (:293-300) and one for the text edit (:302-322).
  - Problem (F-C03): SonarLint `python:S3776`: the new function `replace_confidence` has cognitive complexity 20, above the allowed 15 (reported as CRITICAL code smell).
  - Why (trace): One function parses, finds the camera entry, handles four write shapes (existing value, empty value, flow style, block insert with or without a final newline) and validates the result (person_detector.py:281-332), which makes the only code that rewrites the user's file harder to change safely.
  - Fix direction: Extract the camera-entry lookup (:293-300) and the text edit (:302-322) into private helpers next to `_mapping_pair`. Apply after T002, which changes the same lookup.
  - Verify: Rerun SonarLint on the file; `python -m unittest discover -s tests` (ReplaceConfidenceTests).

- [x] T007 [Low] Decide the failed-save log line in `person_detector.py` (line 1006): keep `logger.error` or switch to `logger.exception`.
  - Problem (F-C04): SonarLint `python:S8572`: `logger.error` inside an `except` block should be `logger.exception()` (MAJOR code smell).
  - Why (trace): On a failed save (:1003-1006) only the exception message is logged, without a traceback. This looks deliberate for an expected failure in a log that is meant to stay quiet (AGENTS.md "Logging is deliberately quiet"), so the impact is small.
  - Fix direction: Either keep `logger.error` and mark the line `# NOSONAR` with the reason, or switch to `logger.exception` and accept the traceback.
  - Verify: Rerun SonarLint; MonitorTests.test_save_failure_keeps_value.

**Checkpoint**: ✋ Run the related specs, typecheck and lint for the changed files. Never the full suite.

## Phase 2: Tests and docs ✅

- [x] T008 [Medium] Add connection-time tests in `tests/test_confidence.py` for command subscription, routing of a received command and republication on connect.
  - Problem (F-B01): No test covers the connection-time wiring of the feature: command-topic subscription, routing of a received command to `Monitor`, and republication of the confidence by `_publish_all`.
  - Why (trace): Three mutations survive: removing the subscribe loop (person_detector.py:755-756), passing `on_command=None` (person_detector.py:959), and removing `publish_snapshot()` from `_publish_all` (person_detector.py:990). Each breaks US-002 or FR-002 with a green suite. `MonitorTests` call `_set_confidence` directly (tests/test_confidence.py:302-353) and `MqttPublisherTests` never call `_handle_connect` (tests/test_confidence.py:227-255).
  - Fix direction: Cover three cases: (1) `_handle_connect` with a mocked `_client` and `reason_code.is_failure=False`, asserting `subscribe(COMMAND_TOPIC, qos=1)` and the birth topic; (2) `monitor.mqtt._handle_message(None, None, message(COMMAND_TOPIC, b"0.6"))`, asserting state and file hold 0.6; (3) `monitor._publish_all()`, asserting `(STATE_TOPIC, "0.5", True)` and the number discovery topic are published. Write case (3) after T003.
  - Verify: `python -m unittest discover -s tests`; each of the three mutations must then fail.

- [x] T009 [Medium] Add failed-save tests to `SaveConfidenceTests` in `tests/test_confidence.py`: make `os.replace` (and, in a second case, `os.fsync`) raise `OSError`, and assert that the temporary file is removed.
  - Problem (F-B02): No test makes a save fail after the temporary file exists, so its removal is unverified.
  - Why (trace): `save_confidence` writes a full copy of the configuration, DVR password included, to `.config-*.tmp` (person_detector.py:349-358); only `os.unlink` at person_detector.py:361 removes it on failure. Removing that call survives. The only failure test on the real function fails earlier, at `mkstemp` (tests/test_confidence.py:213-224).
  - Fix direction: In `SaveConfidenceTests`, patch `app.os.replace` (and, in a second case, `app.os.fsync`) to raise `OSError`; assert the error propagates, the directory lists only `config.yaml` and the content is unchanged.
  - Verify: `python -m unittest discover -s tests`

- [x] T010 [Medium] Add a failed-save test to `MonitorTests` in `tests/test_confidence.py` where the camera was removed from the file by hand, so the `ValueError` path runs; no mock is used.
  - Problem (F-B03): The `ValueError` path of a failed save is untested; only `OSError` is simulated.
  - Why (trace): `replace_confidence` raises `ValueError` when the file was edited by hand since startup into invalid YAML, the camera was removed, or the value is anchored (person_detector.py:292, 300, 331). FR-009 requires keeping and republishing the old value. Narrowing `except (OSError, ValueError)` to `except OSError` survives, because tests/test_confidence.py:329 mocks only `OSError`.
  - Fix direction: In `MonitorTests`, rewrite the file without `garage_1` (no mock), send `"0.6"`, assert the state stays 0.5, the file is unchanged and `(STATE_TOPIC, "0.5", True)` is published.
  - Verify: `python -m unittest discover -s tests`

- [x] T011 [Low] Add a case to the fixtures in `tests/test_confidence.py` that tells the camera's configured value apart from a hard-coded 0.5: `defaults.confidence: 0.3`, `garage_1` at 0.6 and a second camera without its own value.
  - Problem (F-B04): The fixtures cannot tell the camera's configured value from a hard-coded 0.5.
  - Why (trace): `detector.confidence` defaults to 0.5 (person_detector.py:230) and `garage_1` is also 0.5 (tests/test_confidence.py:41). Replacing `camera.confidence` with `0.5` at person_detector.py:828 survives, so FR-013 and SC-004 (no behaviour change without a command) are not tested.
  - Fix direction: Add a case with `defaults.confidence: 0.3`, `garage_1` at 0.6 and a second camera without its own value; assert the two states start at 0.6 and 0.3 and that `_analyse` passes those values to `detect`.
  - Verify: `python -m unittest discover -s tests`

- [x] T012 [Low] Add `save_confidence` tests in `tests/test_confidence.py` for three file-preservation branches: CRLF on disk, a missing key at the end of a file without a newline, and indentation other than four spaces.
  - Problem (F-B05): Three file-preservation branches of the rewrite have no effective test: CRLF on disk, missing key at end of file without a newline, and indentation other than four spaces.
  - Why (trace): These mutations survive: dropping `newline=""` on the read (person_detector.py:342; a CRLF file would be converted to LF, against FR-007, and `test_crlf` only covers the in-memory function), dropping `{newline}` in the end-of-file insert (person_detector.py:320), and hard-coding a 4-space indent (person_detector.py:317).
  - Fix direction: Add (1) a `save_confidence` case on CRLF bytes comparing the bytes on disk; (2) `DVR + "cameras:\n  - id: garage_1"` expecting `...\n    confidence: 0.4`; (3) a `-   id: garage_1` entry (6-column keys) expecting the inserted key at column 6.
  - Verify: `python -m unittest discover -s tests`

- [x] T013 [Low] Add tests in `tests/test_confidence.py` for the metadata and tolerated-failure branches of `save_confidence`: group preservation, the `PermissionError` suppression on `fchown`, and the directory `fsync` suppression.
  - Problem (F-B06): The metadata and tolerated-failure branches of `save_confidence` are untested: group preservation, the `PermissionError` suppression and the directory `fsync` suppression.
  - Why (trace): Removing `os.fchown` or its `suppress(PermissionError)` survives (person_detector.py:354-355). Nothing makes the directory `fsync` fail (person_detector.py:364-369), so a change that reported an already replaced file as a failed save would pass: the file would hold the new value while the service and Home Assistant keep the old one.
  - Fix direction: Patch `app.os.fchown` with `side_effect=PermissionError` and assert the save succeeds; patch `app.os.fchown` with a mock and assert the group passed is the original one (or use a real supplementary group, skipping when there is none); make only the second `os.fsync` call raise and assert the save returns.
  - Verify: `python -m unittest discover -s tests`

- [x] T014 [Low] Add assertions on the log lines in `MonitorTests` in `tests/test_confidence.py`: the invalid-value warning, the accepted-change line with camera and old and new values, and the failed-save error.
  - Problem (F-B07): No test asserts the log lines the requirements ask for.
  - Why (trace): FR-004 (warning on an invalid value), FR-005 (camera, old and new value) and FR-009 (error on a failed save) are implemented at person_detector.py:1000, 1008 and 1006. Removing the accepted-change log survives the suite.
  - Fix direction: Wrap the invalid, accepted and failed-save cases of `MonitorTests` in `assertLogs("person_detector", ...)`, checking level, camera and values. This also stops the expected warnings and tracebacks from printing during the run.
  - Verify: `python -m unittest discover -s tests`

- [x] T015 [P] [Low] Add a note to "Upgrading from 1.0.x" in `README.md` (around line 74) for a server whose `/opt/person-detector` is a git clone updated with `git pull`.
  - Problem (F-B08): The upgrade steps do not cover a server whose `/opt/person-detector` is a git clone updated with `git pull`.
  - Why (trace): README.md:69 says to run "from the new source directory"; in that setup it is `/opt/person-detector` itself, so `sudo cp person_detector.py /opt/person-detector/` exits 1 with "are the same file", and a script or `&&` chain stops before the new unit is installed. `git pull` is never mentioned. The other steps work (`config.yaml` is git-ignored, .gitignore:2). Without the unit copy the old unit keeps `--config /opt/person-detector/config.yaml` and every change is refused; and `git pull` alone never updates `/etc/systemd/system/person-detector.service`.
  - Fix direction: Add one note to "Upgrading from 1.0.x": in a git clone, run `sudo git pull` there instead of the `cp person_detector.py` step; the unit copy, `daemon-reload` and restart are still required.
  - Verify: Follow the section in a clone located at `/opt/person-detector`; no command may fail.

- [x] T016 [P] [Low] Show absolute paths for the `--check-config` and `--test-image` commands in `README.md` (around line 153).
  - Problem (F-B09): The `--check-config` and `--test-image` commands fail for an ordinary admin, and their relative script path only works from `/opt/person-detector`.
  - Why (trace): Both use the default `/etc/person-detector/config.yaml` (person_detector.py:43), inside a `root:person-detector` 0770 directory (README.md:54). A user outside that group gets `PermissionError`, reported as "configuration error" with exit 2 (person_detector.py:1127-1135). `person_detector.py` is resolved against the current directory. The block is unchanged from HEAD (where the 0640 file was equally unreadable), but the diff moved the file it reads.
  - Fix direction: Show `sudo /opt/person-detector/venv/bin/python /opt/person-detector/person_detector.py --check-config` (and the same for `--test-image`).
  - Verify: Run both as a non-root sudo user on Ubuntu 24.04 from the home directory.

**Checkpoint**: ✋ Run the related specs only.

## Needs Verification

- F-A04 (Info, security): After a SIGKILL or power loss between `mkstemp` and `os.replace`, a hidden `.config-*.tmp` holding the DVR and MQTT passwords stays next to the configuration. Cleanup at person_detector.py:359-362 only runs for Python exceptions. Optionally delete leftover `.config-*.tmp` files at startup. Check with `ls -a /etc/person-detector` after killing the process during a save.
- F-A05 (Info, security): After the first save the password file is owned by the service user instead of root (person_detector.py:349, :354-356). This is a documented trade-off in architecture.md, and the 0770 directory already lets the service replace the file. Decide whether FR-007 should say "mode and group" instead of "file permissions are preserved". Do not add a sticky bit to the directory: it would make `os.replace` over the root-owned file fail. Check with `stat -c '%U:%G %a' /etc/person-detector/config.yaml` after one change.
- F-A06 (Info, bug, needs-verification): Pre-existing and outside this change. QoS 1 messages published while the broker is down are queued without a bound and replayed after the reconnection snapshot (person_detector.py:740-744, :858-872). MQTT wildcards in `base_topic` or `discovery_prefix` are not rejected at load time (:220-222). The new confidence state is not affected. Treat as a separate issue, if wanted. Check by stopping the broker during detections and watching the topics on reconnect. The MQTT worker reports reproducing both; the review only read the code.
- F-A07 (Info, requirement): Against `main`, the branch also carries two commits unrelated to the feature (`.idea/`, `CLAUDE.md`, `AGENTS.md`, `ARCHITECTURE.md`, `CHANGELOG.md`, `adr/.gitkeep`): 4e88c1f and 223aa3e, which are also the tip of `chore/add-project-docs`. A PR from this branch to `main` includes them unless that branch is merged first. Merge `chore/add-project-docs` first, or state it in the PR. Check with `git log --oneline main..HEAD`.
- F-B10 (Info, performance, needs-verification): Each distinct command saves synchronously on the paho network thread, with no debounce: three YAML passes (about 3 ms in total on the review Mac for the example file; not measured on the Pi) plus two `fsync` calls. No lock is held during the save, so detection is not blocked. A problem would need a long burst from a looping automation; a Home Assistant slider normally sends on release (frontend behaviour, not verified). No action now; coalesce in a writer thread only if bursts are observed. Time a save on the Pi.
- F-B11, F-C06 (Info, docs and convention): `specs/mqtt-adjustable-confidence/plan.md:3` still says "Not Started" with T001 to T009 unchecked, although the code, tests and docs are in the working tree. `adr/` holds only `.gitkeep` while ARCHITECTURE.md sets the ADR policy to full. ADRs are normally produced at finalize, so this is not a violation yet. Tick the plan and run finalize before or after merge.
- F-B12 (Info, docs): The README does not say that `--test-image` uses `detector.confidence` (person_detector.py:1095-1097), not the per-camera value changed from Home Assistant (saved only to the camera entry, person_detector.py:325). The behaviour predates the diff. An optional half sentence in the `--test-image` bullet (README.md:158-159) would cover it.
- F-C05 (Info, convention): The IDE files committed on this branch (223aa3e) declare a Java SDK (`openjdk-27`, `.idea/misc.xml:4`) and a `JAVA_MODULE` (`.idea/person-detector.iml:2`) in a Python project. The IDE has no Python interpreter for the project, which explains the noisy IntelliJ results. Decide: configure a Python 3.12 interpreter and Python module type, or do not version these two files. No AGENTS.md rule covers IDE files. Rerun IntelliJ inspections after configuring the interpreter.
- Docs gap reported by the conventions check, not in the docs findings: ARCHITECTURE.md:5 still lists only presence, count and events as entities (the Confidence number is missing), and ARCHITECTURE.md:27-28 do not mention command subscription or handling. Confirm and update with the docs.

## Diagnostics Coverage

| Source | Status | Notes |
|---|---|---|
| SonarLint | ran | The stock collector covers only config.example.yaml here (clean) and skips .py (no Python in its language list). The clone ran a patched copy from the scratch directory (`sonar-py/SonarLintCli.java`: adds `Language.PYTHON`, `sonar-python-plugin`, `.py`) on person_detector.py (6 issues) and tests/test_confidence.py (clean). Outputs: diag-sonarlint.txt, diag-sonarlint-python.txt. The skill itself was not modified. |
| TypeScript | skipped | No TypeScript or JavaScript in the change. |
| IntelliJ | ran | All 10 non-Markdown changed files. No error-level item. Warnings only in the two .py files; the IDE appears to have no Python SDK for this project, so type-based inspections are unreliable. |

Files not covered by any source: none of the non-Markdown files. SonarLint has no analyzer mapping for .idea/*, adr/.gitkeep and person-detector.service (IntelliJ only). Markdown files were excluded by the procedure.

## Not Flagged

- Performance: no new unbounded queue, list or cache; no lock held across the file save; per-frame cost in `_analyse` unchanged; one extra retained publish per camera on reconnect.
- Leftover temporary files on ordinary errors (including a full disk) are removed: person_detector.py:350-362.
- No password or file content in the new logs or errors: person_detector.py:292, :300, :331, :1000 (`%.20r`), :1006.
- No RTSP URL or password in the new log calls; ffmpeg output still goes through `redact()`; nothing logged per frame; Vulkan handling unchanged.
- No path traversal or YAML injection from MQTT: the camera comes from a fixed topic map (:956-957, :994) and only a rounded float reaches the file (:302).
- Thread safety: `_set_confidence` and the only writer of the file run on the paho network thread; `confidence` is a single float attribute read by the detector (:1022); no lock cycle found between `CameraState._lock` and paho.
- Retained commands are ignored (:771-773). A retained publish made while already subscribed arrives without the retain flag and is applied once, as a live command.
- BOM, CRLF, non-ASCII text and an empty value with a comment are rewritten correctly (script-checked). An aliased confidence is refused without touching the file, as documented in architecture.md. Exotic YAML is refused rather than corrupted (worker-reported, not re-run).
- systemd: `ReadWritePaths=-/etc/person-detector` with `ProtectSystem=strict` allows the temporary file and the rename in that directory only (read, not run under systemd).
- Anyone allowed to publish on the broker can change the value: accepted and documented (spec.md Notes, README).
- README.md:80 "Without these steps a change ... is refused and logged": true for a code-only update under the 1.0.x unit (explicit `--config /opt/...` plus `ProtectSystem=strict`).
- Upgrade steps: `mv` keeps the 1.0.x `root:person-detector` 0640 set by the old install steps, so the service can read the moved file; requirements and logrotate are unchanged, so no pip or logrotate step is needed.
- Install steps changed by the diff (README.md:54-56) are correct on Ubuntu. As with the old `cp`, line 55 overwrites an existing configuration if the first-install block is run again.
- MQTT topic table, unit description, AGENTS.md, config.example.yaml and CHANGELOG.md agree with the code. VERSION 1.1.0 matches the CHANGELOG.
- Inserting a missing `confidence:` key is required by spec FR-006 and is not a breach of "keep the edit limited to the value" (AGENTS.md:39); README.md:102 says the key is added.
- The only new systemd write path is /etc/person-detector (person-detector.service:22); none under /opt/person-detector.
- Single-module layout, tests in tests/, no new dependency, branch name follows `<type>/<short-description>`.
- Tests: none passes without the change; no order dependence or wall-clock use found.
- SonarLint `python:S1192` at person_detector.py:215, :225, :235 (duplicated "mqtt.", "detector.", "logging." literals): pre-existing lines in `load_config`, not touched, code smell and not error-level.
- SonarLint `python:S8572` at person_detector.py:1081: pre-existing line in `run_test_image`.
- IntelliJ "__init__ should return None" at person_detector.py:708 and :950 (touched lines): false positive, both are annotated `-> None`. The same item at :481, :506, :650 and :826 is on untouched lines.
- Other IntelliJ items in person_detector.py (dataclass without `__init__`, unused callback parameters, chained comparison at :1041, missing return at :561) are on untouched lines.
- IntelliJ items in tests/test_confidence.py (new file): `setUp` naming and attributes defined outside `__init__` are the unittest pattern; "missing return" at :50 is a `with` block that always returns; the type mismatches at :230, :260, :275, :286, :290 and :295 come from duck-typed test helpers and mocks. None changes behaviour.

## Dependencies & Execution Order

- T001 needs the decision on the rule (see its Fix direction) before any code changes.
- T006 depends on T002: both change the camera-entry lookup in `replace_confidence`. Apply T002 first, then split the function.
- T003 and T004 both edit the `Monitor` block around person_detector.py:953-959. Apply them one after the other, not in parallel.
- T008 depends on T003: its `_publish_all` case must cover the final retained publishes, including the empty payloads for disabled cameras.
- Phase 2 edits `tests/test_confidence.py` (T008 to T014), and Phase 1 tasks T002 and T003 add cases there too. Run Phase 2 after Phase 1, and apply the test tasks one at a time.
- T015 and T016 touch only `README.md`, so they can run in parallel with the other tasks.

## Progress Tracking

| Phase | Tasks | Done |
|---|---|---|
| 1: Low and conventions | 7 | 7 |
| 2: Tests and docs | 9 | 9 |
| Total | 16 | 16 |

---

_Generated by /ks-codereview. Read-only review; nothing implemented. Next step: `/codeadvisor-dev:implement specs/codereview/codereview-feat-mqtt-adjustable-confidence.md`_
