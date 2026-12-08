# BeatDance Studio 本机开发与验收

## 从源码启动

在仓库根目录执行以下命令。首次构建需要可用的 Node.js 和 npm，已有 Python 环境时可复用。

```powershell
python -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements.txt
npm --prefix beatdance/studio/web ci
npm --prefix beatdance/studio/web run build
.\.venv\Scripts\python -m beatdance.studio
```

如果前端依赖已安装，可直接用 `node beatdance/studio/web/node_modules/typescript/bin/tsc -p beatdance/studio/web/tsconfig.json` 构建。已有构建产物时直接运行最后一条即可。

在 Edge 或 Chrome 打开 [Studio 首页](http://127.0.0.1:8765)，默认进入“开始运动”。默认工作区为 `data/studio`，管理员可访问 `data/recordings` 下的兼容采集。验证时可用 `--root <工作区路径>` 隔离记录和账户，`--port` 更改 HTTP 端口。

旧资料归入 `admin`。首次使用时，在启动命令后加 `--setup-admin`，在账户页选「初始化 admin」，输入终端显示的初始化码并设置密码。普通用户可在账户页注册。请保存只显示一次的离线恢复码。

## 运动、复盘与编曲

1. 在首页的“听一段示例”区域点击“试听”，可听合成跳绳音乐。要录制运动，先登录，再选择“开始跳绳”或“开始跑步”。
2. 把腕带与电脑接入可互通的 Wi-Fi。在准备页选择“连接腕带”，按提示挥腕、认领腕带并启用声音。需要调整监听地址和数据端口时展开“连接详情”，修改后选择“应用监听”。默认数据端口是 UDP `5005`，自动发现端口是 `5006`。固定目标固件应指向电脑对应网卡的 IPv4。
3. 准备页默认选择自由运动。跳绳可设 100、200 或 300 跳，跑步可设 400 米、3 分钟或 5 分钟。两项运动都可切换连续引导与动作跟随。跑步采用右腕佩戴，开始前可先试跑。选择固定目标后，程序会冻结本轮参考，保存时归档基线与轮次。目标到达后由用户结束运动。[引导与归档口径](Studio个人基线与渐进引导验收.md)
4. 录制期间可开启投屏并把窗口移到第二块屏幕。结束录制、退出账户或移交控制权时投屏清屏。关闭控制页后，服务会在恢复宽限期内保留采集。
5. 从“运动记录”打开一轮复盘，选段回听或查看个人趋势。“节律画像”支持按运动和日期查看记录。有符合条件的个人历史时，可按有效运动进度对比，选段和回听仍使用原始时间。
6. 在 [音乐工作室](http://127.0.0.1:8765/studio) 用内置示例或兼容录制试编曲。从 [我的音乐](http://127.0.0.1:8765/works) 管理版本、导出 WAV、MIDI 和可编辑 JSON 作品包。需要随作品包携带原始六轴数据时，勾选附带原始记录。

## 备份、迁移与回退

在「设置」下载个人备份。保留原始记录选项可以一起携带原始 CSV 与关联附件。导入个人备份时，服务校验文件和引用、重新分配对象 ID，并把资料合并到当前账户。再次导入同一 ZIP 会提示已导入。

整库操作在 Studio 停止后通过运行服务的本机终端执行。

```powershell
.\.venv\Scripts\python -m beatdance.studio --backup-library .tmp/BeatDance-library.zip
.\.venv\Scripts\python -m beatdance.studio --restore-library .tmp/BeatDance-library.zip --root .tmp/restore-check
.\.venv\Scripts\python -m beatdance.studio --root .tmp/restore-check
```

1.1 全库备份带有账户和工作区关系。整库恢复会将目标现有资料保存到 `data/studio/restore-*/previous`，并在下次启动安装已校验的资料。恢复 1.0 全库 ZIP 时，旧库进入 `admin`，同名文件发生冲突时可改用独立工作区演练。

1.0 首次升级先在 `data/studio/pre-1.1` 保存原索引和文件，再在 `migration-1.1.json` 对账。回退时关闭服务，将检查点中的数据库、原始记录、附件和导出复制到独立工作区，再以旧版启动。异常退出的现场记录可在“运动记录”中查找待恢复的草稿。日志保留音频回执，可从原始 CSV 生成重编版。

## 本机服务范围

HTTP 和 WebSocket 绑定本机回环地址，录制、账户和作品保存在本机工作区。内置音源由浏览器合成。[音源清单](Studio音源清单.md)

## 验收范围

当前基线与渐进引导的回归、浏览器复现和真机待测项见 [Studio 个人基线与渐进引导验收](Studio个人基线与渐进引导验收.md)。软件时间戳和浏览器音频回执记录排程。物理出声延迟需要同步音视频实测。

### 1.0 软件验收记录

2026-12-04 在 Windows x64（系统构建 26300）测试。分别在 Edge 158.0.4370.45 和 Chromium 156.0.8078.4 运行端到端流程。浏览器测试拦截发往本机服务以外的 HTTP 请求。

| 阶段 | 软件验收结果 |
| --- | --- |
| 1 | 固定同一输入重跑因果回放，验证动作版、固定速度和固定音色三种对照。离线浏览器可试听和渲染 WAV。 |
| 2 | 模拟腕带走 UDP v1。认领后锁拍、安静后休止、复动后重新锁拍。现场轨保存浏览器排程回执，第二标签页只读。断开控制页后可接管。 |
| 3 | 两个本地档案分别冻结预设和版本。在同速合成素材上完成轻重两组测量，验证亮度排序、半速伴奏、撤销和恢复历史配置。 |
| 4 | 按小节选段、循环和另存版本，导出 WAV、MIDI 与 JSON。向独立空库导入作品包后比较事件和 MIDI。显式携带原始 CSV 的包可从原始动作重新编曲。 |
| 5 | 本机服务可访问内置示例。只读投屏显示拍灯，关闭节拍灯设置在同源页面生效。备份恢复到独立目录后找回作品。强制结束服务后恢复了 319 行原始样本，并将缺失回执的 7 个预测拍标为未知。 |

该次验收通过 67 项 Python 测试和 7 项录像浏览器逻辑测试。Studio 端到端用例可用一次性工作区运行，先在一个终端启动服务，再从另一个终端设置地址并运行测试。

```powershell
# 在另一个 PowerShell 窗口，用空工作区启动本机服务
.\.venv\Scripts\python -m beatdance.studio --port 18765 --root .tmp/studio-browser-acceptance
# 在另一个终端运行，可用 BEATDANCE_PLAYWRIGHT 指向已有的 Playwright 安装
$env:BEATDANCE_TEST_URL = "http://127.0.0.1:18765"
node --test tests/studio_browser.test.cjs
```

默认测试 Edge。可用 `BEATDANCE_BROWSER=chromium` 切换为 Playwright Chromium，或用 `BEATDANCE_BROWSER_EXE` 指定已安装的 Chromium 可执行文件。

### 1.1 验收记录

| 交付项 | 核查结果 |
| --- | --- |
| 私人工作区 | 独立账户通过列表、按 ID 访问、原始文件、导出、个人备份和投屏隔离检查。模拟在迁移检查点后中断，重启完成对账。恢复整库后保留账户归属。 |
| 双运动全流程 | 两种运动通过模拟 UDP 录制、作品回放及项目导出导入。已知事件序列核对了跑步休止、重新锁拍、确认落脚与完整摆臂，以及跳绳半速伴奏。仓库的跑步开发录制回放提取出 74 次落脚和 34 次完整摆臂。 |
| 个人节律画像 | 已知间隔核对了典型频率、MAD 波动率、有效时长及覆盖。两天的跳绳样本生成多个版本后仍计两次，删除后图表与 CSV 同步。 |

真人佩戴腕带的现场验收另行安排。跳绳和右腕跑步分别录制一段，包含主动停顿和恢复。核对运动名称、计数单位、休止与重入，并从节律画像打开对应区间和关联作品。
