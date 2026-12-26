# Public interfaces

## mqtt-adjustable-confidence

`<base>` is `mqtt.base_topic`, `<id>` the camera id.

| Topic | Direction | Payload | Retained |
| --- | --- | --- | --- |
| `<base>/<id>/confidence` | published | confidence in force, for example `0.57` | yes |
| `<base>/<id>/confidence/set` | subscribed | number from 0.01 to 0.99 | no; retained messages are ignored |

Discovery: `<discovery_prefix>/number/person_detector_<id>/confidence/config`.

## mqtt-adjustable-fps

`<base>` is `mqtt.base_topic`, `<id>` the camera id.

| Topic | Direction | Payload | Retained |
| --- | --- | --- | --- |
| `<base>/<id>/fps` | published | frame rate in force, limited to the control's range of 0.5 to 10 (`fps` in the attributes topic holds the real rate), for example `2` | yes |
| `<base>/<id>/fps/set` | subscribed | number from 0.5 to 10 | no; retained messages are ignored |

Discovery: `<discovery_prefix>/number/person_detector_<id>/fps/config`.
