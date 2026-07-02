"""
Video analysis engine.
Uses only ffmpeg/ffprobe — no OpenCV dependency, no frame lists in RAM.
Bug coverage addressed here:
  #2  VFR: probe reports r_frame_rate
  #3  Memory: generator-style chunked analysis, never loads full video
  #12 Short scene filter: discard scene timestamps < 2 s apart
  #18 Long file: chunk analysis in 10-min windows for > 30-min videos
"""
from __future__ import annotations

import json
import re
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Generator, Optional

from ffmpeg_mgr import FFmpegManager

CLIP_TYPES = {
    "teaser":    15,
    "short":     30,
    "deep_dive": 60,
}

CLIP_TARGETS_DEFAULT = {    # how many to pre-select by default
    "teaser":    5,
    "short":     3,
    "deep_dive": 2,
}


@dataclass
class VideoInfo:
    path: Path
    width: int
    height: int
    duration: float
    fps: float
    is_portrait: bool   # True when height > width (9:16 source)


@dataclass
class CandidateClip:
    start: float
    end: float
    duration: float
    clip_type: str
    audio_score: float
    scene_score: float
    combined_score: float
    thumbnail_path: Optional[Path] = None
    selected: bool = True
    is_custom: bool = False


class VideoAnalyzer:
    CHUNK = 600         # 10-minute analysis chunk (bug #18)
    MIN_SCENE_GAP = 2.0 # discard scene changes < 2 s apart (bug #12)

    def __init__(self, mgr: FFmpegManager):
        self.mgr = mgr

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------
    def probe(self, path: Path) -> VideoInfo:
        cmd = [
            str(self.mgr.ffprobe),
            "-v", "quiet",
            "-print_format", "json",
            "-show_streams",
            "-show_format",
            str(path),
        ]
        r = self.mgr.run(cmd)
        data = json.loads(r.stdout)

        vs = next(s for s in data["streams"] if s["codec_type"] == "video")
        w = int(vs["width"])
        h = int(vs["height"])
        dur = float(data["format"]["duration"])

        fps_raw = vs.get("r_frame_rate", "30/1")
        num, den = fps_raw.split("/")
        fps = float(num) / max(float(den), 1)

        return VideoInfo(
            path=path,
            width=w,
            height=h,
            duration=dur,
            fps=fps,
            is_portrait=(h > w),
        )

    def detect_silences(
        self,
        vi: VideoInfo,
        noise_db: float,
        min_dur: float,
        progress: Callable[[str], None] | None = None,
    ) -> list[dict]:
        """Returns list of {silence_start, silence_end} dicts."""
        chunks = self._chunks(vi.duration)
        result = []
        for i, (cs, ce) in enumerate(chunks):
            if progress:
                progress(f"Audio analysis… chunk {i+1}/{len(chunks)}")
            for s in self._silence_chunk(vi.path, noise_db, min_dur, cs, ce):
                result.append(
                    {
                        "silence_start": s["silence_start"] + cs,
                        "silence_end":   s["silence_end"]   + cs,
                    }
                )
        return result

    def detect_scenes(
        self,
        vi: VideoInfo,
        threshold: float,
        progress: Callable[[str], None] | None = None,
    ) -> list[float]:
        """Returns sorted list of scene-change timestamps."""
        chunks = self._chunks(vi.duration)
        times: list[float] = []
        for i, (cs, ce) in enumerate(chunks):
            if progress:
                progress(f"Scene detection… chunk {i+1}/{len(chunks)}")
            for t in self._scene_chunk(vi.path, threshold, cs, ce):
                times.append(t + cs)

        # Bug #12: discard scene changes that are < MIN_SCENE_GAP apart
        times.sort()
        filtered: list[float] = []
        for t in times:
            if not filtered or t - filtered[-1] >= self.MIN_SCENE_GAP:
                filtered.append(t)
        return filtered

    # Fallback: sample every N seconds when scene/silence detection finds nothing.
    # Slideshows with dissolve transitions and constant music return zero detection
    # signals — we still generate evenly-spaced candidates at score 0 so there is
    # always something to export.
    FALLBACK_INTERVAL = 8.0

    def rank_candidates(
        self,
        vi: VideoInfo,
        silences: list[dict],
        scene_times: list[float],
        audio_weight: float = 0.6,
        scene_weight: float = 0.4,
        clip_targets: dict | None = None,
    ) -> list[CandidateClip]:
        """Build, score, de-overlap and return all candidate clips."""
        if clip_targets is None:
            clip_targets = CLIP_TARGETS_DEFAULT

        duration = vi.duration if vi.duration and vi.duration > 0 else 0.0

        # Candidate start points = post-silence endpoints + scene change times
        starts: set[float] = set()
        for s in silences:
            starts.add(round(s["silence_end"], 2))
        for t in scene_times:
            starts.add(round(t, 2))

        # Always seed with time-interval fallback so there are enough candidates.
        # Detection-based starts score higher; time-based pads rank at the bottom.
        if duration >= 15:
            t = 0.0
            while t < duration:
                starts.add(round(t, 2))
                t += self.FALLBACK_INTERVAL

        all_clips: list[CandidateClip] = []
        max_scenes = max(len(scene_times), 1)
        max_hooks  = max(len(silences),    1)

        # Normalise weights so they always sum to 1.0
        total_w = audio_weight + scene_weight
        aw = audio_weight / total_w
        sw = scene_weight / total_w

        for clip_type, clip_len in CLIP_TYPES.items():
            for start in sorted(starts):
                end = start + clip_len
                if end > duration:
                    continue

                hooks_in  = sum(1 for s in silences    if start <= s["silence_end"] <= end)
                scenes_in = sum(1 for t in scene_times if start <= t <= end)

                audio_score = hooks_in  / max_hooks
                scene_score = scenes_in / max_scenes
                combined    = audio_score * aw + scene_score * sw

                all_clips.append(
                    CandidateClip(
                        start=start,
                        end=end,
                        duration=clip_len,
                        clip_type=clip_type,
                        audio_score=audio_score,
                        scene_score=scene_score,
                        combined_score=combined,
                    )
                )

        # Sort by score descending; de-overlap per clip type
        all_clips.sort(key=lambda c: c.combined_score, reverse=True)

        selected_ranges: dict[str, list[tuple[float, float]]] = {
            t: [] for t in CLIP_TYPES
        }
        final: list[CandidateClip] = []

        for clip in all_clips:
            ranges = selected_ranges[clip.clip_type]
            overlap = any(
                clip.start < e and clip.end > s
                for s, e in ranges
            )
            if not overlap:
                ranges.append((clip.start, clip.end))
                final.append(clip)

        # Pre-select the top N of each type per the preset's clip_targets
        type_counts: dict[str, int] = {t: 0 for t in CLIP_TYPES}
        final_sorted = sorted(final, key=lambda c: c.combined_score, reverse=True)
        for clip in final_sorted:
            target = clip_targets.get(clip.clip_type, 0)
            clip.selected = type_counts[clip.clip_type] < target
            type_counts[clip.clip_type] += 1

        # Return sorted by type then start time for display
        final.sort(key=lambda c: (list(CLIP_TYPES).index(c.clip_type), c.start))
        return final

    def make_thumbnail(
        self,
        vi: VideoInfo,
        timestamp: float,
        out_path: Path,
    ) -> Optional[Path]:
        """Extract a single frame thumbnail; returns path or None."""
        w = 160 if not vi.is_portrait else 90
        h = 90  if not vi.is_portrait else 160

        cmd = [
            str(self.mgr.ffmpeg),
            "-ss", str(timestamp + 1.0),  # 1 s into clip for better frame
            "-i", str(vi.path),
            "-vframes", "1",
            "-vf",
            f"scale={w}:{h}:force_original_aspect_ratio=decrease,"
            f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:black",
            "-y",
            str(out_path),
        ]
        self.mgr.run(cmd)
        return out_path if out_path.exists() else None

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------
    def _chunks(self, duration: float) -> list[tuple[float, float]]:
        """Return (start, end) pairs; chunks if > 30 min (bug #18)."""
        if duration <= 1800:
            return [(0.0, duration)]
        chunks = []
        s = 0.0
        while s < duration:
            e = min(s + self.CHUNK, duration)
            chunks.append((s, e))
            s = e
        return chunks

    def _silence_chunk(
        self,
        path: Path,
        noise_db: float,
        min_dur: float,
        start: float,
        end: float,
    ) -> Generator[dict, None, None]:
        cmd = [
            str(self.mgr.ffmpeg),
            "-ss", str(start),
            "-to", str(end),
            "-i", str(path),
            "-af", f"silencedetect=noise={noise_db:.1f}dB:d={min_dur:.2f}",
            "-f", "null", "-",
        ]
        r = self.mgr.run(cmd)
        pending_start: Optional[float] = None
        for line in r.stderr.splitlines():
            if "silence_start" in line:
                m = re.search(r"silence_start:\s*([\d.]+)", line)
                if m:
                    pending_start = float(m.group(1))
            elif "silence_end" in line and pending_start is not None:
                m = re.search(r"silence_end:\s*([\d.]+)", line)
                if m:
                    yield {"silence_start": pending_start, "silence_end": float(m.group(1))}
                    pending_start = None

    def _scene_chunk(
        self,
        path: Path,
        threshold: float,
        start: float,
        end: float,
    ) -> Generator[float, None, None]:
        cmd = [
            str(self.mgr.ffmpeg),
            "-ss", str(start),
            "-to", str(end),
            "-i", str(path),
            "-vf", f"select='gt(scene,{threshold:.2f})',showinfo",
            "-vsync", "vfr",
            "-f", "null", "-",
        ]
        r = self.mgr.run(cmd)
        for line in r.stderr.splitlines():
            if "showinfo" in line and "pts_time" in line:
                m = re.search(r"pts_time:([\d.]+)", line)
                if m:
                    yield float(m.group(1))
