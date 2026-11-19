# 外置摄像头候选网球模型

核对日期：2026-11-17。模型在 Windows PC 本地执行，无在线推理、无图像上传。
二进制权重已下载到本目录并由 Git 忽略；不要删除它们或覆盖原 NPZ 正式模型。
可通过 `.venv-yolo\Scripts\python.exe download_tennis_models.py` 复现已接入的两个文件。
运行时也会核对默认文件的 SHA256。原始来源页面和内部许可证标记有差异，见下文。

| 启动参数 | 来源 | 格式/类别 | 关系 |
|---|---|---|---|
| `--detector rjtpp`（默认） | [RJTPP/tennis-ball-detection](https://huggingface.co/RJTPP/tennis-ball-detection) | YOLOv8n ONNX；仅 `tennis-ball` | 网球专用微调模型 |
| `--detector camthink` | [CamThink Tennis Ball Detection](https://www.camthink.ai/developer-center/models/tennis-ball-detection-yolov8/) | YOLOv8 ONNX；仅 `tennis-ball` | 同一原始权重的另一导出版，不是独立训练模型 |

RJTPP 固定 revision：`3238501e7ae64322313df7521c62adcb4e3a3ef9`。
下载地址固定在 `yolo_tennis_detector.MODELS`；CamThink 使用稳定下载接口，不保存跳转后的临时签名链接。

| 文件 | 字节数 | SHA256 |
|---|---:|---|
| `rjtpp_yolov8n.onnx` | 12091096 | `0020f0356923712947d223fcbbe053748ee862f5642c963041a6dc67ca8f910d` |
| `camthink_yolov8.onnx` | 12265760 | `1cdcaae253627500c618d73a2e1ef5f41946aa831b75f8221d33a6a37ad34c8a` |

两者输出为 `[1,5,N]`，前四维是像素中心坐标/宽高，第五维是网球分类分数，没有单独 objectness。
RJTPP 原导出动态尺寸，元数据推荐1280；本程序固定为640×640以控制全局实时检测延迟。
CamThink 固定640×640。完整相机图像等比缩放并补灰边，反变换后画框，不裁去左右视野。

CamThink description 中原 `.pt` 文件标识为
`ff1b5e73f23309769e1fbfb1d1971c4b00c07bc1f376cc84a57ae02f258c7006`，
与 RJTPP 的原 `.pt` SHA256 一致；本机三张样例的两种导出分数也一致。
源页面均标记 Apache-2.0，而 ONNX 内嵌 Ultralytics metadata 标记 AGPL-3.0；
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
- [kjfk/tennis-ball-detector-yolov8m](https://huggingface.co/kjfk/tennis-ball-detector-yolov8m)：
  更大模型候选，公开文件为 PyTorch `.pt`，本轮没有转换或验证，不能据此宣称效果更好。

已标注旧样例的检测数量为2/2/1，均与标注一致，但样本太少，且其中两张是同场景镜像。
没有独立场地测试集，未测准确率、召回率或远球性能；不保证相较旧模型降低现场误检。
