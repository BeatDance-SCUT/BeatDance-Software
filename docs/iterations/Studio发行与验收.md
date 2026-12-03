# BeatDance Studio 1.0.0 发行与验收

## 安装和首次创作

在 Windows x64 运行 `BeatDance-Studio-1.0.0-Windows-x64-Setup.exe`，从开始菜单打开 BeatDance Studio。安装后的程序自带运行环境。打开的浏览器仅连接本机回环地址。首次使用可从设置页的引导先听合成示例，再连接腕带。安装程序目前使用英语安装界面，应用界面为简体中文。

1. 合成示例可直接保存到作品库。选择小节后试听或循环，另存版本后下载 WAV、MIDI 或可编辑作品包。
2. 接入腕带时，确认腕带与电脑在可互通的 Wi-Fi 中。在「现场演奏」取得控制，输入电脑对应网卡的 IPv4 及端口后开始监听。旧固件的目的地址指向该网卡。默认 UDP 数据端口 5005 另监听发现端口 5006。
3. 挥腕确认来源，再认领和试音。可用访客直接开演，也可建档并保存轻、重两组校准。先结束并保存作品，再将腕带交给下一位。
4. 从作品库导入 JSON 作品包可以继续编辑。默认包只带入符号事件和合成音色设置。附带原始六轴记录需要显式勾选。跨电脑还原档案和多个作品请使用备份 ZIP。
5. 可把「只读投屏」拖到第二块屏幕并进入全屏。安装版的数据默认位于 `%LOCALAPPDATA%\BeatDanceStudio\data`。关闭启动时打开的服务窗口可退出，关闭网页后服务在恢复宽限期内保留采集。

## 备份、迁移与回退

在「设置与帮助」下载备份，可以选择是否附带关联原始记录。接收端选择 ZIP 后先校验，退出服务并重新启动时应用。还原前的索引位于数据目录下的 `studio\pre-restore.sqlite3`。还原到同名原始文件内容不同的工作区会报告冲突。建议优先在空白工作区还原已有备份。

安装和卸载程序文件与用户数据存放在不同目录。升级前先下载备份。回退程序须使用支持对应索引版本的发行包。若需要手工回退索引，先退出服务，另存当前数据库及其 WAL 文件，再按备份恢复流程恢复到独立工作区。异常退出的现场记录在「现场记录」显示为可恢复草稿。日志标记未收到音频回执的拍，另可由动作 CSV 生成重编版。

## 从源码构建

构建环境为 Windows x64、Python 3.13.12、Node 与 Inno Setup 6.7.4。实际安装包无需 Python、Node 或 Inno Setup。构建工具的参考资料见 [PyInstaller 文档](https://pyinstaller.org/en/stable/usage.html) 和 [Inno Setup 下载页](https://jrsoftware.org/inno-setup/downloads)。

```powershell
python -m venv .studio-build
.\.studio-build\Scripts\python -m pip install -r scripts/studio-release/requirements-windows.lock
.\scripts\studio-release\build-windows.ps1 -Python .studio-build\Scripts\python.exe -InnoCompiler 'C:\Path\To\ISCC.exe'
```

安装包及 SHA-256 校验文件存于 `dist/studio-release/release`。发布包含实际运行依赖版本及第三方声明。音源来源与范围见[音源清单](Studio音源清单.md)。

## 验收范围

本轮验收范围为软件。实物腕带、两人盲听、另一台实体电脑和扬声器瞬态与落地的配对测量另行记录。软件时间戳和音频回执用于检查排程意图。物理出声延迟中位数与 P95 需要同步音视频实测。

### 软件验收记录

2026-12-04 在 Windows x64（系统构建 26300）测试。安装后分别在 Edge 158.0.4370.45 和 Chromium 156.0.8078.4 运行端到端流程。浏览器测试拦截发往本机服务以外的 HTTP 请求。安装包以 SHA-256 文件提供完整性校验，当前没有 Authenticode 签名。

| 阶段 | 软件验收结果 |
| --- | --- |
| 1 | 固定同一输入重跑因果回放，验证动作版、固定速度和固定音色三种对照。离线浏览器可试听和渲染 WAV。 |
| 2 | 模拟腕带走 UDP v1。认领后锁拍、安静后休止、复动后重新锁拍。现场轨保存浏览器排程回执，第二标签页只读。断开控制页后可接管。 |
| 3 | 两个本地档案分别冻结预设和版本。在同速合成素材上完成轻重两组测量，验证亮度排序、半速伴奏、撤销和恢复历史配置。 |
| 4 | 按小节选段、循环和另存版本，导出 WAV、MIDI 与 JSON。向独立空库导入作品包后比较事件和 MIDI。显式携带原始 CSV 的包可从原始动作重新编曲。 |
| 5 | Windows 安装包可启动并访问内置示例。只读投屏显示拍灯，关闭节拍灯设置在同源页面生效。备份恢复到独立目录后找回作品。强制结束服务后恢复了 319 行原始样本，并将缺失回执的 7 个预测拍标为未知。 |

仓库回归共 67 项 Python 测试和 7 项录像浏览器回归通过。另有 Studio 端到端浏览器测试，可用一次性工作区重复运行。

```powershell
# 在另一个 PowerShell 窗口，用空工作区启动本机服务
.\.venv\Scripts\python -m beatdance.studio --port 18765 --root .tmp/studio-browser-acceptance
# Playwright 已安装时可在此窗口运行，也可用 BEATDANCE_PLAYWRIGHT 指向它的安装目录
$env:BEATDANCE_TEST_URL = "http://127.0.0.1:18765"
node --test tests/studio_browser.test.cjs
```

默认测试 Edge。可用 `BEATDANCE_BROWSER=chromium` 切换为 Playwright Chromium，或用 `BEATDANCE_BROWSER_EXE` 指定已安装的 Chromium 可执行文件。
