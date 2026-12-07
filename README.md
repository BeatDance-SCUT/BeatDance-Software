# BeatDance — IMU 跳绳与跑步运动监测软件

采集页面新增大字“采集时间”，显示最近已保存样本的 CSV `time`、批次号和启动片段。录视频时先拍清屏幕，再连续拍动作，末尾再拍一次，便于粗对齐；约 0.5 秒的页面刷新周期及网络、渲染延迟不适合直接作为逐次动作真值，需结合明显动作校准。断流或停止时读数保留在最后样本。

## 跳绳编曲台

第 1 期可用本地跳绳记录或合成示例生成底鼓、踩镲与 C 大调旋律和伴奏，跟随拍灯试听动作版、固定速度版、固定音色版，并下载 WAV 和事件日志。关闭「旋律与和声」可试听和导出纯鼓点。

```powershell
npm --prefix beatdance/studio/web ci
npm --prefix beatdance/studio/web run build
.\.venv\Scripts\python -m beatdance.studio
```

在 Edge 或 Chrome 中打开 [本机编曲台](http://127.0.0.1:8765)。前端构建后可离线试听示例，登录后可录制跳绳和跑步、保存作品并查看个人节律画像。旧工作区归入本机 `admin`。首次初始化时，在启动命令后加 `--setup-admin`，使用终端显示的一次性码设置密码。[本机开发与验收](docs/iterations/Studio本机开发与验收.md)

## 正式采集与算法工作台

“视频复核”页支持选择本地视频、输入视频时刻与屏幕采集时间进行单点对齐（可选首尾两点校正漂移），并排同步播放视频和带计数事件的波形。支持慢放、按指定秒数步进、点击波形跳转、前后事件定位、人工疑似漏计／多计记录及 JSON／CSV 导出恢复；可下载独立 HTML 离线复核。详见 [视频复核操作](docs/INFRA.md#视频复核)。

`infra_app.py` 是采集与算法工作台入口，提供采集、数据、标注、实验、对比、视频复核和算法实验台七个页面。

```powershell
.\.venv\Scripts\python -m streamlit run infra_app.py
```

“数据”页可一键创建明确标记的合成六轴示例、标注和数据集，完成无硬件流程验证。支持标注版本、固定数据集引用、参数实验、事件匹配评估、失败片段定位及 HTML／CSV／JSON 导出。完整演示、CLI 和数据契约见 [Infra 使用说明](docs/INFRA.md)。旧 `app.py` 入口已移除；采集统一使用工作台的“采集”页。

**Loss Longer（`loss_longer`）是当前唯一跳绳计数算法。** 实时采集、停止后分析、视频复核和实验共享设备时间逐包计数核心。算法实验台用于比较 Loss Longer 参数，支持一维扫描、事件配对与视频同步复核。详见 [算法说明](docs/LOSS_LONGER.md) 与 [计数实验台](docs/COUNTING_LAB.md)。保存的历史实验仍可浏览和对比。

采集与后续离线复核均在同一工作台完成。

软件接收 ESP32 的六轴 IMU UDP v1 JSON，先保存 CSV，再按所选采集模式逐包计数。跳绳模式显示 Loss Longer 累计计数。跑步模式使用右腕 IMU，显示累计步数、步频、右臂摆动圈数和摆频。停止后可在“数据”页查看整批跑步结果并下载事件 CSV。

填写匿名参与者与计划长度后，采集页可显示运动前的个人节律基线和运动中的短期预测。见[个人运动节律使用与评估](docs/PERSONAL_RHYTHM.md)。

## 快速启动

在仓库根目录执行：

```powershell
python -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements.txt
.\.venv\Scripts\python -m streamlit run infra_app.py
```

已有环境可直接执行最后一条。默认进入“采集”页，选择跳绳或跑步模式，填写监听地址 `0.0.0.0`、UDP 端口 `5005`、匿名参与者、佩戴位置与备注，点击“开始采集”。确认采集时间和样本数增加后再开始动作。结束点击“停止并保存”，在“数据”页查看历史记录。采集期间保持页面打开，切换页面会结束采集。

录视频时先拍清批次、片段与采集时间，并录下明显同步动作；同步动作排除在正式计数区间外。原始 CSV、批次信息与原视频需另行备份。旧分析 CSV 可在“数据”页的专用区域查看。

硬件与电脑需要连接可互通的同一局域网。点击“开始采集”后，更新后的 ESP32 固件会通过 UDP `5006` 自动发现电脑和实际数据端口（默认 `5005`）。完整步骤及排查见 [运行说明](docs/RUNNING.md)。

## 文件放在哪里

| 位置 | 内容 |
| --- | --- |
| `infra_app.py`、`infra/` | 采集、历史数据、标注、实验与视频复核 |
| `beatdance/counting.py` | Loss Longer 计数工厂和回放接口 |
| `beatdance/studio/` | 运动编曲台、现场演奏、档案、作品库与导出 |
| `beatdance/running_rhythm.py`、`beatdance/running_steps.py` | 右腕跑步步数和摆臂节律检测 |
| `beatdance/` | UDP 接收、CSV 处理、信号分析和统一路径 |
| `scripts/` | UDP 回放、质量检查及真值工具 |
| `tests/` | UDP、CSV、算法和界面回归 |
| `data/examples/` | 版本管理的模拟 CSV 示例 |
| `data/recordings/` | 按 UTC 日期和唯一批次保存采集数据 |
| `results/experiments/` | 每配置的独立实验、事件、评分与来源 |
| `results/counting_batches/`、`results/counting_reviews/` | 批次问题与配置、复盘结论及报告；本地备份并检查 Git 状态 |
| `results/algorithm_baseline/` | 原项目的算法结果与结果图 |
| `docs/` | 运行说明、数据格式和文件导航 |
| `docs/reports/phase_1/`、`phase_2/` | 原有中英文阶段报告和截图 |

完整文件树和旧路径对照见 [仓库结构](docs/REPOSITORY_LAYOUT.md)，报告逐项索引见 [阶段材料](docs/reports/README.md)。

## 数据归档

每次开始新采集自动创建一个独立目录：

```text
data/recordings/YYYY-MM-DD/HHMMSS_微秒_随机编号/
├── imu_raw.csv                # 完整已接受原始六轴样本
├── session.json               # 参与者、采集模式、动作标签、备注和质量统计
├── analysis_magnitude.csv     # 跳绳模式停采后生成
└── running_events.csv         # 跑步模式停采后生成
```

原始数据和派生分析分开保存。采集批次默认不进入 Git，需单独备份。字段、单位、标签和机器学习使用建议见 [数据格式](docs/DATA_FORMAT.md)。

## 开发命令

```powershell
# 自动回归
.\.venv\Scripts\python -m unittest discover -s tests -v

# 本机 UDP 回放
.\.venv\Scripts\python -m scripts.replay_capture --speed 10
```

## 验证范围

当前已有三段开发录像逐包回放、本机 UDP 和界面流程验证。实物端到端延迟与独立留出录像准确率待验证。

跑步模式使用仓库内的开发录制完成本机 UDP 和界面回归。3,043 包回放输出 74 步和 34 个完整右臂摆动周期。复现步骤和验证范围见 [跑步模式](docs/RUNNING.md#跑步模式)。
