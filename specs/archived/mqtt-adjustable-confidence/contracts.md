# Contracts: Adjustable detection confidence over MQTT

## MQTT topics

`<base>` is `mqtt.base_topic`, `<id>` the camera id.

| Topic | Direction | Payload | Retained |
| --- | --- | --- | --- |
| `<base>/<id>/confidence` | published | decimal number, for example `0.57` | yes |
| `<base>/<id>/confidence/set` | subscribed | decimal number from 0.01 to 0.99 | no; retained messages are ignored |

### Validation rules

- The payload must parse as a finite number with 0.01 <= value <= 0.99; it is then rounded to two decimals.
- Invalid payload: warning, value unchanged, current value published again.
- Same value as in force: nothing is written, current value published again.
- Save failure: error, value unchanged, current value published again.

## Discovery

Topic `<discovery_prefix>/number/person_detector_<id>/confidence/config`, retained:

```json
{
  "name": "Confidence",
  "unique_id": "person_detector_<id>_confidence",
  "state_topic": "<base>/<id>/confidence",
  "command_topic": "<base>/<id>/confidence/set",
  "min": 0.01,
  "max": 0.99,
  "step": 0.01,
  "mode": "slider",
  "retain": false,
  "entity_category": "config",
  "icon": "mdi:tune",
  "availability": [{"topic": "<base>/status"}]
}
```

The payload also carries the same `device`, `payload_available` and `payload_not_available` as the other entities of the camera.

## State transitions

value in force --[valid command, file saved]--> new value
value in force --[invalid command, or save failed]--> value in force
