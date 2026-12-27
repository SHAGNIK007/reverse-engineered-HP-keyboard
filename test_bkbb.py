#!/usr/bin/env python3
import mmap
import os
import time

BASE = 0xFE400000
SIZE = 0x1000

def snap(mm):
    return (mm[0x650], mm[0x8FE], mm[0x8FF])

def main():
    fd = os.open("/dev/mem", os.O_RDWR | os.O_SYNC)
    mm = mmap.mmap(fd, SIZE, mmap.MAP_SHARED, mmap.PROT_READ | mmap.PROT_WRITE, offset=BASE)
    orig = snap(mm)
    print(f"Initial: 0x650={orig[0]} 0x8FE={orig[1]} 0x8FF(BKBB)={orig[2]}")
    print("Start with keyboard backlight OFF (press F4 if needed).")
    input("Press Enter to begin safe single-byte tests on 0x8FE / 0x8FF... ")
    orig = snap(mm)
    print(f"Baseline: 0x650={orig[0]} 0x8FE={orig[1]} 0x8FF(BKBB)={orig[2]}")

    try:
        tests = [
            ("Write 0x8FE = 1 (BRIGHT?)", [(0x8FE, 1)]),
            ("Write 0x8FF = 1 (BRIGHT?)", [(0x8FF, 1)]),
            ("Write 0x8FE = 2, 0x8FF = 2 (DIM?)", [(0x8FE, 2), (0x8FF, 2)]),
            ("Write 0x8FE = 1, 0x8FF = 1 (BRIGHT?)", [(0x8FE, 1), (0x8FF, 1)]),
        ]
        for desc, writes in tests:
            # Reset to orig first
            mm[0x8FE] = orig[1]
            mm[0x8FF] = orig[2]
            time.sleep(0.3)
            print(f"\n--- {desc} ---")
            for off, val in writes:
                mm[off] = val
            time.sleep(0.5)
            after = snap(mm)
            print(f"  Readback: 0x650={after[0]} 0x8FE={after[1]} 0x8FF(BKBB)={after[2]}")
            ans = input("  Did keyboard backlight visibly change? (y/n/describe): ").strip()
            print(f"  Result: {ans}")
    finally:
        mm[0x8FE] = orig[1]
        mm[0x8FF] = orig[2]
        time.sleep(0.2)
        restored = snap(mm)
        print(f"\nRestored: 0x650={restored[0]} 0x8FE={restored[1]} 0x8FF(BKBB)={restored[2]}")
        mm.close()
        os.close(fd)

if __name__ == "__main__":
    main()
