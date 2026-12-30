# Models

YOLO26n by [Ultralytics](https://github.com/ultralytics/ultralytics), trained on COCO and exported to NCNN without other changes. Only the "person" class is used.

| Folder | `detector.input_size` |
| --- | --- |
| `yolo26n-320x224` | `[320, 224]` |
| `yolo26n-320x320` | `320` |

Copy `model.ncnn.param` and `model.ncnn.bin` of one folder to `/opt/person-detector/model/`. `metadata.yaml` is written by the export and is not needed at runtime.

## How they were made

Exported on 2026-12-30 with `ultralytics` 8.4.267 and `pnnx` 20261020 from [yolo26n.pt](https://github.com/ultralytics/assets/releases/download/v8.4.0/yolo26n.pt) (`imgsz` is height, width):

```bash
yolo export model=yolo26n.pt format=ncnn imgsz=224,320
yolo export model=yolo26n.pt format=ncnn imgsz=320,320
```

## Checksums (SHA-256)

```text
912e98ddf124c1cd7a858293c6436b08bf68484e948f5ef49ce26688c2d574ff  yolo26n-320x224/model.ncnn.bin
f81c04db9dc6aa13b23fb94a0800f181b0b9a62393807e32ee7a7c88dcd24e2d  yolo26n-320x224/model.ncnn.param
46b25571cb0d1edfba4c977927c37dde751cb9a84438cc3968ca47c96e77d9ed  yolo26n-320x320/model.ncnn.bin
1366fc31f1d9132a6acccb7dc54614e4c558f782e1115415d8de33d3adbb7570  yolo26n-320x320/model.ncnn.param
```

## License

The models are licensed by Ultralytics under [AGPL-3.0](../LICENSE). Their source code is in the [ultralytics repository](https://github.com/ultralytics/ultralytics).
