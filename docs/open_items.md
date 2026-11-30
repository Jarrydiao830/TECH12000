# 待确认事项与未实现部分

以下内容**有意留空**，在拿到官方资料或实物测量结果之前不填写、不猜测。

## 等待资料才能实现

| 模块 | 文件 | 需要的资料 |
|---|---|---|
| APNs 发送 | `pc/tech12000/apns.py` | 第二阶段再做；需 Apple 开发者团队配置 |

各文件开头的注释列出了读文档时要确认的具体问题。

## Hiwonder 舵机控制器（驱动已实现，待实物确认）

依据 `docs/vendor/hiwonder/` 中的官方协议实现：USB 虚拟串口（CH341 系列）9600 波特，`CMD_SERVO_MOVE` 无应答，
每秒用 `CMD_GET_BATTERY_VOLTAGE` 查询电压作为在线检测。仍需实物确认：

- macOS 是否直接枚举出 `/dev/cu.*`（厂家只提供 Windows 版 CH341 驱动）。
- 通道 0 是否可用：丝印为 0–15，但厂家示例把 ID 限制在 1–254。建议释放舵机接 1–3 号（同时带过流保护）。
- 上电瞬间各通道的输出行为（手册只写"上电后不会直接回到中位"）。
- 控制器电源通路电流能力（手册未给出）与 X70S 堵转电流是否匹配；跳线帽对应的低压报警阈值（5 V / 6.4 V）。
- 仅接 USB、不接电池时，控制器是否会应答电压查询（不应答则驱动判为未就绪，无法使能）。

## 亚博 IMU（2026-11-29 已上板）

依据 `docs/vendor/yahboom-imu/` 中的通信协议表与模块介绍：串口 115200、帧 `7E 23 LEN FUNC … SUM`，
0x04 帧为 int16 原始加速度/角速度（比例 16/32767 g、2000/32767 °/s），默认 25 Hz、可设 10~100 Hz，
上电约 5 s 后就绪，帧内无时间戳。

接线（`board_config.h`）：IMU TX → XIAO D7，IMU RX → XIAO D6，IMU 3V3 → XIAO 3V3，GND 共地（模块 5V 脚不接）。

**2026-11-29 上板结果（六轴版，固件 V1.0.0）：**

- 整链路已跑通：IMU → XIAO → ESP-NOW → 接收板 → 电脑，100 Hz，6 s 内 0 丢包 / 0 校验错误，RSSI 约 −30 dBm。
- **XIAO 发不进 IMU 排针的 RX**：模块板载 USB 转串口芯片的 TX 与排针 RX 共线并主动拉高；
  XIAO 把 D6 拉低时，模块 RX 只从 3.3 V 降到约 2.9 V，命令（设频率、请求版本号）全部收不到。
- **输出频率会保存在模块里**：用模块自己的 USB 设一次即可，断电重上电仍为 100 Hz：
  `tech12000 imu-probe --port /dev/cu.usbserial-… --rate 100`。操作时先拔掉 XIAO 的 USB，再单独插 IMU 的 Type-C。
  同理，加速度计/陀螺仪校准（0x70）也只能走 USB；本次已平放校准一次，平放 |a| = 9.813 m/s²。
- 手环固件每秒统计实际帧率，低于设定值 80% 时补发设频率命令并请求版本号；串口日志中
  `hz=` 为实测频率，`ver_replies=` 为模块回复数（>0 才说明 XIAO → IMU 方向通）。
- 正常使用时不要同时插 IMU 的 Type-C（会和 XIAO 的 3V3 双路供电）。

仍需确认：

- 传感器坐标轴方向（板上丝印 X/Y/Z）；当前融合规则只用合加速度和合角速度，不依赖方向。
- 手环与接收板固件已于 2026-11-29 在 Mac 上用 PlatformIO 6.2 编译并上板；协议解析部分已用 `firmware/test/test_yb_imu_protocol.cpp` 在电脑上测试。

## RS6240 雷达（驱动已实现，待实物确认）

资料与依据见 `docs/vendor/rs6240/`。要点：

- 底板 USB 是一颗 CH347T。**出厂 Sample 固件的点云（HIF）走 SPI**，Mac 读不到；
  所以演示用厂家 HostSample 附带的 `Tracking_uart_mrs6240_p2512.img`（HIF 走 UART）。
- 电脑端只监听、不发命令；解析 HIF 帧（0xA5 + Check8 + 消息头 + Check32）和 0xC3 点云分片重组。
- 现成固件**只输出点云，没有跟踪目标、没有跌倒算法**。"目标高度"由电脑端从点云估计
  （`fusion.radar.points`，基线规则，未标定）。Tracking 固件只出移动点云，人静止时没有点。

### 在 Windows 上做（一次性）

1. 装驱动：`radar/USB Serial Driver.zip` 里的 CH347 驱动；工具用 SDK 里的 RadarDebugTool。
2. 拨码按"UART-SPI"模式（FUNC SEL 1、2、5、6、7、9 ON，其余 OFF；MODE SEL ON）。
3. 进烧录模式：POWER 拨 OFF → 按住 UPD → POWER 拨 ON → 保持约 2 秒松开。
4. RadarDebugTool 选 SPI、60 MHz，Connect → Download 选 `docs/vendor/rs6240/Tracking_uart_mrs6240_p2512.img`，
   到 100% 后按 NRST 复位。（步骤出自《RS6x_7x_毫米波雷达开发_快速入门》4.3）

### 回到 Mac 上验证

```
.venv/bin/tech12000 ports
.venv/bin/tech12000 radar-probe --port /dev/cu.XXXX --seconds 10 --save data/radar_probe.bin
```

- 有 `frame ... points=` 输出即链路打通；再写 `config/local.yaml`：`sources.radar.driver: rs6240`、`port`、`baud`。
- 0 帧时依次排查：波特率改 115200 / 2000000；拨码是否把 UART0 接到 Type-C；
  这份固件是否需要主机先唤醒/轮询（HIF 手册 6.3，需补主机命令，目前未实现）。
- 确定竖直轴：人站立、蹲下、躺下时看 `radar-probe` 打印的 z 范围，再填 `fusion.radar.points.height_axis / height_sign / height_offset_m`。

### 2026-11-30 实测标定（雷达离地 1.45 m，下倾 20°）

- 平装时站/蹲对比确定：y 朝前、z 朝上 → `height_axis: z`、`height_sign: 1`、`height_offset_m: 1.45`、`tilt_deg: 20`。
- 1 m 与 2 m 两处站立，按 20° 换算的点云高度 p90 为 1.33 / 1.37 m，倾角在误差内无需修正。
- 点云高度不是身高（只看到移动部位）：站 ~1.4 m，深蹲 ~0.5 m，躺 ~0.38 m。蹲低与躺下雷达分不开，需手环冲击区分。
- 单帧太噪（站着 1 s 内"掉落"可达 2–4 m），改为合并 0.5 s 的点（`pool_s`）、少于 20 点不估计、阈值 `height_drop_m: 0.8`。
- 先按 `fusion.radar.zone` 筛点再估计；俯倾时 zone 的 y 是水平离墙距离。现场左后方的 3D 打印机会产生移动点，需用 zone 排除。
- 手环阈值（同日实测，戴腕上）：日常动作 |a| 最高 54 m/s²、最低 1.0，|w| 最高 1543 °/s；
  摔到垫子 3 次 |a| 56/79/81、|w| 1111/1127/1798。定为冲击 40 m/s²、角速度 400 °/s，停用失重判据。
  回放：日常动作不触发，3 次摔倒均触发。手环单独分不开拍桌子与摔倒，依赖与雷达吻合。
- 再测前扑、坐滑、慢倒共 9 次：冲击 26–70 m/s²，40/400 只抓到 5 次。改为冲击 25 m/s²、角速度 350 °/s，
  回放 12 次摔倒全触发、日常动作仍不触发（日常数据只有约 3 分钟）。
- 浴室实测（雷达移到浴室，约高 10 cm、仍下倾 20°；刷牙 + 模拟洗澡约 6.7 分钟，手环戴左手）：
  左手刷牙手环不报；模拟洗澡误报 1 次，原因是雷达单帧高度尖峰 3.53 m 回落被当成骤降。
  加 `max_height_m: 2.2` 丢弃离群估计后，回放浴室 0 误报、12 次摔倒仍全触发。
- 待做：更轻的倒地可能无冲击，需加"倒地后长时间不动"判据；日常动作需更长时间验证；监测区域按现场确认。

### 仍未确认

- 这份 UART 固件的实际波特率（1 Mbps 取自厂家 ESP32 主机示例预设）以及是否主动上报。
- 真机 Check32 是否全部通过（厂家 SPI 示例文档提到某固件 Check32 有偏差）；失败帧当前直接丢弃。
- 坐标系方向、安装姿态；极坐标点云的轴向约定（目前不换算，只计数）。
- motion 与 presence 点云若共用同一 frameIdx 交替分片，当前重组会丢帧（Posture 固件才有 presence）。
- 若要 5 m 内近距离、含存在点云的 Posture 固件走 UART，需在 Windows 上用 CDK 重新编译。

## 需要按实物填写的配置

- `firmware/wristband/src/board_config.h`：接收板 MAC（IMU 引脚/波特率已按下节填写）。
- `firmware/receiver/src/board_config.h`：LED 引脚、按钮引脚。
- `config/local.yaml`：串口设备名；舵机通道、初始位置、释放位置、演示位置、动作时间。

## 尚未标定 / 验证

- `config/default.yaml` 中 `fusion` 下所有阈值都是占位值，只为模拟模式能跑通。
- 状态机是"两路候选时间吻合"的基线规则，未经任何真实数据验证。
- 内置模拟波形是人为构造的，不能用来评估误报、漏报或提前量。
- 端到端延迟（IMU 采样 → 舵机动作 → 充气完成）尚未测量。
- 时间对齐只估计了时钟偏差，最小链路延迟需要另做实验标定。

## macOS 相关风险

- RS6240 底板是 CH347T；烧录与 IDE 只有 Windows 版。Mac 只负责读 UART 固件的数据，能否免驱识别 CH347T 待实物确认。
- Hiwonder 控制器经 CH341 系列 USB 转串口连接（官方使用说明），macOS 能否免驱枚举待实物确认。

## 未编译验证

- iOS App 已在 Xcode 27 / iOS 27 模拟器上编译运行，未在真机上测试（局域网权限弹窗、后台时长以真机为准）。

## 仍需硬件层面考虑

- 建议在舵机电源上加独立的物理开关作为联锁，软件 ARMED 不应是唯一屏障。
- 舵机独立供电、共地、保险保护；控制器供电通路电流能力需对照 X70S 峰值电流。
