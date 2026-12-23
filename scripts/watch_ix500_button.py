#!/usr/bin/env python3
"""Watches the iX500's Scan button the way the scan tray would: looks for the scanner on USB, and only while it is
there reads the button every 1.5 s. It never scans. Every event is printed with its time; Ctrl-C ends it with a summary.

On the hub machine (installed scanix500-server, as its user):
  scp scripts/watch_ix500_button.py dossiary-hub:/tmp/
  ssh -t dossiary-hub 'cd / && sudo -u scanix500 env SANE_CONFIG_DIR=/etc/scanix500/sane.d: python3 /tmp/watch_ix500_button.py'
"""
import sys
import time
from datetime import datetime

INTERVAL = 1.5
IX500_USB = (0x04C5, 0x132B)


def say(text):
    print(f"{datetime.now():%H:%M:%S}  {text}", flush=True)


def watch(usb_ids, resolve, pressed, reset, sleep=time.sleep, clock=time.monotonic, stop=lambda: False):
    """Runs until Ctrl-C (or `stop`); returns (presses, reads, slowest read in seconds)."""
    present = held = False
    device = None
    presses = reads = 0
    slowest = 0.0
    since = clock()
    say("Waiting for the iX500 (switch it on by opening it).")
    try:
        while not stop():
            here = IX500_USB in usb_ids()
            if here != present:
                minutes = (clock() - since) / 60
                say("iX500 is on." if here else f"iX500 is off, after {minutes:.0f} min.")
                present, since, device, held = here, clock(), None, False
            if present:
                start = clock()
                try:
                    if device is None:
                        device = resolve()
                        if device is not None:
                            say("Ready: press the button.")
                    down = device is not None and pressed(device)
                finally:
                    reset()
                if device is not None:
                    reads += 1
                    slowest = max(slowest, clock() - start)
                if down and not held:
                    presses += 1
                    say(f"Press {presses}")
                held = down
            sleep(INTERVAL)
    except KeyboardInterrupt:
        pass
    print()
    say(f"{presses} presses seen, {reads} reads, slowest read {slowest:.1f} s")
    return presses, reads, slowest


if __name__ == "__main__":
    for folder in ("/usr/lib/scanix500", "/usr/lib/python3/dist-packages"):
        sys.path.append(folder)
    from scanix500.menubar.button_watcher import button_pressed, resolve_device_name, sane_exit
    from scanix500.scanners import usb_ids
    watch(usb_ids, resolve_device_name, button_pressed, sane_exit)
