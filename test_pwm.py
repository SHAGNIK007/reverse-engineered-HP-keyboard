#!/usr/bin/env python3
"""Test direct 201-level hardware PWM control on ITE IT5570 DCR3 (0x1805).

Measured on HP Laptop 15-fd0xxx (8BB6, IT5570 rev 0x02):
  0x1805 = 200 (0xC8) -> OFF (0%)
  0x1805 = 100 (0x64) -> DIM (50%)
  0x1805 =   0 (0x00) -> BRIGHT (100%)
"""
import mmap
import os
import time

H2RAM_BASE = 0xFE400000
H2RAM_SIZE = 0x1000
OFF_CUR = 0x8FE
OFF_REQ = 0x8FF

SIO_IDX = 0x2E
SIO_DAT = 0x2F
PWM_HI = 0x18
PWM_LO = 0x05  # DCR3
PWM_MAX = 200  # inverted: 200 = off, 0 = bright

def i2ec_read(fd, hi, lo):
    for r, v in [(0x2E, 0x11), (0x2F, hi), (0x2E, 0x10), (0x2F, lo), (0x2E, 0x12)]:
        os.pwrite(fd, bytes([r]), SIO_IDX)
        os.pwrite(fd, bytes([v]), SIO_DAT)
    os.pwrite(fd, bytes([0x2F]), SIO_IDX)
    return os.pread(fd, 1, SIO_DAT)[0]

def i2ec_write(fd, hi, lo, val):
    val = max(0, min(PWM_MAX, int(val)))
    for r, v in [(0x2E, 0x11), (0x2F, hi), (0x2E, 0x10), (0x2F, lo), (0x2E, 0x12)]:
        os.pwrite(fd, bytes([r]), SIO_IDX)
        os.pwrite(fd, bytes([v]), SIO_DAT)
    os.pwrite(fd, bytes([0x2F]), SIO_IDX)
    os.pwrite(fd, bytes([val]), SIO_DAT)

def set_bkbb(mm, val, timeout=0.4):
    mm[OFF_REQ] = val
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        if mm[OFF_CUR] == val:
            return True
        time.sleep(0.002)
    return False

def set_pct(fd, pct):
    pct = max(0.0, min(100.0, pct))
    raw = round(PWM_MAX * (1.0 - pct / 100.0))
    i2ec_write(fd, PWM_HI, PWM_LO, raw)
    return raw

def main():
    port_fd = os.open("/dev/port", os.O_RDWR)
    mem_fd = os.open("/dev/mem", os.O_RDWR | os.O_SYNC)
    mm = mmap.mmap(mem_fd, H2RAM_SIZE, mmap.MAP_SHARED, mmap.PROT_READ | mmap.PROT_WRITE, offset=H2RAM_BASE)
    orig_bkbb = mm[OFF_CUR]
    orig_pwm = i2ec_read(port_fd, PWM_HI, PWM_LO)
    print(f"Initial: BKBB={orig_bkbb}, DCR3(0x1805)={orig_pwm}")

    try:
        # Ensure EC enables backlight rail
        set_bkbb(mm, 1)
        time.sleep(0.15)

        print("Test 1: Holding 15% brightness (raw=170) for 2 seconds...")
        raw = set_pct(port_fd, 15)
        time.sleep(2.0)
        rb = i2ec_read(port_fd, PWM_HI, PWM_LO)
        print(f"  Wrote {raw}, read back after 2s: {rb} ({'HELD!' if rb == raw else 'EC OVERWROTE IT'})")

        print("Test 2: Silky-smooth 0% -> 100% -> 0% hardware PWM sweep (3 cycles)...")
        for cycle in range(3):
            for step in range(0, 101, 2):
                set_pct(port_fd, step)
                time.sleep(0.015)
            for step in range(100, -1, -2):
                set_pct(port_fd, step)
                time.sleep(0.015)

        print("Done! Did you see a buttery-smooth 0% -> 100% -> 0% fade?")
    finally:
        set_bkbb(mm, orig_bkbb)
        i2ec_write(port_fd, PWM_HI, PWM_LO, orig_pwm)
        mm.close()
        os.close(mem_fd)
        os.close(port_fd)

if __name__ == "__main__":
    main()
