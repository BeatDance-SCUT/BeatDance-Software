# BeatDance · 动随节拍

BeatDance 接收 ESP32 腕带的六轴 IMU 数据，识别跳绳和跑步动作。Studio 用动作驱动音乐，并保存运动记录、节律画像和作品。Streamlit 工作台用于实验采集、人工标注、计数对比和视频复核。

## 安装 Python 依赖

在软件仓库根目录运行。已有可用的 `.venv` 时可复用。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

## 启动 Studio

首次构建需要在终端可用的 Node.js 和 npm。启动后在 Edge 或 Chrome 打开 [Studio 首页](http://127.0.0.1:8765)。

```powershell
npm --prefix beatdance/studio/web ci
npm --prefix beatdance/studio/web run build
.\.venv\Scripts\python.exe -m beatdance.studio
```

已有 `node_modules` 时，可用 `node beatdance/studio/web/node_modules/typescript/bin/tsc -p beatdance/studio/web/tsconfig.json` 直接构建。已有构建产物时可直接运行启动命令。

- **开始运动**可免登录试听合成示例。登录后可进入跳绳或跑步准备页，连接腕带、设置本轮目标并录制。两项运动均支持连续引导及动作跟随。
- **运动记录**可查看单轮复盘、回听和选段。**节律画像**可按运动回看历史，与符合条件的个人趋势对照。
- **音乐工作室**（`/studio`）可从内置素材或兼容的运动记录试编曲。**我的音乐**（`/works`）可管理作品版本，导出 WAV、MIDI 或可编辑作品包。

首次初始化管理员时给启动命令加 `--setup-admin`，在账户页使用终端显示的一次性码。腕带连接、个人备份和整库恢复步骤见 [Studio 本机使用与验收](docs/iterations/Studio本机开发与验收.md)。

## 启动采集与算法工作台

```powershell
.\.venv\Scripts\python.exe -m streamlit run infra_app.py
```

工作台有采集、数据、标注、实验、对比、视频复核和算法实验台七页。首次可在“数据”创建合成六轴示例和标注，跑通无硬件流程。跳绳实时计数与回放共用 Loss Longer。跑步模式使用右腕 IMU，输出步数、步频、摆动圈数和摆频。[工作台操作](docs/INFRA.md) · [计数实验台](docs/COUNTING_LAB.md)

实体采集默认使用 UDP 数据端口 `5005`。支持自动发现的固件使用 `5006` 发出发现请求。同一台电脑上应避免 Studio、工作台及硬件诊断工具同时监听这些端口。录视频时拍清工作台上的批次、启动片段与采集时间，再用明显动作校准录像和波形。[运行与排查](docs/RUNNING.md#udp-实时采集)

## 数据与验证

- **运动数据。** 工作台与管理员采集可使用 `data/recordings/`，Studio 普通账户使用自己的录制目录。原始 `imu_raw.csv` 与 `session.json`、派生分析分开保存。`data/recordings/` 下已有版本化样本，新采集也会出现在 Git 状态中，按需单独备份并选择可提交的批次。[数据目录](data/README.md) · [数据格式](docs/DATA_FORMAT.md)
- **个体节律。** 工作台使用五节点赛前基线和近期残差预测。Studio 用个人历史和最近三次现场节律观测支撑引导，400 米 FPCA + GRU 提供独立的人群参考预测。[个人运动节律](docs/PERSONAL_RHYTHM.md)
- **验证范围。** 本机回归覆盖 UDP、采集和界面流程。真机到扬声器的延迟、独立录像准确率和不同参与者的现场引导效果仍需实测。[Studio 个人基线与渐进引导验收](docs/iterations/Studio个人基线与渐进引导验收.md) · [阶段报告](docs/reports/README.md)

```powershell
# Python 回归
.\.venv\Scripts\python.exe -m unittest discover -s tests -v

# 本机 UDP 回放
.\.venv\Scripts\python.exe -m scripts.replay_capture --speed 10
```

模块、脚本、数据和测试位置见 [仓库导航](docs/REPOSITORY_LAYOUT.md)。
