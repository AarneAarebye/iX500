#!/usr/bin/env python3
"""Times text recognition on this machine with made-up A4 scans, the way scanix500-server would run it
(ocrmypdf -l deu+eng --deskew). Needs what the scanix500-server package installs, no root. It works in a
temporary folder, deletes it at the end and touches nothing else.

Usage (from a Mac):  ssh node-002 'nice -n 10 python3 -' < scripts/time_ocr.py
"""
import glob
import os
import random
import resource
import subprocess
import sys
import tempfile
import time

from PIL import Image, ImageDraw, ImageFilter, ImageFont
from pypdf import PdfReader

WORDS = ("Sehr geehrte Damen und Herren hiermit bestätigen wir den Eingang Ihrer Zahlung für die Rechnung vom Januar "
         "Bitte überweisen Sie den Betrag innerhalb von vierzehn Tagen auf unser Konto Versicherung Vertrag Kündigung "
         "Größe Straße The enclosed document contains the annual statement for your account please keep it with your "
         "records payment received thank you").split()
MARKS = ["Rechnung", "Versicherung", "statement", "überweisen"]
FONTS = ["/usr/share/fonts/**/DejaVuSerif.ttf", "/usr/share/fonts/**/NimbusRoman-Regular.*",
         "/usr/share/fonts/**/LiberationSerif-Regular.ttf", "/usr/share/fonts/**/*Regular.[ot]tf"]


def font(size):
    for pattern in FONTS:
        for path in sorted(glob.glob(pattern, recursive=True)):
            try:
                return ImageFont.truetype(path, size), os.path.basename(path)
            except OSError:
                pass
    sys.exit("No usable font found.")


def page(number, fnt):
    """One gray A4 page at 300 dpi: about 400 words, slightly crooked, with a little scanner noise."""
    rnd = random.Random(number)
    img = Image.new("L", (2480, 3508), 250)
    draw = ImageDraw.Draw(img)
    y = 300
    while y < 3200:
        line = " ".join(MARKS) if y == 300 else ""
        while draw.textlength(line, font=fnt) < 1750:
            line += (" " if line else "") + rnd.choice(WORDS)
        draw.text((250, y), line, font=fnt, fill=30)
        y += 66
    img = img.rotate(rnd.uniform(-0.8, 0.8), fillcolor=250, resample=Image.BICUBIC)
    noise = Image.effect_noise(img.size, 14)
    return Image.blend(img, noise, 0.06).filter(ImageFilter.GaussianBlur(0.6))


def run(source, target, jobs):
    start = time.monotonic()
    done = subprocess.run(["ocrmypdf", "-l", "deu+eng", "--deskew", "--jobs", str(jobs), source, target],
                          capture_output=True, text=True)
    seconds = time.monotonic() - start
    if done.returncode != 0:
        sys.exit(f"ocrmypdf failed ({done.returncode}):\n{done.stderr[-1500:]}")
    return seconds


def main():
    cores = os.cpu_count() or 1
    fnt, name = font(42)
    version = subprocess.run(["ocrmypdf", "--version"], capture_output=True, text=True).stdout.strip()
    model = next((l.split(":", 1)[1].strip() for l in open("/proc/cpuinfo") if l.lower().startswith("model")
                  and not l.split(":", 1)[1].strip().isdigit()), "unknown")
    # At most one page at a time per 500 MB of free memory, so a small machine doesn't run out of it.
    free = next(int(l.split()[1]) for l in open("/proc/meminfo") if l.startswith("MemAvailable")) // 1024
    jobs_max = max(1, min(cores, free // 500))
    print(f"{model}, {cores} threads, ocrmypdf {version}, font {name}", flush=True)
    print(f"load before: {os.getloadavg()[0]:.2f}, {free} MB memory free", flush=True)
    with tempfile.TemporaryDirectory(prefix="time-ocr-") as tmp:
        images = [page(n, fnt) for n in range(10)]
        for count, jobs in ((1, jobs_max), (1, jobs_max), (10, jobs_max)):
            source, target = f"{tmp}/in.pdf", f"{tmp}/out.pdf"
            images[0].save(source, save_all=True, append_images=images[1:count], resolution=300)
            seconds = run(source, target, jobs)
            text = "\n".join(p.extract_text() for p in PdfReader(target).pages)
            found = f", {sum(text.count(m) >= count for m in MARKS)}/{len(MARKS)} test words found"
            print(f"{count:2} page(s), {jobs} at a time: {seconds:6.1f} s, {seconds / count:5.1f} s per page{found}", flush=True)
    peak = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss / 1024
    print(f"largest single process: {peak:.0f} MB", flush=True)


main()
