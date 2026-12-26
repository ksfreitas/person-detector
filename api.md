# Public interfaces

## mqtt-adjustable-confidence

`<base>` is `mqtt.base_topic`, `<id>` the camera id.

| Topic | Direction | Payload | Retained |
| --- | --- | --- | --- |
| `<base>/<id>/confidence` | published | confidence in force, for example `0.57` | yes |
| `<base>/<id>/confidence/set` | subscribed | number from 0.01 to 0.99 | no; retained messages are ignored |

Discovery: `<discovery_prefix>/number/person_detector_<id>/confidence/config`.
