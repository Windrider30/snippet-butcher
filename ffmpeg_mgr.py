"""
FFmpeg binary location, extraction, and zombie-kill management.
Bug #8: tracks all launched Popen objects and kills on shutdown.
Bug #20: all Popen calls use CREATE_NO_WINDOW so no CMD flashes.
"""
import sys
import shutil
import subprocess
from pathlib import Path

IS_WINDOWS = sys.platform == "win32"
EXE_SUFFIX = ".exe" if IS_WINDOWS else ""
CREATE_NO_WINDOW = 0x08000000 if IS_WINDOWS else 0
POPEN_FLAGS = {"creationflags": CREATE_NO_WINDOW} if IS_WINDOWS else {}


class FFmpegManager:
    def __init__(self, app_dir: Path):
        self.app_dir = app_dir
        self.bin_dir = app_dir / "bin"
        self._tracked: list[subprocess.Popen] = []

        self.ffmpeg = self._locate(f"ffmpeg{EXE_SUFFIX}")
        self.ffprobe = self._locate(f"ffprobe{EXE_SUFFIX}")

    # ------------------------------------------------------------------
    # Location helpers
    # ------------------------------------------------------------------
    def _locate(self, exe: str) -> Path:
        # 1. bin/ next to exe (or project root during dev)
        local = self.bin_dir / exe
        if local.exists():
            return local

        # 2. PyInstaller one-file bundle — binaries land in _MEIPASS/bin/
        if getattr(sys, "frozen", False):
            bundled = Path(sys._MEIPASS) / "bin" / exe  # type: ignore[attr-defined]
            if bundled.exists():
                self.bin_dir.mkdir(parents=True, exist_ok=True)
                dest = self.bin_dir / exe
                if not dest.exists():
                    shutil.copy2(bundled, dest)
                return dest

        # 3. System PATH fallback
        found = shutil.which(exe)
        if found:
            return Path(found)

        # Return expected path even if missing — caller will error with a clear message
        return local

    def is_available(self) -> bool:
        return self.ffmpeg.exists() and self.ffprobe.exists()

    def missing_report(self) -> str:
        missing = []
        if not self.ffmpeg.exists():
            missing.append(str(self.ffmpeg))
        if not self.ffprobe.exists():
            missing.append(str(self.ffprobe))
        return "\n".join(missing)

    # ------------------------------------------------------------------
    # Subprocess helpers — all go through here so we can track & kill
    # ------------------------------------------------------------------
    def popen(self, cmd: list[str], **kwargs) -> subprocess.Popen:
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            **POPEN_FLAGS,
            **kwargs,
        )
        self._tracked.append(proc)
        return proc

    def run(self, cmd: list[str], **kwargs) -> subprocess.CompletedProcess:
        return subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            **POPEN_FLAGS,
            **kwargs,
        )

    def untrack(self, proc: subprocess.Popen):
        try:
            self._tracked.remove(proc)
        except ValueError:
            pass

    def kill_all(self):
        """Kill every ffmpeg/ffprobe process this manager spawned (bug #8)."""
        for proc in list(self._tracked):
            try:
                proc.kill()
            except Exception:
                pass
        self._tracked.clear()
