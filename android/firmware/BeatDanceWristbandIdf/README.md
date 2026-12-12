# BeatDance 腕带 ESP-IDF 固件

目标板为 ESP32-S3 Super Mini，4 MB Flash。IMU 接 3.3 V，SDA 用 GPIO8，SCL 用 GPIO9，地址为 `0x68`。支持 WHO_AM_I 为 `0x70` 的 MPU6500 和 `0x71` 的 MPU9250。

## 构建与升级

在 ESP-IDF **6.1.1** 环境中，从仓库根目录构建。

```powershell
idf.py -C android/firmware/BeatDanceWristbandIdf build
idf.py -C android/firmware/BeatDanceWristbandIdf merge-bin
```

交付目录 `android/delivery/firmware/esp-idf/` 包含构建镜像、分段镜像和 `flash_args`。现有设备升级时，从该目录使用分段参数执行刷写。

```powershell
python -m esptool --chip esp32s3 --port COM7 write-flash '@flash_args'
```

分段刷写更新 bootloader、分区表、启动槽标记和应用。现有分区表与 Arduino 版一致，Wi-Fi 配置所在的 `0x9000–0xdfff` 不在写入范围内。新板可用合并镜像。合并镜像从 `0x0` 写入会覆盖已有 Wi-Fi 配置。

需要回滚时，可用 `android/delivery/firmware/` 中的 Arduino bootloader、分区表和应用，分别写到 `0x0`、`0x8000`、`0x10000`。ESP-IDF 可读旧的 `beatdance-net` 四组 SSID 和密码。ESP-IDF 收到的新配置以完整记录独立保存，以防止两次写入中断导致 SSID 和密码不匹配。回滚后 Arduino 读取原有记录，ESP-IDF 期间新添或更换的网络需要在 Arduino 版重新配网。

## 运行行为

| 状态 | 腕带行为 |
| --- | --- |
| 待机联网 | 每 2 秒探测接收端，暂停 IMU。启用 Wi-Fi Modem-sleep、CPU 动态调频和自动轻睡眠。App 首页显示发现的在线腕带，进入准备页才请求真实数据。 |
| 预览与训练 | 保持 50 Hz 六轴采集，单样本 UDP v1 JSON。只在需要实时数据时上报，Android 前台服务维持锁屏与切后台期间的接收。训练使用低延迟 Wi-Fi 模式，并禁止自动轻睡眠。 |
| 退出实时页面 | App 停止回应保活。腕带收到最后一个有效回应 6 秒后停采，恢复待机发现。旧 APK 和桌面监听器持续回应时继续接收原格式数据。 |
| 断网与配网 | 重连退避上限 30 秒。首次未配网或长按 BOOT 约 1.5 秒时开热点，最长约 3 分钟。保持原 `BeatDance-xxxxxx` 命名和固定密码 `test1234`。 |

可在项目的 `BeatDance power management` 菜单中关闭 `BEATDANCE_IDLE_LIGHT_SLEEP` 以排查待机发现或按键问题。电脑连接原生 USB Serial/JTAG 时会禁止自动轻睡眠。串口状态日志用于检查配网、发现、起流和停流。

## 腕带振动

固件 1.1.0 使用 GPIO5 控制 QYF-740 三线模块。已确认的接线为 VCC 接开发板 5 V、GND 共地、IN 接 GPIO5。GPIO5 高电平驱动，低电平截止。商品规格未给出控制输入的最低高电平阈值，使用实际腕带验收 3.3 V 信号的起振可靠性。

默认固定驱动 50 ms、提前补偿 20 ms、两次驱动至少停 40 ms。三个值集中在 [haptic.h](main/haptic.h)，是待佩戴验收的工程初值。使用本地单次定时器关断。App 停止发送后，腕带只执行有效期内已收到的计划。Wi-Fi 链路或采样租约失效时清除队列并拉低 GPIO5。旧客户端可继续接收 v1 IMU 报文。

| 协议 | 内容 |
| --- | --- |
| UDP `BDH1` | 四字节标识，随后是七个网络字节序 32 位整数。依次为腕带令牌、控制版本、拍号、修订号、参考采样序号、目标时间差和下一拍参考时间差。最后两项为有符号微秒。 |
| UDP `BDS1` | 同样的长度。腕带按令牌和控制版本停止；多余字段置零。 |
| IMU 报文 `haptic` | 可选数组，依次为腕带令牌、已接收控制版本、实际驱动的拍号、驱动起止毫秒和运行标记。运行中结束字段为零。 |

分段升级使用上方烧录命令。回滚到 1.0.0 可以解压同名旧版固件包，从其目录使用分段参数执行。

## 软件验证

使用装有 Studio Python 依赖并能调用 GCC 的主机。第一条命令以原固件 C 代码构建主机测试库，第二条命令将同一份 C 代码的样本和探测报文送入已安装新版 APK 的 Android 模拟器。

```powershell
python android/tests/firmware_contract.py
python android/tests/emulator_smoke.py --serial emulator-5570 --library android/.tools/firmware-host.dll
```

模拟覆盖协议、发现、锁屏采集和停流行为。实际工作电流、温升、无线延迟与 GPIO 唤醒稳定性需要硬件测量，本次验收没有这些数据。
