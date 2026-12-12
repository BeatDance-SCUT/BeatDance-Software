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
from firmware_contract import FirmwareCodec, REPLY, build_codec
from haptic_sim import Motor

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from beatdance.studio.materials import demo_samples


def run(serial, library, haptics=False):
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
        deadline = monotonic() + 30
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

            codec = FirmwareCodec(library)
            motor = Motor(library) if haptics else None
            key = uuid4().hex

            def command(action, **data):
                params = json.dumps({"client": client, "sport": "jump-rope", **data})
                return evaluate(f"import('/dist/local.js').then(m => m.request('/api/live/{action}',{params}))")

            deadline = monotonic() + 30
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
            client = evaluate("localStorage.getItem('beatdance-android-training-client')")
            assert client

            def route(path):
                evaluate(f"history.pushState(null,'',{json.dumps(path)}); dispatchEvent(new PopStateEvent('popstate')); true")

            def wait_for(js, label):
                deadline = monotonic() + 10
                while monotonic() < deadline:
                    try:
                        if evaluate(js):
                            return
                    except AssertionError:
                        pass  # Navigation briefly destroys the JavaScript context.
                    sleep(.15)
                raise AssertionError(label)

            def discover(port, nonce, now, should_reply):
                udp.settimeout(1.5 if should_reply else .65)
                udp.sendto(codec.probe(now, nonce), ("127.0.0.1", port))
                try:
                    while True:
                        answer, _ = udp.recvfrom(128)
                        if not answer.startswith((b"BDH1", b"BDS1")):
                            break
                except TimeoutError:
                    if should_reply:
                        raise
                else:
                    assert should_reply and answer == REPLY + f"{nonce:08x}".encode(), answer
                    assert codec.reply(now + 10_000, answer)

            route("/")
            discover(5506, 0x1000, 0, False)
            assert evaluate("fetch('/api/live/readiness').then(r => r.json()).then(r => r.wristband_online)")
            route("/live?device")
            command("control", audio_ready=True)
            command("listen", bind="0.0.0.0", port=5005)
            wait_for("!document.getElementById('live-panel')?.hidden && document.visibilityState === 'visible'",
                     "The training page was not visible for the discovery test.")
            sleep(.4)
            discover(5506, 0x2000, 2_000_000, True)

            def packet(seq, axes):
                assert codec.lease.port
                payload = codec.motion(seq, axes)
                if motor:
                    udp.setblocking(False)
                    try:
                        while True:
                            body, _ = udp.recvfrom(128)
                            motor.receive(body, 1_000_000 + seq * 20000)
                    except BlockingIOError:
                        pass
                    finally:
                        udp.setblocking(True)
                    payload = motor.sample(seq, 1_000_000 + seq * 20000, axes)
                udp.sendto(payload, ("127.0.0.1", 5505))

            packet(0, (0, 0, 1, 0, 120, 0))
            deadline = monotonic() + 3
            while not (status := command("control", audio_ready=True))["sources"] and monotonic() < deadline:
                sleep(.05)
            command("claim", ip=status["sources"][0]["ip"])
            assert command("start", id=key, mode="personal-guide")["id"] == key
            if motor:
                assert not command("haptic", id=key, enabled=False)["haptic_enabled"]
                wait_for("!document.getElementById('haptic-take').disabled && "
                         "document.getElementById('haptic-take').getAttribute('aria-pressed') === 'false'",
                         "The new firmware capability and initial haptic state did not reach the training UI.")
                evaluate("document.getElementById('haptic-take').click(); true")
                wait_for("document.getElementById('haptic-take').getAttribute('aria-pressed') === 'true'",
                         "The haptic button did not persist the preference.")
                assert command("mute", id=key, muted=True)["muted"]
            evaluate(f"BeatDanceAndroid.training('{client}',true,false,0.3)")
            deadline = monotonic() + 22
            while "isForeground=true" not in adb("shell", "dumpsys", "activity", "services", app):
                if monotonic() > deadline:
                    raise AssertionError("Training foreground service did not start.")
                sleep(.1)
            adb("shell", "input", "keyevent", "223")
            try:
                discover(5505, 0x4000, 4_000_000, True)
                started = monotonic()
                for seq, sample in enumerate(islice(demo_samples(), 700), 1):
                    delay = started + seq * .02 - monotonic()
                    if delay > 0:
                        sleep(delay)
                    packet(seq, sample.axes)
                    if motor and seq == 450:
                        assert command("pause", id=key)["paused"]
                    if motor and seq == 470:
                        assert motor.state.stopped and not motor.state.active
                        assert not command("resume", id=key)["paused"]
                    if motor and seq == 350:
                        state = command("control", audio_ready=True)
                        assert motor.started and state["haptic_enabled"], (state["guidance"],
                            state["haptic_enabled"], len(motor.commands), motor.started)
                        assert not command("mute", id=key, muted=False)["muted"]
                    if motor and seq == 649:
                        assert not command("haptic", id=key, enabled=False)["haptic_enabled"]
                    if motor and seq == 665:
                        assert command("mute", id=key, muted=True)["muted"]
            finally:
                adb("shell", "input", "keyevent", "224")
                adb("shell", "wm", "dismiss-keyguard")
            status = command("control", audio_ready=True)
            assert status["id"] == key and status["packets"] >= 670, status
            if motor:
                pulse_ids = [beat for beat, _ in motor.started]
                assert len(pulse_ids) > 5 and len(set(pulse_ids)) == len(pulse_ids), pulse_ids
                assert not motor.state.active and motor.state.stopped
                late = motor.lateness
                print(f"Emulator haptics: {len(pulse_ids)} pulses, {sum(delay <= 1000 for delay in late)} on schedule, "
                      f"{max(late) / 1000:.1f} ms maximum software delay, no duplicates. "
                      "Muted, screen-off, pause/resume and independent stop passed.")
            wait_for("!document.getElementById('end-take').disabled", "The end button never became available.")
            evaluate("document.getElementById('end-take').click(); true")
            wait_for(f"location.pathname === '/review' && location.search.includes('{key}')",
                     "Finishing the training did not open its review.")
            discover(5505, 0x6000, 6_000_000, False)
            assert codec.expire(10_010_000)
            discover(5506, 0xA000, 10_020_000, False)
            evaluate("location.assign('/'); true")
            wait_for("document.getElementById('home-wristband')?.hidden === false",
                     "The idle wristband was not visible on the home page.")
            route("/live?device")
            sleep(.4)
            discover(5506, 0xC000, 12_020_000, True)
            counts = evaluate(f"fetch('/api/takes/{key}').then(r => r.json()).then(t => ({{events:t.events.length, "
                              "audio:t.receipts.filter(r => r.kind === 'scheduled').length,"
                              "muted:t.events.filter(e=>e.kind==='mute' && e.muted).length,"
                              "hapticPlans:t.events.filter(e=>e.haptic_plan).length}))")
            assert counts["audio"] > 0, counts
            if motor:
                assert counts["muted"] == 2 and counts["hapticPlans"] >= len(motor.started)
                assert any(beat for beat, _ in motor.stopped)
            print(f"Emulator idle discovery, 50 Hz preview, keepalive and {status['packets']} samples during sleep, "
                  f"{counts['audio']} audio scheduling receipts, stop and rediscovery passed.")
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
    parser.add_argument("--library", type=Path)
    parser.add_argument("--haptics", action="store_true")
    args = parser.parse_args()
    run(args.serial, args.library or build_codec(), haptics=args.haptics)
