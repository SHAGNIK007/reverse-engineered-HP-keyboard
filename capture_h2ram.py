#!/usr/bin/env python3
import mmap
import os
import sys
import time

BASE = 0xFE400000
SIZE = 0x1000
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "h2ram")
os.makedirs(OUT, exist_ok=True)

def read_h2ram(mm):
    mm.seek(0)
    return mm.read(SIZE)

def main():
    fd = os.open("/dev/mem", os.O_RDONLY | os.O_SYNC)
    mm = mmap.mmap(fd, SIZE, mmap.MAP_SHARED, mmap.PROT_READ, offset=BASE)
    try:
        steps = [
            ("off", "Press F4 until keyboard backlight is OFF"),
            ("dim", "Press F4 until keyboard backlight is DIM"),
            ("bright", "Press F4 until keyboard backlight is BRIGHT"),
            ("off2", "Press F4 back to OFF"),
        ]
        snaps = {}
        for label, prompt in steps:
            input(f"{prompt}, then press Enter... ")
            a = read_h2ram(mm)
            time.sleep(0.5)
            b = read_h2ram(mm)
            open(f"{OUT}/{label}_1.bin", "wb").write(a)
            open(f"{OUT}/{label}_2.bin", "wb").write(b)
            snaps[label] = (a, b)
            print(f"  Captured {label}: BKBB(0x8FF) = {a[0x8FF]} -> {b[0x8FF]}")

        print("\n=== Stable bytes differing across off / dim / bright / off2 ===")
        for i in range(SIZE):
            o1, o2 = snaps["off"]
            d1, d2 = snaps["dim"]
            b1, b2 = snaps["bright"]
            o3, o4 = snaps["off2"]
            if o1[i] == o2[i] == o3[i] == o4[i] and d1[i] == d2[i] and b1[i] == b2[i]:
                if len({o1[i], d1[i], b1[i]}) > 1:
                    print(f"  offset 0x{i:03X} (phys 0x{BASE+i:08X}): off={o1[i]:3d}(0x{o1[i]:02x}) dim={d1[i]:3d}(0x{d1[i]:02x}) bright={b1[i]:3d}(0x{b1[i]:02x})")

        print("\n=== ALL bytes that changed at all ===")
        shown = 0
        for i in range(SIZE):
            vals = [snaps[k][j][i] for k in ["off", "dim", "bright", "off2"] for j in (0, 1)]
            if len(set(vals)) > 1:
                print(f"  0x{i:03X}: off={vals[0]:02x},{vals[1]:02x} dim={vals[2]:02x},{vals[3]:02x} bright={vals[4]:02x},{vals[5]:02x} off2={vals[6]:02x},{vals[7]:02x}")
                shown += 1
                if shown >= 80:
                    print("  ... (truncated)")
                    break
    finally:
        mm.close()
        os.close(fd)

    # Fix ownership if run with sudo
    uid = os.environ.get("SUDO_UID")
    gid = os.environ.get("SUDO_GID")
    if uid and gid:
        uid, gid = int(uid), int(gid)
        os.chown(OUT, uid, gid)
        for fn in os.listdir(OUT):
            os.chown(os.path.join(OUT, fn), uid, gid)

if __name__ == "__main__":
    main()
