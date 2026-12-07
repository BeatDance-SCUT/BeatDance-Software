# 400 米跑步开发数据集

> **相关文档**：[个人运动节律基线总文档](../../docs/PERSONAL_RHYTHM.md) · [FPCA + GRU 主模型说明](../../models/running_400m_fpca_gru/README.md) · [对照实验与 LOPO 评估报告](../../results/running_400m_baseline_study/REPORT.md)

包含 P01 至 P04 四名参与者的跨日 400 米跑步记录，每人 8 轮，共 32 轮，日期范围为 `2026-12-01` 至 `2026-12-08`（UTC）。各轮采用相同的事件检测与 5 秒窗步频计算规则，轮次编号形如 `400m-P01-01`。

## 文件说明

| 文件 | 内容 |
| --- | --- |
| `rounds.csv` | 逐轮时长、步数、中位步频与开始时间概要 |
| `steps.csv` | 落脚事件的发生与确认时刻 |
| `cadence_5s.csv` | 5 秒不重叠步频窗与有效覆盖时长 |
| `rhythm_archive/` | 32 轮 BeatDance 轮次 JSON（`rhythm_round.json`）与赛前基线快照（`rhythm_baseline.json`） |
| `baseline_scores.csv`、`online_predictions.csv` | 开发集全量滚动基线对照和在线回放参考 |
| `summary.json` | 数据集规模与可评分轮次统计 |

## 时域与切分

400 米为固定距离任务；数据层完整保留各轮有效覆盖，建模与评估时统一截取起跑后 **90 秒**（18 个 5 秒窗）。主模型训练与统一对照按 UTC 日期切分：

| 阶段 | 日期（2026 年，UTC） | 轮数 | 说明 |
| --- | --- | ---: | --- |
| 拟合（`fit`） | 12 月 1–4 日 | 16 | 含早期冷启动轮 `400m-P01-01`、`400m-P01-02`、`400m-P02-01` |
| 验证（`validation`） | 12 月 5–6 日 | 8 | 用于 FPCA 主成分数、GRU 候选与 EWMA 对照选参 |
| 留出测试（`held-out`） | 12 月 7–8 日 | 8 | 模型于 `2026-12-07T00:00:00+00:00` 冻结后评估 |
