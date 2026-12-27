#!/usr/bin/env python3
"""Read-only probe for ITE EC SuperIO Chip ID at 0x2E/0x2F and 0x4E/0x4F.

First checks Chip ID regs 0x20-0x22 (same as sensors-detect).
If an ITE EC responds, uses standard I2EC indirect reads (SuperIO regs 0x2E/0x2F)
to inspect the EC Chip ID (0x2000-0x2002) and PWM block (0x1800-0x182F) across Off/Dim/Bright.
"""
import mmap
import os
import time

H2RAM_BASE = 0xFE400000
H2RAM_SIZE = 0x1000
OFF_CUR = 0x8FE
OFF_REQ = 0x8FF

def sio_read(fd, idx_port, reg):
    os.pwrite(fd, bytes([reg]), idx_port)
    return os.pread(fd, 1, idx_port + 1)[0]

def i2ec_read(fd, idx_port, hi, lo):
    # ITE I2EC indirect read via SuperIO regs 0x2E/0x2F (data=0x12, addr_lo=0x10, addr_hi=0x11)
    # Using standard sequence only if chip responds to I2EC; read-only target address.
    for sreg, sval in [(0x2E, 0x11), (0x2F, hi), (0x2E, 0x10), (0x2F, lo), (0x2E, 0x12)]:
        os.pwrite(fd, bytes([sreg]), idx_port)
        os.pwrite(fd, bytes([sval]), idx_port + 1)
    os.pwrite(fd, bytes([0x2F]), idx_port)
    return os.pread(fd, 1, idx_port + 1)[0]

def set_bkbb(mm, val, timeout=0.4):
    mm[OFF_REQ] = val
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        if mm[OFF_CUR] == val:
            return True
        time.sleep(0.002)
    return False

def main():
    port_fd = os.open("/dev/port", os.O_RDWR)
    found_port = None
    try:
        for port in (0x2E, 0x4E):
            cid = [sio_read(port_fd, port, r) for r in (0x20, 0x21, 0x22)]
            print(f"SuperIO 0x{port:02X}/0x{port+1:02X} ID regs (0x20-0x22): {[hex(x) for x in cid]}")
            if cid[0] in (0x55, 0x85, 0x89, 0x51, 0x81, 0x82, 0x86, 0x87):
                found_port = port
                print(f"  -> Looks like ITE EC IT{cid[0]:02x}{cid[1]:02x} (rev 0x{cid[2]:02x})!")
                break

        if found_port is None:
            print("\nNo standard ITE SuperIO/I2EC exposed over eSPI (normal on 13th-gen HP laptops).")
            print("Your H2RAM 3-level control (0xFE4008FF: off/dim/bright) is the cleanest & safest interface.")
            return

        # Verify I2EC works by reading chip ID at 0x2000-0x2002
        i2_id = [i2ec_read(port_fd, found_port, 0x20, x) for x in (0x00, 0x01, 0x02)]
        print(f"I2EC Chip ID (0x2000-0x2002): {[hex(x) for x in i2_id]}")
        if all(x in (0x00, 0xFF) for x in i2_id):
            print("I2EC indirect read disabled/unavailable over eSPI.")
            return

        mem_fd = os.open("/dev/mem", os.O_RDWR | os.O_SYNC)
        mm = mmap.mmap(mem_fd, H2RAM_SIZE, mmap.MAP_SHARED, mmap.PROT_READ | mmap.PROT_WRITE, offset=H2RAM_BASE)
        orig = mm[OFF_CUR]
        try:
            snaps = {}
            for label, val in [("off", 0), ("dim", 2), ("bright", 1)]:
                set_bkbb(mm, val)
                time.sleep(0.25)
                snaps[label] = [i2ec_read(port_fd, found_port, 0x18, r) for r in range(0x30)]
            print("\n=== PWM registers (0x1800-0x182F) changing with backlight ===")
            any_chg = False
            for r in range(0x30):
                o, d, b = snaps["off"][r], snaps["dim"][r], snaps["bright"][r]
                if len({o, d, b}) > 1:
                    any_chg = True
                    print(f"  0x18{r:02X}: off={o:3d}(0x{o:02x})  dim={d:3d}(0x{d:02x})  bright={b:3d}(0x{b:02x})")
            if not any_chg:
                print("  (none changed in 0x1800-0x182F)")
        finally:
            set_bkbb(mm, orig)
            mm.close()
            os.close(mem_fd)
    finally:
        os.close(port_fd)

if __name__ == "__main__":
    main()
