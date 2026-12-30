"""Unit tests for the MQTT-adjustable settings (confidence and fps) in person_detector.py."""

import hashlib
import io
import logging
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import types
import unittest
import unittest.mock
from collections.abc import Callable
from typing import Any

import yaml

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO_ROOT)
try:
    import ncnn  # noqa: F401
except ImportError:  # the tests never run the detector, so a stub module is enough
    sys.modules["ncnn"] = types.ModuleType("ncnn")
import person_detector as app  # noqa: E402

EXAMPLE = os.path.join(REPO_ROOT, "config.example.yaml")
BIRTH_TOPIC = "homeassistant/status"
STATE_TOPIC = "person_detector/garage_1/confidence"
COMMAND_TOPIC = "person_detector/garage_1/confidence/set"
NUMBER_TOPIC = "homeassistant/number/person_detector_garage_1/confidence/config"
FPS_STATE_TOPIC = "person_detector/garage_1/fps"
FPS_COMMAND_TOPIC = "person_detector/garage_1/fps/set"
FPS_NUMBER_TOPIC = "homeassistant/number/person_detector_garage_1/fps/config"
ATTRIBUTES_TOPIC = "person_detector/garage_1/attributes"
AVAILABILITY_TOPIC = "person_detector/garage_1/availability"
COMMENT = "# per-camera sensitivity (0 to 1), overrides defaults"
CONFIDENCE = next(setting for setting in app.NUMBER_SETTINGS if setting.key == "confidence")
FPS = next(setting for setting in app.NUMBER_SETTINGS if setting.key == "fps")

SOURCES = (
    "video_sources:\n"
    "  - id: dvr\n"
    "    host: 192.0.2.10\n"
    "    username: admin\n"
    '    password: "pw-S3cret-xyz"\n'
)
CONFIG_TEXT = SOURCES + (
    "cameras:\n"
    "  - id: garage_1\n"
    "    name: Garage 1\n"
    "    channel: 7\n"
    "    confidence: 0.5\n"
    "  - id: pool\n"
    "    name: Pool\n"
    "    channel: 6\n"
)
DEFAULTS_TEXT = SOURCES + (
    "defaults:\n"
    "  confidence: 0.3\n"
    "cameras:\n"
    "  - id: garage_1\n"
    "    name: Garage 1\n"
    "    channel: 7\n"
    "    confidence: 0.6\n"
    "  - id: pool\n"
    "    name: Pool\n"
    "    channel: 6\n"
)
ID_RE = re.compile(r"^\s*(?:-\s+)?id:\s*(\S+)")
CONFIDENCE_RE = re.compile(r"^\s*(?:-\s+)?confidence:")
FPS_RE = re.compile(r"^\s*(?:-\s+)?fps:")
FPS_VALUE_RE = re.compile(r"fps: \S+")

# Reader tests: the frames are tiny and "ffmpeg" is a child process, so no ffmpeg or camera is needed.
FRAME_SIZE = (6, 4)  # width, height; different sides so that a swap fails
FRAME_BYTES = FRAME_SIZE[0] * FRAME_SIZE[1] * 3
TIMEOUT = 10.0  # longest wait for an event; a passing test never gets near it
FRAME_WRITER = (
    "import sys, time\n"
    "frame = bytes([int(sys.argv[1])]) * int(sys.argv[2])\n"
    "while True:\n"
    "    sys.stdout.buffer.write(frame)\n"
    "    sys.stdout.buffer.flush()\n"
    "    time.sleep(0.005)\n"
)


def read_text(path):
    with open(path, encoding="utf-8", newline="") as handle:
        return handle.read()


def write_text(path, text):
    with open(path, "w", encoding="utf-8", newline="") as handle:
        handle.write(text)


def make_config(test: unittest.TestCase, text=CONFIG_TEXT):
    """Write text (CONFIG_TEXT by default) to a temporary file and load it; returns (path, AppConfig)."""
    directory = tempfile.mkdtemp()
    test.addCleanup(shutil.rmtree, directory, ignore_errors=True)
    path = os.path.join(directory, "config.yaml")
    write_text(path, text)
    return path, app.load_config(path)


def make_monitor(test: unittest.TestCase, text=CONFIG_TEXT):
    """Return (path, Monitor) for a configuration text; the detector is a stub and MQTT publishing is mocked."""
    path, config = make_config(test, text)
    with unittest.mock.patch.object(app, "PersonDetector"):
        monitor = app.Monitor(config, path)
    monitor.mqtt.publish = unittest.mock.Mock()
    return path, monitor


def message(topic, payload, retain=False):
    return types.SimpleNamespace(topic=topic, payload=payload, retain=retain)


def published(mock: Any):
    """(topic, payload, retain) of every call made to a publish mock."""
    calls = []
    for args, kwargs in mock.call_args_list:
        retain = kwargs.get("retain", args[2] if len(args) > 2 else False)
        calls.append((args[0], args[1], retain))
    return calls


def last_payload(mock: Any, topic):
    """Payload of the last publish to topic (a dict for JSON topics)."""
    return [payload for sent_topic, payload, _ in published(mock) if sent_topic == topic][-1]


def camera_block(lines, camera_id):
    """Line range [start, end) of one camera entry, from its id line to the next entry."""
    ids = [i for i, line in enumerate(lines) if ID_RE.match(line)]
    start = next(i for i in ids if ID_RE.match(lines[i]).group(1) == camera_id)
    following = [i for i in ids if i > start]
    return start, (following[0] if following else len(lines))


def marker(fps):
    """First byte of every frame that the fake ffmpeg writes at this rate; it tells the processes apart."""
    return round(fps * 10)


def frame_writer(fps):
    """Fake ffmpeg command at a frame rate: a child process that writes frames until it is killed."""
    return [sys.executable, "-c", FRAME_WRITER, str(marker(fps)), str(FRAME_BYTES)]


class ConstantsTests(unittest.TestCase):
    def test_values(self):
        self.assertEqual(app.VERSION, "2.1.0")
        self.assertEqual((CONFIDENCE.minimum, CONFIDENCE.maximum), (0.01, 0.99))
        self.assertEqual((FPS.minimum, FPS.maximum, FPS.step), (0.5, 10, 0.5))


class ParseSettingTests(unittest.TestCase):
    def test_valid(self):
        cases = {"0.01": 0.01, "0.57": 0.57, "0.99": 0.99, " 0.5 ": 0.5, "0.576": 0.58}
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertAlmostEqual(app.parse_setting(CONFIDENCE, text), expected)

    def test_invalid(self):
        for text in ("", "abc", "nan", "inf", "0", "0.009", "0.995", "1", "-0.5"):
            with self.subTest(text=text):
                self.assertIsNone(app.parse_setting(CONFIDENCE, text))

    def test_fps_valid(self):
        cases = {"0.5": 0.5, "1": 1, "2.5": 2.5, "10": 10}
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertAlmostEqual(app.parse_setting(FPS, text), expected)

    def test_fps_invalid(self):
        for text in ("", "abc", "nan", "inf", "0", "0.4", "10.5", "-1"):
            with self.subTest(text=text):
                self.assertIsNone(app.parse_setting(FPS, text))


class ReplaceSettingTests(unittest.TestCase):
    def test_example_each_camera(self):
        text = read_text(EXAMPLE)
        old_lines = text.splitlines(keepends=True)
        for camera_id in ("garage_1", "pool_gourmet", "garage_2"):
            with self.subTest(camera=camera_id):
                new_lines = app.replace_setting(text, camera_id, "confidence", 0.35).splitlines(keepends=True)
                self.assertEqual(len(new_lines), len(old_lines))
                changed = [i for i, (old, new) in enumerate(zip(old_lines, new_lines)) if old != new]
                self.assertEqual(len(changed), 1)
                index = changed[0]
                start, end = camera_block(old_lines, camera_id)
                self.assertTrue(start < index < end)
                self.assertRegex(old_lines[index], CONFIDENCE_RE)
                self.assertEqual(new_lines[index],
                                 old_lines[index].replace("confidence: 0.5", "confidence: 0.35", 1))
                self.assertIn(COMMENT, new_lines[index])

    def test_example_fps_each_camera(self):
        text = read_text(EXAMPLE)
        old_lines = text.splitlines(keepends=True)
        for camera_id in ("garage_1", "pool_gourmet", "garage_2"):
            with self.subTest(camera=camera_id):
                new_lines = app.replace_setting(text, camera_id, "fps", 2.5).splitlines(keepends=True)
                self.assertEqual(len(new_lines), len(old_lines))
                changed = [i for i, (old, new) in enumerate(zip(old_lines, new_lines)) if old != new]
                self.assertEqual(len(changed), 1)
                index = changed[0]
                start, end = camera_block(old_lines, camera_id)
                self.assertTrue(start < index < end)  # the camera's own line, not the one in defaults
                self.assertRegex(old_lines[index], FPS_RE)
                self.assertEqual(new_lines[index], FPS_VALUE_RE.sub("fps: 2.5", old_lines[index], count=1))

    def test_fps_missing_key(self):
        text = SOURCES + "cameras:\n  - id: garage_1\n    name: Garage 1\n    channel: 7\n"
        new = app.replace_setting(text, "garage_1", "fps", 2.0)  # 2.0 is written as 2
        self.assertEqual(new, SOURCES + "cameras:\n  - id: garage_1\n    fps: 2\n    name: Garage 1\n    channel: 7\n")
        self.assertEqual(new.replace("    fps: 2\n", "", 1), text)

    def test_fps_flow_style_missing_key(self):
        text = SOURCES + "cameras:\n  - {id: garage_1, channel: 7}\n"
        new = app.replace_setting(text, "garage_1", "fps", 2.0)
        self.assertEqual(new, SOURCES + "cameras:\n  - {id: garage_1, fps: 2, channel: 7}\n")

    def test_fps_id_from_merge_key_missing_key(self):
        # The id comes from the anchor: the camera has no id pair, so fps goes before its first key.
        text = SOURCES + "templates:\n  camera: &cam\n    id: garage_1\n    channel: 7\ncameras:\n  - <<: *cam\n"
        new = app.replace_setting(text, "garage_1", "fps", 2.0)
        self.assertEqual(new, SOURCES + "templates:\n  camera: &cam\n    id: garage_1\n    channel: 7\n"
                                        "cameras:\n  - fps: 2\n    <<: *cam\n")

    def test_missing_key(self):
        text = SOURCES + "cameras:\n  - id: garage_1\n    name: Garage 1\n    channel: 7\n"
        new = app.replace_setting(text, "garage_1", "confidence", 0.4)
        self.assertEqual(new, SOURCES + "cameras:\n  - id: garage_1\n    confidence: 0.4\n"
                                        "    name: Garage 1\n    channel: 7\n")
        self.assertEqual(new.replace("    confidence: 0.4\n", "", 1), text)

    def test_flow_style(self):
        text = SOURCES + "cameras:\n  - {id: garage_1, channel: 7}\n"
        new = app.replace_setting(text, "garage_1", "confidence", 0.4)
        self.assertEqual(new, SOURCES + "cameras:\n  - {id: garage_1, confidence: 0.4, channel: 7}\n")

    def test_flow_existing(self):
        text = SOURCES + "cameras:\n  - {id: garage_1, channel: 7, confidence: 0.5}\n"
        new = app.replace_setting(text, "garage_1", "confidence", 0.4)
        self.assertEqual(new, SOURCES + "cameras:\n  - {id: garage_1, channel: 7, confidence: 0.4}\n")

    def test_empty_value(self):
        text = SOURCES + "cameras:\n  - id: garage_1\n    channel: 7\n    confidence:\n"
        new = app.replace_setting(text, "garage_1", "confidence", 0.4)
        self.assertEqual(new, SOURCES + "cameras:\n  - id: garage_1\n    channel: 7\n    confidence: 0.4\n")

    def test_crlf(self):
        text = CONFIG_TEXT.replace("\n", "\r\n")
        garage = app.replace_setting(text, "garage_1", "confidence", 0.3)
        self.assertEqual(garage, CONFIG_TEXT.replace("confidence: 0.5", "confidence: 0.3").replace("\n", "\r\n"))
        pool = app.replace_setting(text, "pool", "confidence", 0.3)
        self.assertEqual(pool, CONFIG_TEXT.replace("  - id: pool\n", "  - id: pool\n    confidence: 0.3\n")
                         .replace("\n", "\r\n"))

    def test_merge_key(self):
        text = SOURCES + ("defaults: &defaults\n  fps: 1\n  confidence: 0.5\n"
                          "cameras:\n  - <<: *defaults\n    id: garage_1\n    channel: 7\n")
        new = app.replace_setting(text, "garage_1", "confidence", 0.3)
        self.assertEqual(new, text.replace("    id: garage_1\n", "    id: garage_1\n    confidence: 0.3\n"))
        data = yaml.safe_load(new)
        self.assertEqual(data["cameras"][0]["confidence"], 0.3)
        self.assertEqual(data["defaults"], {"fps": 1, "confidence": 0.5})

    def test_anchored_alias(self):
        text = SOURCES + ("cameras:\n  - id: garage_1\n    channel: 7\n    confidence: &conf 0.5\n"
                          "  - id: pool\n    channel: 6\n    confidence: *conf\n")
        with self.assertRaises(ValueError):
            app.replace_setting(text, "garage_1", "confidence", 0.3)

    def test_unknown_camera(self):
        with self.assertRaises(ValueError):
            app.replace_setting(CONFIG_TEXT, "nope", "confidence", 0.3)

    def test_invalid_yaml(self):
        # The unterminated quote sits on the password line: the message must not echo it.
        text = 'video_sources:\n  - password: "pw-S3cret-xyz\ncameras: [\n'
        with self.assertRaises(ValueError) as ctx:
            app.replace_setting(text, "garage_1", "confidence", 0.3)
        self.assertNotIn("pw-S3cret-xyz", str(ctx.exception))

    def test_no_trailing_newline(self):
        text = SOURCES + "cameras:\n  - id: garage_1"
        new = app.replace_setting(text, "garage_1", "confidence", 0.4)
        self.assertEqual(new, SOURCES + "cameras:\n  - id: garage_1\n    confidence: 0.4")

    def test_indented_keys(self):
        text = SOURCES + "cameras:\n  -   id: garage_1\n      channel: 7\n"
        new = app.replace_setting(text, "garage_1", "confidence", 0.4)
        self.assertEqual(new, SOURCES + "cameras:\n  -   id: garage_1\n      confidence: 0.4\n      channel: 7\n")


class SaveSettingTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.path = os.path.join(self.dir, "config.yaml")
        write_text(self.path, CONFIG_TEXT)

    def test_update_keeps_mode(self):
        os.chmod(self.path, 0o640)
        app.save_setting(self.path, "garage_1", "confidence", 0.3)
        self.assertEqual(read_text(self.path), CONFIG_TEXT.replace("confidence: 0.5", "confidence: 0.3"))
        self.assertEqual(stat.S_IMODE(os.stat(self.path).st_mode), 0o640)
        self.assertEqual(os.listdir(self.dir), ["config.yaml"])

    def test_symlink(self):
        target = os.path.join(self.dir, "real.yaml")
        os.rename(self.path, target)
        os.symlink(target, self.path)
        app.save_setting(self.path, "garage_1", "confidence", 0.3)
        self.assertTrue(os.path.islink(self.path))
        self.assertEqual(os.readlink(self.path), target)
        self.assertEqual(read_text(target), CONFIG_TEXT.replace("confidence: 0.5", "confidence: 0.3"))
        self.assertEqual(sorted(os.listdir(self.dir)), ["config.yaml", "real.yaml"])

    def test_unknown_camera(self):
        with self.assertRaises(ValueError):
            app.save_setting(self.path, "nope", "confidence", 0.3)
        self.assertEqual(read_text(self.path), CONFIG_TEXT)

    @unittest.skipUnless(os.geteuid() != 0, "root ignores directory permissions")
    def test_read_only_dir(self):
        sub = os.path.join(self.dir, "etc")
        os.mkdir(sub)
        path = os.path.join(sub, "config.yaml")
        write_text(path, CONFIG_TEXT)
        os.chmod(sub, 0o500)
        try:
            with self.assertRaises(OSError):
                app.save_setting(path, "garage_1", "confidence", 0.3)
        finally:
            os.chmod(sub, 0o700)
        self.assertEqual(read_text(path), CONFIG_TEXT)

    def test_crlf_kept(self):
        write_text(self.path, CONFIG_TEXT.replace("\n", "\r\n"))
        app.save_setting(self.path, "garage_1", "confidence", 0.3)
        self.assertEqual(read_text(self.path),
                         CONFIG_TEXT.replace("confidence: 0.5", "confidence: 0.3").replace("\n", "\r\n"))

    def test_merge_key_camera(self):
        text = SOURCES + ("templates:\n  camera: &cam\n    id: garage_1\n    name: Garage 1\n    channel: 7\n"
                          "    confidence: 0.5\n"
                          "cameras:\n  - <<: *cam\n  - id: pool\n    name: Pool\n    channel: 6\n")
        write_text(self.path, text)
        app.save_setting(self.path, "garage_1", "confidence", 0.3)
        data = yaml.safe_load(read_text(self.path))
        original = yaml.safe_load(text)
        self.assertEqual(data["cameras"][0]["id"], "garage_1")
        self.assertEqual(data["cameras"][0]["confidence"], 0.3)
        self.assertEqual(data["templates"], original["templates"])
        self.assertEqual(data["cameras"][1], original["cameras"][1])

    def test_numeric_looking_id(self):
        text = SOURCES + "cameras:\n  - id: 007\n    name: Seven\n    channel: 7\n    confidence: 0.5\n"
        write_text(self.path, text)
        app.save_setting(self.path, "7", "confidence", 0.3)
        self.assertEqual(read_text(self.path), text.replace("confidence: 0.5", "confidence: 0.3"))

    def test_fchown_permission_ignored(self):
        with unittest.mock.patch.object(app.os, "fchown", side_effect=PermissionError("not a member")):
            app.save_setting(self.path, "garage_1", "confidence", 0.3)
        self.assertEqual(read_text(self.path), CONFIG_TEXT.replace("confidence: 0.5", "confidence: 0.3"))

    def test_fchown_keeps_group(self):
        gid = os.stat(self.path).st_gid
        with unittest.mock.patch.object(app.os, "fchown") as fchown:
            app.save_setting(self.path, "garage_1", "confidence", 0.3)
        fchown.assert_called_once_with(unittest.mock.ANY, -1, gid)

    def test_directory_flush_failure_ignored(self):
        with unittest.mock.patch.object(app.os, "fsync", side_effect=[None, OSError("directory flush")]) as fsync:
            app.save_setting(self.path, "garage_1", "confidence", 0.3)
        self.assertEqual(fsync.call_count, 2)
        self.assertEqual(read_text(self.path), CONFIG_TEXT.replace("confidence: 0.5", "confidence: 0.3"))

    def test_replace_failure_keeps_file(self):
        with unittest.mock.patch.object(app.os, "replace", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                app.save_setting(self.path, "garage_1", "confidence", 0.3)
        self.assertEqual(os.listdir(self.dir), ["config.yaml"])
        self.assertEqual(read_text(self.path), CONFIG_TEXT)

    def test_fsync_failure_keeps_file(self):
        with unittest.mock.patch.object(app.os, "fsync", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                app.save_setting(self.path, "garage_1", "confidence", 0.3)
        self.assertEqual(os.listdir(self.dir), ["config.yaml"])
        self.assertEqual(read_text(self.path), CONFIG_TEXT)


class MqttPublisherTests(unittest.TestCase):
    def setUp(self):
        _, config = make_config(self)
        self.ready = unittest.mock.Mock()
        self.command = unittest.mock.Mock()
        self.publisher = app.MqttPublisher(config.mqtt, on_ready=self.ready,
                                           command_topics=(COMMAND_TOPIC,), on_command=self.command)

    def test_birth(self):
        self.publisher._handle_message(None, None, message(BIRTH_TOPIC, b"online"))
        self.ready.assert_called_once_with()

    def test_retained_birth(self):
        self.publisher._handle_message(None, None, message(BIRTH_TOPIC, b"online", retain=True))
        self.ready.assert_called_once_with()

    def test_command(self):
        self.publisher._handle_message(None, None, message(COMMAND_TOPIC, b" 0.57 \n"))
        self.command.assert_called_once_with(COMMAND_TOPIC, "0.57")

    def test_retained_command(self):
        self.publisher._handle_message(None, None, message(COMMAND_TOPIC, b"0.57", retain=True))
        self.command.assert_not_called()

    def test_handler_error(self):
        self.command.side_effect = RuntimeError("boom")
        self.publisher._handle_message(None, None, message(COMMAND_TOPIC, b"0.57"))
        self.command.assert_called_once_with(COMMAND_TOPIC, "0.57")

    def test_connect_subscribes(self):
        self.publisher._client = unittest.mock.Mock()
        self.publisher._handle_connect(None, None, None, types.SimpleNamespace(is_failure=False), None)
        self.publisher._client.subscribe.assert_any_call(COMMAND_TOPIC, qos=1)
        self.publisher._client.subscribe.assert_any_call(BIRTH_TOPIC, qos=1)

    def test_unknown_topic_ignored(self):
        for retain in (False, True):
            with self.subTest(retain=retain), self.assertNoLogs("person_detector"):
                self.publisher._handle_message(None, None,
                                               message("person_detector/pool/confidence/set", b"0.6", retain))
        self.command.assert_not_called()


class DiscoveryTests(unittest.TestCase):
    def test_confidence_entity(self):
        _, config = make_config(self)
        messages = app.discovery_messages(config.mqtt, config.cameras[0])
        self.assertEqual(len(messages), 5)
        topic, payload = messages[3]
        self.assertEqual(topic, "homeassistant/number/person_detector_garage_1/confidence/config")
        self.assertEqual(payload["name"], "Confidence")
        self.assertEqual(payload["unique_id"], "person_detector_garage_1_confidence")
        self.assertEqual(payload["state_topic"], STATE_TOPIC)
        self.assertEqual(payload["command_topic"], COMMAND_TOPIC)
        self.assertEqual((payload["min"], payload["max"], payload["step"]), (0.01, 0.99, 0.01))
        self.assertIs(payload["retain"], False)
        self.assertEqual(payload["availability"], [{"topic": "person_detector/status"}])

    def test_fps_entity(self):
        _, config = make_config(self)
        messages = app.discovery_messages(config.mqtt, config.cameras[0])
        topic, payload = messages[4]
        self.assertEqual(topic, FPS_NUMBER_TOPIC)
        self.assertEqual(payload["name"], "FPS")
        self.assertEqual(payload["unique_id"], "person_detector_garage_1_fps")
        self.assertEqual(payload["state_topic"], FPS_STATE_TOPIC)
        self.assertEqual(payload["command_topic"], FPS_COMMAND_TOPIC)
        self.assertEqual((payload["min"], payload["max"], payload["step"]), (0.5, 10, 0.5))
        self.assertEqual(payload["mode"], "slider")
        self.assertIs(payload["retain"], False)
        self.assertEqual(payload["entity_category"], "config")
        self.assertEqual(payload["availability"], [{"topic": "person_detector/status"}])


class CameraStateTests(unittest.TestCase):
    def setUp(self):
        _, config = make_config(self)
        self.publisher = app.MqttPublisher(config.mqtt, on_ready=lambda: None)
        self.publisher.publish = unittest.mock.Mock()
        self.state = app.CameraState(config.cameras[0], self.publisher)

    def test_starts_at_camera_value(self):
        self.assertEqual(self.state.values["confidence"], 0.5)
        self.assertEqual(self.state.values["fps"], 1)

    def test_set_publishes(self):
        self.state.set_value(CONFIDENCE, 0.57)
        self.assertEqual(self.state.values["confidence"], 0.57)
        self.assertIn((STATE_TOPIC, "0.57", True), published(self.publisher.publish))

    def test_snapshot_publishes(self):
        self.state.publish_snapshot()
        self.assertIn((STATE_TOPIC, "0.5", True), published(self.publisher.publish))

    def test_snapshot_clamped_to_slider(self):
        for value, shown in ((0.995, "0.99"), (0.005, "0.01")):
            with self.subTest(value=value):
                _, config = make_config(self, CONFIG_TEXT.replace("confidence: 0.5", f"confidence: {value}"))
                publisher = app.MqttPublisher(config.mqtt, on_ready=lambda: None)
                publisher.publish = unittest.mock.Mock()
                state = app.CameraState(config.cameras[0], publisher)
                state.publish_snapshot()
                self.assertEqual(state.values["confidence"], value)
                self.assertIn((STATE_TOPIC, shown, True), published(publisher.publish))

    def test_snapshot_publishes_fps(self):
        self.state.publish_snapshot()
        self.assertIn((FPS_STATE_TOPIC, "1", True), published(self.publisher.publish))

    def test_file_value_below_slider_shown_at_minimum(self):
        _, config = make_config(self, CONFIG_TEXT.replace("    channel: 7\n", "    channel: 7\n    fps: 0.2\n"))
        publisher = app.MqttPublisher(config.mqtt, on_ready=lambda: None)
        publisher.publish = unittest.mock.Mock()
        state = app.CameraState(config.cameras[0], publisher)
        state.publish_snapshot()
        self.assertEqual(state.values["fps"], 0.2)  # the value in force keeps the file's rate
        self.assertIn((FPS_STATE_TOPIC, "0.5", True), published(publisher.publish))
        self.assertEqual(last_payload(publisher.publish, ATTRIBUTES_TOPIC)["fps"], 0.2)

    def test_set_value_publishes_attributes_with_new_fps(self):
        self.state.set_value(FPS, 2)
        self.assertEqual(self.state.values["fps"], 2)
        self.assertIn((FPS_STATE_TOPIC, "2", True), published(self.publisher.publish))
        self.assertEqual(last_payload(self.publisher.publish, ATTRIBUTES_TOPIC)["fps"], 2)


class MonitorTests(unittest.TestCase):
    def setUp(self):
        self.path, self.config = make_config(self)
        with unittest.mock.patch.object(app, "PersonDetector"):
            self.monitor = app.Monitor(self.config, self.path)
        self.monitor.mqtt.publish = unittest.mock.Mock()
        self.state = self.monitor.states["garage_1"]
        self.camera = self.monitor.cameras[0]
        self.readers = self.monitor.readers
        for reader in self.readers.values():
            reader.set_fps = unittest.mock.Mock()  # the tests check the call; no ffmpeg is started

    def test_valid_saved_and_published(self):
        self.monitor._handle_command(COMMAND_TOPIC, "0.6")
        self.assertEqual(self.state.values["confidence"], 0.6)
        self.assertEqual(app.load_config(self.path).cameras[0].confidence, 0.6)
        self.assertIn((STATE_TOPIC, "0.6", True), published(self.monitor.mqtt.publish))

    def test_invalid_republishes(self):
        before = read_text(self.path)
        for payload in ("abc", "0.995", "1", "nan"):
            self.monitor.mqtt.publish.reset_mock()
            with self.subTest(payload=payload), unittest.mock.patch.object(app, "save_setting") as save:
                self.monitor._handle_command(COMMAND_TOPIC, payload)
                save.assert_not_called()
                self.assertEqual(self.state.values["confidence"], 0.5)
                self.assertIn((STATE_TOPIC, "0.5", True), published(self.monitor.mqtt.publish))
        self.assertEqual(read_text(self.path), before)

    def test_same_value_not_written(self):
        before = read_text(self.path)
        with unittest.mock.patch.object(app, "save_setting") as save:
            self.monitor._handle_command(COMMAND_TOPIC, "0.5")
        save.assert_not_called()
        self.assertEqual(self.state.values["confidence"], 0.5)
        self.assertIn((STATE_TOPIC, "0.5", True), published(self.monitor.mqtt.publish))
        self.assertEqual(read_text(self.path), before)

    def test_save_failure_keeps_value(self):
        with unittest.mock.patch.object(app, "save_setting", side_effect=OSError("disk full")):
            self.monitor._handle_command(COMMAND_TOPIC, "0.6")
        self.assertEqual(self.state.values["confidence"], 0.5)
        calls = published(self.monitor.mqtt.publish)
        self.assertIn((STATE_TOPIC, "0.5", True), calls)
        self.assertNotIn((STATE_TOPIC, "0.6", True), calls)

    def test_analyse_initial(self):
        self.monitor.detector.detect.return_value = []
        frame = object()
        self.monitor._analyse(self.camera, frame)
        args = self.monitor.detector.detect.call_args[0]
        self.assertIs(args[0], frame)
        self.assertEqual(args[1], 0.5)

    def test_analyse_new_value(self):
        self.monitor._handle_command(COMMAND_TOPIC, "0.6")
        self.monitor.detector.detect.return_value = []
        self.monitor._analyse(self.camera, object())
        self.assertEqual(self.monitor.detector.detect.call_args[0][1], 0.6)

    def test_command_message_wired(self):
        self.monitor.mqtt._handle_message(None, None, message(COMMAND_TOPIC, b"0.6"))
        self.assertEqual(self.state.values["confidence"], 0.6)
        self.assertEqual(app.load_config(self.path).cameras[0].confidence, 0.6)

    def test_publish_all(self):
        self.monitor._publish_all()
        calls = published(self.monitor.mqtt.publish)
        self.assertIn((STATE_TOPIC, "0.5", True), calls)
        self.assertIn(NUMBER_TOPIC, [topic for topic, _, _ in calls])
        self.assertIn((FPS_STATE_TOPIC, "1", True), calls)
        self.assertIn(FPS_NUMBER_TOPIC, [topic for topic, _, _ in calls])

    def test_removed_camera_not_saved(self):
        write_text(self.path, SOURCES + "cameras:\n  - id: pool\n    name: Pool\n    channel: 6\n")
        before = read_text(self.path)
        with self.assertLogs("person_detector", level="WARNING"):
            self.monitor._handle_command(COMMAND_TOPIC, "0.6")
        self.assertEqual(self.state.values["confidence"], 0.5)
        self.assertEqual(read_text(self.path), before)
        calls = published(self.monitor.mqtt.publish)
        self.assertIn((STATE_TOPIC, "0.5", True), calls)
        self.assertNotIn((STATE_TOPIC, "0.6", True), calls)

    def test_invalid_logs_warning(self):
        with self.assertLogs("person_detector", level="WARNING") as logs:
            self.monitor._handle_command(COMMAND_TOPIC, "abc")
        self.assertEqual(logs.records[0].levelname, "WARNING")
        self.assertIn("garage_1", logs.output[0])

    def test_accepted_logs_info(self):
        with self.assertLogs("person_detector", level="INFO") as logs:
            self.monitor._handle_command(COMMAND_TOPIC, "0.6")
        self.assertEqual(logs.records[0].levelname, "INFO")
        for part in ("garage_1", "0.5", "0.6"):
            self.assertIn(part, logs.output[0])

    def test_save_failure_logs_error(self):
        with unittest.mock.patch.object(app, "save_setting", side_effect=OSError("disk full")):
            with self.assertLogs("person_detector", level="ERROR") as logs:
                self.monitor._handle_command(COMMAND_TOPIC, "0.6")
        self.assertEqual(logs.records[0].levelname, "ERROR")
        self.assertIn("garage_1", logs.output[0])

    def test_fps_valid_saved_applied_and_published(self):
        saved_when_applied = []
        self.readers["garage_1"].set_fps.side_effect = lambda fps: saved_when_applied.append(
            app.load_config(self.path).cameras[0].fps)
        self.monitor.mqtt._handle_message(None, None, message(FPS_COMMAND_TOPIC, b"2"))
        self.assertEqual(self.state.values["fps"], 2)
        self.assertEqual(app.load_config(self.path).cameras[0].fps, 2)
        self.assertEqual(saved_when_applied, [2])  # the file already held the new rate when the reader was told
        self.readers["garage_1"].set_fps.assert_called_once_with(2)
        self.assertIn((FPS_STATE_TOPIC, "2", True), published(self.monitor.mqtt.publish))
        self.assertEqual(last_payload(self.monitor.mqtt.publish, ATTRIBUTES_TOPIC)["fps"], 2)

    def test_fps_accepted_logs_info(self):
        with self.assertLogs("person_detector", level="INFO") as logs:
            self.monitor._handle_command(FPS_COMMAND_TOPIC, "2")
        self.assertIn("garage_1: fps changed from 1 to 2", logs.output[0])

    def test_fps_invalid_republishes_without_saving(self):
        before = read_text(self.path)
        for payload in ("abc", "0.4", "10.5", "-1", "nan", "inf", "0"):
            self.readers["garage_1"].set_fps.reset_mock()
            self.monitor.mqtt.publish.reset_mock()
            with self.subTest(payload=payload), unittest.mock.patch.object(app, "save_setting") as save:
                self.monitor._handle_command(FPS_COMMAND_TOPIC, payload)
                save.assert_not_called()
                self.readers["garage_1"].set_fps.assert_not_called()
                self.assertEqual(self.state.values["fps"], 1)
                self.assertIn((FPS_STATE_TOPIC, "1", True), published(self.monitor.mqtt.publish))
        self.assertEqual(read_text(self.path), before)

    def test_fps_unchanged_not_saved(self):
        before = read_text(self.path)
        with unittest.mock.patch.object(app, "save_setting") as save:
            self.monitor._handle_command(FPS_COMMAND_TOPIC, "1")
        save.assert_not_called()
        self.readers["garage_1"].set_fps.assert_not_called()
        self.assertIn((FPS_STATE_TOPIC, "1", True), published(self.monitor.mqtt.publish))
        self.assertEqual(read_text(self.path), before)

    def test_fps_save_failure_keeps_rate(self):
        with unittest.mock.patch.object(app, "save_setting", side_effect=OSError("disk full")):
            with self.assertLogs("person_detector", level="ERROR") as logs:
                self.monitor._handle_command(FPS_COMMAND_TOPIC, "2")
        self.assertIn("garage_1", logs.output[0])
        self.readers["garage_1"].set_fps.assert_not_called()
        self.assertEqual(self.state.values["fps"], 1)
        calls = published(self.monitor.mqtt.publish)
        self.assertIn((FPS_STATE_TOPIC, "1", True), calls)
        self.assertNotIn((FPS_STATE_TOPIC, "2", True), calls)

    def test_fps_command_leaves_confidence_alone(self):
        self.monitor._handle_command(FPS_COMMAND_TOPIC, "2")
        self.assertEqual(self.state.values["confidence"], 0.5)
        self.assertEqual(app.load_config(self.path).cameras[0].confidence, 0.5)
        self.assertNotIn(STATE_TOPIC, [topic for topic, _, _ in published(self.monitor.mqtt.publish)])

    def test_confidence_command_leaves_fps_alone(self):
        self.monitor._handle_command(COMMAND_TOPIC, "0.6")
        self.assertEqual(self.state.values["fps"], 1)
        self.assertEqual(app.load_config(self.path).cameras[0].fps, 1)
        self.readers["garage_1"].set_fps.assert_not_called()
        self.assertNotIn(FPS_STATE_TOPIC, [topic for topic, _, _ in published(self.monitor.mqtt.publish)])

    def test_other_camera_reader_not_touched(self):
        self.monitor._handle_command(FPS_COMMAND_TOPIC, "2")
        self.readers["garage_1"].set_fps.assert_called_once_with(2)
        self.readers["pool"].set_fps.assert_not_called()
        self.monitor._handle_command("person_detector/pool/fps/set", "3")
        self.readers["pool"].set_fps.assert_called_once_with(3)
        self.readers["garage_1"].set_fps.assert_called_once_with(2)


class DefaultsTests(unittest.TestCase):
    def setUp(self):
        _, self.monitor = make_monitor(self, DEFAULTS_TEXT)

    def test_states_start_at_file_values(self):
        self.assertEqual(self.monitor.states["garage_1"].values["confidence"], 0.6)
        self.assertEqual(self.monitor.states["pool"].values["confidence"], 0.3)

    def test_analyse_passes_each_value(self):
        self.monitor.detector.detect.return_value = []
        for camera_id, expected in (("garage_1", 0.6), ("pool", 0.3)):
            with self.subTest(camera=camera_id):
                self.monitor._analyse(self.monitor.states[camera_id].camera, object())
                self.assertEqual(self.monitor.detector.detect.call_args[0][1], expected)


class DisabledCameraTests(unittest.TestCase):
    def setUp(self):
        _, self.monitor = make_monitor(self, CONFIG_TEXT + "    enabled: false\n")

    def test_publish_all_clears_number_entities(self):
        self.monitor._publish_all()
        calls = published(self.monitor.mqtt.publish)
        self.assertIn(("homeassistant/number/person_detector_pool/confidence/config", "", True), calls)
        self.assertIn(("homeassistant/number/person_detector_pool/fps/config", "", True), calls)


class AvailabilityGraceTests(unittest.TestCase):
    """Availability around a frame-rate change: one supervisor pass at a time, on a fake clock."""

    def setUp(self):
        _, self.monitor = make_monitor(self)
        self.reader = self.monitor.readers["garage_1"]
        self.stale = self.monitor.cameras[0].stale_after  # stale_after of garage_1: 15 s by default
        patcher = unittest.mock.patch.object(app, "time")  # replaces the module's clock only
        self.clock = patcher.start()
        self.addCleanup(patcher.stop)

    def set_fps_at(self, now):
        self.clock.monotonic.return_value = now
        self.reader.set_fps(2)

    def supervise_at(self, now):
        """One pass of the supervisor loop with the module clock at now."""
        self.clock.monotonic.return_value = now
        with unittest.mock.patch.object(self.monitor.stop_event, "wait", side_effect=[False, True]):
            # noinspection PyProtectedMember
            self.monitor._supervise()

    def availability_sent(self):
        calls = published(self.monitor.mqtt.publish)
        return [payload for topic, payload, _ in calls if topic == AVAILABILITY_TOPIC]

    def test_delivering_stream_stays_available_during_grace(self):
        change = 1000.0
        self.reader.last_frame_time = change - 5  # still delivering when the rate changes
        self.set_fps_at(change)
        self.supervise_at(change + self.stale - 3)  # silent for more than stale_after, inside the grace
        self.assertEqual(self.availability_sent(), ["online"])

    def test_silence_without_change_is_offline(self):
        change = 1000.0
        self.reader.last_frame_time = change - 5
        self.supervise_at(change + self.stale - 3)  # same silence, no set_fps: no grace
        self.assertEqual(self.availability_sent(), ["offline"])

    def test_silent_stream_gets_no_grace(self):
        change = 1000.0
        self.reader.last_frame_time = change - self.stale - 5  # already silent for longer than stale_after
        self.supervise_at(change)
        self.set_fps_at(change)
        self.supervise_at(change + 1)
        self.assertEqual(self.availability_sent(), ["offline"])

    def test_grace_expires_without_frames(self):
        change = 1000.0
        self.reader.last_frame_time = change - 5
        self.set_fps_at(change)  # grace until change + stale_after
        self.supervise_at(change + self.stale - 3)
        self.supervise_at(change + self.stale + 1)
        self.assertEqual(self.availability_sent(), ["online", "offline"])


class FrameLog:
    """Frames delivered by readers. wait_for blocks on a one-shot event per marker: no fixed sleeps."""

    def __init__(self):
        self._lock = threading.Lock()
        self._markers = []   # marker of every frame, in arrival order
        self._seen = {}      # marker -> Event, set when the first frame with that marker arrives
        self.shapes = set()  # shapes of the delivered frames

    def put(self, _camera, frame):
        """The reader's on_frame callback; it runs on the reader thread."""
        marker_value = int(frame[0, 0, 0])
        with self._lock:
            self.shapes.add(frame.shape)
            self._markers.append(marker_value)
            self._event(marker_value).set()

    def wait_for(self, marker_value):
        with self._lock:
            event = self._event(marker_value)
        if not event.wait(TIMEOUT):
            raise AssertionError(f"no frame with marker {marker_value} within {TIMEOUT} s")

    def sequence(self):
        with self._lock:
            return list(self._markers)

    def _event(self, marker_value):
        """Caller holds the lock."""
        return self._seen.setdefault(marker_value, threading.Event())


class WarningWatch(logging.Handler):
    """Attached to the application logger: keeps the warnings and sets an event on the first one."""

    def __init__(self):
        super().__init__(level=logging.WARNING)
        self.messages = []
        self.warned = threading.Event()

    def emit(self, record):
        self.messages.append(record.getMessage())
        self.warned.set()


class CameraReaderTests(unittest.TestCase):
    """CameraReader threads whose ffmpeg is a child process that writes frames: no ffmpeg or camera needed."""

    def setUp(self):
        _, config = make_config(self)
        self.camera = config.cameras[0]  # garage_1: the file has no fps key, so its rate is 1
        self.url = app.build_rtsp_url(config.video_sources[0], self.camera)
        self.secrets = app.camera_secrets(config.video_sources[0], self.url)
        self.frames = FrameLog()
        self.rates = []            # fps given to _command: one entry per ffmpeg process requested
        self.children = []         # every child process a reader started
        self.after_popen = None    # optional hook, called with the child count after each Popen
        self.patch_attribute(app, "BACKOFF_MIN", 60.0)  # a reconnection would wait far longer than TIMEOUT

    def patch_attribute(self, target, name, *args, **kwargs):
        patcher = unittest.mock.patch.object(target, name, *args, **kwargs)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def patch_ffmpeg(self, make_argv: Callable[[float], list[str]]):
        """Replace ffmpeg by a child process built from make_argv(fps), recording the rates and the children."""
        real_popen = subprocess.Popen

        def command(fps):
            self.rates.append(fps)
            return make_argv(fps)

        def popen(*args, **kwargs):
            proc = real_popen(*args, **kwargs)
            self.children.append(proc)
            if self.after_popen is not None:
                self.after_popen(len(self.children))
            return proc

        self.patch_attribute(app.CameraReader, "_command", side_effect=command)
        self.patch_attribute(app.subprocess, "Popen", side_effect=popen)
        self.addCleanup(self.assert_children_exited)  # registered before the reader, so it runs after the reader stops

    def make_reader(self):
        reader = app.CameraReader(self.camera, self.url, self.secrets, "tcp", FRAME_SIZE, self.frames.put)
        self.addCleanup(self.stop_reader, reader)  # registered last, so it runs first
        return reader

    def stop_reader(self, reader):
        reader.stop()
        if reader.ident is not None:  # the thread was started
            reader.join(timeout=TIMEOUT)
            self.assertFalse(reader.is_alive(), "the reader thread did not stop")

    def assert_children_exited(self):
        """Every child has exited and its pipes are closed: no leaked process and no ResourceWarning."""
        for proc in self.children:
            self.assertIsNotNone(proc.poll(), "a child process outlived its reader")
            self.assertTrue(proc.stdout.closed, "stdout pipe left open")
            self.assertTrue(proc.stderr.closed, "stderr pipe left open")

    def test_command_puts_fps_first(self):
        reader = self.make_reader()
        for fps in (0.5, 2):
            with self.subTest(fps=fps):
                command = reader._command(fps)
                self.assertEqual(command[command.index("-i") + 1], self.url)
                video_filter = command[command.index("-vf") + 1]
                self.assertEqual(video_filter.split(",", 1)[0], f"fps={fps:g}")
                self.assertEqual(video_filter, app.scale_filter(FRAME_SIZE, fps))

    def test_command_decodes_on_one_thread_before_input(self):
        reader = self.make_reader()
        command = reader._command(1)
        i = command.index("-i")
        self.assertEqual(command[i - len(app.DECODE_OPTIONS):i], list(app.DECODE_OPTIONS))

    def test_frames_are_height_by_width(self):
        self.patch_ffmpeg(frame_writer)
        reader = self.make_reader()
        reader.start()
        self.frames.wait_for(marker(1))
        self.assertEqual(self.frames.shapes, {(4, 6, 3)})

    def test_set_fps_on_running_reader_restarts_without_outage(self):
        self.patch_ffmpeg(frame_writer)
        reader = self.make_reader()
        with self.assertNoLogs("person_detector", level="WARNING"):
            reader.start()
            self.frames.wait_for(marker(1))
            reader.set_fps(2)
            self.frames.wait_for(marker(2))
        self.assertEqual(self.rates, [1, 2])
        self.assertEqual(len(self.children), 2)
        self.assertIsNotNone(self.children[0].poll())  # the old process was killed
        frames = self.frames.sequence()
        self.assertNotIn(marker(1), frames[frames.index(marker(2)):])  # no old frame once the new one streams

    def test_set_fps_before_start_uses_new_rate(self):
        self.patch_ffmpeg(frame_writer)
        reader = self.make_reader()
        reader.set_fps(2)
        with self.assertLogs("person_detector", level="INFO") as logs:
            reader.start()
            self.frames.wait_for(marker(2))
        self.assertEqual(self.rates, [2])
        self.assertNotIn(marker(1), self.frames.sequence())
        self.assertTrue(any("started at 2 fps" in line for line in logs.output), logs.output)

    def test_set_fps_while_popen_runs_replaces_the_new_process(self):
        self.patch_ffmpeg(frame_writer)
        reader = self.make_reader()
        # Runs inside Popen of the first process, before the reader has registered that process.
        self.after_popen = lambda count: reader.set_fps(2) if count == 1 else None
        reader.start()
        self.frames.wait_for(marker(2))
        self.assertEqual(self.rates, [1, 2])
        self.assertEqual(len(self.children), 2)
        self.assertIsNotNone(self.children[0].poll())  # the first process was killed, not left running
        frames = self.frames.sequence()
        self.assertNotIn(marker(1), frames[frames.index(marker(2)):])

    def test_exit_without_set_fps_is_still_stream_lost(self):
        self.patch_ffmpeg(lambda fps: [sys.executable, "-c", "pass"])  # ffmpeg exits at once
        reader = self.make_reader()
        watch = WarningWatch()
        logger = logging.getLogger("person_detector")
        logger.addHandler(watch)
        self.addCleanup(logger.removeHandler, watch)
        reader.start()
        if not watch.warned.wait(TIMEOUT):
            raise AssertionError("no warning after the ffmpeg exit")
        self.assertIn("stream lost", watch.messages[0])
        self.assertEqual(self.rates, [1])  # no restart without set_fps: the reader waits out the backoff

    def test_set_fps_keeps_outage_state(self):
        # A planned restart is not an outage: the outage start and the backoff are left as they were.
        reader = self.make_reader()
        reader._outage_since = 100.0
        reader._backoff = 8.0
        reader.set_fps(2)
        self.assertEqual(reader._outage_since, 100.0)
        self.assertEqual(reader._backoff, 8.0)


DOORBELL = (
    "  - id: doorbell\n"
    '    host: "127.0.0.1:8654"\n'
    "    username: allo\n"
    '    password: "bell-P4ss"\n'
    '    rtsp_url: "rtsp://{username}:{password}@{host}/sd"\n'
    "    rtsp_transport: udp\n"
)
TWO_SOURCES = SOURCES + DOORBELL + (
    "cameras:\n"
    "  - id: garage_1\n"
    "    name: Garage 1\n"
    "    channel: 7\n"
    "  - id: front_door\n"
    "    name: Front door\n"
    "    source: doorbell\n"
)
ENCODED_PASSWORD = (
    "video_sources:\n"
    "  - id: dvr\n"
    "    host: 192.0.2.10\n"
    "    username: admin\n"
    '    password: "p%40ss%3Aword"\n'
    "cameras:\n"
    "  - id: garage_1\n"
    "    channel: 7\n"
)


class InputSizeTests(unittest.TestCase):
    """detector.input_size: one integer for a square model input, or [width, height]."""

    def load(self, value):
        _, config = make_config(self, f"detector:\n  input_size: {value}\n" + CONFIG_TEXT)
        return config.detector.input_size

    def test_default_is_a_320_square(self):
        _, config = make_config(self)
        self.assertEqual(config.detector.input_size, (320, 320))

    def test_integer_is_a_square(self):
        self.assertEqual(self.load("256"), (256, 256))

    def test_list_is_width_and_height(self):
        self.assertEqual(self.load("[320, 224]"), (320, 224))

    def test_invalid_values_rejected(self):
        for value in ("300", "0", "-32", "true", "320.0", "[]", "[320]", "[320, 224, 3]", '[320, "224"]',
                      "[320, 200]", "[320, true]", "{width: 320}", '"320x224"'):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, r"detector\.input_size"):
                self.load(value)

    def test_scale_filter_square_and_rectangular(self):
        self.assertEqual(app.scale_filter((320, 320), 1),
                         "fps=1,scale=320:320:force_original_aspect_ratio=decrease,"
                         "pad=320:320:(ow-iw)/2:(oh-ih)/2:color=0x727272")
        self.assertEqual(app.scale_filter((320, 224), None),
                         "scale=320:224:force_original_aspect_ratio=decrease,"
                         "pad=320:224:(ow-iw)/2:(oh-ih)/2:color=0x727272")


class ShippedModelTests(unittest.TestCase):
    """The model files in models/ are intact: a line ending conversion or a partial checkout would break them."""

    def test_checksums_match_the_readme(self):
        text = read_text(os.path.join(REPO_ROOT, "models", "README.md"))
        listed = re.findall(r"^([0-9a-f]{64})  (\S+)\r?$", text, re.MULTILINE)
        self.assertEqual(len(listed), 4)
        for checksum, name in listed:
            with self.subTest(name=name), open(os.path.join(REPO_ROOT, "models", name), "rb") as handle:
                self.assertEqual(hashlib.sha256(handle.read()).hexdigest(), checksum)


class VideoSourceTests(unittest.TestCase):
    """video_sources: the default and explicit sources, the URL templates, and the redaction of the URLs."""

    def test_default_source_is_the_first(self):
        _, config = make_config(self, TWO_SOURCES)
        garage = config.cameras[0]
        self.assertEqual(garage.source, "dvr")
        self.assertEqual(garage.channel, 7)
        self.assertEqual(app.build_rtsp_url(config.video_sources[0], garage),
                         "rtsp://admin:pw-S3cret-xyz@192.0.2.10/cam/realmonitor?channel=7&subtype=1")

    def test_explicit_source_without_channel(self):
        _, config = make_config(self, TWO_SOURCES)
        front = config.cameras[1]
        self.assertEqual(front.source, "doorbell")
        self.assertIsNone(front.channel)
        self.assertEqual(app.build_rtsp_url(config.video_sources[1], front),
                         "rtsp://allo:bell-P4ss@127.0.0.1:8654/sd")

    def test_source_can_come_from_defaults(self):
        text = SOURCES + DOORBELL + "defaults:\n  source: doorbell\ncameras:\n  - id: front_door\n    name: Front door\n"
        _, config = make_config(self, text)
        self.assertEqual(config.cameras[0].source, "doorbell")
        self.assertIsNone(config.cameras[0].channel)

    def test_each_reader_gets_its_source_url_and_transport(self):
        with unittest.mock.patch.object(app, "CameraReader") as reader:
            make_monitor(self, TWO_SOURCES)
        calls = [args for args, _ in reader.call_args_list]
        self.assertEqual([args[1] for args in calls], [
            "rtsp://admin:pw-S3cret-xyz@192.0.2.10/cam/realmonitor?channel=7&subtype=1",
            "rtsp://allo:bell-P4ss@127.0.0.1:8654/sd"])
        self.assertEqual([args[3] for args in calls], ["tcp", "udp"])

    def test_channel_required_when_template_uses_it(self):
        with self.assertRaisesRegex(ValueError, r"cameras\[0\]\.channel"):
            make_config(self, SOURCES + "cameras:\n  - id: garage_1\n    name: Garage 1\n")

    def test_unknown_source_rejected(self):
        with self.assertRaisesRegex(ValueError, r"cameras\[0\]\.source"):
            make_config(self, SOURCES + "cameras:\n  - id: garage_1\n    source: nope\n    channel: 7\n")

    def test_duplicate_source_id_rejected(self):
        text = (SOURCES + "  - id: dvr\n    host: 192.0.2.11\n    username: admin\n    password: other\n"
                "cameras:\n  - id: garage_1\n    channel: 7\n")
        with self.assertRaisesRegex(ValueError, "duplicate video source id"):
            make_config(self, text)

    def test_missing_video_sources_rejected(self):
        with self.assertRaisesRegex(ValueError, "video_sources"):
            make_config(self, "cameras:\n  - id: garage_1\n    channel: 7\n")

    def test_invalid_transport_rejected(self):
        text = SOURCES + "    rtsp_transport: http\n" + "cameras:\n  - id: garage_1\n    channel: 7\n"
        with self.assertRaisesRegex(ValueError, "rtsp_transport"):
            make_config(self, text)

    def test_old_dvr_key_rejected_without_secrets(self):
        text = ('dvr:\n  host: 192.0.2.10\n  username: admin\n  password: "pw-S3cret-xyz"\n'
                "cameras:\n  - id: garage_1\n    channel: 7\n")
        with self.assertRaises(ValueError) as ctx:
            make_config(self, text)
        error = str(ctx.exception)
        self.assertIn("video_sources", error)
        self.assertNotIn("pw-S3cret-xyz", error)
        self.assertNotIn("192.0.2.10", error)

    def test_unknown_placeholder_rejected_without_secrets(self):
        text = SOURCES + ('    rtsp_url: "rtsp://{username}:{password}@{host}/{token}"\n'
                          "cameras:\n  - id: garage_1\n    channel: 7\n")
        with self.assertRaises(ValueError) as ctx:
            make_config(self, text)
        self.assertIn("unknown placeholder", str(ctx.exception))
        self.assertNotIn("pw-S3cret-xyz", str(ctx.exception))

    def test_broken_template_rejected_without_secrets(self):
        text = SOURCES + ('    rtsp_url: "rtsp://{username}:{password}@{host}/sd}"\n'
                          "cameras:\n  - id: garage_1\n    channel: 7\n")
        with self.assertRaises(ValueError) as ctx:
            make_config(self, text)
        self.assertIn("not a valid template", str(ctx.exception))
        self.assertNotIn("pw-S3cret-xyz", str(ctx.exception))

    def test_secrets_redact_url_and_password(self):
        _, config = make_config(self, TWO_SOURCES)
        source = config.video_sources[0]
        url = app.build_rtsp_url(source, config.cameras[0])
        redacted = app.redact(f"ffmpeg failed for {url}, password pw-S3cret-xyz", app.camera_secrets(source, url))
        self.assertEqual(redacted, "ffmpeg failed for ***, password ***")

    def test_secrets_redact_percent_encoded_password(self):
        _, config = make_config(self, ENCODED_PASSWORD)
        source = config.video_sources[0]
        url = app.build_rtsp_url(source, config.cameras[0])
        self.assertIn("p%40ss%3Aword", url)  # as written in the URL
        logged = f"ffmpeg failed for {url}; password p@ss:word"
        redacted = app.redact(logged, app.camera_secrets(source, url))
        self.assertNotIn("p%40ss", redacted)
        self.assertNotIn("p@ss:word", redacted)
        self.assertNotIn("192.0.2.10", redacted)

    def test_reader_secrets_hold_the_url_password_as_written_and_decoded(self):
        with unittest.mock.patch.object(app, "CameraReader") as reader:
            make_monitor(self, ENCODED_PASSWORD)
        secrets = reader.call_args[0][2]
        self.assertIn("p%40ss%3Aword", secrets)  # as written
        self.assertIn("p@ss:word", secrets)  # percent-decoded

    def test_check_config_lists_sources_and_cameras_without_secrets(self):
        path, _ = make_config(self, TWO_SOURCES)
        with unittest.mock.patch("sys.stdout", new_callable=io.StringIO) as out:
            status = app.main(["--config", path, "--check-config"])
        output = out.getvalue()
        self.assertEqual(status, 0)
        self.assertIn("video source dvr: transport=tcp", output)
        self.assertIn("video source doorbell: transport=udp", output)
        self.assertIn("garage_1: name='Garage 1' source=dvr channel=7", output)
        self.assertIn("front_door: name='Front door' source=doorbell channel=-", output)
        self.assertIn("input=320x320", output)
        for secret in ("192.0.2.10", "127.0.0.1", "pw-S3cret-xyz", "bell-P4ss"):
            self.assertNotIn(secret, output)

    def test_attributes_name_source_and_null_channel(self):
        _, config = make_config(self, TWO_SOURCES)
        publisher = app.MqttPublisher(config.mqtt, on_ready=lambda: None)
        publisher.publish = unittest.mock.Mock()
        app.CameraState(config.cameras[1], publisher).publish_snapshot()
        attributes = last_payload(publisher.publish, "person_detector/front_door/attributes")
        self.assertEqual(attributes["source"], "doorbell")
        self.assertIn("channel", attributes)
        self.assertIsNone(attributes["channel"])

    def test_detection_failure_names_source_not_url(self):
        _, monitor = make_monitor(self, TWO_SOURCES)
        camera = monitor.cameras[1]
        monitor._analyse = unittest.mock.Mock(side_effect=RuntimeError("boom"))

        def one_pass(**_kwargs):  # one frame, then the detection loop ends
            monitor.stop_event.set()
            return [(camera, object())]

        monitor.frames.take_pass = one_pass
        with self.assertLogs("person_detector", level="ERROR") as logs:
            monitor._detection_loop()
        self.assertIn("camera front_door (source doorbell): detection failed", logs.output[0])


if __name__ == "__main__":
    unittest.main()
