# 400 米跑步 FPCA + GRU 研究模型

> **相关文档**：[个人运动节律基线总文档](../../docs/PERSONAL_RHYTHM.md) · [400 米开发数据集](../../data/running_400m/README.md) · [对照实验与 LOPO 评估报告](../../results/running_400m_baseline_study/REPORT.md)

FPCA 在开跑前生成前 90 秒的个人步频基线，GRU 每次使用已确认的步频窗口修正后续最多 30 秒的预测（时间分辨率 5 秒）。这些权重用于 400 米研究回放和 Studio 预设的人群参考预测。Studio 的个体现场引导由个人历史和近期现场观测支撑。

## 加载和回放

从仓库根目录执行，冻结权重回放使用 NumPy。

~~~powershell
.\.venv\Scripts\python.exe -m scripts.replay_running_fpca_gru --round-id 400m-P01-07 --at 30
~~~

命令读取仓库内的数据、权重和历史，输出赛前基线及指定时点发布的预测。API 调用可先用 `FunctionalBaseline.load`、`GRUForecast.load` 和 `load_rounds` 加载两层模型及历史，然后将其传给 `start_round`。计划设为 `running`、分析时域 90 秒、`plan_known=True`，反馈组为 `400m-development`。轮次开始时间须等于或晚于模型冻结点。

## 拟合和选择

按 UTC 日期切分训练：2026 年 12 月 1–4 日拟合 16 轮，12 月 5–6 日验证 8 轮，12 月 7–8 日留出 8 轮。模型于 `2026-12-07T00:00:00+00:00` 冻结。验证选择了 1 个 FPCA 主成分（MAE 2.647 步/分）。GRU 在六组候选中选择 Xavier 输入权重、正交循环权重和种子 23，最佳轮次为第 22 个 epoch（验证 MAE 1.531 步/分）。

| 预测方式 | 角色 | 下一 5 秒窗 MAE | 后续最多 30 秒 MAE |
| --- | --- | ---: | ---: |
| **FPCA + GRU** | **主模型** | **1.620** | **1.715** |
| 固定 FPCA | 赛前对照 | 2.010 | 2.019 |
| current-frequency | 在线对照 | 2.022 | 2.625 |
| FPCA + recent-3 | 在线对照 | 1.663 | 1.717 |

表中为训练脚本使用 90 秒内全部可评分发布记录得到的留出 MAE，单位为步/分。统一对照研究在 5、10、15、20、25、30 秒各取一次发布，逐时距结果见[对照研究报告](../../results/running_400m_baseline_study/REPORT.md)。训练配置、验证成绩和留出结果见 `training_config.json`、`gru_initialization.csv` 和 `holdout_online_by_round.csv`。

`fpca.json` 与 `gru.json` 是已选模型，`history/` 提供预测前可用的 24 轮历史。`inference_example.json` 保存该轮的参考输出。当前 NumPy 回放与示例的六步预测最大差约 `4.45e-7` 步/分。完整的 32 轮记录见[数据集](../../data/running_400m/README.md)。

## 训练复现

训练需要 PyTorch。命令将重新训练的权重写入独立目录。

~~~powershell
.\.venv\Scripts\python.exe -m scripts.train_running_fpca_gru data/running_400m/rhythm_archive .tmp/running_400m_fpca_gru --fit-before 2026-12-05T00:00:00+00:00 --test-from 2026-12-07T00:00:00+00:00 --cold-start-rounds 400m-P01-01 400m-P01-02 400m-P02-01
~~~
