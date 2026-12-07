# 个人运动节律

在工作台「采集」页填写匿名参与者，选择跳绳或跑步，再填写计划长度。跳绳用跳数，跑步用秒。采集自然节律时把鼓点设为「关闭」。点击「开始采集」后再开始运动。页面会先显示整轮固定基线。冷启动时页面显示采集提示，或者使用同运动、同计划、同鼓点条件的人群历史。采集时追加的短期预测会单独显示。

用同一个匿名编号记录同一个人。软件把第一条确认动作的发生时刻作为本轮运动起点，采集开始后请及时开始运动，动作结束后及时停采。跑步每 5 秒一个坐标，360 秒计划输出 72 个点。提前停采只保留覆盖段，跑步残窗只记录覆盖时长。到达计划位置后，轮次标签按计划截断，接收器继续保存原始采集，直到点击「停止并保存」。在「数据」页打开采集，可回放任一已发布的短期预测，并导出轮次 JSON。

## 时钟与归档

| 文件或字段 | 内容 |
| --- | --- |
| `imu_raw.csv` | 原始六轴、设备片段和时间、接收时间 |
| `rhythm_baseline.json` | 首包前写入的计划、全曲线、模型版本、历史截点、纳入历史的轮次编号和节点支持量 |
| `rhythm_round.json` | 轮次归档，含结束原因、计划、采集条件、实际起点、原始索引、检测器、动作、频率、缺口和预测日志 |
| `actions` | 动作序号、发生与确认可用时刻、连续段、设备片段及其原始时间、来源和质量 |
| `points` | 绝对跳数或窗末秒数、频率、有效覆盖、最近有效事件时刻、缺失原因 |
| `decisions` 与 `predictions` | 决策时钟、可见事件和缺口数，以及已发布的预测数组 |

同一设备片段使用设备时钟。设备重启按相邻包的主机到达时差接续轮次时钟，保留断点。跳绳跨段、跨缺口或超过 1.5 秒的间隔留空，从第二跳开始有观测。跑步使用不重叠的 5 秒窗，计算首末有效落脚间的步频，初始覆盖要求为 3 秒。出现跨段、采样缺口或窗内落脚长间隔时留空。恢复后沿用本轮的位置和已发布的历史。覆盖阈值和跳绳中断阈值仍需用独立录像校准。

实时窗口只使用已经确认的事件。迟到的事件可以影响以后发布的结果。停止时补确认的动作可用于事后测量，预测日志保留发布当时的输入范围。运动起点、确认延迟和表中的预测发布延迟均在采集时钟口径下计算。

## 复现

在软件仓库根目录运行。`demo` 可重复生成固定随机种子的动作事件和节律曲线，用于验证算法与时间切分。

~~~powershell
.\.venv\Scripts\python -m scripts.personal_rhythm demo .tmp/rhythm-demo
.\.venv\Scripts\python -m scripts.personal_rhythm evaluate .tmp/rhythm-demo .tmp/rhythm-results --fit-before 2026-01-06 --test-from 2026-01-08 --synthetic --fpca
~~~

离线训练 GRU 时，在可导入 PyTorch 的 Python 环境中向上述 `evaluate` 命令加 `--gru`。跳绳与跑步各训练两个模型，分别读完整前缀和最近三点。报告包含固定基线、延用当前频率、最近三点残差、两个 GRU 的同条件对照。评估输出包括留出轮叠图、按轮、按人和按日期的基线误差，以及在线逐预测步长的误差和有效覆盖。`--fit-before` 与 `--test-from` 均为 UTC 日期，分别指定拟合截止与最终检验开始。合成评估用 `--synthetic`，实采归档默认组只评关闭鼓点的已知计划轮次。用 `--feedback` 可指定独立的鼓点组。

已有采集可从 `imu_raw.csv` 按正式检测器回放。可选 `--annotations` 提供对应的视频事件标注 JSON，`--start-s`、`--end-s` 指定实际运动的设备时钟边界。旧文件缺少预先记录的计划时，加 `--unknown-plan` 并给出预先设定的回放范围。此类轮次用于检查测量链路。已知计划的评估只接收有可比计划信息的归档。

~~~powershell
.\.venv\Scripts\python -m scripts.personal_rhythm replay $raw $out --participant P001 --sport running --plan-length 60 --unknown-plan --start-s 23.5 --end-s 54.29 --annotations $labels
~~~

默认运行五节点基线加最近三点残差修正。均值水平线、中位水平线和逐点中位数用于留出对照。节点缺少后段支持时，沿用最后一个受支持节点的估计，并在结果中标明起点。FPCA 和 GRU 输出可通过 `FunctionalBaseline.load` 和 `GRUForecast.load` 读取，分别传给 `beatdance.rhythm_baseline.start_round` 的 `baseline_model` 或 `online_model`。GRU 文件记录适配的基线类型。两类研究模型都需要早于目标轮的冻结版本。现有开发录像可复核测量，跨日个人预测的精度仍需有预先登记计划的独立运动轮次验证。

## 400 米开发集的 FPCA + GRU

仓库包含 [400 米数据集](../data/running_400m/README.md)和[已选模型](../models/running_400m_fpca_gru/README.md)。训练入口为 `scripts.train_running_fpca_gru`。传入轮次归档与输出目录，并用 `--fit-before` 与 `--test-from` 指定 UTC 日期边界。默认分析起跑后 90 秒。FPCA 的基底来自拟合轮次，主成分数由验证轮选择。GRU 的训练残差使用各轮开跑前已结束的历史。通过 `--cold-start-rounds` 指定的早期轮次从第一个已确认的有效步频窗口开始训练。

输出包括 `fpca.json`、`gru.json`、`history/` 和初始化对照表。回放可用 `load_rounds(model_dir / "history")` 加载历史，再将两份已加载模型传给 `start_round`。使用训练组的运动、反馈和预测时域，设置晚于模型冻结点的开始时间。对于 400 米开发组，使用跑步、`400m-development`、已知 90 秒分析时域。历史包只包含估计个人 FPCA 系数所需的轮次和步频标签。
