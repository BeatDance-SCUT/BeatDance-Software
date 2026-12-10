# 数据目录

| 位置 | 用途 | Git 管理 |
| --- | --- | --- |
| `examples/` | 可复现的分析和合成采集示例 | 已跟踪 |
| `recordings/日期/批次/imu_raw.csv` | 一次采集的原始六轴样本 | 已跟踪部分批次，新批次可被 Git 看到 |
| `recordings/日期/批次/session.json` | 参与者、动作标签、备注、单位和质量统计 | 同一批次与原始样本一起管理 |
| `recordings/日期/批次/analysis_*.csv`、`running_events.csv` | 可由原始样本重新生成的派生分析 | 按批次选择备份和提交 |
| `annotations/`、`datasets/` | 工作台人工标注版本与固定数据快照 | 目录被 Git 忽略，需单独备份 |
| `studio/` | Studio 默认的本机账户、普通账户数据和作品工作区 | 目录被 Git 忽略，使用 Studio 备份 |
| `running_400m/` | 400 米跑步开发数据与节律研究归档 | 已跟踪 |
| `count_truth.csv` | 历史人工计数记录 | 已跟踪 |

每次采集由软件创建独立批次。数据复核和模型复现以原始 CSV、批次信息及对应标注为准。分享或提交前按用途挑选数据，并单独备份原始录制。字段、单位和切分口径见 [数据格式](../docs/DATA_FORMAT.md) · [400 米开发数据](running_400m/README.md)。
