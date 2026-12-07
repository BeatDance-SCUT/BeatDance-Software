# 400 米跑步开发数据集

包含 P01 至 P04 四名参与者的 400 米记录，每人 8 轮，共 32 轮。各轮采用相同的事件和步频计算规则。轮次编号形如 `400m-P01-01`。

| 文件 | 内容 |
| --- | --- |
| `rounds.csv` | 逐轮时长、步数和步频概要 |
| `steps.csv` | 落脚事件的发生与确认时刻 |
| `cadence_5s.csv` | 5 秒步频与有效覆盖 |
| `rhythm_archive/` | 32 轮 BeatDance 轮次 JSON 和基线快照 |
| `baseline_scores.csv`、`online_predictions.csv` | 开发集的逐轮基线对照和在线回放参考 |

400 米是任务距离。数据层保留各轮有效覆盖，分析时按模型规定的时域取样。模型拟合、调参与测试各用 16、8、8 轮，具体范围见[模型说明](../../models/running_400m_fpca_gru/README.md)。
