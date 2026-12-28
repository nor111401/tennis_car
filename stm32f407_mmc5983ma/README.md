# STM32F407ZGT6 读取 MMC5983MA

独立台架示例。上电后使用内部 16 MHz HSI、I²C1（100 kHz）和 USART1。每次触发单次测量，确认数据就绪后连续读取 7 字节，通过串口输出三个 18 位无符号原始值。

## 接线

断电接线，先确认模块 VIN 支持 3.3 V 输入，I²C 信号上拉到 3.3 V。

| 开发板 | 外设 |
|---|---|
| 3V3 | MMC5983MA VIN |
| GND | MMC5983MA GND |
| PB6 | MMC5983MA SCL |
| PB7 | MMC5983MA SDA |
| PA9（USART1_TX） | 3.3 V USB-TTL 模块 RXD |
| GND | USB-TTL 模块 GND |

开发板正常独立供电，USB-TTL 的 VCC 和 TXD 留空。若开发板已有连到 PA9 的板载 USB 串口，可直接用对应 USB 接口。若两块板都没有 I²C 上拉，短跳线可在 SCL、SDA 上分别加一个 4.7 kΩ 电阻至 3V3。

## 编译、烧录和查看

1. Windows 安装 Arm GNU Toolchain（bin 加入 PATH）及 STM32CubeF4 V1.28.3 完整固件包。在本目录运行以下命令。如固件包位于自定义位置，在命令末尾加 `-CubeRoot "D:\实际路径\STM32Cube_FW_F4_V1.28.3"`。

   ```powershell
   powershell -NoProfile -ExecutionPolicy Bypass -File .\build.ps1
   ```

2. 用 ST-LINK 通过 SWD 连接目标板。在 STM32CubeProgrammer 选择 ST-LINK / SWD 并连接，打开 `build/compass.hex` 并下载校验。HEX 内含 Flash 起始地址 0x08000000，烧录会覆盖板上原应用。
3. 串口助手选择 USB-TTL 的 COM 口，设置 115200、8 数据位、无校验、1 停止位、无流控，以文本模式打开。让 BOOT0 为低，复位开发板。

预期格式如下，数值仅为示例。

```text
STM32F407 MMC5983MA
MMC5983MA ID=0x30 OK
raw X=131088 Y=134276 Z=124302
```

每行之间约 0.2 秒。水平转动模块时观察 X、Y 的变化。零磁场标称读数 131072，各轴磁场约为 `(raw - 131072) × 100 / 16384` µT。若串口无任何字符，先检查 PA9 到 RXD、共地及串口设置。若有启动文字并提示 `no I2C response`，检查模块供电、PB6/PB7 和上拉。程序遇到错误会报告并自动重试。

[MMC5983MA 原厂数据手册](https://cdn.sparkfun.com/assets/a/b/7/7/2/19921-09102019_MMC5983MA_Datasheet_Rev_A-1635338.pdf) · [ST 微控制器数据手册](https://www.st.com.cn/resource/en/datasheet/stm32f405zg.pdf)
