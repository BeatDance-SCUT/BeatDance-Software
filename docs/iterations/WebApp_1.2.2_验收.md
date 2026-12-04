# BeatDance Studio 1.2.2 验收

## A · 连续主拍

「开始跳绳」默认使用 `rope-guide-v2`。起始拟合采用 10 次新鲜动作，首拍和全局拍号写入现场日志。自首拍起，服务端独立于腕带形成约 200 毫秒的排程窗口。每个 4/4 主拍都有底鼓，低音、和声和旋律沿小节继续。轻重挥音色沿用最近一次稳定运动的估计。

120 BPM 的确定性走查分别注入单次慢拍、持续晚 80 毫秒、4 秒静止、8 秒零输入与重启。拍号、时间、四拍小节位置及编排与无扰动对照逐拍一致。4 秒半开区间恰有 8 拍，复跳时仍沿原来的拍线。

## B · 跨乐句适应

4 小节为一乐句，动作覆盖至少 75%，速度差至少 5%，连续两个合格乐句同向才可换速。下一小节开始以每拍最多 0.5 BPM、每小节最多 2 BPM 渐变。候选速度退出带为 2.5%，反向冷却为两个乐句。换速中的停跳、断流或失去合格证据会保留已达到的速度。回归分别覆盖 120 → 110、120 → 132、只有一个偏慢乐句、门槛附近反向波动、隔跳漏检、倍频和低覆盖。

合成演示中，在 24 秒开始持续放慢。第 69 拍在约 41.00 秒从 120 BPM 开始渐变，第 89 拍在约 51.42 秒到达 110 BPM。恒速版与适应版使用同一段模拟腕带输入和相同的编排规则。音乐工作室的「停跳后跟回下一拍」支持切换试听和导出。

[120 → 110 适应版](../../results/studio_122/audio/demo-120-to-110-adaptive.mp3) · [120 BPM 恒速版](../../results/studio_122/audio/demo-120-to-110-fixed.mp3)

## C · 现场、投屏与复盘

连续静止或没有确认新跳跃满 3 秒后，程序判定停跳。停跳和腕带断流期间，控制页与投屏保留最后一次可信跳频，复跳或重连后用新的有效跳跃间隔更新。

Edge 使用本机服务和模拟 UDP。断流期间运动计数保持不变，投屏拍灯和控制页沿音乐拍线更新。首次走查中，断流区间的 16 个主拍均有 Web Audio 排程回执，导出 WAV 在每个目标拍点均检测到底鼓瞬态，拍间距连续。浏览器回归还覆盖设备重启、静音后沿原时间线恢复、暂停冻结后续接、AudioContext 挂起与恢复、第二控制页接管、突出下一小节主拍、历史作品、跑步和自由跟随。

复盘分别记录运动静止、腕带缺测以及播放器中断，并保留主动静音、暂停和结束。选段显示有回执的主拍和回执未知的拍点，可下载事件日志或现场 WAV。旧版记录按原回执回听。

## D · 历史腕带数据回放

采用 1.2 已标注的三份历史录制，再以一份较长录制听辨持续降速。落点依据历史 IMU 腕部冲击代理，复跳后连续三拍均在 ±60 毫秒才算进入目标范围。历史数据能核对软件排程和回放音轨，主观难度及同步扬声器实测均无观测记录。

| 参与者 | 历史回放结果 |
| --- | --- |
| `1` | 39.68–44.90 秒的静止标注包含 13 个连续计划主拍。该标注窗无复跳段。 |
| `xcy` | 22.50–24.70 秒的静止标注包含 5 个计划主拍。27.10–29.09 秒的复跳标注里有 1 段未达到连续三拍容差。 |
| `hzx` | 已标注的起跳和匀速段内尚未起乐，首拍约在 27.43 秒。所选标注窗无复跳段。 |

持续降速录制的前两个合格乐句覆盖率分别约 98.1% 和 98.1%，两句的典型跳频约 106.8 和 101.1 跳／分。100 秒附近从 125.32 BPM 向 103.94 BPM 过渡，从首个合格乐句开始算起延迟 17.24 秒。动作证据随后消失，速度保持在 106.82 BPM。延迟基准来自软件识别的证据区间。

- [历史停跳重入](../../results/studio_122/audio/recorded-rejoin-adaptive.mp3) · [同输入恒速](../../results/studio_122/audio/recorded-rejoin-fixed.mp3)
- [历史持续降速](../../results/studio_122/audio/recorded-slowdown-adaptive.mp3) · [同输入恒速](../../results/studio_122/audio/recorded-slowdown-fixed.mp3)
- [历史回放结果、数据校验和与乐句覆盖率](../../results/studio_122/history.json)

## 复现

```powershell
npm run build --prefix beatdance/studio/web
.venv/Scripts/python.exe -m unittest discover -s tests -q
.venv/Scripts/python.exe -m scripts.evaluate_continuous --plans .tmp/studio122-plans --output results/studio_122/history.json
.venv/Scripts/python.exe -m beatdance.studio --port 18824 --root .tmp/studio122-acceptance
```

另开一个 PowerShell 窗口运行浏览器用例与音频渲染。可用 `BEATDANCE_PLAYWRIGHT` 指向本机 Playwright 安装目录，渲染还需 FFmpeg。

```powershell
$env:BEATDANCE_TEST_URL = 'http://127.0.0.1:18824'
node --test tests/studio_browser.test.cjs
node scripts/render_guidance_clips.cjs $env:BEATDANCE_TEST_URL .tmp/studio122-plans results/studio_122/audio
```
