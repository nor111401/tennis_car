# 外置 RTSP 摄像头网球检测

## 在网页上位机观看

双击项目根目录的 `start_web_console.cmd`。启动电脑上的视频桥接和网页服务，
自动打开 `http://127.0.0.1:4173/?camera=external`。在“视频来源”选择外置摄像头即可
观看本地YOLO结果，或切回树莓派。无需连接小车即可观察外置画面。
默认RJTPP、CPU、1280输入、0.50门槛。网页JPEG预览最长边960，保持完整视野。
桥接仅监听127.0.0.1:9010，通过网页服务转发，图像不会进入PWA离线缓存。
RTSP账号/密码继续通过环境变量配置，不进入网页。网络要求和独立窗口相同。
日志位于 `tmp/web-camera-*.log` 和 `tmp/web-console-*.log`。
关闭网页不会停止后台桥接。启动脚本会复用已占用4173/9010的服务，更新服务代码后需重启对应进程。

网页支持四点标定、撤销、俯视图和点击查询。依次点左近、右近、右远、左远角。
宽/深都留空时显示0～1相对坐标，都填入正数时换算为米。编号只对应当前帧，未跨帧追踪。
标定只保存在当前页面会话内，刷新、调整机位/焦距/裁切后重新标定。区域外不输出地面坐标。
以框底边中点估算接地位置，地面不平、球离地或镜头畸变会产生误差。
本功能仅显示坐标，未将外置检测接入小车自动运动。

在项目文件夹内双击 `start_tennis_detection.cmd`（当前工作副本为`D:\document\大创2.0\tennis car`）。
主程序为 `rtsp_tennis_camera.py`，默认使用网球专用 **RJTPP YOLOv8n**，在电脑上用 OpenVINO 推理。
原 `rtsp_camera_preview.py` 和 `start_camera_preview.cmd` 已按用户要求删除；取流代码已迁入新主程序。
无需商家 SDK，不向摄像头固件安装模型，不连接树莓派、电机、UART 或 GPIO。

## 使用和切换

```powershell
cd "D:\document\大创2.0\tennis car"
.\start_tennis_detection.cmd
# 新增独立训练的KJFK YOLOv8m：960输入、0.50门槛、本机默认CPU更快：
.\start_tennis_detection_yolov8m.cmd
# 原模型也可显式选择CPU，避免把设备差异当成模型差异：
.\start_tennis_detection.cmd --device CPU --confidence 0.50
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
# 默认RJTPP使用1280输入、0.50门槛；640可用于速度/远球对照：
.\start_tennis_detection.cmd --input-size 1280 --confidence 0.50
.\start_tennis_detection.cmd --input-size 640 --confidence 0.50
```

默认置信度0.50，单类 NMS IoU0.45，最多检测12 FPS。`AUTO` 优先 Intel GPU，GPU 编译失败时回退 CPU，
窗口会显示实际设备和回退提示；显式 `--device GPU` 失败则报错。首次加载/编译需要等待几秒。
本机 Intel Arc Pro GPU 已实际推理成功。模型来源、哈希、同源关系与许可标记见
[模型清单](../models/tennis_yolo/README.md)。RJTPP和CamThink同源；新增KJFK是另一训练权重。
2026-12-17本机空帧基准显示CPU快于GPU，因此YOLOv8m专用启动脚本显式选CPU；普通入口AUTO规则不变。

YOLO 将完整画面等比缩放并补边，保持长宽比，不作中心裁切，不用颜色阈值预筛。
2026-12-17起，动态RJTPP默认输入1280×1280，以保留远球细节，置信度门槛仍为0.50；
`--input-size 640`可恢复原尺寸。可选边长为320～2048的32倍数；固定尺寸模型（如CamThink）
默认沿用原尺寸，显式请求不兼容尺寸会报错，不强行修改固定图。高分辨率增加计算量，
不能保证每帧分数提高或消除误检；远球效果需同场景验证。
KJFK默认960×960，与发布者训练/推荐推理尺寸一致；同样保留所有过门槛球，不采用发布者示例的“仅保留最高分一个球”。
`--detect-max-side` 和 `--detect-min-area` 只适用于 `legacy`；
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
这指正常运行；KJFK的首次本地转换另需独立PyTorch导出环境，见[模型清单](../models/tennis_yolo/README.md)。

## 两模型同图对照

准备无检测框/文字叠加的原始摄像头照片，保持真实远球和无球背景。以下命令对相同图片分别运行
原RJTPP/1280、RJTPP/960（尺寸对照）和新KJFK/960，门槛固定0.50：

```powershell
.\.venv-yolo\Scripts\python.exe compare_tennis_models.py --images "原图1.png" "原图2.png" --device CPU
# 只测空白1080p帧速度，不检验真球精度：
.\.venv-yolo\Scripts\python.exe compare_tennis_models.py --benchmark --device CPU
```

结果默认在`tmp/tennis-model-comparison/`：JSON含每帧框/分数和耗时；真实图片模式另生成并排检测图。
未提供人工真值时，检出帧数不能称为召回率，分数不能称为准确率；本轮用户暂不方便放球，现场效果尚未比较。

本机8张空白1920×1080帧、预热2次、含预处理/后处理的中位耗时：

| 模型/输入 | CPU | GPU.0 |
|---|---:|---:|
| RJTPP YOLOv8n / 1280 | 23.61ms | 108.04ms |
| RJTPP YOLOv8n / 960 | 14.49ms | 60.24ms |
| KJFK YOLOv8m / 960 | 59.30ms | 579.19ms |

均为本机空帧基准，不代表GUI帧率/现场识别效果；先前实时8帧/其他负载的基准保留作历史记录。
新入口`start_tennis_detection_yolov8m.cmd --duration 3`已在正常Windows会话加载CPU模型、启动并自动退出0；
27项相关回归通过，真球现场精度待测。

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
置信度、推理耗时和实际模型输入尺寸。完整视野表示没有裁切，输入包含补边。
推理耗时含预处理、推理和后处理，不含首次编译；本地帧龄从解码完成起计，均不代表端到端视频延迟。

## 分辨率对照（2026-12-17）

- 相关单测`python -m unittest -v test_yolo_tennis_detector test_rtsp_tennis_detector`：24项通过。
- 同一组8张1920×1080实物帧、0.50门槛、OpenVINO GPU.0：640/1280推理中位数分别
  30.45/140.93ms，包含预处理/后处理，不代表窗口FPS。两种尺寸均无过门槛目标，
  无人工真值，不能证明远球精度或置信度已改善；需保持球的位置/光照进行现场对照。
- 用户已确认此前摄像头窗口出图；历史2026-11-17取流失败仍保留下方作为历史记录。

## 历史验证（2026-11-17）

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

## 地面四点标定与俯视图

打开独立预览，点击“四点标定”，依次点地面矩形的左近、右近、右远、左远角。
右键或“撤销”退回上一步。“四点标定”会清除旧点。只在实时画面内选点，黑边无效。
统计框默认收起。位置、角度、焦距或裁切改变后需重标，每次打开窗口也需重标。

左近角为 (0,0)，向右和向远分别为 X、Y 正方向。默认各轴独立归一化到 0～1，
方形地图仅表达相对位置。点击“尺寸”输入宽度和深度（米），以空格分隔，留空恢复相对坐标。
在区域内点击可查询橙色点。黄色编号对应当前帧的网球框，编号不跨帧跟踪。
区域外不计算坐标。断流隐藏目标，重连后如机位有变化请重新标定。

仅适用于平整地面。以检测框底边中点近似接地点，球离地、遮挡、框偏差和镜头畸变都会影响结果。
可在区域内另选几个已知位置检查误差。结果仅供观察，未发送给小车。
