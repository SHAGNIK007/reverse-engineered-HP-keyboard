#!/usr/bin/env python3
import mmap
import os
import time

BASE = 0xFE400000
SIZE = 0x1000
OFF_CUR = 0x8FE
OFF_REQ = 0x8FF  # BKBB

def set_level(mm, val, timeout=0.5):
    t0 = time.monotonic()
    mm[OFF_REQ] = val
    while time.monotonic() - t0 < timeout:
        if mm[OFF_CUR] == val:
            return (time.monotonic() - t0) * 1000.0
        time.sleep(0.002)
    return None

def main():
    fd = os.open("/dev/mem", os.O_RDWR | os.O_SYNC)
    mm = mmap.mmap(fd, SIZE, mmap.MAP_SHARED, mmap.PROT_READ | mmap.PROT_WRITE, offset=BASE)
    orig = mm[OFF_CUR]
    try:
        print(f"Initial: 0x8FE(cur)={mm[OFF_CUR]} 0x8FF(req/BKBB)={mm[OFF_REQ]}")
        for label, val in [("DIM (2)", 2), ("BRIGHT (1)", 1), ("OFF (0)", 0), ("BRIGHT (1)", 1), ("DIM (2)", 2), ("OFF (0)", 0)]:
            ms = set_level(mm, val)
            if ms is not None:
                print(f"  Set {label:10s} -> EC acked (0x8FE=={mm[OFF_CUR]}) in {ms:.1f} ms")
            else:
                print(f"  Set {label:10s} -> TIMEOUT (0x8FE={mm[OFF_CUR]}, 0x8FF={mm[OFF_REQ]})")
            time.sleep(0.7)

        print("\nRunning breathing demo (3 cycles: OFF -> DIM -> BRIGHT -> DIM -> OFF)...")
        seq = [(2, 0.15), (1, 0.25), (2, 0.15), (0, 0.25)]
        for _ in range(3):
            for val, dur in seq:
                set_level(mm, val)
                time.sleep(dur)

        print("Running rapid blink demo (5 flashes)...")
        for _ in range(5):
            set_level(mm, 1)
            time.sleep(0.08)
            set_level(mm, 0)
            time.sleep(0.08)

        print("\nDone! Check how clean and responsive it looked.")
    finally:
        set_level(mm, orig)
        mm.close()
        os.close(fd)

if __name__ == "__main__":
    main()
