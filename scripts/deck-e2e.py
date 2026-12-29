#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Runs Whisker against a virtual Steam Deck and checks what comes out the other end.

Creates the Deck's built-in controller (28DE:1205) through /dev/uhid, a microphone that hears
what the test plays, hil-test.py's virtual Game Mode screen and a headless sway for the settings
window. Then it holds L5, plays audio into the microphone, releases L5 and compares
the keys Whisker typed with the expected text.

  cmake -B build-e2e -DFETCHCONTENT_SOURCE_DIR_TRANSCRIBE_CPP="$PWD/tests/fake-transcribe"
  cmake --build build-e2e --target whisker
  sudo python3 -I scripts/deck-e2e.py --whisker build-e2e/whisker

That build swaps the speech model for tests/fake-transcribe, which turns tones back into text.
With a normal build, pass --model, --wav (48 kHz mono 16-bit) and --expect to use real speech.
Needs root (or access to /dev/uhid, /dev/uinput and /dev/input), pipewire, wireplumber,
dbus-daemon, Xvfb and sway. Don't run it on a machine where Steam runs:
Steam would pick up the fake Deck.
"""
import argparse
import array
import contextlib
import fcntl
import glob
import importlib.util
import json
import math
import os
import re
import shutil
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import wave

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_spec = importlib.util.spec_from_file_location("whisker_hil", os.path.join(REPO, "scripts", "hil-test.py"))
hil = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(hil)
record = hil.record

MIC_RATE = 48000
PHRASE = "Hello Deck 42!"
TONE_BASE_HZ, TONE_STEP_HZ = 600, 200
TONE_S, GAP_S = 0.1, 0.05
MAX_AUDIO_LOSS_S = 0.7
# PHRASE has 10 different letters, digits and marks
MIN_GLYPH_SHAPES = 8

# The Deck's controller interface: one unnumbered 64-byte input and one 64-byte feature report
DECK_RDESC = bytes([
    0x06, 0xFF, 0xFF, 0x09, 0x01, 0xA1, 0x01,
    0x09, 0x02, 0x09, 0x03, 0x15, 0x00, 0x26, 0xFF, 0x00, 0x75, 0x08, 0x95, 0x40, 0x81, 0x02,
    0x09, 0x06, 0x09, 0x07, 0x15, 0x00, 0x26, 0xFF, 0x00, 0x75, 0x08, 0x95, 0x40, 0xB1, 0x02,
    0xC0,
])
# Button bits from the kernel's steam_do_deck_input_event (drivers/hid/hid-steam.c)
DECK = {"R2": 0, "L2": 1, "R1": 2, "L1": 3, "Y": 4, "B": 5, "X": 6, "A": 7,
        "up": 8, "right": 9, "left": 10, "down": 11, "select": 12, "guide": 13, "start": 14,
        "L5": 15, "R5": 16, "L3": 22, "R3": 26, "L4": 41, "R4": 42}
DECK_RUMBLE = 0xEB

KEYS = {2: "1!", 3: "2@", 4: "3#", 5: "4$", 6: "5%", 7: "6^", 8: "7&", 9: "8*", 10: "9(", 11: "0)",
        12: "-_", 13: "=+", 26: "[{", 27: "]}", 39: ";:", 40: "'\"", 41: "`~", 43: "\\|",
        51: ",<", 52: ".>", 53: "/?", 57: "  ", 28: "\n\n", 15: "\t\t"}
for _row, _start in (("qwertyuiop", 16), ("asdfghjkl", 30), ("zxcvbnm", 44)):
    KEYS.update({_start + i: c + c.upper() for i, c in enumerate(_row)})
KEY_BACKSPACE, KEY_LEFTSHIFT = 14, 42
EVIOCGRAB = 0x40044590
EVENT = struct.Struct("llHHi")


class FakeSteamDeck(hil.FakeSteamController):
    """The Deck's built-in controller, sending reports every 4 ms like the real one."""

    NAME = b"Whisker E2E Steam Deck"
    RDESC = DECK_RDESC

    def __init__(self):
        self.word = 0
        self.packet = 0
        super().__init__(product=0x1205)
        threading.Thread(target=self._stream, daemon=True).start()

    def _stream(self):
        while self.alive:
            self.packet += 1
            report = struct.pack("<BBBBIQ", 1, 0, 9, 64, self.packet, self.word).ljust(64, b"\0")
            try:
                os.write(self.fd, struct.pack(f"<IH{hil.UHID_DATA_MAX}s", hil.UHID_INPUT2, 64, report))
            except OSError:
                return
            time.sleep(0.004)

    def hold(self, *names):
        self.word = sum(1 << DECK[n] for n in names)

    def rumble_reports(self, since):
        return [c for t, c in self.commands if t >= since and c[:1] == bytes([DECK_RUMBLE])]


class Typed:
    """Reads Whisker's virtual keyboard like a game would and turns key events into text."""

    def __init__(self):
        self.text = ""
        self.shift = False
        path = next(p for p in glob.glob("/sys/class/input/event*/device/name")
                    if open(p).read().strip() == "whisker")
        self.fd = os.open("/dev/input/" + path.split("/")[4], os.O_RDONLY)
        fcntl.ioctl(self.fd, EVIOCGRAB, 1)
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        while True:
            try:
                data = os.read(self.fd, EVENT.size * 64)
            except OSError:
                return
            for _, _, kind, code, value in EVENT.iter_unpack(data):
                if kind != hil.EV_KEY:
                    continue
                if code == KEY_LEFTSHIFT:
                    self.shift = value != 0
                elif value and code == KEY_BACKSPACE:
                    self.text = self.text[:-1]
                elif value:
                    self.text += KEYS[code][self.shift] if code in KEYS else f"<{code}>"

    def take(self, settle=0.5, timeout=8.0):
        """The text typed since the last call, once typing has started and then stopped."""
        end = time.monotonic() + timeout
        last, since = self.text, time.monotonic()
        while time.monotonic() < end:
            time.sleep(0.05)
            if self.text != last:
                last, since = self.text, time.monotonic()
            elif self.text and time.monotonic() - since > settle:
                break
        text, self.text = self.text, ""
        return text


def tones(text):
    pcm = array.array("h")
    for byte in text.encode():
        for nibble in (byte >> 4, byte & 15):
            hz = TONE_BASE_HZ + nibble * TONE_STEP_HZ
            pcm.extend(int(12000 * math.sin(2 * math.pi * hz * i / MIC_RATE))
                       for i in range(int(MIC_RATE * TONE_S)))
            pcm.extend([0] * int(MIC_RATE * GAP_S))
    return pcm.tobytes()


def read_wav(path):
    with wave.open(path) as w:
        if (w.getframerate(), w.getnchannels(), w.getsampwidth()) != (MIC_RATE, 1, 2):
            sys.exit(f"deck-e2e: {path} must be 48 kHz mono 16-bit")
        return w.readframes(w.getnframes())


def words(text):
    return re.sub(r"[^a-z0-9 ]", "", text.lower()).split()


def capture_command(*command, env=None):
    return subprocess.run(command, capture_output=True, text=True, env=env).stdout


def add_microphone(workdir):
    """A microphone that hears whisker-e2e-speaker, for the PipeWire that virtual_game_mode starts."""
    conf = f"{workdir}/config/pipewire/pipewire.conf.d"
    os.makedirs(conf)
    with open(f"{conf}/mic.conf", "w") as f:
        f.write("context.objects = [ { factory = adapter args = { factory.name = support.null-audio-sink\n"
                "node.name = whisker-e2e-speaker media.class = Audio/Sink audio.position = [ MONO ] } } ]\n"
                "context.modules = [ { name = libpipewire-module-loopback args = { audio.position = [ MONO ]\n"
                "capture.props = { stream.capture.sink = true target.object = whisker-e2e-speaker }\n"
                "playback.props = { media.class = Audio/Source node.name = whisker-e2e-mic } } } ]\n")
    os.environ["XDG_CONFIG_HOME"] = f"{workdir}/config"


class Desktop:
    """Session bus and audio routing around virtual_game_mode's screen, PipeWire and gamescope socket."""

    def __init__(self, workdir, display, framebuffer):
        self.workdir = workdir
        self.framebuffer = framebuffer
        self.procs = []
        self.env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": workdir, "DISPLAY": display,
                    "XDG_RUNTIME_DIR": workdir, "XDG_CONFIG_HOME": os.environ["XDG_CONFIG_HOME"],
                    "DBUS_SESSION_BUS_ADDRESS": f"unix:path={workdir}/bus"}
        self.spawn("dbus-daemon", "--session", "--nofork", f"--address=unix:path={workdir}/bus")
        hil.wait_until(lambda: os.path.exists(f"{workdir}/bus"), 20.0)
        self.spawn("wireplumber")
        self.mic_ready = hil.wait_until(
            lambda: "whisker-e2e-mic" in capture_command("pw-cli", "ls", "Node", env=self.env), 20.0)

    def spawn(self, *command, env=None):
        log = open(f"{self.workdir}/{os.path.basename(command[0])}.log", "w")
        proc = subprocess.Popen(command, env=env or self.env, cwd=self.workdir, stdout=log, stderr=log)
        self.procs.append(proc)
        return proc

    def play(self, pcm):
        """Speaks into the microphone and returns once Whisker had time to hear all of it."""
        path = f"{self.workdir}/speech.wav"
        with wave.open(path, "w") as w:
            w.setparams((1, 2, MIC_RATE, 0, "NONE", ""))
            w.writeframes(pcm)
        subprocess.run(["pw-play", "--target", "whisker-e2e-speaker", path], env=self.env, check=True, timeout=60)
        time.sleep(0.5)

    def screen(self):
        with open(self.framebuffer, "rb") as f:
            return f.read()

    def close(self):
        for proc in reversed(self.procs):
            proc.terminate()
        for proc in self.procs:
            with contextlib.suppress(subprocess.TimeoutExpired):
                proc.wait(5)
                continue
            proc.kill()


class Whisker(hil.Whisker):
    def __init__(self, command, desktop, model):
        self.workdir = desktop.workdir
        self.lines = []
        config = f"{self.workdir}/config.yaml"
        with open(config, "w") as f:
            f.write(f"model: {model}\nbackend: cpu\ntrigger_button: L5\ntrigger_key: \"\"\n"
                    "overlay: true\noverlay_position: bottom\ntray: false\naudio_cue: false\nhaptic: true\n"
                    "history: 5\nauto_update: false\nchat_profile: none\n"
                    "pedals:\n  left:\n    action: none\n  center:\n    action: transcribe\n"
                    "    output: type\n  right:\n    action: none\n")
        self.config = config
        self.socket_path = f"{self.workdir}/whisker.sock"
        env = dict(desktop.env, WHISKER_SERVICE="1", APPIMAGE_EXTRACT_AND_RUN="1")
        self.proc = subprocess.Popen(command + ["-c", config], env=env, cwd=self.workdir,
                                     stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        threading.Thread(target=self._collect, daemon=True).start()

    def ask(self, command, timeout=12):
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(timeout)
            s.connect(self.socket_path)
            s.sendall(command.encode() + b"\n")
            return s.makefile().readline().strip()


def check_buttons(whisker, deck):
    wrong = []
    for name in DECK:
        since = whisker.mark()

        def press(name=name, since=since):
            whisker.wait("controller: waiting for a button press", since)
            deck.hold(name)
            time.sleep(0.05)
            deck.hold()
        threading.Thread(target=press, daemon=True).start()
        reply = whisker.ask("capture")
        if reply != f"{name} Steam Deck":
            wrong.append(f"{name} gave {reply!r}")
    record(f"input: all {len(DECK)} Deck buttons are recognized", not wrong, "; ".join(wrong))


def dictate(whisker, deck, desktop, pcm, during=lambda: None):
    since = whisker.mark()
    deck.hold("L5")
    started = whisker.wait(r"whisker: recording\.\.\.", since, 5.0)
    during()
    desktop.play(pcm)
    deck.hold()
    return bool(started and whisker.wait(r"whisker: (captured|below noise)", since, 5.0))


def held_and_captured(whisker, since):
    """Seconds L5 was down and seconds of audio Whisker recorded, both from its log."""
    lines = whisker.lines[since:]
    down, up = (next(t for t, line in lines if f"trigger {edge} on" in line) for edge in ("down", "up"))
    captured = next(m for _, line in lines if (m := re.search(r"captured ([\d.]+)s audio", line)))
    return up - down, float(captured[1])


def check_push_to_talk(whisker, deck, desktop, typed, args):
    pcm = read_wav(args.wav) if args.wav else tones(PHRASE)
    expected = args.expect if args.wav else PHRASE

    def same(text):
        return words(text) == words(expected) if args.wav else text == expected

    desktop.play(pcm)
    stray = typed.take(timeout=1.0)
    record("push to talk: nothing is typed while L5 is up", not stray and not whisker.seen("recording"), repr(stray))

    since = whisker.mark()
    deck.hold("L4")
    time.sleep(0.5)
    deck.hold()
    record("push to talk: another back button doesn't record", not whisker.seen("recording", since))

    seen = {}
    since = whisker.mark()
    start = time.monotonic()

    def during():
        seen["status"] = whisker.ask("status")
    ran = dictate(whisker, deck, desktop, pcm, during)
    record("push to talk: L5 down starts and L5 up stops the recording", ran and seen["status"] == "recording",
           f"status while held {seen['status']!r}")
    if ran:
        held, captured = held_and_captured(whisker, since)
        record("push to talk: audio is recorded for as long as L5 is held", abs(held - captured) < MAX_AUDIO_LOSS_S,
               f"held {held:.1f} s, recorded {captured:.1f} s")
    whisker.wait(r'^whisker: "', since, args.timeout)
    time.sleep(0.3)  # the overlay shows the text for 1.5 s, so grab the frame before anything slow
    frame = desktop.screen()
    text = typed.take(timeout=args.timeout)
    record("push to talk: the spoken text is typed on the keyboard", same(text), repr(text))
    shapes = len(hil.glyph_shapes(hil.text_pixels(frame)))
    record("overlay: the spoken text is drawn in Game Mode", shapes >= MIN_GLYPH_SHAPES, f"{shapes} distinct shapes")
    record("overlay: disappears again",
           hil.wait_until(lambda: not hil.text_pixels(desktop.screen()), 10.0) is not None)
    rumble = deck.rumble_reports(start)
    stops = [r for r in rumble if not any(r[4:9])]
    record("haptics: the Deck rumbles and stops again", len(rumble) > len(stops) > 0,
           f"{len(rumble)} rumble commands, {len(stops)} stops")
    saved = hil.wait_until(lambda: glob.glob(f"{desktop.workdir}/.local/share/pedal-stt/history/*/text.txt"), 5.0) or []
    record("history: the text is saved", len(saved) == 1 and same(open(saved[0]).read()))

    dictate(whisker, deck, desktop, bytes(MIC_RATE * 2))
    silence = typed.take(timeout=1.0)
    record("push to talk: silence types nothing", not silence, repr(silence))

    if not args.wav:
        cut = len(tones(PHRASE[:5]))
        dictate(whisker, deck, desktop, pcm[:cut])
        desktop.play(pcm[cut:])
        text = typed.take(timeout=args.timeout)
        record("push to talk: words after L5 is released are left out", text == PHRASE[:5].strip(), repr(text))
    record("push to talk: idle again", whisker.ask("status") == "idle")


def check_settings(command, whisker, desktop):
    env = dict(desktop.env, WLR_BACKENDS="headless", WLR_RENDERER="pixman", WLR_LIBINPUT_NO_DEVICES="1")
    env.pop("DISPLAY")
    desktop.spawn("sway", "-c", "/dev/null", env=env)
    ipc = hil.wait_until(lambda: glob.glob(f"{desktop.workdir}/sway-ipc.*.sock"), 20.0)
    wayland = hil.wait_until(
        lambda: [p for p in glob.glob(f"{desktop.workdir}/wayland-*") if not p.endswith(".lock")], 20.0)
    if not ipc or not wayland:
        record("settings: headless compositor", False, "sway didn't start")
        return
    env.update(SWAYSOCK=ipc[0], WAYLAND_DISPLAY=os.path.basename(wayland[0]), SDL_VIDEODRIVER="wayland")
    app = desktop.spawn(*command, "--settings", "-c", whisker.config, env=env)

    def windows():
        tree = capture_command("swaymsg", "-rt", "get_tree", env=env)
        found, stack = [], [json.loads(tree)] if tree else []
        while stack:
            node = stack.pop()
            stack += node["nodes"] + node["floating_nodes"]
            if node.get("pid") == app.pid and node["visible"]:
                found.append((node["name"], node["rect"]["width"], node["rect"]["height"]))
        return found
    start = time.monotonic()
    found = hil.wait_until(windows, 120.0)
    record("settings: the window opens", bool(found), f"{found!r} after {time.monotonic() - start:.0f} s")
    capture_command("swaymsg", "[title=.*] kill", env=env)
    with contextlib.suppress(subprocess.TimeoutExpired):
        app.wait(10)
    # settingsRun returns 1 when nothing was saved; a crash or a hang gives anything else
    record("settings: closing it exits normally", app.returncode == 1, f"exit code {app.returncode}")


def run(command, args, workdir, display, framebuffer):
    deck = desktop = whisker = None
    try:
        deck = FakeSteamDeck()
        desktop = Desktop(workdir, display, framebuffer)
        if not desktop.mic_ready:
            record("virtual microphone", False, "PipeWire node missing")
        nodes = hil.wait_until(lambda: [n for n in glob.glob("/sys/class/hidraw/hidraw*")
                                        if "00001205" in open(f"{n}/device/uevent").read()], 20.0) or []
        # Steam keeps the controller open in Game Mode, so hold it open here too
        steam = [os.open("/dev/" + os.path.basename(n), os.O_RDWR | os.O_NONBLOCK) for n in nodes]
        whisker = Whisker(command, desktop, args.model or __file__)
        ready = whisker.wait(r"whisker: ready", timeout=90)
        record("opens: Whisker starts and reports ready", bool(ready) and whisker.ask("status") == "idle")
        path = hil.device_path(whisker, "Steam Deck")
        record("input: the Deck's controller is found and streaming", path is not None, path or "")
        if ready and path:
            typed = Typed()
            check_buttons(whisker, deck)
            check_push_to_talk(whisker, deck, desktop, typed, args)
        check_settings(command, whisker, desktop)
        record("opens: still running after all checks", whisker.proc.poll() is None)
        code = whisker.stop()
        record("opens: exits cleanly", code == 0, f"exit code {code}")
        for fd in steam:
            os.close(fd)
    finally:
        if whisker and whisker.proc.poll() is None:
            whisker.proc.send_signal(signal.SIGKILL)
        if desktop:
            desktop.close()
        if deck:
            deck.destroy()
        if args.logs:
            os.makedirs(args.logs, exist_ok=True)
            for log in glob.glob(f"{workdir}/*.log"):
                shutil.copy(log, args.logs)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--whisker", required=True, help="whisker binary or extracted AppRun")
    parser.add_argument("--model", help="speech model, for a build with the real transcribe.cpp")
    parser.add_argument("--wav", help="speech to play instead of tones")
    parser.add_argument("--expect", help="words expected from --wav")
    parser.add_argument("--timeout", type=float, default=10.0, help="seconds to wait for typed text")
    parser.add_argument("--logs", help="copy the logs of the helper processes here")
    args = parser.parse_args()
    if len({bool(args.model), bool(args.wav), bool(args.expect)}) != 1:
        parser.error("--model, --wav and --expect go together")
    command = [os.path.abspath(args.whisker)]
    missing = [t for t in ("pipewire", "wireplumber", "pw-cli", "pw-play", "dbus-daemon", "Xvfb",
                           "sway", "swaymsg") if not shutil.which(t)]
    if missing:
        sys.exit(f"deck-e2e: missing {', '.join(missing)}")

    with tempfile.TemporaryDirectory(prefix="whisker-e2e-") as workdir:
        add_microphone(workdir)
        with hil.virtual_game_mode(workdir) as (display, framebuffer):
            run(command, args, workdir, display, framebuffer)

    print()
    width = max(len(name) for name, _, _ in hil.results)
    for name, status, detail in hil.results:
        print(f"{status:4}  {name.ljust(width)}  {detail}")
    failed = [r for r in hil.results if r[1] == "FAIL"]
    print(f"\n{len(hil.results) - len(failed)}/{len(hil.results)} checks passed")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
