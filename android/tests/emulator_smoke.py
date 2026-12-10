"""Replay UDP into a debug APK and check capture during emulator sleep."""

import argparse
import json
from itertools import islice
from pathlib import Path
import re
import socket
import subprocess
import sys
from time import monotonic, sleep
from urllib.request import urlopen
from uuid import uuid4

from websockets.sync.client import connect

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from beatdance.imu_udp import FLAT_AXES
from beatdance.studio.materials import demo_samples


def run(serial):
    def adb(*arguments):
        return subprocess.check_output(["adb", "-s", serial, *arguments], text=True).strip()

    assert serial.startswith("emulator-"), "This test uses a simulator only."
    app = "best.anota.beatdance"
    pid = adb("shell", "pidof", app)
    port = int(adb("forward", "tcp:0", "localabstract:webview_devtools_remote_" + pid))
    redirects = []
    try:
        for host, guest in [(5505, 5005), (5506, 5006)]:
            listing = adb("emu", "redir", "list")
            if not re.search(rf"udp:{host}:{guest}\b", listing):
                adb("emu", "redir", "add", f"udp:{host}:{guest}")
                redirects.append(host)
        deadline = monotonic() + 15
        while True:
            with urlopen(f"http://127.0.0.1:{port}/json/list", timeout=4) as response:
                targets = [item for item in json.load(response) if item["type"] == "page"
                           and item["url"].startswith("http://127.0.0.1:")]
            if targets:
                target = targets[0]
                break
            if monotonic() > deadline:
                raise AssertionError("The emulator WebView did not load Studio.")
            sleep(.15)
        with connect(target["webSocketDebuggerUrl"], proxy=None) as debugger, socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as udp:
            sequence = 0

            def evaluate(js, timeout=15):
                nonlocal sequence
                sequence += 1
                debugger.send(json.dumps({"id": sequence, "method": "Runtime.evaluate", "params": {
                    "expression": js, "awaitPromise": True, "returnByValue": True, "userGesture": True}}))
                while True:
                    result = json.loads(debugger.recv(timeout=timeout))
                    if result.get("id") == sequence:
                        if "error" in result or "exceptionDetails" in result.get("result", {}):
                            raise AssertionError(json.dumps(result, ensure_ascii=False))
                        return result["result"]["result"].get("value")

            client, key = uuid4().hex, uuid4().hex

            def command(action, **data):
                params = json.dumps({"client": client, "sport": "jump-rope", **data})
                return evaluate(f"import('/dist/local.js').then(m => m.request('/api/live/{action}',{params}))")

            deadline = monotonic() + 15
            while True:
                try:
                    if evaluate("location.protocol === 'http:' && document.readyState === 'complete'"):
                        break
                except AssertionError:
                    if monotonic() > deadline:
                        raise
                if monotonic() > deadline:
                    raise AssertionError("The emulator WebView did not finish navigating to Studio.")
                sleep(.2)
            session = evaluate("fetch('/api/session').then(r => r.json()).then(r => r.account.name)")
            assert session == "本机资料库", session
            command("control", audio_ready=True)
            command("listen", bind="0.0.0.0", port=5005)
            udp.settimeout(3)
            udp.sendto(b"BEATDANCE_DISCOVER_V1 1234abcd", ("127.0.0.1", 5506))
            answer, _ = udp.recvfrom(128)
            assert answer == b"BEATDANCE_RECEIVER_V1 1234abcd", answer

            def packet(seq, axes):
                udp.sendto(json.dumps({"v": 1, "seq": seq, "t_us": seq * 20000,
                    **dict(zip(FLAT_AXES, axes))}).encode(), ("127.0.0.1", 5505))

            packet(0, (0, 0, 1, 0, 120, 0))
            deadline = monotonic() + 3
            while not (status := command("control", audio_ready=True))["sources"] and monotonic() < deadline:
                sleep(.05)
            command("claim", ip=status["sources"][0]["ip"])
            command("start", id=key, mode="personal-guide")
            evaluate(f"BeatDanceAndroid.training('{client}',true,false,0.3)")
            deadline = monotonic() + 3
            while "isForeground=true" not in adb("shell", "dumpsys", "activity", "services", app):
                if monotonic() > deadline:
                    raise AssertionError("Training foreground service did not start.")
                sleep(.1)
            adb("shell", "input", "keyevent", "223")
            try:
                started = monotonic()
                for seq, sample in enumerate(islice(demo_samples(), 700), 1):
                    delay = started + seq * .02 - monotonic()
                    if delay > 0:
                        sleep(delay)
                    packet(seq, sample.axes)
            finally:
                adb("shell", "input", "keyevent", "224")
                adb("shell", "wm", "dismiss-keyguard")
            status = command("control", audio_ready=True)
            assert status["id"] == key and status["packets"] >= 670, status
            assert command("end", id=key)["saved"] == key
            counts = evaluate(f"fetch('/api/takes/{key}').then(r => r.json()).then(t => ({{events:t.events.length, "
                              "audio:t.receipts.filter(r => r.kind === 'scheduled').length}))")
            assert counts["audio"] > 0, counts
            print(f"Emulator discovery reply, foreground service, {status['packets']} samples during sleep, "
                  f"{counts['audio']} audio scheduling receipts and saved take passed.")
            outcome = evaluate("""(async () => {
                const {request, binary} = await import('/dist/local.js');
                const {renderWav} = await import('/dist/audio.js');
                const {id} = await request('/api/works/from-material',{material:'demo',variant:'motion',song:true});
                const detail = await request('/api/works/' + id);
                const revision = detail.revision;
                const response = {};
                for (const [format, magic] of [['mid','MThd'],['json','{']]) {
                    const file = await request('/api/works/export',
                        {id,revision,format,job:crypto.randomUUID(),raw:false});
                    const blob = await binary('/api/exports/' + file.id);
                    response[format] = (await blob.slice(0,magic.length).text()) === magic;
                    if (format === 'json') {
                        const pkg = JSON.parse(await blob.text());
                        response.reopen = Boolean((await request('/api/works/import',pkg)).id);
                    }
                }
                const body = detail.body;
                const duration = Math.min(8, body.duration);
                const wav = await renderWav(body.beats.filter(beat => beat.target_s < duration),
                    duration, body.song, body.cues.filter(cue => cue.at_s < duration));
                const uploaded = await binary('/api/wav/' + id + '/' + revision + '/' + crypto.randomUUID(),wav);
                response.wav = Boolean(JSON.parse(await uploaded.text()).id) && (await wav.slice(0,4).text()) === 'RIFF';
                return response;
            })()""", timeout=60)
            assert all(outcome.values()) and len(outcome) == 4, outcome
            print("Emulator WAV, MIDI, editable JSON and JSON reimport passed.")
    finally:
        for host in redirects:
            adb("emu", "redir", "del", f"udp:{host}")
        adb("forward", "--remove", f"tcp:{port}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--serial", required=True)
    run(parser.parse_args().serial)
