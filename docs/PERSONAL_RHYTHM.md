# 个人运动节律基线算法（FPCA + GRU）

本文档是个人运动节律基线模块的总入口，涵盖算法架构、400 米跑步主模型结果、采集与时钟归档规范、代码索引及复现步骤。

> **相关文档**：[400 米开发数据集](../data/running_400m/README.md) · [FPCA + GRU 主模型说明](../models/running_400m_fpca_gru/README.md) · [对照实验与 LOPO 评估报告](../results/running_400m_baseline_study/REPORT.md)

## 一、算法方案与定位

系统采用**“赛前个人基线 + 赛中在线短期修正”**的两层架构，**选定 `FPCA + GRU` 作为主模型**；其余方法用于留出对照与冷启动过渡。

| 层级 | 主模型方案 | 对照 / 过渡方案 | 作用 |
| --- | --- | --- | --- |
| 第一层：赛前固定基线 | **FPCA（函数型主成分）** | `nodes`（五节点）、`point-median`、`mean`、`median` | 开跑/起跳前生成整轮步频/跳频参考曲线，写入 `rhythm_baseline.json` |
| 第二层：赛中在线修正 | **因果多步 GRU** | `recent-3`（最近三点残差）、`EWMA-decay`、`current-frequency` | 根据已确认的观测前缀修正未来短期预测（跑步 5 秒一窗，最多预测后续 30 秒） |

- **严格因果约束**：赛前基线只能使用当前轮次开始前已结束的历史轮次；赛中预测只使用发布时刻之前已确认的事件与缺口，迟到事件不影响已发布的历史预测。
- **冷启动策略**：
  - 无个人历史（0 轮）：优先提示采集首轮，或使用同运动、同计划、同鼓点条件的人群历史先验；
  - 仅有 1 轮个人历史：与人群先验收缩融合（默认 `shrinkage = 0.5`），建议先用固定基线或轻量修正过渡；
  - 满 2 轮及以上个人历史：启用 **`FPCA + GRU` 主模型**，跨日与跨人表现最稳。

## 二、400 米跑步开发集主模型结果

基于 4 名参与者（P01–P04）、每人 8 轮共 32 轮跨日 400 米跑步数据（`2026-12-01` 至 `2026-12-08` UTC，分析起跑后 90 秒、5 秒窗）：12 月 1–4 日拟合（16 轮）、12 月 5–6 日验证选参（8 轮）、12 月 7–8 日留出测试（8 轮），模型于 `2026-12-07T00:00:00+00:00` 冻结。

- **模型配置**：验证选定 **1 个 FPCA 主成分**（验证基线 MAE `2.647` 步/分）；GRU 选定 `xavier-orthogonal` 初始化、种子 23、最佳第 22 个 epoch（验证 MAE `1.531` 步/分）。
- **留出测试结果（MAE，单位：步/分）**：

| 评估口径 | 主模型 `FPCA + GRU` | 固定 FPCA 对照 | `recent-3` 对照 | `EWMA-decay` 对照 | `current-frequency` 对照 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 90 秒全发布点（下一 5s 窗 / 后续 30s） | **1.620 / 1.715** | 2.010 / 2.019 | 1.663 / 1.717 | — | 2.022 / 2.625 |
| 5–30s 公共发布点（下一 5s 窗 / 六时距平均） | **1.831 / 2.000** | 2.050 / 1.944 | 1.942 / 2.154 | 1.799 / 2.044 | 2.463 / 3.037 |
| 4 折 LOPO 2+ 轮个人历史（下一 5s 窗 / 六时距平均） | **2.060 / 2.206** | 2.262 / 2.255 | 1.873 / 2.262 | 1.955 / 2.306 | 2.098 / 2.725 |

> 完整分步长表（5s–30s）、赛前基线全对照（`mean`/`median`/`nodes`/`point-median`/1–3 成分 FPCA）及 LOPO 冷启动逐轮明细见 [对照实验与 LOPO 评估报告](../results/running_400m_baseline_study/REPORT.md)。

## 三、工作台采集、时钟与归档规范

### 采集操作
在工作台「采集」页填写匿名参与者编号（同一人保持相同编号），选择跳绳或跑步并填写计划长度（跳绳用跳数、跑步用秒）；采集自然节律时将鼓点设为「关闭」。点击「开始采集」后及时开始运动，动作结束后及时停采。

- 软件以**第一条确认动作的发生时刻**作为本轮运动起点；
- 跑步每 5 秒一个坐标（例如 360 秒计划输出 72 个点，400 米开发集截断前 90 秒输出 18 个点）；
- 提前停采只保留已覆盖段，跑步残窗只记录覆盖时长；到达计划位置后轮次标签按计划截断，接收器继续保存原始 IMU 直到点击「停止并保存」；
- 在「数据」页可回放任一已发布的短期预测，并导出轮次 JSON。

### 归档文件与字段

| 文件或字段 | 内容 |
| --- | --- |
| `imu_raw.csv` | 原始六轴、设备片段与设备时间、主机接收时间 |
| `rhythm_baseline.json` | 首包前写入的计划、赛前基线全曲线、模型版本、历史截点、纳入历史的轮次编号和节点支持量 |
| `rhythm_round.json` | 轮次归档，含结束原因、计划、采集条件、实际起点、原始索引、检测器、动作、频率、缺口和预测日志 |
| `actions` | 动作序号、发生时刻、确认可用时刻、连续段、设备片段及其原始时间、来源和质量 |
| `points` | 绝对跳数或窗末秒数、频率、有效覆盖时长、最近有效事件时刻、缺失原因 |
| `decisions` 与 `predictions` | 决策时钟、可见事件和缺口数，以及已发布的预测数组 |

### 时钟与缺失规则
- 同一设备片段使用设备时钟；设备重启按相邻包的主机到达时差接续轮次时钟，并保留断点。
- **跳绳**：跨段、跨缺口或超过 `1.5` 秒的间隔留空，从第 2 跳开始有频率观测。
- **跑步**：不重叠 5 秒窗，计算首末有效落脚间的步频，初始有效覆盖要求为 `3` 秒；跨段、采样缺口或窗内落脚长间隔留空，恢复后沿用本轮坐标和已发布历史。
- 停止时补确认的动作可用于事后测量，但预测日志严格保留发布当时的输入范围；运动起点、确认延迟和预测发布延迟均按采集时钟口径计算。

## 四、代码与产物索引

| 路径 | 职责 |
| --- | --- |
| `beatdance/personal_rhythm.py` | 轮次计划、频率量测、缺失规则、在线残差修正与 `ActiveRound` |
| `beatdance/rhythm_baseline.py` | 历史因果过滤、五节点基线（`nodes`）与 `mean`/`median`/`point-median` 对照、`start_round` 入口 |
| `beatdance/rhythm_fpca.py` | 按人均衡 FPCA 基底拟合、Ridge 跨轮系数预测与 `FunctionalBaseline` 序列化 |
| `beatdance/rhythm_online.py` | 公共因果发布点提取、多步残差 GRU 训练/推理与 `GRUForecast` 序列化 |
| `beatdance/rhythm_capture.py` | 采集期实时基线/预测接入与 `rhythm_baseline.json` / `rhythm_round.json` 读写 |
| `scripts/train_running_fpca_gru.py` | 400 米跑步 `FPCA + GRU` 主模型训练与冻结入口 |
| `scripts/replay_running_fpca_gru.py` | 加载已冻结 `fpca.json`、`gru.json` 和 `history/` 进行因果回放 |
| `scripts/evaluate_running_400m_controls.py` | 8 轮统一留出对照、分步长（5s–30s）评估与 4 折 LOPO 冷启动评估 |
| `scripts/personal_rhythm.py` | 合成 demo、通用框架评估（`--fpca` / `--gru`）与原始 `imu_raw.csv` 回放 |
| `tests/test_personal_rhythm.py` | 测量掩码、设备重启、因果截断与基线冷启动单元测试 |
| `data/running_400m/` | 400 米跑步开发集（4 人 × 8 轮，`2026-12-01`–`12-08`） |
| `models/running_400m_fpca_gru/` | 已冻结的 `fpca.json`、`gru.json`、`history/` 与训练配置/留出明细 |
| `results/running_400m_baseline_study/` | 同口径对照表、LOPO 汇总/逐轮 CSV 与中文研究报告 |

## 五、环境与复现命令

在仓库根目录执行。运行 GRU 训练、回放与完整对照需要 `.venv` 中安装 PyTorch（CPU 版即可）：

```powershell
.\.venv\Scripts\python.exe -m pip install torch --index-url https://download.pytorch.org/whl/cpu
```

### 1. 主模型训练与回放（400 米开发集）

```powershell
# 训练并冻结 FPCA + GRU 主模型
.\.venv\Scripts\python.exe -m scripts.train_running_fpca_gru data/running_400m/rhythm_archive models/running_400m_fpca_gru --fit-before 2026-12-05T00:00:00+00:00 --test-from 2026-12-07T00:00:00+00:00 --cold-start-rounds 400m-P01-01 400m-P01-02 400m-P02-01

# 使用冻结模型和历史回放 400m-P01-07 在第 30 秒发布的预测
.\.venv\Scripts\python.exe -m scripts.replay_running_fpca_gru --round-id 400m-P01-07 --at 30
```

API 调用方式：先通过 `FunctionalBaseline.load`、`GRUForecast.load` 和 `load_rounds(model_dir / "history")` 加载模型与历史，再传给 `beatdance.rhythm_baseline.start_round(..., baseline_model=fpca, online_model=gru)`。目标轮次的开始时间须不早于模型 `frozen_at`，且保持与训练组一致的运动、反馈组与时域设定（400 米开发组为 `running`、`400m-development`、已知 90 秒时域）。

### 2. 对照实验、合成评估、原始回放与单元测试

```powershell
# 生成 8 轮同切分对照、分步长对照与 4 折 LOPO 全部 CSV
.\.venv\Scripts\python.exe -m scripts.evaluate_running_400m_controls

# 个人节律核心单元测试
.\.venv\Scripts\python.exe -m unittest tests.test_personal_rhythm -v

# 合成数据验证（加 --gru 可同时训练对比两个 GRU）
.\.venv\Scripts\python.exe -m scripts.personal_rhythm demo .tmp/rhythm-demo
.\.venv\Scripts\python.exe -m scripts.personal_rhythm evaluate .tmp/rhythm-demo .tmp/rhythm-results --fit-before 2026-01-06 --test-from 2026-01-08 --synthetic --fpca

# 从原始 imu_raw.csv 按正式检测器回放（旧采集缺预先计划时加 --unknown-plan）
.\.venv\Scripts\python.exe -m scripts.personal_rhythm replay $raw $out --participant P001 --sport running --plan-length 60 --unknown-plan --start-s 23.5 --end-s 54.29 --annotations $labels
```

## 六、已知边界与后续扩展

1. **新用户前 1–2 轮冷启动**：4 折 LOPO 表明 `FPCA + GRU` 在用户拥有 2 轮及以上历史时表现最稳；0–1 轮历史下样本极少，GRU 多步预测容易过冲，工程落地时建议先以人群基线/固定 FPCA 过渡，第 3 轮起切入 `FPCA + GRU`。
2. **远端步长保守性**：在起跑前 30 秒发布预测时，`FPCA + GRU` 在近端 5–10 秒优势明显，20–30 秒外推误差略高于纯固定 FPCA，属小样本训练（15 轮）下的正常表现。
3. **数据与阈值扩展**：当前实测闭环基于 4 人 × 8 轮的 400 米跑步前 90 秒；跳绳的多轮跨日实采、更长距离跑步（如 800m / 360s 疲劳段）以及跑步 3 秒覆盖阈值与跳绳 1.5 秒中断阈值的独立录像校准，留待后续数据扩充时持续验证。
