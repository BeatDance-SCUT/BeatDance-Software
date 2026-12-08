# BeatDance Studio 中期答辩：产品架构与个人基线算法总览

> **文档定位**：本文档面向中期答辩汇报，系统梳理 BeatDance Studio 的端到端产品逻辑、算法架构与实证结果，并明确区分**「主线已实施（`main`）」**与**「下一阶段闭环智能引导设计（`feat/smart-guidance`）」**。

---

## 一、产品定位与整体系统逻辑

BeatDance Studio 围绕**“以单次真实运动为核心、以音乐主拍守住听觉连贯性、以个人历史基线支撑个体化引导与复盘”**展开，覆盖跳绳与跑步两项运动：

![BeatDance Studio 双层基线与渐进连续引导系统架构](figures/fig1_system_architecture.svg)

| 生命周期阶段 | 已实施能力（`main` 主线） | 演进设计（`feat/smart-guidance` 分支） |
| --- | --- | --- |
| **1. 准备与意图设定** | 运动选择（跳绳/跑步）、自由 vs 定目标（时长/距离/跳数，个人历史配速/跳频换算）、引导模式选择、**引导强度三档（`follow` / `match` / `push`）** | 将强度意图直接映射至闭环控制器的期望目标速度与编曲能量策略 |
| **2. 赛前基线冻结** | 仅读取 `started < cutoff` 且 `include_in_baseline = 1` 的同协议历史，拟合两阶段 FPCA 先验并冻结 `prior_baseline` 至 `Take.snapshot` | 同左（严格保持因果边界，杜绝未来信息泄露） |
| **3. 运动中实时引导** | 单事件源检测 + `MotionBoundsTracker`；旁路 `LiveRhythm` 每 5 秒/5 跳预测；三段式连续时钟（`listening → settling → guiding ↔ break_hold`），预测持续掉速时底鼓 `+0.10` 托底 | 在乐句边界计算**锁相度 $R$、有符号相位 $\bar{\phi}$、速度顺应度 $g$、MAD 稳定性**，执行四象限「试探—观察—决策」闭环 |
| **4. 结束与基线准入** | 结束时自主勾选是否纳入基线；`/review` 支持事后切换纳入状态与一键体感反馈（偏慢/刚好/偏快）；自动归档 `rhythm_baseline.json` 与 `rhythm_round.json` | 收集闭环引导响应日志与主观反馈，服务下一阶段轻量 MPC / 个人参数适配 |
| **5. 非运动态基线画像** | `/rhythms` 顶部展示**「我的当前基线」独立看板**（巡航基线、Q25–Q75 区间、冷启动进度、近期趋势）；支持真实时间轴与 0%–100% 有效进度轴对照 | 同左，并持续沉淀同协议真机数据用于激活端侧 Residual-GRU |

---

## 二、感知与有效运动边界层

1. **硬件与时钟同步**：ESP32 腕带通过 UDP 5005 发送六轴 IMU 流；`PacketClock` 处理设备重启分段，`DeviceClockFit` 以最近 80 帧的 10% 分位偏移估计主机单调时钟映射与抖动。
2. **单次动作检测**：
   - **跳绳**：`RhythmReplay`（Loss Longer 算法）识别过零与起跳落地，支持轻重挥校准映射音色亮度；
   - **跑步**：`RunningRhythmCounter` 同时提取单步落脚（`step`）与摆臂周期（`arm`），`RunningDistanceEstimator` 结合身高/校准步幅估计实时距离与有效距离。
3. **有效运动边界（`MotionBoundsTracker`）**：统一识别真实起动点 `effective_start_s`、停顿/绊绳/断流区间 `pauses` 与有效结束点 `effective_end_s`，确保：
   - 试动、停顿与信号空白不污染有效时长与频率统计；
   - 跳绳 `recorded_jump_round` 保留原始确认可用时刻（`available_s`），用于严格因果回放。

---

## 三、双层个人基线体系

### 3.1 运动前与运动中：两阶段 FPCA + EWMA / Residual-GRU

为解决传统单阶段模型在**跨时长、自由运动、0–1 轮冷启动**下的失效问题，主线已升级为两阶段分解架构（`beatdance/rhythm_fpca.py`、`beatdance/rhythm_online.py`）：

1. **赛前两阶段 FPCA（`RunningFPCA` / `JumpFPCA`）**：
   - 将节律拆解为 **巡航水位（`cruise`） + 起动段偏移（`start`） + 中后程归一化形态（`body`）**；
   - 结合 **45 天时间衰减权重**、**目标长度相似度核**与 **样本量贝叶斯收缩**（$\alpha = n_{\text{eff}} / (n_{\text{eff}} + \lambda)$），在 0 轮、1 轮、2+ 轮历史间平滑过渡，100% 支持自由运动与任意 60–3600 秒/30–2000 跳目标。
2. **运动中在线残差预测**：
   - 基础层：`RunningEWMA` / `JumpEWMA` 对偏离赛前基线的当前残差做指数平滑与衰减外推；
   - 增强层：纯 NumPy `GRUForecast`（推理最大绝对误差 $2.38 \times 10^{-7}$ vs PyTorch）对 EWMA 残差做受门控微调：
     $$\Delta_{\text{GRU}} = 0.1 \times \text{gate}(\text{reliability}) \times \tanh(\text{GRU}(x_t, c))$$
   - **协议隔离与降级保护**：`trend_baseline.py` 强制要求同协议（`studio-guide` / `studio-motion`）配对权重（`fpca.json + gru.json`）。当前仓库仅含 `400m-development` 与 `off` 离线研究数据，因此正式端当前安全运行在 **现场个人 FPCA + EWMA**，待积累足够同协议真机数据后可无缝激活 GRU。

### 3.2 复盘、画像与基线准入控制

1. **有效进度趋势带（`trend_baseline.py`）**：按本轮有效长度的 `0.70–1.35×` 筛选历史（优先同佩戴），剔除停顿和断流后投影到 21 个有效进度点（0%–100%，跨断点不插值），满 3 轮输出 Q25–Q75 区间带与前/中/后三段偏差；跑步 0 历史且 70–130 秒时提供只读 `400 米人群参考`。
2. **显式基线准入控制（`include_in_baseline`）**：
   - 原始 `imu_raw.csv` 与 `rhythm_round.json` 始终完整留存；
   - 运动结束时用户可取消“纳入个人基线”（如热身、测试、状态异常），复盘页 `/review` 支持随时事后切换；
   - `/rhythms` 顶部独立看板实时汇总当前巡航基线、Q25–Q75 区间、纳入/排除轮次与近期变化。

---

## 四、三段式连续音乐时钟与引导强度

**架构铁律**：*基线与在线预测只作决策大脑，发声拍线始终由独立连续音乐时钟守住。*

1. **`listening → settling`（起动入拍）**：利用冻结基线中位数 $\pm 35\%$ 收窄合法间隔窗，抑制半频/倍频误锁，在下一未来拍无感起乐。
2. **`settling`（柔性磨合，1–2 个乐句）**：每小节边界最多调整 $\le 4\text{ BPM}$，自然追上用户加速后的巡航速度；和声、低音与旋律随前 4 小节逐步铺开。
3. **`guiding ↔ break_hold`（稳定引导与断流保拍）**：小节边界限幅 $\le 2\text{ BPM/bar}$；停顿、绊绳或腕带断流期间音乐主拍连续不停；恢复后沿原拍线无感接回。
4. **引导强度设定（`follow` / `match` / `push`）**：在开练前由用户显式指定意图（不参考过往基线 / 贴合个人基线 / 轻度超越基线），为闭环智能引导提供约束边界。

---

## 五、实测与基准验证结果

### 5.1 400 米跑步两阶段基准（`results/running_twostage_benchmark/`）

![400 米跑步两阶段基线与在线预测基准测试结果](figures/fig2_running_twostage_benchmark.svg)

- **时间留出测试（8 轮）**：两阶段 FPCA + Residual-GRU 取得最低误差（下一 5s 窗 **1.761** 步/分，5–30s 均值 **1.993** 步/分），较固定 FPCA（2.513）下降 **20.7%**。
- **4 折 LOPO 冷启动**：旧版 v1 GRU 在 0 轮历史时无法评分（0/4），1 轮历史时仅覆盖 2/4 且 MAE 高达 3.808；两阶段模型实现 **0/1/2+ 轮 100% 覆盖**，1 轮历史全量 4 轮 MAE 降至 **1.787** 步/分。

### 5.2 跳绳两阶段因果回放（`results/jumprope_twostage_benchmark/`）

![跳绳两阶段基线因果回放对比](figures/fig3_jumprope_benchmark.svg)

- 在 13 轮真实无反馈跳绳数据上，时间顺序验证选出 `best_epoch = 0`（零修正门控），使 GRU 自动退回至稳健的 **EWMA 基线（Causal-LOO MAE = 17.776 跳/分）**，避免了小样本神经网络对实时听觉节拍的过拟合风险；同时通过运动边界放宽（0.252 s 起动容差），典型录段确认保留率由 `35/225` 提升至 **`225/225`**。

### 5.3 连续音乐时钟断流与掉速仿真（`RunningContinuousGuide` 实测）

![三段式渐进连续引导时钟仿真轨迹](figures/fig4_progressive_clock_continuity.svg)

- 在 62 秒仿真序列（起跑加速 → 巡航 → **8 秒腕带信号断流** → 恢复 → 持续掉速）中，音乐时钟全程保持 25 ms 连续排程、零断拍；断流期间稳定守拍，后程掉速时先触发托底脉冲再以 $\le 2\text{ BPM/bar}$ 平滑顺应。

---

## 六、下阶段规划

1. **人机闭环智能引导（`feat/smart-guidance` 分支）**：在乐句边界联合观测**锁相度 $R$、有符号相位 $\bar{\phi}$、速度顺应度 $g$、间隔 MAD 波动率**，实现「同步轻松推进 / 吃力原地稳拍 / 疲劳平滑让步 / 脱锁极简重跟」四象限闭环控制与编曲协同。
2. **M4 真机多人多轮验收**：在实际扬声器与实体 ESP32 腕带下采集 `studio-guide` / `studio-motion` 真机数据，统计首拍误差、磨合收敛拍数、停顿恢复拍数与主观舒适度，并在积累足够同协议样本后激活端侧 Residual-GRU。
