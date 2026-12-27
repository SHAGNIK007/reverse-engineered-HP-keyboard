#!/usr/bin/env python3
"""HP Laptop 15-fd0xxx (8BB6 / ITE IT5570) 201-level hardware PWM backlight controller.

Hardware interface discovered via DSDT + H2RAM + SuperIO I2EC reverse engineering:
  - H2RAM 0xFE4008FE: current EC-acknowledged BKBB state (read-only status)
  - H2RAM 0xFE4008FF: requested BKBB state (0=off, 2=dim, 1=bright)
  - ITE IT5570 (rev 0x02) I2EC DCR3 @ 0x1805 (via SuperIO 0x2E/0x2F):
      200 (0xC8) =   0% (OFF)
      100 (0x64) =  50% (DIM)
        0 (0x00) = 100% (BRIGHT)
"""
import argparse
import json
import math
import mmap
import os
import pwd
import random
import select
import shutil
import signal
import socket
import struct
import subprocess
import sys
import threading
import time

H2RAM_BASE = 0xFE400000
H2RAM_SIZE = 0x1000
OFF_CUR = 0x8FE
OFF_REQ = 0x8FF  # BKBB

SIO_IDX = 0x2E
SIO_DAT = 0x2F
PWM_HI = 0x18
PWM_LO = 0x05  # DCR3
PWM_MAX = 200  # inverted: 200 = off, 0 = bright

BKBB_OFF = 0
BKBB_BRIGHT = 1
BKBB_DIM = 2
STATE_LABELS = {0: "off", 1: "bright", 2: "dim"}

DEFAULT_SOCK = "/run/hp-kbd-fx.sock"

MODE_CYCLE = [
    "breathe",
    "aurora",
    "heartbeat",
    "pulse",
    "candle",
    "fireplace",
    "thunder",
    "typing",
    "cpu",
    "audio",
    "bright",
    "dim",
    "off",
]

MORSE = {
    "A": ".-", "B": "-...", "C": "-.-.", "D": "-..", "E": ".", "F": "..-.",
    "G": "--.", "H": "....", "I": "..", "J": ".---", "K": "-.-", "L": ".-..",
    "M": "--", "N": "-.", "O": "---", "P": ".--.", "Q": "--.-", "R": ".-.",
    "S": "...", "T": "-", "U": "..-", "V": "...-", "W": ".--", "X": "-..-",
    "Y": "-.--", "Z": "--..",
    "0": "-----", "1": ".----", "2": "..---", "3": "...--", "4": "....-",
    "5": ".....", "6": "-....", "7": "--...", "8": "---..", "9": "----.",
    " ": " ",
}

STOP = False

def _handle_stop(signum, frame):
    global STOP
    STOP = True

def gamma_map(level01, min_pct, max_pct, gamma):
    """Map normalized 0..1 brightness to perceptual percentage in [min_pct, max_pct]."""
    level01 = max(0.0, min(1.0, level01))
    curved = level01 ** gamma if gamma > 0 else level01
    return min_pct + (max_pct - min_pct) * curved

def _is_stopped(stop_event):
    if stop_event is not None:
        return stop_event.is_set() or STOP
    return STOP

def _wait(dt, stop_event):
    if stop_event is not None:
        return not stop_event.wait(dt) and not STOP
    if STOP:
        return False
    time.sleep(dt)
    return not STOP

class KbdPWM:
    def __init__(self, readonly=False):
        self.readonly = readonly
        self.lock = threading.Lock()
        # I2EC reads write index selector ports 0x2E/0x2F, so /dev/port needs O_RDWR even for status
        self.port_fd = os.open("/dev/port", os.O_RDWR)
        mem_flags = os.O_RDONLY | os.O_SYNC if readonly else os.O_RDWR | os.O_SYNC
        mem_prot = mmap.PROT_READ if readonly else (mmap.PROT_READ | mmap.PROT_WRITE)
        self.mem_fd = os.open("/dev/mem", mem_flags)
        self.mm = mmap.mmap(self.mem_fd, H2RAM_SIZE, mmap.MAP_SHARED, mem_prot, offset=H2RAM_BASE)
        self._last_raw = None

    def _i2ec_select(self, hi, lo):
        for r, v in [(0x2E, 0x11), (0x2F, hi), (0x2E, 0x10), (0x2F, lo), (0x2E, 0x12)]:
            os.pwrite(self.port_fd, bytes([r]), SIO_IDX)
            os.pwrite(self.port_fd, bytes([v]), SIO_DAT)

    def read_raw_pwm(self):
        with self.lock:
            self._i2ec_select(PWM_HI, PWM_LO)
            os.pwrite(self.port_fd, bytes([0x2F]), SIO_IDX)
            return os.pread(self.port_fd, 1, SIO_DAT)[0]

    def write_raw_pwm(self, raw):
        if self.readonly:
            raise RuntimeError("Opened read-only")
        raw = max(0, min(PWM_MAX, int(raw)))
        with self.lock:
            if raw == self._last_raw:
                return raw
            self._i2ec_select(PWM_HI, PWM_LO)
            os.pwrite(self.port_fd, bytes([0x2F]), SIO_IDX)
            os.pwrite(self.port_fd, bytes([raw]), SIO_DAT)
            self._last_raw = raw
            return raw

    def get_bkbb(self):
        with self.lock:
            return self.mm[OFF_CUR]

    def set_bkbb(self, level, timeout=0.3):
        if self.readonly:
            raise RuntimeError("Opened read-only")
        with self.lock:
            if self.mm[OFF_CUR] == level and self.mm[OFF_REQ] == level:
                return True
            self.mm[OFF_REQ] = level
            t0 = time.monotonic()
            while time.monotonic() - t0 < timeout:
                if self.mm[OFF_CUR] == level:
                    self._last_raw = None  # EC may have updated DCR3
                    return True
                time.sleep(0.002)
            return False

    def enable_rail(self):
        if self.get_bkbb() == BKBB_OFF:
            cur_raw = self.read_raw_pwm()
            self.set_bkbb(BKBB_BRIGHT)
            with self.lock:
                self._last_raw = None
            self.write_raw_pwm(cur_raw)

    def invalidate_cache(self):
        with self.lock:
            self._last_raw = None

    def set_pct(self, pct):
        pct = max(0.0, min(100.0, float(pct)))
        raw = round(PWM_MAX * (1.0 - pct / 100.0))
        self.write_raw_pwm(raw)
        return raw

    def set_static(self, pct):
        pct = max(0.0, min(100.0, float(pct)))
        if pct == 0.0:
            self.set_bkbb(BKBB_OFF)
            self.write_raw_pwm(PWM_MAX)
            return PWM_MAX
        if pct == 100.0:
            self.set_bkbb(BKBB_BRIGHT)
            self.write_raw_pwm(0)
            return 0
        self.enable_rail()
        return self.set_pct(pct)

    def raw_to_pct(self, raw):
        return max(0.0, min(100.0, (PWM_MAX - raw) / PWM_MAX * 100.0))

    def close(self):
        with self.lock:
            self.mm.close()
            os.close(self.mem_fd)
            os.close(self.port_fd)

def find_kbd_event():
    try:
        data = open("/proc/bus/input/devices").read()
    except OSError:
        return None
    for block in data.split("\n\n"):
        if "AT Translated Set 2 keyboard" in block:
            for line in block.splitlines():
                if line.startswith("H: Handlers="):
                    for tok in line.split():
                        if tok.startswith("event"):
                            return f"/dev/input/{tok}"
    return None

# ---------------- Smooth 60 FPS Hardware PWM Patterns ----------------

def _check_resume(kb, last_wall_ref):
    now = time.time()
    if now - last_wall_ref[0] > 3.0:
        kb.invalidate_cache()
        kb.enable_rail()
    last_wall_ref[0] = now

def pat_breathe(kb, cfg, stop_event=None):
    t = 0.0
    dt = 1.0 / 60.0
    last_wall = [time.time()]
    while _wait(dt, stop_event):
        _check_resume(kb, last_wall)
        period = 3.6 / cfg["speed"]
        lvl = 0.5 - 0.5 * math.cos(2.0 * math.pi * t / period)
        kb.set_pct(gamma_map(lvl, cfg["min"], cfg["max"], cfg["gamma"]))
        t += dt

def pat_pulse(kb, cfg, stop_event=None):
    t = 0.0
    dt = 1.0 / 60.0
    last_wall = [time.time()]
    while _wait(dt, stop_event):
        _check_resume(kb, last_wall)
        period = 1.6 / cfg["speed"]
        phase = (t % period) / period
        lvl = (phase / 0.08) if phase < 0.08 else math.exp(-5.0 * (phase - 0.08))
        kb.set_pct(gamma_map(lvl, cfg["min"], cfg["max"], cfg["gamma"]))
        t += dt

def pat_heartbeat(kb, cfg, stop_event=None):
    t = 0.0
    dt = 1.0 / 60.0
    last_wall = [time.time()]
    while _wait(dt, stop_event):
        _check_resume(kb, last_wall)
        period = 1.25 / cfg["speed"]
        p = (t % period) / period
        b1 = math.exp(-((p - 0.14) / 0.045) ** 2)
        b2 = 0.72 * math.exp(-((p - 0.28) / 0.055) ** 2)
        kb.set_pct(gamma_map(max(b1, b2), cfg["min"], cfg["max"], cfg["gamma"]))
        t += dt

def pat_aurora(kb, cfg, stop_event=None):
    t = 0.0
    dt = 1.0 / 60.0
    last_wall = [time.time()]
    while _wait(dt, stop_event):
        _check_resume(kb, last_wall)
        s = t * cfg["speed"]
        v = (
            0.50 * (0.5 + 0.5 * math.sin(s * 0.9))
            + 0.30 * (0.5 + 0.5 * math.sin(s * 1.7 + 1.1))
            + 0.20 * (0.5 + 0.5 * math.sin(s * 2.9 + 2.4))
        )
        kb.set_pct(gamma_map(v, cfg["min"], cfg["max"], cfg["gamma"]))
        t += dt

def pat_candle(kb, cfg, stop_event=None):
    dt = 1.0 / 45.0
    cur = 0.55
    target = 0.65
    next_pick = 0.0
    t = 0.0
    last_wall = [time.time()]
    while _wait(dt, stop_event):
        _check_resume(kb, last_wall)
        if t >= next_pick:
            target = random.triangular(0.18, 1.0, 0.70)
            next_pick = t + random.uniform(0.04, 0.18) / cfg["speed"]
        cur += (target - cur) * min(1.0, 0.28 * cfg["speed"])
        kb.set_pct(gamma_map(cur, cfg["min"], cfg["max"], cfg["gamma"]))
        t += dt

def pat_fireplace(kb, cfg, stop_event=None):
    dt = 1.0 / 45.0
    cur = 0.35
    target = 0.4
    next_pick = 0.0
    t = 0.0
    last_wall = [time.time()]
    while _wait(dt, stop_event):
        _check_resume(kb, last_wall)
        if t >= next_pick:
            if random.random() < 0.14:
                target = random.uniform(0.85, 1.0)
                next_pick = t + random.uniform(0.03, 0.08) / cfg["speed"]
            else:
                target = random.uniform(0.12, 0.55)
                next_pick = t + random.uniform(0.08, 0.30) / cfg["speed"]
        cur += (target - cur) * min(1.0, 0.22 * cfg["speed"])
        kb.set_pct(gamma_map(cur, cfg["min"], cfg["max"], cfg["gamma"]))
        t += dt

def pat_thunder(kb, cfg, stop_event=None):
    dt = 1.0 / 60.0
    base = 0.12
    lvl = base
    last_wall = [time.time()]
    next_strike = time.monotonic() + random.uniform(1.5, 4.0) / cfg["speed"]
    while _wait(dt, stop_event):
        _check_resume(kb, last_wall)
        if time.monotonic() >= next_strike:
            flashes = random.randint(1, 3)
            for i in range(flashes):
                kb.set_pct(gamma_map(1.0 if i == 0 else random.uniform(0.65, 1.0), cfg["min"], cfg["max"], cfg["gamma"]))
                if not _wait(random.uniform(0.03, 0.08), stop_event):
                    return
                kb.set_pct(gamma_map(base, cfg["min"], cfg["max"], cfg["gamma"]))
                if i < flashes - 1 and not _wait(random.uniform(0.04, 0.11), stop_event):
                    return
            lvl = 0.85
            next_strike = time.monotonic() + random.uniform(2.0, 6.0) / cfg["speed"]
        lvl = base + (lvl - base) * 0.88
        kb.set_pct(gamma_map(lvl, cfg["min"], cfg["max"], cfg["gamma"]))

def pat_ramp(kb, cfg, stop_event=None):
    t = 0.0
    dt = 1.0 / 60.0
    last_wall = [time.time()]
    while _wait(dt, stop_event):
        _check_resume(kb, last_wall)
        period = 2.0 / cfg["speed"]
        lvl = (t % period) / period
        kb.set_pct(gamma_map(lvl, cfg["min"], cfg["max"], cfg["gamma"]))
        t += dt

def pat_blink(kb, cfg, stop_event=None):
    last_wall = [time.time()]
    while not _is_stopped(stop_event):
        _check_resume(kb, last_wall)
        half = 0.45 / cfg["speed"]
        kb.set_pct(cfg["max"])
        if not _wait(half, stop_event):
            return
        kb.set_pct(cfg["min"])
        if not _wait(half, stop_event):
            return

def pat_strobe(kb, cfg, stop_event=None):
    last_wall = [time.time()]
    while not _is_stopped(stop_event):
        _check_resume(kb, last_wall)
        half = 0.055 / cfg["speed"]
        kb.set_pct(cfg["max"])
        if not _wait(half, stop_event):
            return
        kb.set_pct(cfg["min"])
        if not _wait(half, stop_event):
            return

def pat_morse(kb, cfg, stop_event=None):
    text = cfg.get("text", "SOS")
    last_wall = [time.time()]
    while not _is_stopped(stop_event):
        _check_resume(kb, last_wall)
        unit = 0.12 / cfg["speed"]
        for ch in text.upper():
            code = MORSE.get(ch)
            if not code:
                continue
            if code == " ":
                kb.set_pct(cfg["min"])
                if not _wait(unit * 4, stop_event):
                    return
                continue
            for sym in code:
                kb.set_pct(cfg["max"])
                if not _wait(unit * (3 if sym == "-" else 1), stop_event):
                    return
                kb.set_pct(cfg["min"])
                if not _wait(unit, stop_event):
                    return
            if not _wait(unit * 2, stop_event):
                return
        if not _wait(unit * 6, stop_event):
            return

def read_cpu_times():
    parts = [int(x) for x in open("/proc/stat").readline().split()[1:]]
    idle = parts[3] + (parts[4] if len(parts) > 4 else 0)
    return sum(parts), idle

def pat_cpu(kb, cfg, stop_event=None):
    prev_tot, prev_idle = read_cpu_times()
    smoothed = 0.0
    last_sample = time.monotonic()
    dt = 1.0 / 30.0
    target = 0.0
    last_wall = [time.time()]
    while _wait(dt, stop_event):
        _check_resume(kb, last_wall)
        now = time.monotonic()
        if now - last_sample >= 0.25 / cfg["speed"]:
            tot, idle = read_cpu_times()
            dtot, di = tot - prev_tot, idle - prev_idle
            prev_tot, prev_idle = tot, idle
            target = 0.0 if dtot == 0 else max(0.0, min(1.0, 1.0 - di / dtot))
            last_sample = now
        smoothed += (target - smoothed) * 0.12
        kb.set_pct(gamma_map(smoothed, cfg["min"], cfg["max"], cfg["gamma"]))

def pat_typing(kb, cfg, stop_event=None):
    dev = find_kbd_event()
    if not dev:
        while _wait(1.0, stop_event):
            dev = find_kbd_event()
            if dev:
                break
        if not dev:
            return
    ev_fmt = "llHHI"  # struct input_event on 64-bit Linux
    ev_size = struct.calcsize(ev_fmt)
    fd = os.open(dev, os.O_RDONLY | os.O_NONBLOCK)
    lvl = 0.0
    last_wall = [time.time()]
    try:
        while not _is_stopped(stop_event):
            _check_resume(kb, last_wall)
            r, _, _ = select.select([fd], [], [], 1.0 / 60.0)
            if r:
                try:
                    buf = os.read(fd, ev_size * 16)
                except BlockingIOError:
                    buf = b""
                for i in range(0, len(buf) - ev_size + 1, ev_size):
                    _, _, ev_type, _, ev_val = struct.unpack(ev_fmt, buf[i:i+ev_size])
                    if ev_type == 1 and ev_val == 1:
                        lvl = 1.0
            else:
                decay = math.exp(-2.6 * cfg["speed"] / 60.0)
                lvl *= decay
                if lvl < 0.005:
                    lvl = 0.0
            kb.set_pct(gamma_map(lvl, cfg["min"], cfg["max"], cfg["gamma"]))
    finally:
        os.close(fd)

def pat_audio(kb, cfg, stop_event=None):
    if not shutil.which("parec"):
        while _wait(1.0, stop_event):
            pass
        return

    user = cfg.get("user") or os.environ.get("SUDO_USER")
    cmd = ["parec", "-d", "@DEFAULT_MONITOR@", "--format=s16le", "--rate=16000", "--channels=1", "--latency-msec=25"]
    env = os.environ.copy()
    if os.geteuid() == 0 and user:
        pw = pwd.getpwnam(user)
        env["XDG_RUNTIME_DIR"] = f"/run/user/{pw.pw_uid}"
        env["HOME"] = pw.pw_dir
        cmd = ["sudo", "-u", user, "-E"] + cmd

    chunk = 640  # ~20 ms at 16 kHz mono (~50 FPS)
    last_wall = [time.time()]
    while not _is_stopped(stop_event):
        proc = None
        try:
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env)
            peak_ema = 1800.0
            smoothed = 0.0
            while not _is_stopped(stop_event):
                _check_resume(kb, last_wall)
                r, _, _ = select.select([proc.stdout], [], [], 0.1)
                if not r:
                    continue
                data = proc.stdout.read(chunk)
                if not data:
                    break
                samples = struct.unpack(f"<{len(data)//2}h", data)
                if not samples:
                    continue
                rms = (sum(s * s for s in samples) / len(samples)) ** 0.5
                peak_ema = max(rms, peak_ema * 0.996, 450.0)
                target = max(0.0, min(1.0, (rms / peak_ema - 0.04) / 0.85))
                coeff = 0.55 if target > smoothed else 0.16 * cfg["speed"]
                smoothed += (target - smoothed) * min(1.0, coeff)
                kb.set_pct(gamma_map(smoothed, cfg["min"], cfg["max"], cfg["gamma"]))
        finally:
            if proc is not None:
                proc.terminate()
                try:
                    proc.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    proc.kill()
        if not _is_stopped(stop_event):
            _wait(1.5, stop_event)  # wait for PipeWire/PulseAudio on boot

def parse_level(val):
    low = str(val).lower()
    if low == "off":
        return 0.0
    if low in ("dim", "low"):
        return 50.0
    if low in ("bright", "high", "max"):
        return 100.0
    try:
        pct = float(low.rstrip("%"))
    except ValueError:
        raise argparse.ArgumentTypeError("Use off|dim|bright or a number 0-100 (e.g. 15 or 37.5)")
    if not (0.0 <= pct <= 100.0):
        raise argparse.ArgumentTypeError("Brightness percentage must be between 0 and 100")
    return pct

PATTERNS = {
    "breathe": ("Silky gamma-corrected sine breathing", pat_breathe),
    "pulse": ("Sharp attack with smooth exponential fade", pat_pulse),
    "heartbeat": ("Smooth lub-dub double heartbeat", pat_heartbeat),
    "aurora": ("Slow dreamy layered sine waves", pat_aurora),
    "candle": ("Cozy organic warm flicker", pat_candle),
    "fireplace": ("Ember swells with bright crackles", pat_fireplace),
    "thunder": ("Dim glow with lightning flashes", pat_thunder),
    "ramp": ("Smooth sawtooth ramp up", pat_ramp),
    "blink": ("Steady on/off blink", pat_blink),
    "strobe": ("Fast hard strobe", pat_strobe),
    "morse": ("Blink Morse code text", pat_morse),
    "cpu": ("Smooth live CPU usage glow", pat_cpu),
    "typing": ("Flash bright on keypress, fade smoothly when idle", pat_typing),
    "audio": ("Smooth 50 FPS audio-reactive visualizer", pat_audio),
}

# ---------------- Daemon Mode (boot service + Unix socket IPC) ----------------

class BacklightDaemon:
    def __init__(self, sock_path, user, default_mode, cfg):
        self.sock_path = sock_path
        self.user = user
        self.cfg = dict(cfg)
        self.cfg["user"] = user
        self.kb = KbdPWM(readonly=False)
        self.mode = default_mode
        self.static_pct = None
        self.worker = None
        self.worker_stop = None
        self.ctrl_lock = threading.Lock()

    def _stop_worker(self):
        if self.worker_stop is not None:
            self.worker_stop.set()
        if self.worker is not None and self.worker.is_alive():
            self.worker.join(timeout=2.0)
        self.worker = None
        self.worker_stop = None

    def apply_mode(self, mode, pct=None):
        with self.ctrl_lock:
            self._stop_worker()
            if pct is not None:
                pct = max(0.0, min(100.0, float(pct)))
                self.mode = f"{pct:g}%"
                self.static_pct = pct
                self.kb.set_static(pct)
                return self._status_dict()

            if mode in ("off", "dim", "bright"):
                level_map = {"off": 0.0, "dim": 50.0, "bright": 100.0}
                self.mode = mode
                self.static_pct = level_map[mode]
                self.kb.set_static(self.static_pct)
                return self._status_dict()

            if mode not in PATTERNS:
                return {"ok": False, "error": f"Unknown mode: {mode}"}

            self.mode = mode
            self.static_pct = None
            self.kb.enable_rail()
            self.worker_stop = threading.Event()
            cfg_copy = dict(self.cfg)
            fn = PATTERNS[mode][1]
            self.worker = threading.Thread(
                target=fn, args=(self.kb, cfg_copy, self.worker_stop), daemon=True
            )
            self.worker.start()
            return self._status_dict()

    def _status_dict(self):
        bk = self.kb.get_bkbb()
        raw = self.kb.read_raw_pwm()
        return {
            "ok": True,
            "mode": self.mode,
            "bkbb": STATE_LABELS.get(bk, str(bk)),
            "raw_pwm": raw,
            "pct": round(self.kb.raw_to_pct(raw), 1),
            "speed": self.cfg["speed"],
            "min": self.cfg["min"],
            "max": self.cfg["max"],
            "gamma": self.cfg["gamma"],
            "cycle": MODE_CYCLE,
        }

    def handle_request(self, req):
        cmd = req.get("cmd")
        if cmd == "status":
            return self._status_dict()
        if cmd == "list":
            return {"ok": True, "cycle": MODE_CYCLE, "patterns": sorted(PATTERNS.keys())}
        if cmd == "next":
            idx = MODE_CYCLE.index(self.mode) if self.mode in MODE_CYCLE else -1
            return self.apply_mode(MODE_CYCLE[(idx + 1) % len(MODE_CYCLE)])
        if cmd == "prev":
            idx = MODE_CYCLE.index(self.mode) if self.mode in MODE_CYCLE else 0
            return self.apply_mode(MODE_CYCLE[(idx - 1) % len(MODE_CYCLE)])
        if cmd == "set_mode":
            if "pct" in req and req["pct"] is not None:
                return self.apply_mode(None, pct=req["pct"])
            mode = str(req.get("mode", "")).strip().lower()
            if mode in ("0", "off"):
                return self.apply_mode("off")
            if mode in ("dim", "low"):
                return self.apply_mode("dim")
            if mode in ("bright", "high", "max"):
                return self.apply_mode("bright")
            try:
                pct = float(mode.rstrip("%"))
                if 0.0 <= pct <= 100.0:
                    return self.apply_mode(None, pct=pct)
            except ValueError:
                pass
            return self.apply_mode(mode)
        if cmd == "set_params":
            for k in ("speed", "min", "max", "gamma"):
                if k in req and req[k] is not None:
                    v = float(req[k])
                    if k == "speed" and v <= 0:
                        return {"ok": False, "error": "speed must be > 0"}
                    if k in ("min", "max"):
                        v = max(0.0, min(100.0, v))
                    self.cfg[k] = v
            if self.cfg["max"] < self.cfg["min"]:
                self.cfg["max"] = self.cfg["min"]
            if "text" in req and req["text"]:
                self.cfg["text"] = str(req["text"])
            if self.static_pct is None and self.mode in PATTERNS:
                return self.apply_mode(self.mode)
            return self._status_dict()
        return {"ok": False, "error": f"Unknown command: {cmd}"}

    def run(self):
        if os.path.exists(self.sock_path):
            os.unlink(self.sock_path)
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        srv.bind(self.sock_path)
        if self.user:
            pw = pwd.getpwnam(self.user)
            os.chown(self.sock_path, pw.pw_uid, pw.pw_gid)
        os.chmod(self.sock_path, 0o600)
        srv.listen(8)
        srv.settimeout(0.5)

        print(f"hp-kbd-fx daemon listening on {self.sock_path} (default={self.mode})", flush=True)
        self.apply_mode(self.mode)
        try:
            while not STOP:
                try:
                    conn, _ = srv.accept()
                except socket.timeout:
                    continue
                with conn:
                    conn.settimeout(2.0)
                    try:
                        data = conn.recv(4096)
                        if not data:
                            continue
                        req = json.loads(data.decode("utf-8"))
                        resp = self.handle_request(req)
                    except Exception as e:
                        resp = {"ok": False, "error": str(e)}
                    conn.sendall((json.dumps(resp) + "\n").encode("utf-8"))
        finally:
            self._stop_worker()
            try:
                srv.close()
                if os.path.exists(self.sock_path):
                    os.unlink(self.sock_path)
            except OSError:
                pass
            self.kb.close()

def main():
    signal.signal(signal.SIGINT, _handle_stop)
    signal.signal(signal.SIGTERM, _handle_stop)

    p = argparse.ArgumentParser(
        description="HP 15-fd0xxx (8BB6 / IT5570) 201-level hardware PWM keyboard backlight controller"
    )
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status", help="Show current BKBB state and hardware PWM %%")

    sp_set = sub.add_parser("set", help="Set exact brightness: off|dim|bright or 0-100%%")
    sp_set.add_argument("level", type=parse_level)

    sp_daemon = sub.add_parser("daemon", help="Run background daemon with Unix socket control")
    sp_daemon.add_argument("--socket", default=DEFAULT_SOCK, help=f"Socket path (default: {DEFAULT_SOCK})")
    sp_daemon.add_argument("--user", default=None, help="User allowed to control socket & run parec")
    sp_daemon.add_argument("--default-mode", default="breathe", help="Startup mode (default: breathe)")
    sp_daemon.add_argument("--speed", type=float, default=1.0)
    sp_daemon.add_argument("--min", type=float, default=0.0)
    sp_daemon.add_argument("--max", type=float, default=100.0)
    sp_daemon.add_argument("--gamma", type=float, default=2.2)
    sp_daemon.add_argument("--text", default="SOS")

    for name, (hlp, _) in PATTERNS.items():
        sp = sub.add_parser(name, help=hlp)
        sp.add_argument("--speed", type=float, default=1.0, help="Speed multiplier (default: 1.0)")
        sp.add_argument("--min", type=float, default=0.0, help="Minimum brightness %% (default: 0)")
        sp.add_argument("--max", type=float, default=100.0, help="Maximum brightness %% (default: 100)")
        sp.add_argument("--gamma", type=float, default=2.2, help="Perceptual gamma curve (default: 2.2)")
        sp.add_argument("--restore", action="store_true", help="Restore original state on exit")
        if name == "morse":
            sp.add_argument("--text", default="SOS", help="Text to blink in Morse code (default: SOS)")

    args = p.parse_args()

    if args.cmd == "status":
        kb = KbdPWM(readonly=True)
        try:
            bk = kb.get_bkbb()
            raw = kb.read_raw_pwm()
            pct = kb.raw_to_pct(raw)
            print(f"BKBB: {STATE_LABELS.get(bk, f'unknown({bk})')} ({bk}) | DCR3(0x1805): {raw}/200 ({pct:.1f}%)")
        finally:
            kb.close()
        return

    if args.cmd == "daemon":
        cfg = {
            "speed": max(0.05, args.speed),
            "min": max(0.0, min(100.0, args.min)),
            "max": max(0.0, min(100.0, args.max)),
            "gamma": args.gamma,
            "text": args.text,
        }
        BacklightDaemon(args.socket, args.user, args.default_mode, cfg).run()
        return

    kb = KbdPWM(readonly=False)
    orig_bkbb = kb.get_bkbb()
    orig_raw = kb.read_raw_pwm()
    try:
        if args.cmd == "set":
            raw = kb.set_static(args.level)
            print(f"Set {args.level:.1f}% (DCR3={raw}/200)")
            return

        if args.speed <= 0:
            p.error("--speed must be > 0")
        args.min = max(0.0, min(100.0, args.min))
        args.max = max(args.min, min(100.0, args.max))

        kb.enable_rail()
        cfg = {
            "speed": args.speed,
            "min": args.min,
            "max": args.max,
            "gamma": args.gamma,
            "text": getattr(args, "text", "SOS"),
        }
        print(f"Running '{args.cmd}' (PWM 201-step, range={args.min:.0f}-{args.max:.0f}%, speed={args.speed}, gamma={args.gamma}). Ctrl+C to stop.")
        PATTERNS[args.cmd][1](kb, cfg)
    finally:
        if getattr(args, "restore", False):
            kb.set_bkbb(orig_bkbb)
            kb.write_raw_pwm(orig_raw)
        kb.close()

if __name__ == "__main__":
    main()
