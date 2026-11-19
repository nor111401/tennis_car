# 外置 RTSP 摄像头网球检测

现在统一双击 `D:\code\python\tennis\start_tennis_detection.cmd`。
主程序为 `rtsp_tennis_camera.py`，默认使用网球专用 **RJTPP YOLOv8n**，在电脑上用 OpenVINO 推理。
原 `rtsp_camera_preview.py` 和 `start_camera_preview.cmd` 已按用户要求删除；取流代码已迁入新主程序。
无需商家 SDK，不向摄像头固件安装模型，不连接树莓派、电机、UART 或 GPIO。

## 使用和切换

```powershell
cd D:\code\python\tennis
.\start_tennis_detection.cmd
# CamThink 是同一原始模型的另一导出版，可比较运行稳定性：
.\start_tennis_detection.cmd --detector camthink
# 与原有 NPZ 模型作对照：
.\start_tennis_detection.cmd --detector legacy
# 提高分数门槛可减少部分低分误检，也可能增加漏检：
.\start_tennis_detection.cmd --confidence 0.65
# 显式选择设备，或使用副码流：
.\start_tennis_detection.cmd --device CPU
.\start_tennis_detection.cmd --device GPU
.\start_tennis_detection.cmd --stream 1
```

默认置信度0.50，单类 NMS IoU0.45，最多检测12 FPS。`AUTO` 优先 Intel GPU，GPU 编译失败时回退 CPU，
窗口会显示实际设备和回退提示；显式 `--device GPU` 失败则报错。首次加载/编译需要等待几秒。
本机 Intel Arc Pro GPU 已实际推理成功。模型来源、哈希、同源关系与许可标记见
[模型清单](../models/tennis_yolo/README.md)。两个 YOLO 选项不是两个独立训练模型。

YOLO 将完整画面等比缩放并补边至640×640，保持长宽比，不作中心裁切，不用颜色阈值预筛。
远处很小的球仍可能在缩放时丢失。`--detect-max-side` 和 `--detect-min-area` 只适用于 `legacy`；
它保留原NPZ候选/形状验证逻辑。`--detect-max-fps` 适用于所有模型。
自定义 ONNX 可用 `--model 路径`，仅支持元数据标明单类 tennis-ball 的 NCHW YOLOv8 或 end-to-end 输出，
不支持直接传入 `.pt`，也不会把通用 sports-ball 当成网球专用模型。

## 环境

已建立独立 `.venv-yolo`，原 `.venv` 保留。需要重建时使用支持 Tkinter 的 Windows Python 3.13：

```powershell
python -m venv .venv-yolo
.\.venv-yolo\Scripts\python.exe -m pip install -r requirements-tennis-camera.txt
.\.venv-yolo\Scripts\python.exe download_tennis_models.py
```

下载器只下载公开权重，校验 SHA256 后才安装；有效文件不会重复下载，已有哈希不符文件不会覆盖。
正常检测仅使用本地文件。OpenVINO 导入期间使用其 CI 禁用机制关闭转换工具的用量遥测，随后恢复原环境变量。
不需要 PyTorch、Ultralytics Python 包或 NVIDIA CUDA。Tkinter 由 Python 安装器的 Tcl/Tk 组件提供。

## 网络与退出

摄像头现场地址 `192.168.1.10:554`、通道1、主码流；电脑有线地址曾手动设置为 `192.168.1.20/24`，
无网关，Wi-Fi 独立上网。程序不修改网络配置。地址可通过 `--host/--port/--channel` 改变。
用户名来自 `TENNIS_CAMERA_USER` 或 `--user`，密码仅来自 `TENNIS_CAMERA_PASSWORD` 或 `--ask-password` 隐藏输入，
不写入代码、文档或日志。不要把带凭据的 RTSP 完整地址提交到仓库。

默认低延迟 TCP、单解码线程；`--profile compatible` 回退原TCP/自动线程。
采集与检测均只处理最新帧，显示的框与画面来自同一帧。打开/读取超时为5/3秒，失败2秒重试；
1.5秒无新帧隐藏旧画面和旧框。模型加载失败直接退出，推理失败显式提示，不退回颜色猜测。
`R` 重连，`F11` 全屏，`Q`/`Esc`/关窗退出，`--duration 10` 定时关闭。

若没有画面，先确认供电、以太网链路和实际摄像头IP，再检查代理/TUN是否接管局域网路由。
本轮实时测试未取到帧；当时 `Find-NetRoute -RemoteIPAddress 192.168.1.10` 选择 Meta 虚拟网卡，
TCP端口可建立连接但RTSP OPTIONS/DESCRIBE未返回状态行，兼容模式同样无帧，不能仅以TCP连通判定摄像头正常。
未自动更改路由或关闭代理。

## 角落指标

接收/显示/检测FPS均按真实的新帧计数；显示原始分辨率、源标称FPS、解码线程数、
取帧等待耗时、本地帧龄、累计帧数、重连次数、模型名称、实际推理设备、网球数量、
置信度、推理耗时和模型输入尺寸。完整视野表示没有裁切，640×640输入包含补边。
推理耗时含预处理、推理和后处理，不含首次编译；本地帧龄从解码完成起计，均不代表端到端视频延迟。

## 本轮验证（2026-11-17）

- `python -m unittest -v test_yolo_tennis_detector test_rtsp_tennis_detector test_tennis_ball_verifier test_tennis_candidate_filter`：
  在 `.venv-yolo` 中78项通过，含真实CPU图、坐标反变换、补边/NMS/无效框、模型哈希和异步配对/清框。
- Intel GPU实推通过，预热后1080p空帧含预处理约9.5～12.1ms；已标注旧样例推理约7.8～12.9ms（首次约23ms）。
- 两个YOLO导出在旧标注图分别识别2/2/1个球；不代表独立测试集精度。
- 真模型GPU离线GUI8/8检查通过：检测框和标签、空帧清框、恢复识别、小窗面板完整、画面可见、
  正常停止线程、无Tk异常、不导入电机模块。两个导出版分别8/8通过；RJTPP该次显示/检测约10.5～10.9FPS，
  CamThink另次负载下约2.1～7.4FPS，实际窗口速度受机器负载影响。
- 最终入口 `start_tennis_detection.cmd --duration 3` 实际GPU加载、窗口启动和定时退出通过（退出0），
  `--help`、编译检查、缺失模型失败检查、下载哈希核对、`pip check`、源码空白及Git差异检查均通过。
- 现场RTSP集成尝试未通过实时帧检查，不能声称已用当前摄像头验证YOLO识别。
  用户暂不便放球，真实网球/远球/运动模糊/误检率改善尚未验收。
- 本轮不涉及车辆代码，未运行完整车辆/前端套件，未部署树莓派或测试电机。
