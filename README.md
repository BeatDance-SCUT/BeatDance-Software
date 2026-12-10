# BeatDance · 动随节拍

BeatDance 将 ESP32 腕带采集的六轴 IMU 信号转成跳绳和跑步事件。项目提供两个本机应用，共用 UDP 接收、录制存储、动作识别和节律算法。

| 应用 | 用途 | 无腕带体验 |
| --- | --- | --- |
| **Studio** | 运动节拍引导、单轮复盘、个人节律画像和音乐编曲。作品可导出为 WAV、MIDI 或可编辑作品包。 | 在“开始运动”试听合成示例。 |
| **Streamlit 工作台** | 采集与导入、人工标注、计数实验、算法对比和视频复核。 | 在“数据”创建合成流程示例，再用随附的数据集运行实验。 |

## 快速开始

在仓库根目录执行以下 PowerShell 命令。Windows 本机已验证 Python 3.13 和 Node.js 24。两个应用共用 Python 环境，Studio 前端构建还需要 Node.js 和 npm。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

### 启动 Studio

```powershell
npm --prefix beatdance/studio/web ci
npm --prefix beatdance/studio/web run build
.\.venv\Scripts\python.exe -m beatdance.studio
```

在 Edge 或 Chrome 打开 [Studio 首页](http://127.0.0.1:8765)。已有前端构建产物时，可直接运行最后一条命令。登录后选择跳绳或跑步、连接腕带并设置本轮目标。首次初始化本机管理员时，在启动命令后加上 `--setup-admin`，随后在账户页使用终端显示的一次性码。[账户、运动和备份操作](docs/iterations/Studio本机开发与验收.md)

### 启动工作台

```powershell
.\.venv\Scripts\python.exe -m streamlit run infra_app.py
```

Windows 也可双击 `start.bat`，然后打开终端显示的地址。跳绳计数的实时采集和离线回放共用 Loss Longer。跑步采集使用右腕 IMU，可查看步数、步频、摆臂圈数和摆频。[工作台操作](docs/INFRA.md) · [计数实验台](docs/COUNTING_LAB.md)

### 连接腕带

让电脑和 ESP32 接入可互通的 Wi-Fi。默认数据端口为 UDP `5005`，支持自动发现的固件使用 UDP `5006`。同一台电脑上，请在一个应用中完成监听和录制，再切换到另一个应用。可用已保存的采集向本机端口回放数据，验证接收流程。[UDP 采集、回放与排查](docs/RUNNING.md#udp-实时采集)

## 仓库结构

| 位置 | 职责 |
| --- | --- |
| `beatdance/` | UDP 接收、录制读写、动作检测、事件评估和节律模型 |
| `beatdance/studio/` | Studio 启动命令、HTTP/WebSocket 服务和 `web/` 前端源码 |
| `beatdance/workbench/` | 工作台页面、数据集管理、离线实验和视频复核 |
| `data/`、`models/`、`results/` | 采集与示例、模型、评估和验收归档 |
| `scripts/`、`tests/`、`docs/` | 回放与研究工具、自动化测试、开发与使用文档 |

`infra_app.py` 是 Streamlit 启动入口。离线工具使用 `python -m beatdance.workbench.<模块>`，原有 `infra.demo`、`infra.experiments` 和 `infra.counting_lab` 命令也可使用。[模块导航](docs/REPOSITORY_LAYOUT.md)

## 数据与结果

- **腕带采集**按批次保存在 `data/recordings/`。每批的 `imu_raw.csv` 和 `session.json` 与派生分析分开保存。目录内含已纳入 Git 的样本，新采集也会出现在 Git 状态中，提交时请按批次选择。[数据目录](data/README.md) · [数据格式](docs/DATA_FORMAT.md)
- **本机工作区**包括 `data/studio/` 下的账户和普通用户录制，以及 `data/annotations/`、`data/datasets/` 下的工作台标注与数据集快照。这些目录由 Git 忽略，使用应用导出或单独备份。[Studio 备份与恢复](docs/iterations/Studio本机开发与验收.md#备份迁移与回退)
- **实验结果**集中在 `results/`。本机实验、计数批次和复盘输出默认由 Git 忽略。版本化归档包含历史计数核对图、节律模型评估和 Studio 验收结果。[结果目录](results/README.md) · [个人运动节律](docs/PERSONAL_RHYTHM.md)

## 回归测试

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
node --test tests/video_review_browser.test.cjs
```

Python 用例覆盖 UDP、采集、算法和本机应用流程。Studio 端到端测试需要先构建前端、启动独立测试工作区，并配置 Playwright。[Studio 浏览器测试](docs/iterations/Studio本机开发与验收.md#验收范围) · [项目阶段报告](docs/reports/README.md)
