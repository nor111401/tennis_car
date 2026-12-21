# 外置摄像头候选网球模型

核对日期：2026-12-17（新增KJFK权重；旧来源审查保留原记录）。模型在 Windows PC 本地执行，无在线推理、无图像上传。
二进制权重已下载到本目录并由 Git 忽略；不要删除它们或覆盖原 NPZ 正式模型。
可通过 `.venv-yolo\Scripts\python.exe download_tennis_models.py` 复现已接入的两个文件。
运行时也会核对默认文件的 SHA256。原始来源页面和内部许可证标记有差异，见下文。

| 启动参数 | 来源 | 格式/类别 | 关系 |
|---|---|---|---|
| `--detector rjtpp`（默认） | [RJTPP/tennis-ball-detection](https://huggingface.co/RJTPP/tennis-ball-detection) | YOLOv8n ONNX；仅 `tennis-ball` | 网球专用微调模型 |
| `--detector camthink` | [CamThink Tennis Ball Detection](https://www.camthink.ai/developer-center/models/tennis-ball-detection-yolov8/) | YOLOv8 ONNX；仅 `tennis-ball` | 同一原始权重的另一导出版，不是独立训练模型 |
| `--detector kjfk` | [kjfk/tennis-ball-detector-yolov8m](https://huggingface.co/kjfk/tennis-ball-detector-yolov8m) | YOLOv8m本地转ONNX；仅 `tennis ball` | 另一独立微调权重；推荐960输入，现场效果未验收 |

RJTPP 固定 revision：`3238501e7ae64322313df7521c62adcb4e3a3ef9`。
下载地址固定在 `yolo_tennis_detector.MODELS`；CamThink 使用稳定下载接口，不保存跳转后的临时签名链接。

| 文件 | 字节数 | SHA256 |
|---|---:|---|
| `rjtpp_yolov8n.onnx` | 12091096 | `0020f0356923712947d223fcbbe053748ee862f5642c963041a6dc67ca8f910d` |
| `camthink_yolov8.onnx` | 12265760 | `1cdcaae253627500c618d73a2e1ef5f41946aa831b75f8221d33a6a37ad34c8a` |
| `kjfk_yolov8m.onnx`（本地转换） | 103443424 | `e25b4af7b2452b113f752f4f1f0a75f598213ba353471a43cfc3326e420f737d` |

三个导出输出均为 `[1,5,N]`，前四维是像素中心坐标/宽高，第五维是网球分类分数，没有单独 objectness。
RJTPP 原导出动态尺寸，元数据推荐1280；2026-12-17起默认使用1280×1280以保留远球细节，
可用`--input-size 640`恢复原实时性优先设置。置信度默认仍0.50，高分辨率的速度/效果须实测。
CamThink 固定640×640，默认沿用此尺寸，不接受显式1280请求。
完整相机图像等比缩放并补灰边，反变换后画框，不裁去左右视野。

## KJFK YOLOv8m准备与对照

源文件`ball_finetuned.pt`：52,048,651字节，固定revision
`2c87e925b73bc47b092f758e9275bd6eb6396e0e`，SHA256
`980c68ac1573052283fc1b8c5da37d494a7a6f4c56c8d00fd16ec851c147c021`。
发布页标记AGPL-3.0，针对比赛/业余录像、960输入微调；其数据集和指标不代表本项目5米地面球效果。
本地确认单类`tennis ball`、25,856,899个参数；按960动态尺寸、opset17、无内置NMS、FP32导出。
原始PT仅在隔离导出环境加载，使用`weights_only=True`和固定类型白名单；默认查看器只加载校验过的ONNX。

首次恢复需独立导出环境（已有ONNX时可跳过）。以下命令不修改`.venv-yolo`运行环境：

```powershell
python -m venv tmp/yolo-export-env
.\tmp\yolo-export-env\Scripts\python.exe -m pip install --no-cache-dir -r requirements-tennis-export.txt
.\tmp\yolo-export-env\Scripts\python.exe prepare_tennis_yolov8m.py
```

转换器固定源revision/哈希，关闭自动安装，输出归一化元数据后核对ONNX哈希；已有不同文件不会覆盖，
不同转换结果保留`.partial`供检查。源码缓存位于忽略的`models/tennis_yolo/cache/kjfk/`，不提交二进制。
本机导出使用Python3.13.9、CPU PyTorch2.15.0、torchvision0.29.2、Ultralytics8.4.244、ONNX1.23.2、
NumPy2.5.5、protobuf6.33.6、ml_dtypes0.7.0；已在另一路径完整重导出并得到相同ONNX SHA256。
本机复用系统PyTorch时，导出环境安装PyPI NumPy以避免Conda MKL/OpenMP冲突；未使用重复运行库放行开关。

正常查看：双击`start_tennis_detection_yolov8m.cmd`，960输入、0.50门槛，专用入口显式选CPU（本机更快），
可附加`--device GPU`覆盖。原入口/原默认模型保留。发布者示例0.15门槛和仅最高分单球逻辑不沿用。
`compare_tennis_models.py --images ... --device CPU`用相同原图对照原1280、新960和原960尺寸控制，
保存每帧框/分数/耗时及并排图。速度基准和命令见`docs/RTSP_CAMERA_PREVIEW.md`。
27项相关测试通过；用户当前不方便放球，未测现场漏检/误检/召回率，未宣称新模型更准确。
后续用户试用反馈此候选更差、无法识别，当前窗口已恢复原RJTPP/1280/CPU/0.50；权重保留。
排查时原图未见球，暂不能量化复现；该背景图上原始PT与ONNX显式FP32输出基本一致，
不代表有球样本验收通过。新模型仍为实验候选，不应据模型规模或发布者指标宣称适用本现场。

CamThink description 中原 `.pt` 文件标识为
`ff1b5e73f23309769e1fbfb1d1971c4b00c07bc1f376cc84a57ae02f258c7006`，
与 RJTPP 的原 `.pt` SHA256 一致；本机三张样例的两种导出分数也一致。
RJTPP与CamThink源页面均标记 Apache-2.0，而其ONNX内嵌Ultralytics metadata标记AGPL-3.0；
记录该差异，后续分发/商用前应向模型发布方确认适用条款。

还检查过以下候选，未接入启动选项：

- [leonbeier/tennis_demo](https://github.com/leonbeier/tennis_demo)：
  `comparison/yolo26n.onnx` 实际是80类 COCO 通用模型，含 sports ball，并非网球专用。
  本地审查副本 `leon_yolo26n.onnx` 保留，不作为网球模型加载。
  SHA256 `05a4abdd07f2790bee9ab5f7a6fcf443e3dc75951fd7d8f841c4f4bd5f720315`。
- [RamessesN/CourtSweeper](https://github.com/RamessesN/CourtSweeper)：
  虽有单类 Tennis-Ball ONNX，但仓库 LICENSE 明确禁止未经书面许可使用、复制、修改或分发，故不接入或运行。
  下载检查的 `courtsweeper_v2.onnx` 副本保留但不参与程序。
  SHA256 `b49444325b71515f9625fad829561e2cb4b3d56f386c88df8e69ef25bc09468e`。

已标注旧样例的检测数量为2/2/1，均与标注一致，但样本太少，且其中两张是同场景镜像。
没有独立场地测试集，未测准确率、召回率或远球性能；不保证相较旧模型降低现场误检。
