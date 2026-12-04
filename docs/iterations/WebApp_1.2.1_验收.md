# BeatDance Studio 1.2.1 运动优先验收

## A · 开始运动与导航

首页并列「开始跳绳」和「开始跑步」。两个入口各有动作图形和相应的声音提示。登录后显示本人最近一次运动。未登录可直接播放标为合成的跳绳示例，选择运动后登录会返回已选项目。

一级导航为开始运动、运动记录、节律画像。账户、主题和设置在全局工具区。「运动记录 → 我的音乐 → 音乐工作室」可打开旧有编曲、标注与对照工具。旧 `/?material=…` 转到 `/studio` 并保留素材参数，`/works?id=…&revision=…` 和 `/rhythms?id=…` 保留原入口。记录、原始数据与投屏沿用账户隔离。

[桌面首页](../../results/studio_121/home.png) · [320 px 暗色首页](../../results/studio_121/home-mobile.png)

## B · 准备、运动与恢复

已认领的在线腕带可从首页一次点击启动，声音在同一点击中启用。首次准备页按连接、挥腕认领、启用声音提示；默认监听 5005，可在连接详情调整网卡和端口。遇到浏览器阻止播放时，显示「启用声音并开始」。佩戴、试音与声音偏好在准备页按需展开。

运动主屏突出项目、次数和一句状态，使用绳圈、跑姿及节拍灯表示当前动作。次级指标为时长和当前频率。静音、暂停和结束始终可操作；音乐 BPM、音色、信号质量和投屏收进详情。暂停主动点继续，断流等待腕带恢复。刷新后在设备租约释放时可启用声音接回原会话。另一标签页持有租约时显示设备使用中。投屏只显示运动信息与图形，减少动态效果设置同步作用于宿主和投屏。

[首次准备](../../results/studio_121/preparation.png) · [跳绳停跳](../../results/studio_121/live-quiet.png) · [320 px 跳绳中](../../results/studio_121/guided-live-mobile.png) · [跑步现场](../../results/studio_121/running-live.png) · [只读投屏](../../results/studio_121/projection.png)

## C · 记录、复盘与音乐

运动记录按日期与项目筛选，行内显示有效时长、动作数、待分类或待恢复状态。录制结束即出现记录。复盘先显示项目、次数、时长与节律片段，再提供查看选段、与上次比较、回听或打开相关音乐。旧记录按现有数据展示运动曲线；跑步显示步频、连续跑段及摆臂。回听用实际排程回执构建，缺口在曲线上标记。跟回提示需要连续三次落回偏离前参考拍线，并且三次均与已排程主拍匹配。

记录可关联多个音乐版本，另存版本与无原始动作的音乐导入包均不会增加运动次数。作品可按原始时钟映射回同一运动选段。比对同项目的两次运动后，可以直接打开参照运动和它的音乐。

[运动记录列表](../../results/studio_121/records.png) · [桌面复盘](../../results/studio_121/guided-review.png) · [320 px 复盘](../../results/studio_121/guided-review-mobile.png)

## 验证方式

本轮浏览器流程使用模拟 UDP 腕带和独立测试数据目录。从公开首页试听开始，覆盖首次认领、已配对直达、找拍、静音、暂停、断流、重入、刷新续接、受限的第二标签页及投屏。结束后以记录为入口回听、填写感受、另存两个音乐版本、回到原片段，并对比两次跑步。历史兼容通过 `admin` 测试数据核对，包含原始记录、无作品、无引导日志及无历史基准的情况。

```powershell
npm run build --prefix beatdance/studio/web
.venv/Scripts/python.exe -m unittest discover -s tests
.venv/Scripts/python.exe -m beatdance.studio --port 18781 --root .tmp/studio-121-acceptance
```

在另一个 PowerShell 窗口设置 `BEATDANCE_TEST_URL=http://127.0.0.1:18781`，运行 `node --test tests/studio_browser.test.cjs`。可用 `BEATDANCE_PLAYWRIGHT` 指定 Playwright 安装路径，用 `BEATDANCE_TEST_OUTPUT` 保存截图。Python 套件与浏览器测试顺序运行，以便两套模拟采集分别使用腕带发现端口。以上界面样例均来自模拟采集。
