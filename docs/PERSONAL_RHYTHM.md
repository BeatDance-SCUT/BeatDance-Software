# 个人运动节律基线与在线预测

运动前冻结本轮参考曲线，运动中用截至发布时已确认的动作预测接下来一段。历史轮次须在本轮开始前结束。迟到的动作可以进入后续计算，已发布的预测保留当时的输入和结果。

## 一、工作台、Studio 与 400 米研究

| 场景 | 运动前 | 运动中 |
| --- | --- | --- |
| Streamlit 工作台 | 填写参与者和计划长度后，以可比历史生成五节点基线。个人历史少时可用条件匹配的人群先验。 | 用最近三点有效残差修正短期预测。 |
| Studio | 固定目标下冻结同账号的相近长度历史趋势，优先匹配佩戴条件。复盘与画像也可按有效运动进度对照可比历史。 | 连续引导使用个人历史和最近三次现场节律观测。400 米预设另提供随仓 FPCA + GRU 的人群参考预测。 |
| 400 米离线研究 | 用 FPCA 根据已有轮次生成起跑后前 90 秒的基线。 | 训练好的多步 GRU 用已确认的步频窗修正后续预测，5 秒一窗，最多向后 30 秒。 |

冷启动时，工作台按运动、计划长度和反馈条件匹配历史。无适用历史时先采集首轮。Studio 按当前账号的可用记录生成个人趋势，随仓 400 米人群参考使用独立的预测口径。

[Studio 个人基线与渐进引导验收](iterations/Studio个人基线与渐进引导验收.md) · [400 米开发数据](../data/running_400m/README.md) · [冻结模型与回放](../models/running_400m_fpca_gru/README.md) · [对照与 LOPO 评估](../results/running_400m_baseline_study/REPORT.md)

## 二、400 米跑步开发集结果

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
| `beatdance/rhythm_capture.py` | 工作台实时基线和预测接入，读写 `rhythm_baseline.json`、`rhythm_round.json` |
| `beatdance/studio/live_rhythm.py`、`trend_baseline.py` | Studio 现场节律观测、个人历史趋势、固定目标归档和 400 米研究参考 |
| `scripts/train_running_fpca_gru.py` | 400 米跑步 `FPCA + GRU` 主模型训练与冻结入口 |
| `scripts/replay_running_fpca_gru.py` | 加载已冻结 `fpca.json`、`gru.json` 和 `history/` 进行因果回放 |
| `scripts/evaluate_running_400m_controls.py` | 8 轮统一留出对照、分步长（5s–30s）评估与 4 折 LOPO 冷启动评估 |
| `scripts/personal_rhythm.py` | 合成 demo、通用框架评估（`--fpca` / `--gru`）与原始 `imu_raw.csv` 回放 |
| `tests/test_personal_rhythm.py` | 测量掩码、设备重启、因果截断与基线冷启动单元测试 |
| `data/running_400m/` | 400 米跑步开发集（4 人 × 8 轮，`2026-12-01`–`12-08`） |
| `models/running_400m_fpca_gru/` | 已冻结的 `fpca.json`、`gru.json`、`history/` 与训练配置/留出明细 |
| `results/running_400m_baseline_study/` | 同口径对照表、LOPO 汇总/逐轮 CSV 与中文研究报告 |

## 五、环境与复现命令

在仓库根目录执行。随仓 GRU 权重可用 NumPy 运行，包括 Studio 预设和命令行回放。训练 GRU 或重算四折留人评估时需在相同环境安装 PyTorch，CPU 版即可。

```powershell
.\.venv\Scripts\python.exe -m pip install torch --index-url https://download.pytorch.org/whl/cpu
```

### 1. 主模型训练与回放（400 米开发集）

```powershell
# 在独立目录训练并冻结 FPCA + GRU
.\.venv\Scripts\python.exe -m scripts.train_running_fpca_gru data/running_400m/rhythm_archive .tmp/running_400m_fpca_gru --fit-before 2026-12-05T00:00:00+00:00 --test-from 2026-12-07T00:00:00+00:00 --cold-start-rounds 400m-P01-01 400m-P01-02 400m-P02-01

# 使用冻结模型和历史回放 400m-P01-07 在第 30 秒发布的预测
.\.venv\Scripts\python.exe -m scripts.replay_running_fpca_gru --round-id 400m-P01-07 --at 30
```

API 调用方式：先通过 `FunctionalBaseline.load`、`GRUForecast.load` 和 `load_rounds(model_dir / "history")` 加载模型与历史，再传给 `beatdance.rhythm_baseline.start_round(..., baseline_model=fpca, online_model=gru)`。目标轮次的开始时间须不早于模型 `frozen_at`，且保持与训练组一致的运动、反馈组与时域设定（400 米开发组为 `running`、`400m-development`、已知 90 秒时域）。

### 2. 对照实验、合成评估、原始回放与单元测试

```powershell
# 复现留出对照和四折 LOPO，将 CSV 写入临时目录
.\.venv\Scripts\python.exe -m scripts.evaluate_running_400m_controls --output .tmp/running_400m_controls

# 个人节律核心单元测试
.\.venv\Scripts\python.exe -m unittest tests.test_personal_rhythm -v

# 合成数据验证（加 --gru 可同时训练对比两个 GRU）
.\.venv\Scripts\python.exe -m scripts.personal_rhythm demo .tmp/rhythm-demo
.\.venv\Scripts\python.exe -m scripts.personal_rhythm evaluate .tmp/rhythm-demo .tmp/rhythm-results --fit-before 2026-01-06 --test-from 2026-01-08 --synthetic --fpca

# 从原始 imu_raw.csv 按正式检测器回放（旧采集缺预先计划时加 --unknown-plan）
.\.venv\Scripts\python.exe -m scripts.personal_rhythm replay $raw $out --participant P001 --sport running --plan-length 60 --unknown-plan --start-s 23.5 --end-s 54.29 --annotations $labels
```

## 六、已知边界与后续扩展

1. **新用户冷启动。** 四折留人评估中，FPCA + GRU 在 0、1、2+ 轮个人历史时分别可评分 0/4、2/4、23/24 轮。2+ 轮组的六时距平均 MAE 在表列方法中最低，下一窗 MAE 则由其他对照取得。这些分组用于解释开发集结果。
2. **不同预测时距。** 在起跑后 5–30 秒的公共发布点上，FPCA + GRU 的下一窗 MAE 为 1.831 步/分，固定 FPCA 为 2.050。六时距平均 MAE 分别为 2.000 和 1.944 步/分。
3. **数据范围。** 现有 400 米结果来自 4 人各 8 轮的前 90 秒数据。跨日跳绳、更长距离跑步、测量阈值的独立录像校准以及实物引导效果仍待验证。
