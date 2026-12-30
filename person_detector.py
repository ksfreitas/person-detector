#!/usr/bin/env python3
"""Person detector for RTSP cameras, reporting to Home Assistant over MQTT.

Every enabled camera is decoded by an ffmpeg subprocess (RTSP, letterboxed to
the model input size). A single detection worker analyses the latest frame of
each camera with a YOLO model exported to NCNN and publishes the results to
Mosquitto: retained availability, occupancy, count and attributes topics, plus
a non-retained event for every detected / cleared transition. Home Assistant
discovery is published on every connection, so the entities appear automatically.

The confidence and the frame rate (fps) of each camera can be changed from Home
Assistant; the new value is saved in the configuration file and then applied.

Modes: run as a service (default), --check-config, and --test-image PATH.
"""

import argparse
import contextlib
import json
import logging
import logging.handlers
import os
import re
import signal
import stat
import string
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
from collections import deque
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime
from typing import IO, Any

import ncnn
import numpy as np
import paho.mqtt.client as mqtt
import yaml

VERSION = "2.1.0"
DEFAULT_CONFIG = "/etc/person-detector/config.yaml"
DEFAULT_RTSP_URL = "rtsp://{username}:{password}@{host}/cam/realmonitor?channel={channel}&subtype={subtype}"
URL_PLACEHOLDERS = ("username", "password", "host", "channel", "subtype")  # replaced in rtsp_url templates
UNIT_INTERVAL = "between 0 and 1 (exclusive)"
INPUT_STRIDE = 32           # every side of the model input is a multiple of the largest YOLO stride
MQTT_PREFIX = "mqtt."         # section prefixes used in configuration error messages
DETECTOR_PREFIX = "detector."
LOGGING_PREFIX = "logging."
ID_RE = re.compile(r"[a-z0-9_]+")  # camera and video source ids
LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR")
PERSON_ROW = 4              # row of COCO class 0 ("person") in the (84, N) output
OUTPUT_ROWS = 84            # 4 box values followed by 80 class scores
LETTERBOX_COLOR = "0x727272"
FFMPEG_TIMEOUT_US = "10000000"
# One decoding thread returns each frame as soon as it arrives: several threads hold back one frame per thread,
# which on a camera sending one frame every few seconds delays the first picture past stale_after.
# Skipping the H.264 loop filter saves about 20% of decoding CPU with no visible effect at detection size.
DECODE_OPTIONS = ("-threads", "1", "-skip_loop_filter", "all")  # decoder options, placed before "-i"
BACKOFF_MIN = 2.0           # first reconnection delay, seconds
BACKOFF_MAX = 60.0
OUTAGE_REMINDER_S = 600.0   # spacing of "still unavailable" warnings during an outage
DEVICE_RE = re.compile(r"cpu|auto|vulkan(:\d+)?")
SOFTWARE_GPU_MARKERS = ("llvmpipe", "lavapipe", "softpipe", "swiftshader")  # CPU-emulated Vulkan devices

logger = logging.getLogger("person_detector")
_REQUIRED: Any = object()   # sentinel: the setting has no default


@dataclass(frozen=True)
class VideoSource:
    """An RTSP server that cameras read from: a DVR, or a camera or server with its own URL template."""
    id: str
    host: str
    username: str
    password: str
    rtsp_url: str          # template; {username}, {password}, {host}, {channel} and {subtype} are replaced
    rtsp_transport: str    # "tcp" or "udp"
    subtype: int

    def uses(self, placeholder: str) -> bool:
        """True when the URL template has the placeholder, for example "channel"."""
        return placeholder in template_fields(self.rtsp_url)


@dataclass(frozen=True)
class MqttConfig:
    host: str
    port: int
    username: str | None
    password: str | None
    client_id: str
    base_topic: str
    discovery_prefix: str
    ha_status_topic: str

    def topic(self, *parts: str) -> str:
        """Topic below the base topic, e.g. topic("garage_1", "person")."""
        return "/".join((self.base_topic, *parts))


@dataclass(frozen=True)
class DetectorConfig:
    model_param: str
    model_bin: str
    input_size: tuple[int, int]  # (width, height)
    threads: int
    device: str
    confidence: float
    nms_iou: float


@dataclass(frozen=True)
class LoggingConfig:
    file: str
    level: str
    stats_interval: float


@dataclass(frozen=True)
class CameraConfig:
    id: str
    name: str
    source: str              # id of the video source the camera reads
    channel: int | None      # value of {channel} in that source's URL; None when the URL has no {channel}
    enabled: bool
    fps: float
    confidence: float
    detect_frames: int
    clear_after: float
    stale_after: float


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


@dataclass(frozen=True)
class AppConfig:
    video_sources: list[VideoSource]
    mqtt: MqttConfig
    detector: DetectorConfig
    logging: LoggingConfig
    cameras: list[CameraConfig]


# ----------------------------------------------------------------- configuration

def _lookup(section: dict[str, Any], prefix: str, key: str, default: Any = _REQUIRED) -> Any:
    """Return section[key]; a missing or null value falls back to the default."""
    value = section.get(key)
    if value is not None:
        return value
    if default is _REQUIRED:
        raise ValueError(f"missing required setting '{prefix}{key}'")
    return default


def _text(section: dict[str, Any], prefix: str, key: str, default: Any = _REQUIRED) -> str | None:
    value = _lookup(section, prefix, key, default)
    return None if value is None else str(value)


def _integer(section: dict[str, Any], prefix: str, key: str,
             default: Any = _REQUIRED, minimum: int = 0) -> int:
    value = _lookup(section, prefix, key, default)
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise ValueError(f"'{prefix}{key}' must be an integer >= {minimum}")
    return value


def _number(section: dict[str, Any], prefix: str, key: str, default: Any,
            valid: Callable[[float], bool], rule: str) -> float:
    value = _lookup(section, prefix, key, default)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not valid(value):
        raise ValueError(f"'{prefix}{key}' must be {rule}")
    return float(value)


def _input_size(section: dict[str, Any], prefix: str, key: str, default: Any = _REQUIRED) -> tuple[int, int]:
    """Model input as (width, height), from one integer (a square) or a [width, height] list."""
    value = _lookup(section, prefix, key, default)
    sides = value if isinstance(value, list) else [value, value]
    if len(sides) != 2 or any(isinstance(side, bool) or not isinstance(side, int)
                              or side < INPUT_STRIDE or side % INPUT_STRIDE for side in sides):
        raise ValueError(f"'{prefix}{key}' must be a multiple of {INPUT_STRIDE}, "
                         f"or [width, height] with multiples of {INPUT_STRIDE}")
    return sides[0], sides[1]


def _section(raw: dict[str, Any], key: str) -> dict[str, Any]:
    value = raw.get(key) or {}
    if not isinstance(value, dict):
        raise ValueError(f"'{key}' must be a mapping")
    return value


def _camera(entry: Any, index: int, defaults: dict[str, Any], confidence: float,
            video_sources: list[VideoSource]) -> CameraConfig:
    """Merge the defaults into one camera entry (camera keys win) and validate it."""
    if not isinstance(entry, dict):
        raise ValueError(f"cameras[{index}] must be a mapping")
    prefix = f"cameras[{index}]."
    camera_id = _text(entry, prefix, "id")
    if not ID_RE.fullmatch(camera_id):
        raise ValueError(f"'{prefix}id' may only contain lowercase letters, digits and underscores")
    merged = {**defaults, **entry}
    enabled = merged.get("enabled", True)
    if not isinstance(enabled, bool):
        raise ValueError(f"'{prefix}enabled' must be true or false")
    sources = {source.id: source for source in video_sources}
    source_id = _text(merged, prefix, "source", video_sources[0].id)  # the first source unless one is set
    if source_id not in sources:
        raise ValueError(f"'{prefix}source' does not match the id of any entry in 'video_sources'")
    # The channel is read from the camera's own entry only: a channel in defaults is not used.
    channel = None
    if entry.get("channel") is not None or sources[source_id].uses("channel"):
        channel = _integer(entry, prefix, "channel", minimum=1)
    return CameraConfig(
        id=camera_id,
        name=_text(entry, prefix, "name", camera_id),
        source=source_id,
        channel=channel,
        enabled=enabled,
        fps=_number(merged, prefix, "fps", 1, lambda v: 0 < v <= 10, "greater than 0 and at most 10"),
        confidence=_number(merged, prefix, "confidence", confidence, lambda v: 0 < v < 1, UNIT_INTERVAL),
        detect_frames=_integer(merged, prefix, "detect_frames", 1, minimum=1),
        clear_after=_number(merged, prefix, "clear_after", 10, lambda v: v >= 0, "zero or positive"),
        stale_after=_number(merged, prefix, "stale_after", 15, lambda v: v > 0, "greater than 0"),
    )


def template_fields(template: str) -> set[str]:
    """Names of the {placeholders} of a URL template; ValueError if the template is broken."""
    return {field for _, field, _, _ in string.Formatter().parse(template) if field is not None}


def _video_source(entry: Any, index: int) -> VideoSource:
    """Validate one entry of video_sources. Error messages never echo URLs or passwords."""
    if not isinstance(entry, dict):
        raise ValueError(f"video_sources[{index}] must be a mapping")
    prefix = f"video_sources[{index}]."
    source_id = _text(entry, prefix, "id")
    if not ID_RE.fullmatch(source_id):
        raise ValueError(f"'{prefix}id' may only contain lowercase letters, digits and underscores")
    template = _text(entry, prefix, "rtsp_url", DEFAULT_RTSP_URL)
    try:
        fields = template_fields(template)
    except ValueError:
        raise ValueError(f"'{prefix}rtsp_url' is not a valid template") from None
    if not fields <= set(URL_PLACEHOLDERS):
        allowed = ", ".join(f"{{{name}}}" for name in URL_PLACEHOLDERS)
        raise ValueError(f"'{prefix}rtsp_url' has an unknown placeholder (allowed: {allowed})")
    try:
        template.format(username="", password="", host="", channel=1, subtype=0)  # rejects a bad format spec
    except (KeyError, IndexError, ValueError):
        raise ValueError(f"'{prefix}rtsp_url' is not a valid template") from None
    transport = _text(entry, prefix, "rtsp_transport", "tcp")
    if transport not in ("tcp", "udp"):
        raise ValueError(f"'{prefix}rtsp_transport' must be 'tcp' or 'udp'")
    return VideoSource(
        id=source_id,
        # Each of these is required only when the template uses it.
        host=_text(entry, prefix, "host", _REQUIRED if "host" in fields else ""),
        username=_text(entry, prefix, "username", _REQUIRED if "username" in fields else ""),
        password=_text(entry, prefix, "password", _REQUIRED if "password" in fields else ""),
        rtsp_url=template,
        rtsp_transport=transport,
        subtype=_integer(entry, prefix, "subtype", 1),
    )


def _video_sources(raw: dict[str, Any]) -> list[VideoSource]:
    entries = raw.get("video_sources")
    if not isinstance(entries, list) or not entries:
        raise ValueError("'video_sources' must be a non-empty list of mappings")
    sources = [_video_source(entry, i) for i, entry in enumerate(entries)]
    ids = [source.id for source in sources]
    duplicates = sorted({sid for sid in ids if ids.count(sid) > 1})
    if duplicates:
        raise ValueError(f"duplicate video source id(s): {', '.join(duplicates)}")
    return sources


def load_config(path: str) -> AppConfig:
    """Load and validate the YAML file. Errors never echo passwords or URLs."""
    with open(path, encoding="utf-8") as handle:
        raw = yaml.safe_load(handle)
    if not isinstance(raw, dict):
        raise ValueError("the configuration must be a YAML mapping")
    if "dvr" in raw:
        raise ValueError("the 'dvr' section was replaced by 'video_sources' (see README)")
    video_sources = _video_sources(raw)
    mqtt_raw, det_raw, log_raw = (_section(raw, key) for key in ("mqtt", "detector", "logging"))

    mqtt_cfg = MqttConfig(
        host=_text(mqtt_raw, MQTT_PREFIX, "host", "localhost"),
        port=_integer(mqtt_raw, MQTT_PREFIX, "port", 1883, minimum=1),
        username=_text(mqtt_raw, MQTT_PREFIX, "username", None),
        password=_text(mqtt_raw, MQTT_PREFIX, "password", None),
        client_id=_text(mqtt_raw, MQTT_PREFIX, "client_id", "person-detector"),
        base_topic=_text(mqtt_raw, MQTT_PREFIX, "base_topic", "person_detector").strip("/"),
        discovery_prefix=_text(mqtt_raw, MQTT_PREFIX, "discovery_prefix", "homeassistant").strip("/"),
        ha_status_topic=_text(mqtt_raw, MQTT_PREFIX, "ha_status_topic", "homeassistant/status"),
    )
    detector_cfg = DetectorConfig(
        model_param=_text(det_raw, DETECTOR_PREFIX, "model_param", "/opt/person-detector/model/model.ncnn.param"),
        model_bin=_text(det_raw, DETECTOR_PREFIX, "model_bin", "/opt/person-detector/model/model.ncnn.bin"),
        input_size=_input_size(det_raw, DETECTOR_PREFIX, "input_size", 320),
        threads=_integer(det_raw, DETECTOR_PREFIX, "threads", 2, minimum=1),
        device=(_text(det_raw, DETECTOR_PREFIX, "device", "cpu") or "").strip().lower(),
        confidence=_number(det_raw, DETECTOR_PREFIX, "confidence", 0.5, lambda v: 0 < v < 1, UNIT_INTERVAL),
        nms_iou=_number(det_raw, DETECTOR_PREFIX, "nms_iou", 0.45, lambda v: 0 < v < 1, UNIT_INTERVAL),
    )
    if not DEVICE_RE.fullmatch(detector_cfg.device):
        raise ValueError("'detector.device' must be cpu, auto, vulkan or vulkan:N")
    level = (_text(log_raw, LOGGING_PREFIX, "level", "INFO") or "").upper()
    if level not in LOG_LEVELS:
        raise ValueError("'logging.level' must be DEBUG, INFO, WARNING or ERROR")
    logging_cfg = LoggingConfig(
        file=_text(log_raw, LOGGING_PREFIX, "file", "/var/log/person-detector/person-detector.log"),
        level=level,
        stats_interval=_number(log_raw, LOGGING_PREFIX, "stats_interval", 3600, lambda v: v >= 0, "zero or positive"),
    )

    defaults = _section(raw, "defaults")
    raw_cameras = raw.get("cameras")
    if not isinstance(raw_cameras, list) or not raw_cameras:
        raise ValueError("at least one camera must be listed under 'cameras'")
    cameras = [_camera(entry, i, defaults, detector_cfg.confidence, video_sources)
               for i, entry in enumerate(raw_cameras)]
    ids = [camera.id for camera in cameras]
    duplicates = sorted({cid for cid in ids if ids.count(cid) > 1})
    if duplicates:
        raise ValueError(f"duplicate camera id(s): {', '.join(duplicates)}")
    if not any(camera.enabled for camera in cameras):
        raise ValueError("no camera is enabled")
    return AppConfig(video_sources, mqtt_cfg, detector_cfg, logging_cfg, cameras)


# ------------------------------------------------------- configuration updates

def parse_setting(setting: NumberSetting, payload: str) -> float | None:
    """Value of a command for a number setting, rounded to two decimals; None if it is invalid."""
    try:
        value = float(payload)
    except ValueError:
        return None
    if not setting.minimum <= value <= setting.maximum:  # also rejects NaN
        return None
    return round(value, 2)


def _mapping_pair(node: yaml.Node | None, key: str) -> tuple[yaml.Node, yaml.Node] | None:
    """(key node, value node) of key in a mapping node; the last one wins, as when loading."""
    found = None
    if isinstance(node, yaml.MappingNode):
        for key_node, value_node in node.value:
            if isinstance(key_node, yaml.ScalarNode) and key_node.value == key:
                found = (key_node, value_node)
    return found


def _camera_node(data: Any, root: yaml.Node | None, camera_id: str) -> tuple[int, yaml.MappingNode]:
    """Position and node of a camera, matching ids as load_config resolves them."""
    cameras = data.get("cameras") if isinstance(data, dict) else None
    pair = _mapping_pair(root, "cameras")
    if isinstance(cameras, list) and pair and isinstance(pair[1], yaml.SequenceNode):
        for index, (camera, node) in enumerate(zip(cameras, pair[1].value)):
            if isinstance(camera, dict) and str(camera.get("id")) == camera_id:
                return index, node
    raise ValueError(f"camera '{camera_id}' is not in the configuration file")


def _write_setting(text: str, entry: yaml.MappingNode, key: str, number: str) -> str:
    """text with number as the value of key in the camera mapping entry."""
    pair = _mapping_pair(entry, key)
    if pair is not None:
        key_node, value_node = pair
        start, end = value_node.start_mark.index, value_node.end_mark.index
        if start == end:  # a key without a value: write right after its colon
            start = end = text.index(":", key_node.end_mark.index) + 1
            number = f" {number}"
        return f"{text[:start]}{number}{text[end:]}"
    first_key = entry.value[0][0]
    newline = "\r\n" if "\r\n" in text else "\n"
    id_pair = _mapping_pair(entry, "id")
    # An id from a merge key or an alias is written elsewhere in the file: it marks no place here.
    if id_pair is None or id_pair[1].start_mark.index < id_pair[0].end_mark.index:
        start = first_key.start_mark.index
        separator = ", " if entry.flow_style else newline + " " * first_key.start_mark.column
        return f"{text[:start]}{key}: {number}{separator}{text[start:]}"
    id_end = id_pair[1].end_mark.index
    if entry.flow_style:
        return f"{text[:id_end]}, {key}: {number}{text[id_end:]}"
    # A new line below the id, aligned with the other keys of this camera.
    line = f"{' ' * first_key.start_mark.column}{key}: {number}"
    line_end = text.find("\n", id_end)
    if line_end < 0:
        return f"{text}{newline}{line}"
    return f"{text[:line_end + 1]}{line}{newline}{text[line_end + 1:]}"


def replace_setting(text: str, camera_id: str, key: str, value: float) -> str:
    """Return the configuration text with one setting of one camera set to value.

    Only that value changes, so comments, order and layout survive. The result is parsed
    and compared with the original before it is returned. Errors never quote the file,
    which holds passwords.
    """
    try:
        expected = yaml.safe_load(text)
        root = yaml.compose(text, Loader=yaml.SafeLoader)
    except yaml.YAMLError:
        raise ValueError("the configuration file is not valid YAML") from None
    index, entry = _camera_node(expected, root, camera_id)
    new_text = _write_setting(text, entry, key, f"{value:g}")

    # A new dict: anchors and merge keys make safe_load share objects between entries.
    expected["cameras"][index] = {**expected["cameras"][index], key: value}
    try:
        only_the_value_changed = yaml.safe_load(new_text) == expected
    except yaml.YAMLError:
        only_the_value_changed = False
    if not only_the_value_changed:
        raise ValueError(f"cannot set '{key}' of camera '{camera_id}' without changing other settings")
    return new_text


def save_setting(path: str, camera_id: str, key: str, value: float) -> None:
    """Atomically rewrite one setting of one camera in the configuration file.

    The new file keeps the group and mode of the old one and is never more readable than
    it. Raises OSError or ValueError, leaving the file untouched.
    """
    target = os.path.realpath(path)
    with open(target, encoding="utf-8", newline="") as handle:
        info = os.fstat(handle.fileno())
        text = handle.read()
    new_text = replace_setting(text, camera_id, key, value)
    if new_text == text:
        return
    directory = os.path.dirname(target)
    descriptor, temporary = tempfile.mkstemp(prefix=".config-", suffix=".tmp", dir=directory)  # mode 0600
    try:
        with open(descriptor, "w", encoding="utf-8", newline="") as handle:
            handle.write(new_text)
            handle.flush()
            with contextlib.suppress(PermissionError):  # not a member of that group
                os.fchown(handle.fileno(), -1, info.st_gid)
            os.fchmod(handle.fileno(), stat.S_IMODE(info.st_mode))
            os.fsync(handle.fileno())
        os.replace(temporary, target)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(temporary)
        raise
    # The file is already replaced: a failure to flush the directory is not a failed save.
    with contextlib.suppress(OSError):
        directory_fd = os.open(directory, os.O_RDONLY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)


# ----------------------------------------------------------------------- helpers

def build_rtsp_url(source: VideoSource, camera: CameraConfig) -> str:
    """Return the RTSP URL of a camera: its source's template, filled in. It contains the password: never log it."""
    return source.rtsp_url.format(username=source.username, password=source.password,
                                  host=source.host, channel=camera.channel, subtype=source.subtype)


def camera_source(camera: CameraConfig) -> str:
    """How log lines name the source of a camera, for example "source dvr, channel 7". Its URL is never shown."""
    if camera.channel is None:
        return f"source {camera.source}"
    return f"source {camera.source}, channel {camera.channel}"


def camera_secrets(source: VideoSource, url: str) -> tuple[str, ...]:
    """Strings to redact from the logs: the URL, the source password, and the password inside the URL
    as written and percent-decoded. Empty strings are left out."""
    try:
        url_password = urllib.parse.urlsplit(url).password or ""
    except ValueError:  # brackets in a password can make the URL unsplittable: the source password still applies
        url_password = source.password
    secrets = (url, source.password, url_password, urllib.parse.unquote(url_password))
    return tuple(secret for secret in secrets if secret)


def scale_filter(size: tuple[int, int], fps: float | None) -> str:
    """ffmpeg filter chain: optional frame rate, then letterbox to size (width, height)."""
    width, height = size
    steps = [f"scale={width}:{height}:force_original_aspect_ratio=decrease",
             f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:color={LETTERBOX_COLOR}"]
    if fps is not None:
        steps.insert(0, f"fps={fps:g}")
    return ",".join(steps)


def redact(text: str, secrets: Iterable[str]) -> str:
    """Replace every secret (password, full RTSP URL) by asterisks."""
    for secret in secrets:
        if secret:
            text = text.replace(secret, "***")
    return text


def _kill_quietly(proc: subprocess.Popen) -> None:
    try:
        proc.kill()
    except OSError:
        pass


def _read_exact(stream: IO[bytes] | None, size: int) -> bytearray | None:
    """Read exactly size bytes; None means end of stream or a read error."""
    if stream is None:
        return None
    buf = bytearray()
    try:
        while len(buf) < size:
            chunk = stream.read(size - len(buf))
            if not chunk:
                return None
            buf += chunk
    except (OSError, ValueError):
        return None
    return buf


def _nms(boxes: np.ndarray, scores: np.ndarray, iou_threshold: float) -> list[int]:
    """Greedy non-maximum suppression; returns the kept indices, best score first."""
    areas = (boxes[:, 2] - boxes[:, 0]) * (boxes[:, 3] - boxes[:, 1])
    order = scores.argsort()[::-1]
    kept: list[int] = []
    while order.size:
        best, rest = int(order[0]), order[1:]
        kept.append(best)
        width = np.clip(np.minimum(boxes[best, 2], boxes[rest, 2]) - np.maximum(boxes[best, 0], boxes[rest, 0]), 0, None)
        height = np.clip(np.minimum(boxes[best, 3], boxes[rest, 3]) - np.maximum(boxes[best, 1], boxes[rest, 1]), 0, None)
        inter = width * height
        iou = inter / np.maximum(areas[best] + areas[rest] - inter, 1e-9)
        order = rest[iou <= iou_threshold]
    return kept


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def setup_logging(cfg: LoggingConfig, to_stderr: bool = False) -> None:
    """Write log lines to the log file (or to stderr in test-image mode)."""
    if to_stderr:
        handler: logging.Handler = logging.StreamHandler(sys.stderr)
    else:
        os.makedirs(os.path.dirname(cfg.file) or ".", exist_ok=True)
        # WatchedFileHandler reopens the file after logrotate moves it.
        handler = logging.handlers.WatchedFileHandler(cfg.file, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    root = logging.getLogger()
    root.addHandler(handler)
    root.setLevel(cfg.level)


def select_device(spec: str) -> tuple[int | None, str]:
    """Resolve detector.device into (Vulkan device index, or None for the CPU, and a description).

    "auto" takes the first hardware GPU and skips CPU-emulated Vulkan devices such as llvmpipe.
    A missing Vulkan device falls back to the CPU with a warning instead of stopping the service.
    """
    if spec == "cpu":
        return None, "CPU"
    try:
        gpus = [(i, ncnn.get_gpu_info(i).device_name()) for i in range(ncnn.get_gpu_count())]
    except Exception:  # NCNN built without Vulkan, or no Vulkan loader
        gpus = []
    if spec == "auto":
        for index, name in gpus:
            if not any(marker in name.lower() for marker in SOFTWARE_GPU_MARKERS):
                return index, f"Vulkan device {index} ({name})"
        return None, "CPU (no hardware Vulkan GPU found)"
    index = int(spec.split(":", 1)[1]) if ":" in spec else 0
    if index < len(gpus):
        return index, f"Vulkan device {index} ({gpus[index][1]})"
    logger.warning("detector: Vulkan device %d not found (%d available), using the CPU", index, len(gpus))
    return None, "CPU (Vulkan device not found)"


class FrameQueue:
    """Latest pending frame per camera; a newer frame replaces an unprocessed older one."""

    def __init__(self) -> None:
        self._condition = threading.Condition()
        self._pending: dict[str, tuple[CameraConfig, np.ndarray]] = {}

    def put(self, camera: CameraConfig, frame: np.ndarray) -> None:
        with self._condition:
            self._pending[camera.id] = (camera, frame)
            self._condition.notify()

    def take_pass(self, timeout: float) -> list[tuple[CameraConfig, np.ndarray]]:
        """Wait up to timeout for work, then return one frame per camera (one round-robin pass)."""
        with self._condition:
            if not self._pending:
                self._condition.wait(timeout)
            batch = list(self._pending.values())
            self._pending.clear()
        return batch


# ------------------------------------------------------------------ frame source

class CameraReader(threading.Thread):
    """Decodes one camera with ffmpeg and reconnects with exponential backoff."""

    def __init__(self, camera: CameraConfig, url: str, secrets: Iterable[str], transport: str,
                 size: tuple[int, int], on_frame: Callable[[CameraConfig, np.ndarray], None]) -> None:
        super().__init__(name=f"reader-{camera.id}", daemon=True)
        self.camera = camera
        self.last_frame_time = time.monotonic()  # creation time counts until the first frame
        self.process_started = self.last_frame_time  # start of the current ffmpeg process
        self.restart_grace_until = 0.0  # a planned restart does not count as silence until then
        self._label = f"camera {camera.id} ({camera_source(camera)})"
        self._secrets = tuple(sorted(secrets, key=len, reverse=True))
        self._url = url
        self._transport = transport
        self._size = size
        self._frame_bytes = size[0] * size[1] * 3
        self._on_frame = on_frame
        self._stop_event = threading.Event()
        self._lock = threading.Lock()
        self._proc: subprocess.Popen | None = None
        self._fps = camera.fps                # frame rate of the next ffmpeg process
        self._restart_requested = False       # set_fps ran: the current process is being replaced
        self._stderr_lines: deque[str] = deque(maxlen=5)
        self._stderr_thread: threading.Thread | None = None
        self._backoff = BACKOFF_MIN
        self._streamed = False
        self._outage_since: float | None = None
        self._last_outage_log = 0.0

    def run(self) -> None:
        with self._lock:
            fps = self._fps
        logger.info("%s: started at %g fps", self._label, fps)
        while not self._stop_event.is_set():
            proc = self._start_process()
            if proc is not None:
                self._read_frames(proc)
            self._finish_process()
            if self._stop_event.is_set():
                break
            with self._lock:
                restarting = self._restart_requested
            if restarting:  # planned restart for a new frame rate: not an outage, no backoff
                continue
            self._on_stream_failed()
            if self._stop_event.wait(self._backoff):
                break
            self._backoff = min(self._backoff * 2, BACKOFF_MAX)
        self._finish_process()

    def stop(self) -> None:
        """Stop the thread; ffmpeg is killed so that a blocked read returns."""
        with self._lock:
            self._stop_event.set()
            proc = self._proc
        if proc is not None:
            _kill_quietly(proc)

    def kill_stream(self) -> None:
        """Kill the current ffmpeg process; the thread then reconnects."""
        with self._lock:
            proc = self._proc
        if proc is not None:
            _kill_quietly(proc)

    def set_fps(self, fps: float) -> None:
        """Use a new frame rate. ffmpeg only takes it at start, so the current process is replaced."""
        now = time.monotonic()
        with self._lock:
            self._fps = fps
            self._restart_requested = True
            proc = self._proc
            if now - self.last_frame_time < self.camera.stale_after:  # delivering: allow time to reconnect
                self.restart_grace_until = now + self.camera.stale_after
        if proc is not None:
            _kill_quietly(proc)

    def is_running(self) -> bool:
        with self._lock:
            return self._proc is not None and self._proc.poll() is None

    def _command(self, fps: float) -> list[str]:
        """The ffmpeg command at a frame rate. It contains the RTSP URL: never log it."""
        return ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error",
                "-rtsp_transport", self._transport, "-timeout", FFMPEG_TIMEOUT_US,
                *DECODE_OPTIONS, "-i", self._url, "-an", "-vf", scale_filter(self._size, fps),
                "-pix_fmt", "rgb24", "-f", "rawvideo", "pipe:1"]

    def _start_process(self) -> subprocess.Popen | None:
        self._stderr_lines.clear()
        with self._lock:
            fps = self._fps
            self._restart_requested = False
        try:
            proc = subprocess.Popen(self._command(fps), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE, bufsize=0)
        except OSError as exc:
            self._stderr_lines.append(f"cannot start ffmpeg: {exc}")
            return None
        self._stderr_thread = threading.Thread(target=self._drain_stderr, args=(proc,), daemon=True)
        self._stderr_thread.start()
        with self._lock:
            self.process_started = time.monotonic()
            self._proc = proc
            if self._stop_event.is_set() or self._restart_requested:  # stop() or set_fps() ran before registration
                _kill_quietly(proc)
        return proc

    def _drain_stderr(self, proc: subprocess.Popen) -> None:
        """Keep the last stderr lines so that ffmpeg never blocks on a full pipe."""
        try:
            for raw in iter(proc.stderr.readline, b""):
                line = redact(raw.decode("utf-8", "replace").strip(), self._secrets)
                if line:
                    self._stderr_lines.append(line)
        except (OSError, ValueError):
            pass

    def _read_frames(self, proc: subprocess.Popen) -> None:
        width, height = self._size
        while not self._stop_event.is_set():
            buf = _read_exact(proc.stdout, self._frame_bytes)
            if buf is None:
                return
            frame = np.frombuffer(buf, dtype=np.uint8).reshape(height, width, 3)
            self._note_frame()
            self._on_frame(self.camera, frame)
            self.last_frame_time = time.monotonic()

    def _note_frame(self) -> None:
        """Log the first frame and the end of an outage; reset the reconnection backoff."""
        self._backoff = BACKOFF_MIN
        if not self._streamed:
            self._streamed = True
            self._outage_since = None
            logger.info("%s: streaming", self._label)
        elif self._outage_since is not None:
            downtime = int(time.monotonic() - self._outage_since)
            self._outage_since = None
            logger.info("%s: stream restored after %d s", self._label, downtime)

    def _on_stream_failed(self) -> None:
        """Warn once per outage, then remind every 10 minutes."""
        now = time.monotonic()
        if self._outage_since is None:
            self._outage_since = now
            self._last_outage_log = now
            reason = self._stderr_lines[-1] if self._stderr_lines else "no output"
            logger.warning("%s: stream lost (%s), reconnecting", self._label, reason)
        elif now - self._last_outage_log >= OUTAGE_REMINDER_S:
            self._last_outage_log = now
            minutes = int((now - self._outage_since) // 60)
            logger.warning("%s: still unavailable for %d min", self._label, minutes)

    def _finish_process(self) -> None:
        """Make sure the current ffmpeg process has exited and release its pipes."""
        with self._lock:
            proc, self._proc = self._proc, None
        if proc is None:
            return
        if proc.poll() is None:
            proc.terminate()
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            _kill_quietly(proc)
        if self._stderr_thread is not None:
            self._stderr_thread.join(timeout=1)
        for pipe in (proc.stdout, proc.stderr):
            if pipe is not None:
                pipe.close()


# --------------------------------------------------------------------- detector

class PersonDetector:
    """NCNN runtime wrapper for a YOLO11 or YOLO26 model; reports people only (COCO class 0)."""

    def __init__(self, param_path: str, bin_path: str, input_size: tuple[int, int], threads: int,
                 device: str = "cpu") -> None:
        for path in (param_path, bin_path):
            if not os.path.isfile(path):
                raise FileNotFoundError(f"model file not found: {path}")
        self.input_size = input_size
        vulkan_index, self.device_description = select_device(device)
        self._net = ncnn.Net()
        # The Vulkan options have to be set before load_param(). Vulkan is switched off
        # explicitly for the CPU: leaving NCNN's default on segfaults on the Raspberry Pi.
        if vulkan_index is None:
            self._net.opt.use_vulkan_compute = False
        else:
            self._net.opt.use_vulkan_compute = True
            self._net.set_vulkan_device(vulkan_index)
        self._net.opt.num_threads = threads
        self._net.load_param(param_path)
        self._net.load_model(bin_path)
        self._stats_lock = threading.Lock()
        self._inference_count = 0
        self._inference_ms = 0.0

    def detect(self, frame_rgb: np.ndarray, confidence: float, iou: float) -> list[tuple[float, tuple[float, float, float, float]]]:
        """Return (score, (x1, y1, x2, y2)) for every person, best first, in input pixels."""
        chw = np.ascontiguousarray(frame_rgb.transpose(2, 0, 1), dtype=np.float32) / 255.0
        x = np.ascontiguousarray(chw, dtype=np.float32)
        started = time.perf_counter()
        with self._net.create_extractor() as ex:
            ex.input("in0", ncnn.Mat(x))  # x must stay alive until extract() returns
            out = np.array(ex.extract("out0")[1])
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        with self._stats_lock:
            self._inference_count += 1
            self._inference_ms += elapsed_ms

        out = out.reshape(OUTPUT_ROWS, -1)
        person_scores = out[PERSON_ROW]
        keep = person_scores >= confidence
        if not np.any(keep):
            return []
        cx, cy, w, h = (out[i, keep] for i in range(4))
        boxes = np.stack([cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2], axis=1)
        scores = person_scores[keep]
        return [(float(scores[i]), tuple(float(v) for v in boxes[i])) for i in _nms(boxes, scores, iou)]

    def take_average_inference_ms(self) -> float:
        """Mean inference time in ms since the previous call; resets the totals."""
        with self._stats_lock:
            count, total = self._inference_count, self._inference_ms
            self._inference_count, self._inference_ms = 0, 0.0
        return total / count if count else 0.0


# ------------------------------------------------------------------------- MQTT

class MqttPublisher:
    """paho-mqtt v2 client: keeps the broker connection alive and publishes messages."""

    def __init__(self, cfg: MqttConfig, on_ready: Callable[[], None], command_topics: Iterable[str] = (),
                 on_command: Callable[[str, str], None] | None = None) -> None:
        self.cfg = cfg
        self._on_ready = on_ready
        self._command_topics = tuple(command_topics)
        self._on_command = on_command
        self._connected = False
        self._was_connected = False
        self._stopping = False
        self._client = mqtt.Client(callback_api_version=mqtt.CallbackAPIVersion.VERSION2,
                                   client_id=cfg.client_id)
        if cfg.username:
            self._client.username_pw_set(cfg.username, cfg.password)
        self._client.reconnect_delay_set(min_delay=1, max_delay=60)
        self._client.will_set(self.topic("status"), "offline", qos=1, retain=True)
        self._client.on_connect = self._handle_connect
        self._client.on_disconnect = self._handle_disconnect
        self._client.on_message = self._handle_message

    def topic(self, *parts: str) -> str:
        """Topic below the base topic, e.g. topic("garage_1", "person")."""
        return self.cfg.topic(*parts)

    def start(self) -> None:
        """Connect in the background so that the app starts even if the broker is down."""
        self._client.connect_async(self.cfg.host, self.cfg.port, keepalive=60)
        self._client.loop_start()

    def stop(self) -> None:
        self._stopping = True
        self._client.disconnect()
        self._client.loop_stop()

    def publish(self, topic: str, payload: str | dict[str, Any], retain: bool = False) -> mqtt.MQTTMessageInfo:
        """QoS 1 publish; dictionaries are sent as JSON. Safe to call from any thread."""
        if isinstance(payload, dict):
            payload = json.dumps(payload)
        return self._client.publish(topic, payload, qos=1, retain=retain)

    def _handle_connect(self, _client: Any, _userdata: Any, _flags: Any, reason_code: Any, _properties: Any) -> None:
        if reason_code.is_failure:
            logger.warning("MQTT connection refused: %s", reason_code)
            return
        verb = "reconnected to" if self._was_connected else "connected to"
        logger.info("MQTT %s %s:%d", verb, self.cfg.host, self.cfg.port)
        self._was_connected = True
        self._connected = True
        self._client.subscribe(self.cfg.ha_status_topic, qos=1)
        for topic in self._command_topics:
            self._client.subscribe(topic, qos=1)
        self.publish(self.topic("status"), "online", retain=True)
        self._run_on_ready()

    def _handle_disconnect(self, _client: Any, _userdata: Any, _flags: Any, reason_code: Any, _properties: Any) -> None:
        if self._connected and not self._stopping:
            logger.warning("MQTT disconnected (%s), reconnecting", reason_code)
        self._connected = False

    def _handle_message(self, _client: Any, _userdata: Any, message: mqtt.MQTTMessage) -> None:
        payload = message.payload.decode("utf-8", "replace").strip()
        if message.topic == self.cfg.ha_status_topic:
            # Home Assistant announces its start on the birth topic: publish everything again.
            if payload == "online":
                self._run_on_ready()
        elif message.topic not in self._command_topics:
            return
        elif message.retain:
            # A stored command would override the configuration file on every reconnection.
            logger.warning("ignoring a retained command on %s", message.topic)
        elif self._on_command is not None:
            try:
                self._on_command(message.topic, payload)
            except Exception:
                logger.exception("could not handle the command on %s", message.topic)

    def _run_on_ready(self) -> None:
        try:
            self._on_ready()
        except Exception:
            logger.exception("could not publish Home Assistant discovery and states")


def discovery_messages(cfg: MqttConfig, camera: CameraConfig) -> list[tuple[str, dict[str, Any]]]:
    """Home Assistant discovery (topic, payload) pairs for the entities of one camera."""
    base, cid, prefix = cfg.base_topic, camera.id, cfg.discovery_prefix
    object_id = f"person_detector_{cid}"
    common: dict[str, Any] = {
        "device": {"identifiers": [object_id], "name": f"{camera.name} camera",
                   "manufacturer": "person-detector", "model": "YOLO NCNN", "sw_version": VERSION},
        "availability": [{"topic": f"{base}/status"}, {"topic": f"{base}/{cid}/availability"}],
        "availability_mode": "all",
        "payload_available": "online",
        "payload_not_available": "offline",
    }
    messages = [
        (f"{prefix}/binary_sensor/{object_id}/person/config", {
            "name": "Person", "unique_id": f"{object_id}_person", "device_class": "occupancy",
            "state_topic": f"{base}/{cid}/person", "payload_on": "ON", "payload_off": "OFF",
            "json_attributes_topic": f"{base}/{cid}/attributes", **common}),
        (f"{prefix}/sensor/{object_id}/count/config", {
            "name": "Person count", "unique_id": f"{object_id}_count",
            "state_topic": f"{base}/{cid}/count", "state_class": "measurement",
            "icon": "mdi:account-multiple", **common}),
        (f"{prefix}/event/{object_id}/person_event/config", {
            "name": "Person event", "unique_id": f"{object_id}_event",
            "state_topic": f"{base}/{cid}/event", "event_types": ["detected", "cleared"], **common}),
    ]
    for setting in NUMBER_SETTINGS:
        messages.append((f"{prefix}/number/{object_id}/{setting.key}/config", {
            "name": setting.name, "unique_id": f"{object_id}_{setting.key}",
            "state_topic": f"{base}/{cid}/{setting.key}", "command_topic": f"{base}/{cid}/{setting.key}/set",
            "min": setting.minimum, "max": setting.maximum, "step": setting.step, "mode": "slider", "retain": False,
            "entity_category": "config", "icon": setting.icon, **common,
            # Usable while the camera stream is down: only the application has to be online.
            "availability": [{"topic": f"{base}/status"}]}))
    return messages


# ------------------------------------------------------------------ camera state

class CameraState:
    """Detection state of one camera; publishes its transitions and values to MQTT."""

    def __init__(self, camera: CameraConfig, mqtt_client: MqttPublisher) -> None:
        self.camera = camera
        # Values in force; Home Assistant may change them.
        self.values: dict[str, float] = {s.key: getattr(camera, s.key) for s in NUMBER_SETTINGS}
        self._mqtt = mqtt_client
        self._lock = threading.Lock()
        self.detected = False
        self.hits = 0                 # consecutive analysed frames with a person
        self.last_seen = 0.0          # monotonic time of the last frame with a person
        self.last_count = 0
        self.last_score = 0.0
        self.last_detected_at: str | None = None
        self.last_cleared_at: str | None = None
        self.available: bool | None = None
        self.frames = 0               # statistics, reset every stats interval
        self.detections = 0

    def _topic(self, suffix: str) -> str:
        return self._mqtt.topic(self.camera.id, suffix)

    def update(self, count: int, score: float, now: float) -> None:
        """Feed one analysed frame: number of persons and best score."""
        with self._lock:
            self.frames += 1
            if count > 0:
                self.detections += 1
                self.hits += 1
                self.last_seen = now
                self.last_score = score
            else:
                self.hits = 0
            if count != self.last_count:
                self.last_count = count
                self._mqtt.publish(self._topic("count"), str(count), retain=True)
            if count > 0 and not self.detected and self.hits >= self.camera.detect_frames:
                self._set_detected(count)

    def check_clear(self, now: float) -> None:
        """Report "cleared" once no person has been seen for clear_after seconds."""
        with self._lock:
            if self.detected and now - self.last_seen >= self.camera.clear_after:
                self.detected = False
                self.last_cleared_at = _now_iso()
                logger.info("camera %s: cleared after %d s", self.camera.id, int(now - self.last_seen))
                self._mqtt.publish(self._topic("person"), "OFF", retain=True)
                self._publish_attributes()
                self._mqtt.publish(self._topic("event"),
                                   self._event("cleared", self.last_count, self.last_cleared_at))

    def set_available(self, available: bool) -> None:
        """Publish the stream availability when it changes."""
        with self._lock:
            if available != self.available:
                self.available = available
                self._mqtt.publish(self._topic("availability"), "online" if available else "offline", retain=True)

    def set_value(self, setting: NumberSetting, value: float) -> None:
        """Use a new value from the next analyzed frame on and publish it."""
        with self._lock:
            self.values[setting.key] = value
            self._publish_value(setting)
            if setting.key == "fps":  # the attributes report the frame rate in force
                self._publish_attributes()

    def publish_value(self, setting: NumberSetting) -> None:
        with self._lock:
            self._publish_value(setting)

    def publish_snapshot(self) -> None:
        """Republish the complete current state (after every MQTT connection)."""
        with self._lock:
            if self.available is not None:
                self._mqtt.publish(self._topic("availability"), "online" if self.available else "offline", retain=True)
            self._mqtt.publish(self._topic("person"), "ON" if self.detected else "OFF", retain=True)
            self._mqtt.publish(self._topic("count"), str(self.last_count), retain=True)
            self._publish_attributes()
            for setting in NUMBER_SETTINGS:
                self._publish_value(setting)

    def take_counters(self) -> tuple[int, int]:
        """(frames, detections) since the previous call; resets both."""
        with self._lock:
            counters = (self.frames, self.detections)
            self.frames = 0
            self.detections = 0
        return counters

    def _set_detected(self, count: int) -> None:
        """Caller holds the lock."""
        self.detected = True
        self.last_detected_at = _now_iso()
        logger.info("camera %s: person detected (count=%d, score=%.2f)", self.camera.id, count, self.last_score)
        self._mqtt.publish(self._topic("person"), "ON", retain=True)
        self._publish_attributes()
        self._mqtt.publish(self._topic("event"), self._event("detected", count, self.last_detected_at))

    def _publish_value(self, setting: NumberSetting) -> None:
        """Caller holds the lock."""
        # The file accepts values the control cannot show; Home Assistant rejects one outside its range.
        shown = min(max(self.values[setting.key], setting.minimum), setting.maximum)
        self._mqtt.publish(self._topic(setting.key), f"{shown:g}", retain=True)

    def _publish_attributes(self) -> None:
        attributes = {
            "camera": self.camera.id,
            "name": self.camera.name,
            "source": self.camera.source,
            "channel": self.camera.channel,
            "fps": self.values["fps"],
            "last_detected": self.last_detected_at,
            "last_cleared": self.last_cleared_at,
            "last_score": round(self.last_score, 2),
        }
        self._mqtt.publish(self._topic("attributes"), attributes, retain=True)

    def _event(self, event_type: str, count: int, timestamp: str | None) -> dict[str, Any]:
        return {
            "event_type": event_type,
            "camera": self.camera.id,
            "name": self.camera.name,
            "count": count,
            "score": round(self.last_score, 2),
            "timestamp": timestamp,
        }


# ------------------------------------------------------------------ supervisor

class Monitor:
    """Owns the stream readers, the detection worker, the MQTT connection and the supervisor loop."""

    def __init__(self, config: AppConfig, config_path: str) -> None:
        self.config = config
        self.config_path = config_path
        self.cameras = [camera for camera in config.cameras if camera.enabled]
        self.stop_event = threading.Event()
        self.frames = FrameQueue()
        self._commands = {config.mqtt.topic(camera.id, setting.key, "set"): (camera.id, setting)
                          for camera in self.cameras for setting in NUMBER_SETTINGS}
        self.mqtt = MqttPublisher(config.mqtt, on_ready=self._publish_all,
                                  command_topics=self._commands, on_command=self._handle_command)
        self.detector = PersonDetector(config.detector.model_param, config.detector.model_bin,
                                       config.detector.input_size, config.detector.threads,
                                       config.detector.device)
        self.states = {camera.id: CameraState(camera, self.mqtt) for camera in self.cameras}
        self.readers: dict[str, CameraReader] = {}
        sources = {source.id: source for source in config.video_sources}
        for camera in self.cameras:
            source = sources[camera.source]
            url = build_rtsp_url(source, camera)
            self.readers[camera.id] = CameraReader(camera, url, camera_secrets(source, url),
                                                   source.rtsp_transport,
                                                   config.detector.input_size, self.frames.put)

    def run(self) -> int:
        logger.info("person-detector %s starting with %d camera(s)", VERSION, len(self.cameras))
        logger.info("detector: %s, %d CPU threads", self.detector.device_description, self.config.detector.threads)
        worker = threading.Thread(target=self._detection_loop, name="detector", daemon=True)
        try:
            self.mqtt.start()
            worker.start()
            for reader in self.readers.values():
                reader.start()
            self._supervise()
        finally:
            self._shutdown(worker)
        return 0

    def _publish_all(self) -> None:
        """Discovery and current state of every camera; runs on each MQTT (re)connection."""
        for camera in self.cameras:
            for topic, payload in discovery_messages(self.config.mqtt, camera):
                self.mqtt.publish(topic, payload, retain=True)
            self.states[camera.id].publish_snapshot()
        number_suffixes = tuple(f"/{setting.key}/config" for setting in NUMBER_SETTINGS)
        for camera in self.config.cameras:
            if not camera.enabled:  # an earlier run may have left its "number" controls behind
                for topic, _ in discovery_messages(self.config.mqtt, camera):
                    if topic.endswith(number_suffixes):
                        self.mqtt.publish(topic, "", retain=True)

    def _handle_command(self, topic: str, payload: str) -> None:
        """Command from Home Assistant: save the value in the configuration file, then use it."""
        command = self._commands.get(topic)
        if command is None:
            return
        camera_id, setting = command
        state = self.states[camera_id]
        value = parse_setting(setting, payload)
        if value is None:
            logger.warning("camera %s: invalid %s %.20r, expected a number from %g to %g",
                           camera_id, setting.key, payload, setting.minimum, setting.maximum)
        elif value != state.values[setting.key]:
            try:
                save_setting(self.config_path, camera_id, setting.key, value)
            except (OSError, ValueError) as exc:
                # An expected failure: the log stays quiet, without a traceback.
                logger.error("camera %s: %s not changed, cannot save the configuration: %s",  # NOSONAR
                             camera_id, setting.key, exc)
            else:
                logger.info("camera %s: %s changed from %g to %g",
                            camera_id, setting.key, state.values[setting.key], value)
                state.set_value(setting, value)
                if setting.key == "fps":
                    self.readers[camera_id].set_fps(value)  # ffmpeg restarts at the new rate
                return
        state.publish_value(setting)  # nothing changed: tell Home Assistant the value in force

    def _detection_loop(self) -> None:
        while not self.stop_event.is_set():
            for camera, frame in self.frames.take_pass(timeout=1.0):
                try:
                    self._analyse(camera, frame)
                except Exception:
                    logger.exception("camera %s (%s): detection failed", camera.id, camera_source(camera))

    def _analyse(self, camera: CameraConfig, frame: np.ndarray) -> None:
        confidence = self.states[camera.id].values["confidence"]
        detections = self.detector.detect(frame, confidence, self.config.detector.nms_iou)
        best = detections[0][0] if detections else 0.0
        self.states[camera.id].update(len(detections), best, time.monotonic())

    def _supervise(self) -> None:
        """Once per second: availability, watchdog restarts and clearing of stale detections."""
        stats_interval = self.config.logging.stats_interval
        last_stats = time.monotonic()
        while not self.stop_event.wait(1.0):
            now = time.monotonic()
            for camera in self.cameras:
                reader = self.readers[camera.id]
                silent_for = now - reader.last_frame_time
                self.states[camera.id].set_available(
                    silent_for < camera.stale_after or now < reader.restart_grace_until)
                # A new ffmpeg process gets the full stale_after to connect and deliver a frame.
                stalled_for = now - max(reader.last_frame_time, reader.process_started)
                if stalled_for >= camera.stale_after and reader.is_running():
                    reader.kill_stream()
                self.states[camera.id].check_clear(now)
            if 0 < stats_interval <= now - last_stats:
                self._log_stats()
                last_stats = now

    def _log_stats(self) -> None:
        avg_ms = self.detector.take_average_inference_ms()  # one shared detector serves all cameras
        for camera in self.cameras:
            frames, detections = self.states[camera.id].take_counters()
            logger.info("stats %s: frames=%d avg_inference=%.1f ms detections=%d",
                        camera.id, frames, avg_ms, detections)

    def _shutdown(self, worker: threading.Thread) -> None:
        logger.info("shutting down")
        self.stop_event.set()
        for reader in self.readers.values():
            reader.stop()
        for reader in self.readers.values():
            if reader.is_alive():
                reader.join(timeout=5)
        if worker.is_alive():
            worker.join(timeout=5)
        try:
            self.mqtt.publish(self.mqtt.topic("status"), "offline", retain=True).wait_for_publish(timeout=2)
        except (RuntimeError, ValueError):
            pass  # broker unreachable: nothing more can be reported
        self.mqtt.stop()
        logger.info("stopped")


# ------------------------------------------------------------------- entry points

def run_test_image(config: AppConfig, image_path: str) -> int:
    """Decode one image like a camera frame and print the people found in it."""
    size = config.detector.input_size
    width, height = size
    cmd = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-i", os.path.abspath(image_path),
           "-vf", scale_filter(size, None), "-frames:v", "1", "-pix_fmt", "rgb24", "-f", "rawvideo", "pipe:1"]
    try:
        result = subprocess.run(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, check=False)
    except OSError as exc:
        # An expected failure: no traceback needed.
        logger.error("cannot run ffmpeg: %s", exc)  # NOSONAR
        return 1
    if result.returncode != 0 or len(result.stdout) != width * height * 3:
        message = result.stderr.decode("utf-8", "replace").strip() or "no frame decoded"
        logger.error("cannot decode %s: %s", image_path, message)
        return 1
    frame = np.frombuffer(result.stdout, dtype=np.uint8).reshape(height, width, 3)
    try:
        detector = PersonDetector(config.detector.model_param, config.detector.model_bin,
                                  size, config.detector.threads, config.detector.device)
    except Exception:
        logger.exception("cannot load the model")
        return 1
    print(f"device: {detector.device_description}")
    detector.detect(frame, config.detector.confidence, config.detector.nms_iou)  # warm-up
    started = time.perf_counter()
    detections = detector.detect(frame, config.detector.confidence, config.detector.nms_iou)
    print(f"inference: {(time.perf_counter() - started) * 1000:.0f} ms")
    print(f"persons: {len(detections)}")
    for score, (x1, y1, x2, y2) in detections:
        print(f"  score={score:.2f} box=({round(x1)},{round(y1)},{round(x2)},{round(y2)})")
    return 0


def install_signal_handlers(stop_event: threading.Event) -> None:
    """Turn SIGTERM and SIGINT into a clean shutdown request."""
    def request_stop(_signum: int, _frame: Any) -> None:
        stop_event.set()

    signal.signal(signal.SIGTERM, request_stop)
    signal.signal(signal.SIGINT, request_stop)


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Detect people in RTSP camera streams and report them to Home Assistant over MQTT.")
    parser.add_argument("--config", default=DEFAULT_CONFIG,
                        help="YAML configuration file (default: %(default)s)")
    parser.add_argument("--test-image", metavar="PATH", help="run the detector on one image and exit")
    parser.add_argument("--check-config", action="store_true", help="validate the configuration and exit")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        config = load_config(args.config)
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)  # the YAML message itself may echo secrets
        where = f" near line {mark.line + 1}" if mark is not None else ""
        print(f"configuration error: invalid YAML{where}", file=sys.stderr)
        return 2
    except (OSError, ValueError) as exc:
        print(f"configuration error: {exc}", file=sys.stderr)
        return 2

    if args.check_config:
        print("config OK")
        width, height = config.detector.input_size
        print(f"  detector: device={config.detector.device} threads={config.detector.threads} input={width}x{height}")
        for source in config.video_sources:
            print(f"  video source {source.id}: transport={source.rtsp_transport}")
        for camera in config.cameras:
            state = "enabled" if camera.enabled else "disabled"
            channel = "-" if camera.channel is None else camera.channel
            print(f"  {camera.id}: name={camera.name!r} source={camera.source} channel={channel} "
                  f"fps={camera.fps:g} confidence={camera.confidence:g} ({state})")
        return 0

    if args.test_image:
        setup_logging(config.logging, to_stderr=True)
        return run_test_image(config, args.test_image)

    try:
        setup_logging(config.logging)
    except OSError as exc:
        print(f"cannot open the log file: {exc}", file=sys.stderr)
        return 1
    try:
        monitor = Monitor(config, args.config)
    except Exception:
        logger.exception("startup failed")
        return 1
    install_signal_handlers(monitor.stop_event)
    try:
        return monitor.run()
    except Exception:
        logger.exception("unexpected error, stopping")
        return 1


if __name__ == "__main__":
    sys.exit(main())
