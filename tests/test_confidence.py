"""Unit tests for the MQTT-adjustable detection confidence in person_detector.py."""

import os
import re
import shutil
import stat
import sys
import tempfile
import types
import unittest
import unittest.mock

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
COMMENT = "# per-camera sensitivity (0 to 1), overrides defaults"

DVR = (
    "dvr:\n"
    "  host: 192.0.2.10\n"
    "  username: admin\n"
    '  password: "pw-S3cret-xyz"\n'
)
CONFIG_TEXT = DVR + (
    "cameras:\n"
    "  - id: garage_1\n"
    "    name: Garage 1\n"
    "    channel: 7\n"
    "    confidence: 0.5\n"
    "  - id: pool\n"
    "    name: Pool\n"
    "    channel: 6\n"
)
DEFAULTS_TEXT = DVR + (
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


def read_text(path):
    with open(path, encoding="utf-8", newline="") as handle:
        return handle.read()


def write_text(path, text):
    with open(path, "w", encoding="utf-8", newline="") as handle:
        handle.write(text)


def make_config(test, text=CONFIG_TEXT):
    """Write text (CONFIG_TEXT by default) to a temporary file and load it; returns (path, AppConfig)."""
    directory = tempfile.mkdtemp()
    test.addCleanup(shutil.rmtree, directory, ignore_errors=True)
    path = os.path.join(directory, "config.yaml")
    write_text(path, text)
    return path, app.load_config(path)


def make_monitor(test, text=CONFIG_TEXT):
    """Return (path, Monitor) for a configuration text; the detector is a stub and MQTT publishing is mocked."""
    path, config = make_config(test, text)
    with unittest.mock.patch.object(app, "PersonDetector"):
        monitor = app.Monitor(config, path)
    monitor.mqtt.publish = unittest.mock.Mock()
    return path, monitor


def message(topic, payload, retain=False):
    return types.SimpleNamespace(topic=topic, payload=payload, retain=retain)


def published(mock):
    """(topic, payload, retain) of every call made to a publish mock."""
    calls = []
    for args, kwargs in mock.call_args_list:
        retain = kwargs.get("retain", args[2] if len(args) > 2 else False)
        calls.append((args[0], args[1], retain))
    return calls


def camera_block(lines, camera_id):
    """Line range [start, end) of one camera entry, from its id line to the next entry."""
    ids = [i for i, line in enumerate(lines) if ID_RE.match(line)]
    start = next(i for i in ids if ID_RE.match(lines[i]).group(1) == camera_id)
    following = [i for i in ids if i > start]
    return start, (following[0] if following else len(lines))


class ConstantsTests(unittest.TestCase):
    def test_values(self):
        self.assertEqual(app.VERSION, "1.1.0")
        self.assertEqual(app.CONFIDENCE_MIN, 0.01)
        self.assertEqual(app.CONFIDENCE_MAX, 0.99)


class ParseConfidenceTests(unittest.TestCase):
    def test_valid(self):
        cases = {"0.01": 0.01, "0.57": 0.57, "0.99": 0.99, " 0.5 ": 0.5, "0.576": 0.58}
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertAlmostEqual(app.parse_confidence(text), expected)

    def test_invalid(self):
        for text in ("", "abc", "nan", "inf", "0", "0.009", "0.995", "1", "-0.5"):
            with self.subTest(text=text):
                self.assertIsNone(app.parse_confidence(text))


class ReplaceConfidenceTests(unittest.TestCase):
    def test_example_each_camera(self):
        text = read_text(EXAMPLE)
        old_lines = text.splitlines(keepends=True)
        for camera_id in ("garage_1", "pool_gourmet", "garage_2"):
            with self.subTest(camera=camera_id):
                new_lines = app.replace_confidence(text, camera_id, 0.35).splitlines(keepends=True)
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

    def test_missing_key(self):
        text = DVR + "cameras:\n  - id: garage_1\n    name: Garage 1\n    channel: 7\n"
        new = app.replace_confidence(text, "garage_1", 0.4)
        self.assertEqual(new, DVR + "cameras:\n  - id: garage_1\n    confidence: 0.4\n"
                                    "    name: Garage 1\n    channel: 7\n")
        self.assertEqual(new.replace("    confidence: 0.4\n", "", 1), text)

    def test_flow_style(self):
        text = DVR + "cameras:\n  - {id: garage_1, channel: 7}\n"
        new = app.replace_confidence(text, "garage_1", 0.4)
        self.assertEqual(new, DVR + "cameras:\n  - {id: garage_1, confidence: 0.4, channel: 7}\n")

    def test_flow_existing(self):
        text = DVR + "cameras:\n  - {id: garage_1, channel: 7, confidence: 0.5}\n"
        new = app.replace_confidence(text, "garage_1", 0.4)
        self.assertEqual(new, DVR + "cameras:\n  - {id: garage_1, channel: 7, confidence: 0.4}\n")

    def test_empty_value(self):
        text = DVR + "cameras:\n  - id: garage_1\n    channel: 7\n    confidence:\n"
        new = app.replace_confidence(text, "garage_1", 0.4)
        self.assertEqual(new, DVR + "cameras:\n  - id: garage_1\n    channel: 7\n    confidence: 0.4\n")

    def test_crlf(self):
        text = CONFIG_TEXT.replace("\n", "\r\n")
        garage = app.replace_confidence(text, "garage_1", 0.3)
        self.assertEqual(garage, CONFIG_TEXT.replace("confidence: 0.5", "confidence: 0.3").replace("\n", "\r\n"))
        pool = app.replace_confidence(text, "pool", 0.3)
        self.assertEqual(pool, CONFIG_TEXT.replace("  - id: pool\n", "  - id: pool\n    confidence: 0.3\n")
                         .replace("\n", "\r\n"))

    def test_merge_key(self):
        text = DVR + ("defaults: &defaults\n  fps: 1\n  confidence: 0.5\n"
                      "cameras:\n  - <<: *defaults\n    id: garage_1\n    channel: 7\n")
        new = app.replace_confidence(text, "garage_1", 0.3)
        self.assertEqual(new, text.replace("    id: garage_1\n", "    id: garage_1\n    confidence: 0.3\n"))
        data = yaml.safe_load(new)
        self.assertEqual(data["cameras"][0]["confidence"], 0.3)
        self.assertEqual(data["defaults"], {"fps": 1, "confidence": 0.5})

    def test_anchored_alias(self):
        text = DVR + ("cameras:\n  - id: garage_1\n    channel: 7\n    confidence: &conf 0.5\n"
                      "  - id: pool\n    channel: 6\n    confidence: *conf\n")
        with self.assertRaises(ValueError):
            app.replace_confidence(text, "garage_1", 0.3)

    def test_unknown_camera(self):
        with self.assertRaises(ValueError):
            app.replace_confidence(CONFIG_TEXT, "nope", 0.3)

    def test_invalid_yaml(self):
        # The unterminated quote sits on the password line: the message must not echo it.
        text = 'dvr:\n  password: "pw-S3cret-xyz\ncameras: [\n'
        with self.assertRaises(ValueError) as ctx:
            app.replace_confidence(text, "garage_1", 0.3)
        self.assertNotIn("pw-S3cret-xyz", str(ctx.exception))

    def test_no_trailing_newline(self):
        text = DVR + "cameras:\n  - id: garage_1"
        new = app.replace_confidence(text, "garage_1", 0.4)
        self.assertEqual(new, DVR + "cameras:\n  - id: garage_1\n    confidence: 0.4")

    def test_indented_keys(self):
        text = DVR + "cameras:\n  -   id: garage_1\n      channel: 7\n"
        new = app.replace_confidence(text, "garage_1", 0.4)
        self.assertEqual(new, DVR + "cameras:\n  -   id: garage_1\n      confidence: 0.4\n      channel: 7\n")


class SaveConfidenceTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.path = os.path.join(self.dir, "config.yaml")
        write_text(self.path, CONFIG_TEXT)

    def test_update_keeps_mode(self):
        os.chmod(self.path, 0o640)
        app.save_confidence(self.path, "garage_1", 0.3)
        self.assertEqual(read_text(self.path), CONFIG_TEXT.replace("confidence: 0.5", "confidence: 0.3"))
        self.assertEqual(stat.S_IMODE(os.stat(self.path).st_mode), 0o640)
        self.assertEqual(os.listdir(self.dir), ["config.yaml"])

    def test_symlink(self):
        target = os.path.join(self.dir, "real.yaml")
        os.rename(self.path, target)
        os.symlink(target, self.path)
        app.save_confidence(self.path, "garage_1", 0.3)
        self.assertTrue(os.path.islink(self.path))
        self.assertEqual(os.readlink(self.path), target)
        self.assertEqual(read_text(target), CONFIG_TEXT.replace("confidence: 0.5", "confidence: 0.3"))
        self.assertEqual(sorted(os.listdir(self.dir)), ["config.yaml", "real.yaml"])

    def test_unknown_camera(self):
        with self.assertRaises(ValueError):
            app.save_confidence(self.path, "nope", 0.3)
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
                app.save_confidence(path, "garage_1", 0.3)
        finally:
            os.chmod(sub, 0o700)
        self.assertEqual(read_text(path), CONFIG_TEXT)

    def test_crlf_kept(self):
        write_text(self.path, CONFIG_TEXT.replace("\n", "\r\n"))
        app.save_confidence(self.path, "garage_1", 0.3)
        self.assertEqual(read_text(self.path),
                         CONFIG_TEXT.replace("confidence: 0.5", "confidence: 0.3").replace("\n", "\r\n"))

    def test_merge_key_camera(self):
        text = DVR + ("templates:\n  camera: &cam\n    id: garage_1\n    name: Garage 1\n    channel: 7\n"
                      "    confidence: 0.5\n"
                      "cameras:\n  - <<: *cam\n  - id: pool\n    name: Pool\n    channel: 6\n")
        write_text(self.path, text)
        app.save_confidence(self.path, "garage_1", 0.3)
        data = yaml.safe_load(read_text(self.path))
        original = yaml.safe_load(text)
        self.assertEqual(data["cameras"][0]["id"], "garage_1")
        self.assertEqual(data["cameras"][0]["confidence"], 0.3)
        self.assertEqual(data["templates"], original["templates"])
        self.assertEqual(data["cameras"][1], original["cameras"][1])

    def test_numeric_looking_id(self):
        text = DVR + "cameras:\n  - id: 007\n    name: Seven\n    channel: 7\n    confidence: 0.5\n"
        write_text(self.path, text)
        app.save_confidence(self.path, "7", 0.3)
        self.assertEqual(read_text(self.path), text.replace("confidence: 0.5", "confidence: 0.3"))

    def test_fchown_permission_ignored(self):
        with unittest.mock.patch.object(app.os, "fchown", side_effect=PermissionError("not a member")):
            app.save_confidence(self.path, "garage_1", 0.3)
        self.assertEqual(read_text(self.path), CONFIG_TEXT.replace("confidence: 0.5", "confidence: 0.3"))

    def test_fchown_keeps_group(self):
        gid = os.stat(self.path).st_gid
        with unittest.mock.patch.object(app.os, "fchown") as fchown:
            app.save_confidence(self.path, "garage_1", 0.3)
        fchown.assert_called_once_with(unittest.mock.ANY, -1, gid)

    def test_directory_flush_failure_ignored(self):
        with unittest.mock.patch.object(app.os, "fsync", side_effect=[None, OSError("directory flush")]) as fsync:
            app.save_confidence(self.path, "garage_1", 0.3)
        self.assertEqual(fsync.call_count, 2)
        self.assertEqual(read_text(self.path), CONFIG_TEXT.replace("confidence: 0.5", "confidence: 0.3"))

    def test_replace_failure_keeps_file(self):
        with unittest.mock.patch.object(app.os, "replace", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                app.save_confidence(self.path, "garage_1", 0.3)
        self.assertEqual(os.listdir(self.dir), ["config.yaml"])
        self.assertEqual(read_text(self.path), CONFIG_TEXT)

    def test_fsync_failure_keeps_file(self):
        with unittest.mock.patch.object(app.os, "fsync", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                app.save_confidence(self.path, "garage_1", 0.3)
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
        self.assertEqual(len(messages), 4)
        topic, payload = messages[3]
        self.assertEqual(topic, "homeassistant/number/person_detector_garage_1/confidence/config")
        self.assertEqual(payload["name"], "Confidence")
        self.assertEqual(payload["state_topic"], STATE_TOPIC)
        self.assertEqual(payload["command_topic"], COMMAND_TOPIC)
        self.assertEqual((payload["min"], payload["max"], payload["step"]), (0.01, 0.99, 0.01))
        self.assertIs(payload["retain"], False)
        self.assertEqual(payload["availability"], [{"topic": "person_detector/status"}])


class CameraStateTests(unittest.TestCase):
    def setUp(self):
        _, config = make_config(self)
        self.publisher = app.MqttPublisher(config.mqtt, on_ready=lambda: None)
        self.publisher.publish = unittest.mock.Mock()
        self.state = app.CameraState(config.cameras[0], self.publisher)

    def test_starts_at_camera_value(self):
        self.assertEqual(self.state.confidence, 0.5)

    def test_set_publishes(self):
        self.state.set_confidence(0.57)
        self.assertEqual(self.state.confidence, 0.57)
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
                self.assertEqual(state.confidence, value)
                self.assertIn((STATE_TOPIC, shown, True), published(publisher.publish))


class MonitorTests(unittest.TestCase):
    def setUp(self):
        self.path, self.config = make_config(self)
        with unittest.mock.patch.object(app, "PersonDetector"):
            self.monitor = app.Monitor(self.config, self.path)
        self.monitor.mqtt.publish = unittest.mock.Mock()
        self.state = self.monitor.states["garage_1"]
        self.camera = self.monitor.cameras[0]

    def test_valid_saved_and_published(self):
        self.monitor._set_confidence(COMMAND_TOPIC, "0.6")
        self.assertEqual(self.state.confidence, 0.6)
        self.assertEqual(app.load_config(self.path).cameras[0].confidence, 0.6)
        self.assertIn((STATE_TOPIC, "0.6", True), published(self.monitor.mqtt.publish))

    def test_invalid_republishes(self):
        before = read_text(self.path)
        for payload in ("abc", "0.995", "1", "nan"):
            self.monitor.mqtt.publish.reset_mock()
            with self.subTest(payload=payload), unittest.mock.patch.object(app, "save_confidence") as save:
                self.monitor._set_confidence(COMMAND_TOPIC, payload)
                save.assert_not_called()
                self.assertEqual(self.state.confidence, 0.5)
                self.assertIn((STATE_TOPIC, "0.5", True), published(self.monitor.mqtt.publish))
        self.assertEqual(read_text(self.path), before)

    def test_same_value_not_written(self):
        before = read_text(self.path)
        with unittest.mock.patch.object(app, "save_confidence") as save:
            self.monitor._set_confidence(COMMAND_TOPIC, "0.5")
        save.assert_not_called()
        self.assertEqual(self.state.confidence, 0.5)
        self.assertIn((STATE_TOPIC, "0.5", True), published(self.monitor.mqtt.publish))
        self.assertEqual(read_text(self.path), before)

    def test_save_failure_keeps_value(self):
        with unittest.mock.patch.object(app, "save_confidence", side_effect=OSError("disk full")):
            self.monitor._set_confidence(COMMAND_TOPIC, "0.6")
        self.assertEqual(self.state.confidence, 0.5)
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
        self.monitor._set_confidence(COMMAND_TOPIC, "0.6")
        self.monitor.detector.detect.return_value = []
        self.monitor._analyse(self.camera, object())
        self.assertEqual(self.monitor.detector.detect.call_args[0][1], 0.6)

    def test_command_message_wired(self):
        self.monitor.mqtt._handle_message(None, None, message(COMMAND_TOPIC, b"0.6"))
        self.assertEqual(self.state.confidence, 0.6)
        self.assertEqual(app.load_config(self.path).cameras[0].confidence, 0.6)

    def test_publish_all(self):
        self.monitor._publish_all()
        calls = published(self.monitor.mqtt.publish)
        self.assertIn((STATE_TOPIC, "0.5", True), calls)
        self.assertIn(NUMBER_TOPIC, [topic for topic, _, _ in calls])

    def test_removed_camera_not_saved(self):
        write_text(self.path, DVR + "cameras:\n  - id: pool\n    name: Pool\n    channel: 6\n")
        before = read_text(self.path)
        with self.assertLogs("person_detector", level="WARNING"):
            self.monitor._set_confidence(COMMAND_TOPIC, "0.6")
        self.assertEqual(self.state.confidence, 0.5)
        self.assertEqual(read_text(self.path), before)
        calls = published(self.monitor.mqtt.publish)
        self.assertIn((STATE_TOPIC, "0.5", True), calls)
        self.assertNotIn((STATE_TOPIC, "0.6", True), calls)

    def test_invalid_logs_warning(self):
        with self.assertLogs("person_detector", level="WARNING") as logs:
            self.monitor._set_confidence(COMMAND_TOPIC, "abc")
        self.assertEqual(logs.records[0].levelname, "WARNING")
        self.assertIn("garage_1", logs.output[0])

    def test_accepted_logs_info(self):
        with self.assertLogs("person_detector", level="INFO") as logs:
            self.monitor._set_confidence(COMMAND_TOPIC, "0.6")
        self.assertEqual(logs.records[0].levelname, "INFO")
        for part in ("garage_1", "0.5", "0.6"):
            self.assertIn(part, logs.output[0])

    def test_save_failure_logs_error(self):
        with unittest.mock.patch.object(app, "save_confidence", side_effect=OSError("disk full")):
            with self.assertLogs("person_detector", level="ERROR") as logs:
                self.monitor._set_confidence(COMMAND_TOPIC, "0.6")
        self.assertEqual(logs.records[0].levelname, "ERROR")
        self.assertIn("garage_1", logs.output[0])


class DefaultsTests(unittest.TestCase):
    def setUp(self):
        _, self.monitor = make_monitor(self, DEFAULTS_TEXT)

    def test_states_start_at_file_values(self):
        self.assertEqual(self.monitor.states["garage_1"].confidence, 0.6)
        self.assertEqual(self.monitor.states["pool"].confidence, 0.3)

    def test_analyse_passes_each_value(self):
        self.monitor.detector.detect.return_value = []
        for camera_id, expected in (("garage_1", 0.6), ("pool", 0.3)):
            with self.subTest(camera=camera_id):
                self.monitor._analyse(self.monitor.states[camera_id].camera, object())
                self.assertEqual(self.monitor.detector.detect.call_args[0][1], expected)


class DisabledCameraTests(unittest.TestCase):
    def setUp(self):
        _, self.monitor = make_monitor(self, CONFIG_TEXT + "    enabled: false\n")

    def test_publish_all_clears_number_entity(self):
        self.monitor._publish_all()
        self.assertIn(("homeassistant/number/person_detector_pool/confidence/config", "", True),
                      published(self.monitor.mqtt.publish))


if __name__ == "__main__":
    unittest.main()
