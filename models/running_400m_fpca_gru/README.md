# 400 米跑步 FPCA + GRU

FPCA 在开跑前生成前 90 秒的步频基线。GRU 每次使用已确认的步频窗口修正后续最多 30 秒的预测。步频和预测的时间分辨率为 5 秒。

## 加载和回放

在仓库根目录用可导入 PyTorch 的 Python 环境运行：

~~~powershell
python -m scripts.replay_running_fpca_gru --round-id 400m-P01-07 --at 30
~~~

命令读取仓库内的数据、权重和历史，输出赛前基线及指定时点发布的预测。API 调用可先用 `FunctionalBaseline.load`、`GRUForecast.load` 和 `load_rounds` 加载两层模型及历史，然后将其传给 `start_round`。计划设为 `running`、分析时域 90 秒、`plan_known=True`，反馈组为 `400m-development`。轮次开始时间须等于或晚于模型冻结点。

## 拟合和选择

每人前 4 轮拟合，接下来的 2 轮验证，最后 2 轮留出测试。验证时选定 1 个 FPCA 主成分，GRU 在六组初始化中选择 Xavier 输入权重、正交循环权重和种子 23。

| 预测方式 | 下一 5 秒窗 MAE | 后续最多 30 秒 MAE |
| --- | ---: | ---: |
| 固定 FPCA | 2.010 | 2.019 |
| FPCA + 最近三点修正 | 1.663 | 1.717 |
| FPCA + GRU | 1.620 | 1.715 |

误差单位为步/分，按相同留出轮次、发布时点和目标窗比较。两种修正的多步表现接近。训练配置、验证成绩和留出结果见 `training_config.json`、`gru_initialization.csv` 和 `holdout_online_by_round.csv`。

`fpca.json` 与 `gru.json` 是已选模型，`history/` 提供预测前可用的 24 轮历史。完整的 32 轮记录见[数据集](../../data/running_400m/README.md)。

## 复训

~~~powershell
python -m scripts.train_running_fpca_gru data/running_400m/rhythm_archive .tmp/running_400m_retrain --fit-before 2027-01-05T00:00:00+00:00 --test-from 2027-01-07T00:00:00+00:00 --cold-start-rounds 400m-P01-01 400m-P01-02 400m-P02-01
~~~
