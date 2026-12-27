# HP Laptop 15-fd0xxx (8BB6 / IT5570) Keyboard Backlight PWM Controller

Reverse-engineered **201-level hardware PWM** control for the single-zone white keyboard backlight on the **HP Laptop 15-fd0xxx** (tested on SKU `B6MD1PA#ACJ` / HP 15-fd0492TU), which exposes **no** `/sys/class/leds/*kbd_backlight*` interface or `hp-wmi` backlight attribute on Linux.

## Verified Hardware
| Component | Value |
|---|---|
| Model / SKU | `HP Laptop 15-fd0xxx` (`B6MD1PA#ACJ` / 15-fd0492TU) |
| Motherboard | HP `8BB6` (rev `61.56`) |
| BIOS | AMI `F.26` (04/22/2026) |
| Embedded Controller | **ITE IT5570** (rev `0x02`) over eSPI |
| Keyboard | Internal PS/2 (`AT Translated Set 2 keyboard` via `i8042`) |
| OS / Kernel | Pop!_OS 24.04 LTS / Linux `7.3.9-76070309-generic` |
| Kernel config | `CONFIG_DEVMEM=y`, `CONFIG_IO_STRICT_DEVMEM` unset, lockdown `[none]`, Secure Boot off |

---

## Reverse-Engineering Findings

### 1. ACPI `DSDT` → `H2RA` (`0xFE400000`) & `BKBB` (`0xFE4008FF`)
Decompiling `/sys/firmware/acpi/tables/DSDT` revealed an ITE EC host-to-RAM shared memory window:
```asl
OperationRegion (H2RA, SystemMemory, 0xFE400000, 0x1000)
Field (H2RA, AnyAcc, NoLock, Preserve)
{
    ...
    Offset (0x8FF),
    BKBB,   8,
}
```
The EC hotkey methods `_Q63` and `_Q6F` read `BKBB` when `F4` cycles **Off → Dim → Bright**. Diffing read-only snapshots of `0xFE400000`–`0xFE400FFF` showed a 2-byte request/ack handshake:

| Physical Address | H2RAM Offset | Role | `OFF` | `DIM` | `BRIGHT` |
|---|---|---|---|---|---|
| `0xFE4008FE` | `0x8FE` | EC current applied state (read-only status) | `0` | `2` | `1` |
| `0xFE4008FF` | `0x8FF` (`BKBB`) | Target state written by host/EC | `0` | `2` | `1` |

> **Important handshake detail:** The EC only applies a change when **`0x8FF != 0x8FE`**. Writing both bytes simultaneously does nothing; write **only `0x8FF`** and wait for the EC to mirror the value into `0x8FE`.

*(Note: `hp-wmi` command `0x20009` used on HP Omen/Victus laptops does **not** exist in this DSDT, and `0x20008` has only stubbed/partial methods.)*

### 2. Super I/O I2EC (`0x2E`/`0x2F`) → `IT5570` Hardware PWM (`DCR3` @ `0x1805`)
Legacy ports `0x381`–`0x383` (`PEI1`–`PEI3` in DSDT) returned `0xFF`, but standard Super I/O ports **`0x2E`/`0x2F`** exposed the **ITE IT5570** (rev `0x02`) and its I2EC indirect register bridge (`reg 0x11` = addr hi, `reg 0x10` = addr lo, `reg 0x12` = data, via index `0x2E`/`0x2F`).

Scanning the PWM block (`0x1800`–`0x182F`) across Off / Dim / Bright isolated a single register:

| Backlight State | `IT5570` `DCR3` (`0x1805`) | Effective Brightness |
|---|---|---|
| `OFF` | `200` (`0xC8`) | `0%` |
| `DIM` | `100` (`0x64`) | `50%` |
| `BRIGHT` | `0` (`0x00`) | `100%` |

- Inverted PWM polarity: `raw = round(200 * (1 - pct / 100))`.
- The EC **does not** overwrite `0x1805` while the backlight rail is enabled (`BKBB = 1`), giving flicker-free, **201-step (0.5% resolution)** hardware PWM control!

---

## Architecture
```text
User / Hotkey (Super+Alt+B)
        │  (no sudo needed)
        ▼
  kbdfx client (~/.local/bin/kbdfx)
        │  JSON over /run/hp-kbd-fx.sock (mode 0600, owned by user)
        ▼
  hp-kbd-fx.service (root, /opt/hp-kbd-fx/hp_kbd_fx.py daemon)
        ├── /dev/mem  → H2RAM 0xFE4008FE / 0xFE4008FF (rail enable/ack)
        └── /dev/port → I2EC  0x2E/0x2F → DCR3 0x1805 (201-step PWM)
```
Running the daemon as a `systemd` service avoids granting passwordless `sudo` to your hotkey or shell. The root script is installed to `/opt/hp-kbd-fx/hp_kbd_fx.py` (`root:root`, `0755`), and the control socket only accepts whitelisted mode names and numeric parameters.

---

## Install (Boot Service + `kbdfx` Command + Hotkeys)

```bash
git clone https://github.com/SHAGNIK007/reverse-engineered-HP-keyboard.git
cd reverse-engineered-HP-keyboard
sudo bash ./install.sh
```

This:
1. Installs `/opt/hp-kbd-fx/hp_kbd_fx.py` (`root:root`, `0755`).
2. Installs and enables `hp-kbd-fx.service` (starts **breathe** automatically on every boot, with automatic wake-from-suspend recovery, configured for your invoking user).
3. Symlinks `./kbdfx` → `~/.local/bin/kbdfx`.

### COSMIC Desktop Hotkeys
Stored in `~/.config/cosmic/com.system76.CosmicSettings.Shortcuts/v1/custom`:
- **`Super + Alt + B`** — next pattern (with desktop notification)
- **`Super + Alt + Shift + B`** — previous pattern (with desktop notification)

*(Your physical `F4` key continues to work natively at the EC level.)*

---

## Usage (`kbdfx`, no `sudo` needed)

```bash
kbdfx status              # show active mode, BKBB state, and PWM %
kbdfx next                # cycle forward
kbdfx prev                # cycle backward
kbdfx list                # show cycle order and all patterns

# Jump straight to any mode
kbdfx breathe             # silky gamma-corrected sine wave
kbdfx aurora              # slow layered sine waves
kbdfx heartbeat           # realistic lub-dub
kbdfx pulse               # sharp attack, smooth decay
kbdfx candle              # organic cozy flicker
kbdfx fireplace           # ember swells + bright crackles
kbdfx thunder             # dim glow + lightning flashes
kbdfx ramp                # smooth sawtooth ramp
kbdfx blink               # steady blink
kbdfx strobe              # fast flash
kbdfx morse               # Morse code (default: SOS)
kbdfx cpu                 # smooth live CPU usage glow
kbdfx typing              # flash bright on keypress, fade when idle (no key logging)
kbdfx audio               # smooth 50 FPS PipeWire/PulseAudio visualizer

# Static brightness
kbdfx off
kbdfx dim
kbdfx bright
kbdfx 15                  # any 0-100% value

# Live tuning
kbdfx speed 1.5
kbdfx min 5
kbdfx max 80
kbdfx gamma 2.2
kbdfx text "HELLO"        # for morse mode
```

### Standalone CLI (without daemon)
```bash
sudo ./hp_kbd_fx.py set 25
sudo ./hp_kbd_fx.py breathe --min 5 --max 85 --speed 1.2 --restore
```

---

## Uninstall
```bash
sudo bash ./install.sh --uninstall
```

---

## Safety Notes & Caveats
- **Only two EC targets are ever written:** `BKBB` (`0xFE4008FF`) and `DCR3` (`0x1805`, clamped strictly to `0..200`).
- **Secure Boot / Kernel Lockdown:** Requires `CONFIG_DEVMEM=y` without `CONFIG_IO_STRICT_DEVMEM` and kernel lockdown disabled (`[none]`).
- **Other HP 15-fd / IT5570 units:** Always re-verify `BKBB` and `DCRx` offsets read-only before writing on a different motherboard ID or BIOS version — EC RAM layouts can shift between revisions!
- **Repository files:**
  - `hp_kbd_fx.py` — main PWM engine & daemon
  - `kbdfx` — unprivileged Unix socket CLI client
  - `hp-kbd-fx.service` — `systemd` unit
  - `install.sh` — installer/uninstaller
  - `dump.sh`, `capture_h2ram.py`, `test_bkbb.py`, `verify_bkbb.py`, `probe_ite_pwm.py`, `test_pwm.py` — reverse-engineering & verification scripts
