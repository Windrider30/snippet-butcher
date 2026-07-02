"""
Clip export engine.
Bug coverage:
  #1  GOP alignment: -ss BEFORE -i
  #2  VFR fix: -r 30
  #4  Audio fade: 50 ms afade in/out
  #5  Pathing: list-based cmd, no shell=True
  #7  Crop accuracy: uses probed width/height, never hardcoded
  #9  Disk space: checked before any render starts
  #11 Metadata strip: -map_metadata -1
  #13 Progress smoothing: exponential moving average
  #14 Color space: -pix_fmt yuv420p
  #15 Temp cleanup: finally block
  #16 Audio resample: -ar 44100
  #17 Duplicate naming: timestamp-based filenames
  #19 Illegal chars: sanitize_filename()
  #20 No CMD window: CREATE_NO_WINDOW in Popen
"""
from __future__ import annotations

import datetime
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

from ffmpeg_mgr import FFmpegManager
from analyzer import CandidateClip, VideoInfo

POPEN_FLAGS = {"creationflags": 0x08000000} if sys.platform == "win32" else {}
DISK_RESERVE_BYTES = 5 * 1024 * 1024 * 1024  # 5 GB (bug #9)


def sanitize_filename(name: str) -> str:
    """Strip characters that break Windows filesystems (bug #19)."""
    for ch in r'?*:|<>"/\\':
        name = name.replace(ch, "_")
    return name[:180]


def make_even(n: int) -> int:
    return n if n % 2 == 0 else n - 1


@dataclass
class ExportSettings:
    export_16x9: bool = True
    export_9x16: bool = True
    audio_fade_ms: int = 50


class ClipExporter:
    def __init__(self, mgr: FFmpegManager):
        self.mgr = mgr
        self._temp_files: list[Path] = []

    # ------------------------------------------------------------------
    # Public
    # ------------------------------------------------------------------
    def check_disk(self, output_dir: Path) -> bool:
        try:
            free = shutil.disk_usage(output_dir).free
            return free >= DISK_RESERVE_BYTES
        except Exception:
            return True  # can't check → proceed optimistically

    def export_clip(
        self,
        vi: VideoInfo,
        clip: CandidateClip,
        output_dir: Path,
        settings: ExportSettings,
        progress_cb: Optional[Callable[[int], None]] = None,
        status_cb:   Optional[Callable[[str], None]] = None,
    ) -> list[Path]:
        """Export one clip in requested formats. Returns paths written."""
        folder = "custom" if clip.is_custom else clip.clip_type
        landscape_dir = output_dir / folder / "landscape"
        portrait_dir  = output_dir / folder / "portrait"
        landscape_dir.mkdir(parents=True, exist_ok=True)
        portrait_dir.mkdir(parents=True, exist_ok=True)
        outputs: list[Path] = []

        ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        label = sanitize_filename(f"{folder}_{ts}_{int(clip.start)}s")

        try:
            if settings.export_16x9:
                if status_cb:
                    status_cb(f"Rendering {label} (16:9)…")
                out = landscape_dir / f"{label}_16x9.mp4"
                if self._render(vi, clip, out, "16x9", settings, progress_cb):
                    outputs.append(out)

            if settings.export_9x16:
                if status_cb:
                    status_cb(f"Rendering {label} (9:16)…")
                out = portrait_dir / f"{label}_9x16.mp4"
                if self._render(vi, clip, out, "9x16", settings, progress_cb):
                    outputs.append(out)
        finally:
            self._purge_temp()  # bug #15

        return outputs

    def kill_all(self):
        self.mgr.kill_all()

    # ------------------------------------------------------------------
    # Rendering
    # ------------------------------------------------------------------
    def _render(
        self,
        vi: VideoInfo,
        clip: CandidateClip,
        out_path: Path,
        orientation: str,
        settings: ExportSettings,
        progress_cb: Optional[Callable[[int], None]],
    ) -> bool:
        fade = settings.audio_fade_ms / 1000.0
        fade_out_st = max(0.0, clip.duration - fade)

        if orientation == "16x9":
            cmd = self._cmd_16x9(vi, clip, out_path, fade, fade_out_st)
        else:
            cmd = self._cmd_9x16(vi, clip, out_path, fade, fade_out_st)

        return self._run_ffmpeg(cmd, clip.duration, progress_cb)

    def _encode_tail(self, af: str) -> list[str]:
        """Common encode options appended after -vf or -filter_complex mapping."""
        return [
            "-c:v", "libx264",
            "-preset", "fast",
            "-crf", "23",
            "-r", "30",                     # VFR fix (bug #2)
            "-pix_fmt", "yuv420p",          # mobile compat (bug #14)
            "-c:a", "aac",
            "-b:a", "128k",
            "-ar", "44100",                 # resample (bug #16)
            "-af", af,
            "-map_metadata", "-1",          # strip metadata (bug #11)
            "-movflags", "+faststart",
            "-y",
        ]

    def _cmd_16x9(
        self,
        vi: VideoInfo,
        clip: CandidateClip,
        out_path: Path,
        fade: float,
        fade_out_st: float,
    ) -> list[str]:
        if vi.is_portrait:
            # 9:16 → 16:9 with blurred background.
            # Audio MUST live inside filter_complex when -filter_complex is used;
            # mixing -filter_complex (video) with -af (audio) works on modern FFmpeg
            # but can silently drop audio on some builds, so we keep it all in one graph.
            af_chain = (
                f"afade=t=in:st=0:d={fade:.3f},"       # bug #4
                f"afade=t=out:st={fade_out_st:.3f}:d={fade:.3f},"
                f"aresample=44100"                       # bug #16
            )
            fc = (
                "[0:v]scale=1920:1080:force_original_aspect_ratio=decrease[fg];"
                "[0:v]scale=1920:1080:force_original_aspect_ratio=increase,"
                "crop=1920:1080,gblur=sigma=30[bg];"
                "[bg][fg]overlay=(W-w)/2:(H-h)/2[vout];"
                f"[0:a]{af_chain}[aout]"
            )
            return [
                str(self.mgr.ffmpeg),
                "-ss", str(clip.start),             # bug #1: -ss before -i
                "-i",  str(vi.path),
                "-t",  str(clip.duration),
                "-filter_complex", fc,
                "-map", "[vout]",
                "-map", "[aout]",
                "-c:v", "libx264",
                "-preset", "fast",
                "-crf", "23",
                "-r", "30",
                "-pix_fmt", "yuv420p",
                "-c:a", "aac",
                "-b:a", "128k",
                "-ar", "44100",
                "-map_metadata", "-1",
                "-movflags", "+faststart",
                "-y",
                str(out_path),
            ]
        else:
            # 16:9 → 16:9: simple scale + -vf, safe to use -af separately
            af = (
                f"afade=t=in:st=0:d={fade:.3f},"
                f"afade=t=out:st={fade_out_st:.3f}:d={fade:.3f},"
                f"aresample=44100"
            )
            return [
                str(self.mgr.ffmpeg),
                "-ss", str(clip.start),
                "-i",  str(vi.path),
                "-t",  str(clip.duration),
                "-vf", "scale=1920:1080",
            ] + self._encode_tail(af) + [str(out_path)]

    def _cmd_9x16(
        self,
        vi: VideoInfo,
        clip: CandidateClip,
        out_path: Path,
        fade: float,
        fade_out_st: float,
    ) -> list[str]:
        af = (
            f"afade=t=in:st=0:d={fade:.3f},"
            f"afade=t=out:st={fade_out_st:.3f}:d={fade:.3f},"
            f"aresample=44100"
        )
        if vi.is_portrait:
            # Already 9:16 — scale to standard 1080×1920
            return [
                str(self.mgr.ffmpeg),
                "-ss", str(clip.start),
                "-i",  str(vi.path),
                "-t",  str(clip.duration),
                "-vf", "scale=1080:1920",
            ] + self._encode_tail(af) + [str(out_path)]
        else:
            # 16:9 → 9:16: center-weighted crop (bug #7: use probed dims, never hardcode)
            crop_w = make_even(int(vi.height * 9 / 16))
            crop_h = vi.height
            crop_x = make_even((vi.width - crop_w) // 2)
            vf = f"crop={crop_w}:{crop_h}:{crop_x}:0,scale=1080:1920"
            return [
                str(self.mgr.ffmpeg),
                "-ss", str(clip.start),
                "-i",  str(vi.path),
                "-t",  str(clip.duration),
                "-vf", vf,
            ] + self._encode_tail(af) + [str(out_path)]

    # ------------------------------------------------------------------
    # Progress-aware ffmpeg runner
    # ------------------------------------------------------------------
    def _run_ffmpeg(
        self,
        cmd: list[str],
        duration: float,
        progress_cb: Optional[Callable[[int], None]],
    ) -> bool:
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            **POPEN_FLAGS,    # bug #20 (Windows only)
        )
        self.mgr._tracked.append(proc)

        smooth = 0.0
        try:
            while True:
                line = proc.stderr.readline()
                if not line and proc.poll() is not None:
                    break
                if "time=" in line and duration > 0:
                    m = re.search(r"time=(\d+):(\d+):([\d.]+)", line)
                    if m:
                        elapsed = (
                            int(m.group(1)) * 3600
                            + int(m.group(2)) * 60
                            + float(m.group(3))
                        )
                        raw = min(100.0, elapsed / duration * 100)
                        # Exponential smoothing to prevent jitter (bug #13)
                        smooth = smooth * 0.7 + raw * 0.3
                        if progress_cb:
                            progress_cb(int(smooth))
        finally:
            proc.wait()
            self.mgr.untrack(proc)

        if progress_cb:
            progress_cb(100)
        return proc.returncode == 0

    def _purge_temp(self):
        """Delete any .tmp / .ts artefacts regardless of success (bug #15)."""
        for f in list(self._temp_files):
            try:
                f.unlink(missing_ok=True)
            except Exception:
                pass
        self._temp_files.clear()
