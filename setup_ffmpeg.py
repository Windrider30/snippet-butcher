"""
One-time script: download a static FFmpeg build into bin\
Run this BEFORE build.bat, or let build.bat call it automatically.

Downloads from the official BtbN GitHub releases (GPL, Windows 64-bit).
No external Python dependencies beyond the stdlib.
"""
import os
import sys
import shutil
import zipfile
import urllib.request
from pathlib import Path

# Latest static GPL Windows build from BtbN (maintained, small-ish zip)
FFMPEG_URL = (
    "https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/"
    "ffmpeg-master-latest-win64-gpl.zip"
)

BIN_DIR = Path(__file__).parent / "bin"


def download(url: str, dest: Path):
    print(f"Downloading {url}")
    print("(This is ~70 MB — go get a coffee.)")
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req) as resp, open(dest, "wb") as f:
        total = int(resp.headers.get("Content-Length", 0))
        done  = 0
        chunk = 65536
        while True:
            block = resp.read(chunk)
            if not block:
                break
            f.write(block)
            done += len(block)
            if total:
                pct = done * 100 // total
                print(f"\r  {pct:3d}%  {done/1_000_000:.1f} MB", end="", flush=True)
    print()


def extract_bins(zip_path: Path, dest_dir: Path):
    dest_dir.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zip_path) as zf:
        names = zf.namelist()
        for target in ("ffmpeg.exe", "ffprobe.exe"):
            # Find the exe anywhere in the zip tree
            matches = [n for n in names if n.endswith(f"/{target}") or n == target]
            if not matches:
                print(f"WARNING: {target} not found in zip.")
                continue
            src = matches[0]
            out = dest_dir / target
            with zf.open(src) as zin, open(out, "wb") as fout:
                shutil.copyfileobj(zin, fout)
            print(f"  Extracted {target} → {out}")


def main():
    ffmpeg_exe  = BIN_DIR / "ffmpeg.exe"
    ffprobe_exe = BIN_DIR / "ffprobe.exe"

    if ffmpeg_exe.exists() and ffprobe_exe.exists():
        print("ffmpeg.exe and ffprobe.exe already present in bin\\  — nothing to do.")
        return

    tmp_zip = Path(__file__).parent / "_ffmpeg_tmp.zip"
    try:
        download(FFMPEG_URL, tmp_zip)
        extract_bins(tmp_zip, BIN_DIR)
    finally:
        if tmp_zip.exists():
            tmp_zip.unlink()

    if ffmpeg_exe.exists() and ffprobe_exe.exists():
        print("\nSuccess! FFmpeg is ready. Run build.bat to compile the exe.")
    else:
        print("\nSomething went wrong. Check the output above.")
        sys.exit(1)


if __name__ == "__main__":
    main()
