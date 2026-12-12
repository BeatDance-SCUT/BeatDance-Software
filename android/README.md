# BeatDance Studio for Android

Android App 在本地运行 Studio 的 Python 算法、记录和作品库，并在 WebView 中加载 Studio 界面。Java 前台服务持有训练租约，使用 Android 音频轨播放训练节拍。复盘、编曲试听和 WAV 渲染沿用 Web Audio。手机端使用 Cloudflare Worker 同步，生产 API 为 `https://api.anota.best`。

## 子目录

| 目录 | 内容 |
| --- | --- |
| `app/` | Android App、手机内的 Studio 运行层及同步客户端 |
| `firmware/BeatDanceWristbandIdf/` | ESP32-S3 原生 ESP-IDF 固件、低功耗待机与 50 Hz 训练 |
| `firmware/BeatDanceWristband/` | Arduino 基线固件，供对照与回滚 |
| `worker/` | Cloudflare Worker、D1 迁移与 Wrangler 部署脚本 |
| `scripts/` | 从当前项目打包 Studio 算法、界面与示例 |
| `tests/` | 双端同步、录制回放、Android 模拟器与备份测试 |
| `delivery/` | 本次构建交付，包含 APK 与固件构建产物 |

## 构建

Android 构建使用 JDK 17、Android SDK Platform 37.0、Build Tools 36、Python 3.13、Node.js 和 npm。APK 包含 `arm64-v8a` 和 `x86_64`，最低 Android 10。PowerShell 在仓库根目录运行以下命令，`ANDROID_HOME` 指向本机 SDK。

```powershell
$env:BEATDANCE_PYTHON = (Get-Command python.exe).Source
.\android\gradlew.bat -p android :app:assembleDebug
```

APK 由 `android/app/build/outputs/apk/debug/app-debug.apk` 生成。本地验收包为 `delivery/BeatDance-Studio-debug.apk`，手机桌面显示 **BeatDance** 和紫底四条节拍柱图标。1.0.1 修复腕带配网权限，并在 Studio 页头提供腕带配网和云同步面板。它可覆盖安装使用相同调试签名的 1.0.0。Android Gradle 插件与 Python 运行时由 Gradle Wrapper 下载。构建所用的 TypeScript 安装优先复用桌面依赖，缺少依赖时安装到 `android/app/build/`。

1.0.2 修复 Cloudflare 拒绝旧版同步请求的问题，可覆盖安装使用同一调试签名的 1.0.1。

1.0.3 调整「我的节律画像」在手机窄屏上的标题、筛选和基线卡片布局。

Android 1.0.5 与 ESP-IDF 腕带固件 1.1.0 配套。训练页可独立开关腕带振动。首次使用默认关闭，选择保存在本机。开启后，每个预测主拍短振一次，可在鼓声静音、锁屏和离线时继续跟拍。旧腕带仍可采集和播放鼓声，训练页会提示振动需要新版固件。首页可发现待机腕带，准备页请求实时采样，退出后腕带回到低功耗待机。

新版固件面向 ESP32-S3 Super Mini 与 MPU6500/MPU9250。构建、保留配网记录的升级方法、回滚和软件验证命令见 [ESP-IDF 腕带固件](firmware/BeatDanceWristbandIdf/README.md)。Arduino 基线可用 Arduino CLI 和 ESP32 Arduino core 3.3.12 构建。

```powershell
arduino-cli compile --fqbn 'esp32:esp32:esp32s3:USBMode=hwcdc,CDCOnBoot=cdc' --output-dir android/delivery/firmware android/firmware/BeatDanceWristband
arduino-cli upload --fqbn 'esp32:esp32:esp32s3:USBMode=hwcdc,CDCOnBoot=cdc' -p COMx --input-dir android/delivery/firmware android/firmware/BeatDanceWristband
arduino-cli monitor -p COMx --config baudrate=115200
```

首次启动或运行中长按 BOOT 约 1.5 秒进入配网模式。在 App 的「腕带配网」中填写串口显示的 `BeatDance-xxxxxx` 和固定配网密码 `test1234`，再填写目标 Wi-Fi 或手机热点的名称和密码。要配置同一部手机的热点，发送配置前先关闭该热点，发送后再打开。腕带会轮流尝试最近配置的最多四个网络。

## 同步、迁移与控制台

App 的「云同步」支持注册、登录、恢复码、立即同步和按需下载训练采样。已有本机资料会在用户确认目标账号后并入云端。自动同步由系统安排，联网后可以选「立即同步」查看结果。每个本机资料库绑定一个云账号。需要切换到另一个账号时，可先导出个人备份，再清除 App 数据创建独立资料库。

桌面 Studio 在「设置」导出个人 ZIP。需要在手机重分析旧训练时，勾选「保留原始记录」。然后在 App「设置」选择该 ZIP 恢复个人资料。通过「云同步 → 按需下载训练采样」下载新机上的原始数据，再从运动记录或音乐工作室打开。

Wrangler 生产部署配置位于 `worker/`。`deploy.ps1` 复用或创建 `beatdance-studio` D1 与私有 `beatdance-studio-private` R2 桶，执行迁移并绑定 `api.anota.best`。首次部署产生的密码派生密钥需要跟随云端恢复一并保管。部署脚本生成的生产配置和本地密钥文件由 Git 忽略。

```powershell
wrangler whoami
pwsh -File android/worker/deploy.ps1
```

## 软件验收

先在 `android/worker/` 用 Wrangler 启动本地 Worker，再从仓库根目录运行测试。`AUTH_PEPPER` 示例仅用于本地模拟。

```powershell
wrangler d1 migrations apply beatdance-studio --local
wrangler dev --ip 127.0.0.1 --port 8791 --var AUTH_PEPPER:local-test-only
```

```powershell
$env:BEATDANCE_SYNC_TEST_URL = 'http://127.0.0.1:8791'
.\.venv\Scripts\python.exe -m unittest discover -s android/tests -v
.\.venv\Scripts\python.exe android/tests/firmware_contract.py
.\.venv\Scripts\python.exe android/tests/haptic_sim.py
.\.venv\Scripts\python.exe android/tests/emulator_smoke.py --serial emulator-5570
.\.venv\Scripts\python.exe android/tests/emulator_smoke.py --serial emulator-5570 --haptics
```

模拟器用例要求新版调试 APK 已打开首页，并通过 GCC 编译固件协议测试库。两种模式分别覆盖旧腕带和带振动的腕带。运行带振动标记的备份与云同步测试前，将 `BEATDANCE_PACKAGED_STUDIO` 指向 `android/app/build/generated/studio` 的绝对路径。[真机验收清单](验收清单.md)
