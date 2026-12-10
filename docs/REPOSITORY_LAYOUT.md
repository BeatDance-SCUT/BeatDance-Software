# 仓库文件导航

Studio 与工作台都位于 `beatdance/` 下，共用采集、录制读写、动作识别和节律算法。研究脚本在 `scripts/`，通过 `python -m scripts.<模块>` 运行。默认的仓库数据、模型和结果路径集中定义在 `beatdance/paths.py`。

## 应用与共用算法

| 位置 | 职责 |
| --- | --- |
| `beatdance/studio/__main__.py`、`server.py` | 本机 Studio 启动与整库备份命令、HTTP 和 WebSocket 服务、账户工作区 |
| `beatdance/studio/live.py`、`live_rhythm.py` | 现场设备会话、动作接收、节律预测和轮次归档 |
| `beatdance/studio/continuous.py`、`running_guide.py` | 跳绳和跑步连续引导，维护音乐节拍及过渡状态 |
| `beatdance/studio/trend_baseline.py`、`records.py` | 个人历史趋势、运动记录和复盘 |
| `beatdance/studio/materials.py`、`works.py` | 编曲素材、作品版本和导出 |
| `beatdance/studio/web/` | HTML、CSS 和 TypeScript。构建生成 `dist/`，由 Studio 本机服务提供。 |
| `infra_app.py`、`beatdance/workbench/app.py` | Streamlit 工作台入口及采集、数据和实验页面 |
| `beatdance/workbench/store.py`、`experiments.py` | 工作台标注版本、数据集快照和实验运行 |
| `beatdance/workbench/counting_lab.py`、`counting_ui.py`、`video_review.py` | Loss Longer 参数比较、视频同步和人工复核 |
| `beatdance/capture_store.py`、`evaluation.py` | 两个应用共用的录制查找与校验、人工事件匹配 |
| `beatdance/imu_udp.py`、`packet_clock.py`、`recordings.py` | UDP v1 接收、设备时钟、原始 CSV 读写与派生分析 |
| `beatdance/counting.py`、`loss_longer.py`、`waveform.py`、`landing.py` | 跳绳动作确认和计数 |
| `beatdance/running_steps.py`、`running_rhythm.py` | 右腕跑步落脚、摆臂和滚动频率 |
| `beatdance/personal_rhythm.py`、`rhythm_baseline.py`、`rhythm_capture.py` | 轮次和动作契约、基线和预测、缺口处理及轮次文件 |
| `beatdance/rhythm_fpca.py`、`rhythm_online.py` | 400 米研究模型的 FPCA 基线、GRU 残差预测及权重读写 |

`infra/` 保留 `python -m infra.demo`、`python -m infra.experiments` 和 `python -m infra.counting_lab` 三个旧命令。源码和新命令使用 `beatdance.workbench`。

## 数据、模型和验证

| 位置 | 内容 |
| --- | --- |
| `data/examples/` | 示例数据，包括明确标记的合成采集和标注 |
| `data/recordings/` | 按 UTC 日期和批次保存的原始采集及派生文件 |
| `data/studio/` | Studio 默认工作区，含本机账户、普通账户的数据及备份相关状态 |
| `data/annotations/`、`data/datasets/` | 工作台人工标注版本和数据集快照 |
| `data/running_400m/`、`models/running_400m_fpca_gru/` | 400 米开发数据、冻结模型及回放所需历史 |
| `results/` | 已归档的研究评估与 Studio 验收产物，以及本地工作台实验和复盘结果 |
| `scripts/` | UDP 回放、质量核对、算法评估和个人节律训练与回放 |
| `tests/` | Python 回归、Studio 浏览器端到端和视频复核逻辑测试 |

`.venv/`、`.tmp/`、`node_modules/` 和 `dist/` 为本机依赖或生成文件。录制与备份的版本管理规则见 [数据目录](../data/README.md) 和 [Studio 本机使用与验收](iterations/Studio本机开发与验收.md#备份迁移与回退)。

## 文档入口

- 安装、采集和端口问题见 [README](../README.md) 与 [运行说明](RUNNING.md)。
- 标注、视频复核和参数实验见 [工作台说明](INFRA.md) 与 [计数实验台](COUNTING_LAB.md)。
- 原始样本、派生事件和节律定义见 [数据格式](DATA_FORMAT.md)、[Loss Longer](LOSS_LONGER.md) 与 [个人运动节律](PERSONAL_RHYTHM.md)。
- Studio 的本机操作和软件验证见 [本机使用与验收](iterations/Studio本机开发与验收.md) 与 [个人基线与渐进引导验收](iterations/Studio个人基线与渐进引导验收.md)。中英文阶段报告见 [阶段材料](reports/README.md)。
