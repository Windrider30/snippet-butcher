"""
Main PySide6 window for Snippet Butcher.
Dark theme, high contrast, Grumpy Marketer brand voice.
Threading: QThread workers keep the UI fully responsive.
Bug coverage:
  #6  Admin manifest handled in .spec / app.manifest
  #8  Zombie kill on closeEvent
  #9  Disk check before export
  #20 No CMD windows (CREATE_NO_WINDOW in mgr/exporter)
"""
from __future__ import annotations

import random
import sys
import tempfile
from pathlib import Path
from typing import Optional

from PySide6.QtCore import (
    QMimeData,
    QObject,
    Qt,
    QThread,
    Signal,
    Slot,
)
from PySide6.QtGui import QColor, QDragEnterEvent, QDropEvent, QFont, QPalette
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QSpacerItem,
    QSpinBox,
    QStatusBar,
    QTabBar,
    QVBoxLayout,
    QWidget,
)

from analyzer import CandidateClip, VideoAnalyzer, VideoInfo
from clip_card import ClipCard, TimeSpinBox
from exporter import ClipExporter, ExportSettings
from ffmpeg_mgr import FFmpegManager

# ---------------------------------------------------------------------------
# Grumpy strings
# ---------------------------------------------------------------------------
ANALYSIS_MSGS = [
    "Sifting through your rambling for anything useful…",
    "Finding the parts people actually care about…",
    "Identifying your best 3 minutes. Shouldn't take long.",
    "Scanning for moments that don't make viewers click away.",
    "Detecting your only good take. Standby.",
    "Separating signal from your considerable noise.",
    "Almost found something interesting. Don't get excited.",
    "Peak detection engaged. Results may disappoint.",
    "Locating the needle in this haystack of 'content.'",
    "This would go faster if there were more good parts.",
]

EXPORT_MSGS = [
    "Stop whining, I'm cutting the video.",
    "Rendering your 'content.' And I use that term loosely.",
    "Chopping. Not your fault you talk too much.",
    "Exporting at a speed that reflects my enthusiasm.",
    "Creating clips the algorithm will pretend to care about.",
    "Almost done. Unlike your editing career.",
    "Encoding your unedited stream-of-consciousness. Sigh.",
    "Processing without judgment. Okay, with some judgment.",
    "Silently judging your b-roll while encoding.",
    "Done when done. Not a moment sooner.",
]

DONE_MSGS = [
    "Fine. Your clips are ready. Go make money or whatever.",
    "Export complete. Don't thank me.",
    "Done. Try not to post all of them at once.",
    "Clips exported. You still need to write a hook yourself.",
    "Finished. The algorithm is not impressed, but I did my part.",
]


# ---------------------------------------------------------------------------
# Content-type presets
# Each entry: slider values + internal scoring weights + pre-select targets
# ---------------------------------------------------------------------------
PRESETS: dict[str, dict] = {
    "Auto (Default)": {
        "noise_db":     -38,
        "silence_dur":    5,   # ×0.1 s  →  0.5 s
        "scene_thresh":   2,   # ÷10     →  0.2
        "audio_fade":    50,
        "audio_weight": 0.6,
        "scene_weight": 0.4,
        "clip_targets": {"teaser": 5, "short": 3, "deep_dive": 2},
        "desc": "Balanced detection for general content.",
    },
    "Podcast": {
        "noise_db":     -25,
        "silence_dur":    3,   # 0.3 s — catches sentence breaks
        "scene_thresh":   5,   # 0.5 — camera barely moves, mostly irrelevant
        "audio_fade":    30,
        "audio_weight": 0.9,
        "scene_weight": 0.1,
        "clip_targets": {"teaser": 2, "short": 5, "deep_dive": 5},
        "desc": "Solo talking-head. Cuts on speech pauses. Skews longer clips.",
    },
    "Interview": {
        "noise_db":     -28,
        "silence_dur":    4,   # 0.4 s
        "scene_thresh":   3,   # 0.3 — catches camera switches between subjects
        "audio_fade":    40,
        "audio_weight": 0.7,
        "scene_weight": 0.3,
        "clip_targets": {"teaser": 3, "short": 4, "deep_dive": 3},
        "desc": "Two-person or panel. Balances speaker pauses with camera cuts.",
    },
    "Slideshow": {
        "noise_db":     -50,
        "silence_dur":   10,   # 1.0 s — music rarely goes silent
        "scene_thresh":   2,   # 0.2 — low, but relies on time-based fallback
        "audio_fade":    80,
        "audio_weight": 0.2,
        "scene_weight": 0.8,
        "clip_targets": {"teaser": 5, "short": 3, "deep_dive": 2},
        "desc": "Photo montages with background music. Time-based sampling.",
    },
    "Keynote / Event": {
        "noise_db":     -30,
        "silence_dur":    8,   # 0.8 s — long pauses = emphasis, audience reaction
        "scene_thresh":   4,   # 0.4
        "audio_fade":    60,
        "audio_weight": 0.65,
        "scene_weight": 0.35,
        "clip_targets": {"teaser": 2, "short": 3, "deep_dive": 5},
        "desc": "Conference talks, product launches. Skews toward deep dives.",
    },
    "Tutorial / Demo": {
        "noise_db":     -40,
        "silence_dur":    6,   # 0.6 s — screen recordings can be quiet
        "scene_thresh":   3,   # 0.3 — catches screen transitions
        "audio_fade":    40,
        "audio_weight": 0.5,
        "scene_weight": 0.5,
        "clip_targets": {"teaser": 5, "short": 4, "deep_dive": 2},
        "desc": "Screen recordings and how-to videos. Equal audio/scene split.",
    },
}


# ---------------------------------------------------------------------------
# Worker threads
# ---------------------------------------------------------------------------
class FrameExtractWorker(QThread):
    progress_msg = Signal(str)
    done         = Signal(str, int)   # output_dir, frame_count
    error        = Signal(str)

    def __init__(
        self,
        mgr: "FFmpegManager",
        video_path: Path,
        start: float,
        end: float,
        out_dir: Path,
        fmt: str = "png",
    ):
        super().__init__()
        self.mgr        = mgr
        self.video_path = video_path
        self.start      = start
        self.end        = end
        self.out_dir    = out_dir
        self.fmt        = fmt
        self._abort     = False

    def abort(self):
        self._abort = True
        self.mgr.kill_all()

    def run(self):
        import tempfile, time
        tmp_err = None
        proc    = None
        try:
            self.out_dir.mkdir(parents=True, exist_ok=True)
            duration = self.end - self.start

            self.progress_msg.emit(
                f"Starting extraction  {self.start:.0f}s → {self.end:.0f}s  ({duration:.0f}s)…"
            )

            cmd = [
                str(self.mgr.ffmpeg),
                "-y",
                "-i", str(self.video_path),
                "-ss", str(self.start),
                "-t",  str(duration),
                "-vsync", "drop",
                str(self.out_dir / f"frame_%05d.{self.fmt}"),
            ]

            # Write stderr to a temp file — avoids pipe-buffer deadlock on long runs
            tmp_err = tempfile.NamedTemporaryFile(
                mode="w", suffix=".txt", delete=False, encoding="utf-8"
            )
            import subprocess as _sp
            _popen_flags = {"creationflags": 0x08000000} if sys.platform == "win32" else {}
            proc = _sp.Popen(
                cmd,
                stdout=_sp.DEVNULL,
                stderr=tmp_err,
                **_popen_flags,   # CREATE_NO_WINDOW (Windows only)
            )
            self.mgr._tracked.append(proc)

            # Poll every 0.4 s — count written frames and report progress live
            while proc.poll() is None:
                if self._abort:
                    proc.kill()
                    return
                count = len(list(self.out_dir.glob(f"*.{self.fmt}")))
                self.progress_msg.emit(f"Extracting… {count} frames written so far")
                time.sleep(0.4)

            self.mgr.untrack(proc)
            tmp_err.close()

            if self._abort:
                return

            # Read stderr for error reporting
            stderr_txt = Path(tmp_err.name).read_text(encoding="utf-8", errors="replace")

            if proc.returncode != 0:
                self.error.emit(
                    f"ffmpeg exited with code {proc.returncode}.\n\n{stderr_txt.strip()[-2000:]}"
                )
                return

            count = len(list(self.out_dir.glob(f"*.{self.fmt}")))
            if count == 0:
                self.error.emit(
                    f"ffmpeg finished (code 0) but wrote 0 frames.\n\n"
                    f"Output folder:\n{self.out_dir}\n\n"
                    f"ffmpeg output:\n{stderr_txt.strip()[-2000:]}"
                )
                return

            self.done.emit(str(self.out_dir), count)

        except Exception as exc:
            import traceback
            self.error.emit(f"{exc}\n\n{traceback.format_exc()}")
        finally:
            if tmp_err and not tmp_err.closed:
                tmp_err.close()
            try:
                Path(tmp_err.name).unlink(missing_ok=True)
            except Exception:
                pass


class AnalyzeWorker(QThread):
    progress_msg   = Signal(str)
    thumb_ready    = Signal(int, str)   # index, file path
    done           = Signal(object)     # list[CandidateClip] — object avoids QVariantList coercion
    error          = Signal(str)

    def __init__(
        self,
        analyzer: VideoAnalyzer,
        vi: VideoInfo,
        noise_db: float,
        silence_dur: float,
        scene_thresh: float,
        cache_dir: Path,
        audio_weight: float = 0.6,
        scene_weight: float = 0.4,
        clip_targets: dict | None = None,
    ):
        super().__init__()
        self.analyzer     = analyzer
        self.vi           = vi
        self.noise_db     = noise_db
        self.silence_dur  = silence_dur
        self.scene_thresh = scene_thresh
        self.cache_dir    = cache_dir
        self.audio_weight = audio_weight
        self.scene_weight = scene_weight
        self.clip_targets = clip_targets
        self._abort       = False

    def abort(self):
        self._abort = True
        self.analyzer.mgr.kill_all()

    def run(self):
        try:
            self.progress_msg.emit(random.choice(ANALYSIS_MSGS))
            silences = self.analyzer.detect_silences(
                self.vi, self.noise_db, self.silence_dur,
                progress=lambda m: self.progress_msg.emit(m),
            )
            if self._abort:
                return

            # Diagnostic: tell the user exactly what audio analysis found
            self.progress_msg.emit(
                f"Audio pass done — {len(silences)} silence period(s) found. "
                f"({'continuous music / no silences detected' if not silences else 'using audio hooks'})"
            )

            self.progress_msg.emit(random.choice(ANALYSIS_MSGS))
            scenes = self.analyzer.detect_scenes(
                self.vi, self.scene_thresh,
                progress=lambda m: self.progress_msg.emit(m),
            )
            if self._abort:
                return

            # Diagnostic: tell the user exactly what scene detection found
            self.progress_msg.emit(
                f"Scene pass done — {len(scenes)} hard cut(s) found at threshold {self.scene_thresh:.1f}. "
                f"({'no hard cuts — using time-based fallback' if not scenes else 'using scene hooks'})"
            )

            self.progress_msg.emit("Ranking clips. Bracing for mediocrity…")
            clips = self.analyzer.rank_candidates(
                self.vi, silences, scenes,
                audio_weight=self.audio_weight,
                scene_weight=self.scene_weight,
                clip_targets=self.clip_targets,
            )

            self.progress_msg.emit(
                f"Candidate generation complete — {len(clips)} clip(s) built "
                f"(video duration: {self.vi.duration:.1f}s)."
            )

            if not clips:
                self.error.emit(
                    f"Still 0 clips after fallback. "
                    f"Video duration={self.vi.duration:.1f}s. "
                    f"This video may be shorter than the minimum 15-second clip length, "
                    f"or ffprobe returned an invalid duration."
                )
                return

            self.done.emit(clips)

            # Generate thumbnails after main result is delivered
            self.cache_dir.mkdir(parents=True, exist_ok=True)
            for i, clip in enumerate(clips):
                if self._abort:
                    break
                out = self.cache_dir / f"thumb_{i:04d}.jpg"
                result = self.analyzer.make_thumbnail(self.vi, clip.start, out)
                if result:
                    self.thumb_ready.emit(i, str(result))

        except Exception as exc:
            import traceback
            self.error.emit(f"{exc}\n\n{traceback.format_exc()}")


class ExportWorker(QThread):
    progress_pct = Signal(int)
    status_msg   = Signal(str)
    clip_done    = Signal(str)   # output path
    done         = Signal(int)   # total exported
    error        = Signal(str)

    def __init__(
        self,
        exporter: ClipExporter,
        vi: VideoInfo,
        clips: list[CandidateClip],
        output_dir: Path,
        settings: ExportSettings,
    ):
        super().__init__()
        self.exporter   = exporter
        self.vi         = vi
        self.clips      = clips
        self.output_dir = output_dir
        self.settings   = settings
        self._abort     = False

    def abort(self):
        self._abort = True
        self.exporter.kill_all()

    def run(self):
        try:
            count = 0
            for clip in self.clips:
                if self._abort:
                    break
                self.status_msg.emit(random.choice(EXPORT_MSGS))
                outputs = self.exporter.export_clip(
                    self.vi,
                    clip,
                    self.output_dir,
                    self.settings,
                    progress_cb=lambda p: self.progress_pct.emit(p),
                    status_cb=lambda m: self.status_msg.emit(m),
                )
                for p in outputs:
                    self.clip_done.emit(str(p))
                    count += 1

            self.done.emit(count)
        except Exception as exc:
            self.error.emit(str(exc))


# ---------------------------------------------------------------------------
# Drop zone widget
# ---------------------------------------------------------------------------
class DropZone(QLabel):
    file_dropped = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAcceptDrops(True)
        self.setAlignment(Qt.AlignCenter)
        self.setMinimumHeight(110)
        self.setText("DROP VIDEO HERE\n\nor click to browse")
        self._apply_idle_style()

    def _apply_idle_style(self):
        self.setStyleSheet(
            "DropZone {"
            "  border: 2px dashed #555;"
            "  border-radius: 8px;"
            "  color: #888;"
            "  font-size: 13px;"
            "  font-weight: bold;"
            "  letter-spacing: 1px;"
            "}"
            "DropZone:hover { border-color: #ff3c00; color: #ff3c00; }"
        )

    def _apply_active_style(self):
        self.setStyleSheet(
            "DropZone {"
            "  border: 2px solid #ff3c00;"
            "  border-radius: 8px;"
            "  color: #ff3c00;"
            "  font-size: 11px;"
            "  font-weight: bold;"
            "}"
        )

    def dragEnterEvent(self, e: QDragEnterEvent):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()
            self._apply_active_style()

    def dragLeaveEvent(self, _):
        self._apply_idle_style()

    def dropEvent(self, e: QDropEvent):
        self._apply_idle_style()
        urls = e.mimeData().urls()
        if urls:
            self.file_dropped.emit(urls[0].toLocalFile())

    def mousePressEvent(self, _):
        from PySide6.QtWidgets import QFileDialog
        path, _ = QFileDialog.getOpenFileName(
            self, "Select Video", "",
            "Video Files (*.mp4 *.mov *.mkv *.avi *.webm *.m4v);;All Files (*)"
        )
        if path:
            self.file_dropped.emit(path)


# ---------------------------------------------------------------------------
# Slider row helper
# ---------------------------------------------------------------------------
def _make_slider(
    label: str,
    lo: int,
    hi: int,
    default: int,
    fmt: str,
    parent_layout: QVBoxLayout,
) -> QSlider:
    row = QHBoxLayout()
    lbl = QLabel(label)
    lbl.setStyleSheet("color:#ccc; font-size:12px;")
    lbl.setFixedWidth(140)
    row.addWidget(lbl)

    slider = QSlider(Qt.Horizontal)
    slider.setRange(lo, hi)
    slider.setValue(default)
    slider.setStyleSheet(
        "QSlider::groove:horizontal { height:4px; background:#3a3a3a; border-radius:2px; }"
        "QSlider::handle:horizontal { background:#ff3c00; width:14px; height:14px;"
        "  margin:-5px 0; border-radius:7px; }"
        "QSlider::sub-page:horizontal { background:#ff3c00; border-radius:2px; }"
    )
    row.addWidget(slider, 1)

    val_lbl = QLabel(fmt.format(default))
    val_lbl.setStyleSheet("color:#ff9900; font-size:12px; font-weight:bold;")
    val_lbl.setFixedWidth(52)
    row.addWidget(val_lbl)

    def _update(v):
        val_lbl.setText(fmt.format(v))

    slider.valueChanged.connect(_update)
    parent_layout.addLayout(row)
    return slider


# ---------------------------------------------------------------------------
# Main Window
# ---------------------------------------------------------------------------
class MainWindow(QMainWindow):
    def __init__(self, mgr: FFmpegManager, app_dir: Path):
        super().__init__()
        self.mgr       = mgr
        self.app_dir   = app_dir
        self.cache_dir    = app_dir / "cache" / "thumbs"
        self.out_dir      = app_dir / "output"
        self._config_file = app_dir / "config.json"
        self._load_config()

        self.analyzer  = VideoAnalyzer(mgr)
        self.exporter  = ClipExporter(mgr)

        self.vi:       Optional[VideoInfo]       = None
        self.clips:    list[CandidateClip]       = []
        self.cards:    list[ClipCard]            = []

        self._analyze_worker:  Optional[AnalyzeWorker]      = None
        self._export_worker:   Optional[ExportWorker]       = None
        self._extract_worker:  Optional[FrameExtractWorker] = None

        self._build_ui()
        self._apply_theme()
        self.setWindowTitle("SNIPPET BUTCHER — The Grumpy Marketer")
        self.resize(1080, 760)

        if not mgr.is_available():
            QMessageBox.critical(
                self, "FFmpeg Missing",
                f"Could not find ffmpeg/ffprobe.\n\nExpected in:\n{mgr.missing_report()}\n\n"
                "Place ffmpeg and ffprobe binaries in the bin/ folder next to this program, "
                "or run setup_ffmpeg.py to download them automatically."
            )

    # ------------------------------------------------------------------
    # UI construction
    # ------------------------------------------------------------------
    def _build_ui(self):
        central = QWidget()
        self.setCentralWidget(central)
        root = QHBoxLayout(central)
        root.setContentsMargins(12, 12, 12, 12)
        root.setSpacing(12)

        root.addWidget(self._make_left_panel(), 0)
        root.addWidget(self._make_right_panel(), 1)

        # Status bar
        sb = QStatusBar()
        self.setStatusBar(sb)
        self._status_lbl = QLabel("Ready. Drop a video to begin.")
        self._status_lbl.setStyleSheet("color:#aaa; font-size:12px; padding-left:4px;")
        self._progress = QProgressBar()
        self._progress.setRange(0, 100)
        self._progress.setValue(0)
        self._progress.setFixedWidth(200)
        self._progress.setFixedHeight(14)
        self._progress.setTextVisible(False)
        self._progress.setStyleSheet(
            "QProgressBar { background:#2a2a2a; border-radius:7px; }"
            "QProgressBar::chunk { background:#ff3c00; border-radius:7px; }"
        )
        sb.addWidget(self._status_lbl, 1)
        sb.addPermanentWidget(self._progress)

    def _make_left_panel(self) -> QWidget:
        # Outer container — fixed width, holds scroll area + pinned Analyze button
        outer = QWidget()
        outer.setFixedWidth(420)
        outer_layout = QVBoxLayout(outer)
        outer_layout.setContentsMargins(0, 0, 0, 0)
        outer_layout.setSpacing(6)

        # Scrollable inner panel for all controls
        scroll_area = QScrollArea()
        scroll_area.setWidgetResizable(True)
        scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll_area.setStyleSheet(
            "QScrollArea { border:none; background:transparent; }"
            "QScrollBar:vertical { background:#1a1a1a; width:6px; border-radius:3px; margin:0; }"
            "QScrollBar::handle:vertical { background:#3a3a3a; border-radius:3px; min-height:20px; }"
            "QScrollBar::handle:vertical:hover { background:#555; }"
            "QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height:0; }"
        )

        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, 0, 8, 0)
        layout.setSpacing(10)

        # Title
        title = QLabel("SNIPPET BUTCHER")
        title.setStyleSheet(
            "color:#ff3c00; font-size:22px; font-weight:900; letter-spacing:3px;"
        )
        layout.addWidget(title)

        sub = QLabel("by The Grumpy Marketer")
        sub.setStyleSheet("color:#555; font-size:11px; letter-spacing:1px;")
        layout.addWidget(sub)

        sep = QFrame()
        sep.setFrameShape(QFrame.HLine)
        sep.setStyleSheet("color:#3a3a3a;")
        layout.addWidget(sep)

        # Drop zone
        self._drop = DropZone()
        self._drop.file_dropped.connect(self._on_file_dropped)
        layout.addWidget(self._drop)

        # Video info
        self._video_info_lbl = QLabel("")
        self._video_info_lbl.setStyleSheet("color:#888; font-size:11px;")
        self._video_info_lbl.setWordWrap(True)
        layout.addWidget(self._video_info_lbl)

        # ----------------------------------------------------------------
        # Content-type preset selector
        # ----------------------------------------------------------------
        from PySide6.QtWidgets import QComboBox
        mode_lbl = QLabel("CONTENT TYPE")
        mode_lbl.setStyleSheet(
            "color:#666; font-size:10px; font-weight:bold; letter-spacing:1px;"
        )
        layout.addWidget(mode_lbl)

        self._preset_combo = QComboBox()
        for name in PRESETS:
            self._preset_combo.addItem(name)
        self._preset_combo.setStyleSheet(
            "QComboBox {"
            "  background:#2a2a2a; color:#f0f0f0; border:1px solid #3a3a3a;"
            "  border-radius:5px; padding:7px 10px; font-size:13px; font-weight:bold;"
            "}"
            "QComboBox:hover { border-color:#ff3c00; }"
            "QComboBox::drop-down { border:none; width:28px; }"
            "QComboBox::down-arrow { width:10px; height:10px; }"
            "QComboBox QAbstractItemView {"
            "  background:#2a2a2a; color:#f0f0f0; border:1px solid #555;"
            "  selection-background-color:#ff3c00; selection-color:#fff;"
            "  padding:4px;"
            "}"
        )
        self._preset_combo.currentTextChanged.connect(self._on_preset_changed)
        layout.addWidget(self._preset_combo)

        self._preset_desc = QLabel(PRESETS["Auto (Default)"]["desc"])
        self._preset_desc.setWordWrap(True)
        self._preset_desc.setStyleSheet(
            "color:#666; font-size:11px; font-style:italic; padding:2px 2px 6px 2px;"
        )
        layout.addWidget(self._preset_desc)

        # Detection settings
        det_box = QGroupBox("DETECTION SETTINGS")
        det_box.setStyleSheet(self._group_style())
        det_layout = QVBoxLayout(det_box)
        det_layout.setSpacing(8)

        self._noise_slider   = _make_slider(
            "Silence threshold", -60, -10, -38, "{} dB", det_layout
        )
        self._dur_slider     = _make_slider(
            "Min silence length", 1, 30, 5, "{} ×0.1s", det_layout
        )  # value / 10 = seconds
        self._scene_slider   = _make_slider(
            "Scene threshold", 1, 9, 2, "0.{}",  det_layout
        )  # value / 10 = threshold — lower = more sensitive, catches soft dissolves

        layout.addWidget(det_box)

        # Export settings
        exp_box = QGroupBox("EXPORT SETTINGS")
        exp_box.setStyleSheet(self._group_style())
        exp_layout = QVBoxLayout(exp_box)
        exp_layout.setSpacing(8)

        self._fade_slider = _make_slider(
            "Audio fade",  10, 200, 50, "{} ms", exp_layout
        )

        self._cb_16x9 = QCheckBox("Export 16:9  (YouTube / landscape)")
        self._cb_9x16 = QCheckBox("Export 9:16  (TikTok / Shorts / portrait)")
        for cb in (self._cb_16x9, self._cb_9x16):
            cb.setChecked(True)
            cb.setStyleSheet("color:#ccc; font-size:12px;")
        exp_layout.addWidget(self._cb_16x9)
        exp_layout.addWidget(self._cb_9x16)

        # Output folder picker
        out_lbl = QLabel("OUTPUT FOLDER")
        out_lbl.setStyleSheet(
            "color:#666; font-size:10px; font-weight:bold; letter-spacing:1px; margin-top:4px;"
        )
        exp_layout.addWidget(out_lbl)

        out_row = QHBoxLayout()
        self._out_path_lbl = QLabel(str(self.out_dir))
        self._out_path_lbl.setStyleSheet("color:#888; font-size:10px;")
        self._out_path_lbl.setWordWrap(True)
        out_row.addWidget(self._out_path_lbl, 1)

        browse_btn = QPushButton("Browse…")
        browse_btn.setFixedHeight(24)
        browse_btn.setStyleSheet(self._btn_style("#3a3a3a", text_color="#ccc", small=True))
        browse_btn.clicked.connect(self._on_browse_output)
        out_row.addWidget(browse_btn)
        exp_layout.addLayout(out_row)

        reset_btn = QPushButton("Reset to default")
        reset_btn.setFixedHeight(18)
        reset_btn.setStyleSheet(
            "QPushButton { background:transparent; color:#555; font-size:10px;"
            "  border:none; text-align:left; padding:0; }"
            "QPushButton:hover { color:#ff9900; }"
        )
        reset_btn.clicked.connect(self._on_reset_output)
        exp_layout.addWidget(reset_btn)

        layout.addWidget(exp_box)

        # ----------------------------------------------------------------
        # Custom Clip Cutter
        # ----------------------------------------------------------------
        cut_box = QGroupBox("CUSTOM CLIP CUTTER")
        cut_box.setStyleSheet(
            "QGroupBox { border:1px solid #2a5a2a; border-radius:6px; margin-top:8px;"
            "  font-size:11px; color:#66cc66; letter-spacing:1px; padding-top:4px; }"
            "QGroupBox::title { subcontrol-origin:margin; left:8px; padding:0 4px; }"
        )
        cut_layout = QVBoxLayout(cut_box)
        cut_layout.setSpacing(7)

        # Shared spinbox style
        _ss = (
            "QSpinBox {"
            "  background:#1a1a1a; color:#f0f0f0;"
            "  border:1px solid #3a3a3a; border-radius:3px;"
            "  font-size:14px; font-weight:bold; padding:3px 4px; }"
            "QSpinBox:focus { border-color:#ff3c00; }"
            "QSpinBox:disabled { color:#333; border-color:#222; }"
        )

        def _make_ms_pair(min_val=0, max_min=9999, enabled=False):
            m = QSpinBox(); m.setRange(min_val, max_min); m.setSuffix(" m")
            m.setFixedWidth(66); m.setEnabled(enabled); m.setStyleSheet(_ss)
            s = QSpinBox(); s.setRange(0, 59); s.setSuffix(" s")
            s.setFixedWidth(60); s.setEnabled(enabled); s.setStyleSheet(_ss)
            return m, s

        # Start row
        self._custom_start_min, self._custom_start_sec = _make_ms_pair()
        row_s = QHBoxLayout(); row_s.setSpacing(5)
        lbl_s = QLabel("Start"); lbl_s.setStyleSheet("color:#ccc;font-size:12px;font-weight:bold;"); lbl_s.setFixedWidth(36)
        row_s.addWidget(lbl_s)
        row_s.addWidget(self._custom_start_min)
        row_s.addWidget(self._custom_start_sec)
        row_s.addStretch()
        cut_layout.addLayout(row_s)

        # End row
        self._custom_end_min, self._custom_end_sec = _make_ms_pair()
        row_e = QHBoxLayout(); row_e.setSpacing(5)
        lbl_e = QLabel("End"); lbl_e.setStyleSheet("color:#ccc;font-size:12px;font-weight:bold;"); lbl_e.setFixedWidth(36)
        row_e.addWidget(lbl_e)
        row_e.addWidget(self._custom_end_min)
        row_e.addWidget(self._custom_end_sec)
        row_e.addStretch()
        cut_layout.addLayout(row_e)

        # Live duration readout
        self._custom_dur_lbl = QLabel("Duration: —")
        self._custom_dur_lbl.setStyleSheet(
            "color:#555; font-size:11px; font-style:italic;"
        )
        cut_layout.addWidget(self._custom_dur_lbl)

        # Connect all four spinboxes for live update
        for w in (self._custom_start_min, self._custom_start_sec,
                  self._custom_end_min,   self._custom_end_sec):
            w.valueChanged.connect(self._update_custom_dur)

        # Add button
        self._add_custom_btn = QPushButton("+ ADD TO EXPORT LIST")
        self._add_custom_btn.setEnabled(False)
        self._add_custom_btn.setFixedHeight(34)
        self._add_custom_btn.setStyleSheet(
            "QPushButton { background:#1a3a1a; color:#66cc66;"
            "  border:1px solid #2a5a2a; border-radius:5px;"
            "  font-weight:bold; font-size:12px; letter-spacing:0.5px; }"
            "QPushButton:hover { background:#2a5a2a; color:#88ff88; border-color:#44aa44; }"
            "QPushButton:disabled { background:#111; color:#2a2a2a; border-color:#1a1a1a; }"
        )
        self._add_custom_btn.clicked.connect(self._on_add_custom)
        cut_layout.addWidget(self._add_custom_btn)

        self._custom_count_lbl = QLabel("No custom clips yet — add as many as you like")
        self._custom_count_lbl.setWordWrap(True)
        self._custom_count_lbl.setStyleSheet(
            "color:#2a5a2a; font-size:10px; font-style:italic;"
        )
        cut_layout.addWidget(self._custom_count_lbl)

        layout.addWidget(cut_box)

        # ----------------------------------------------------------------
        # Frame Extractor
        # ----------------------------------------------------------------
        frm_box = QGroupBox("FRAME EXTRACTOR")
        frm_box.setStyleSheet(
            "QGroupBox { border:1px solid #2a3a5a; border-radius:6px; margin-top:8px;"
            "  font-size:11px; color:#6688cc; letter-spacing:1px; padding-top:6px; }"
            "QGroupBox::title { subcontrol-origin:margin; left:8px; padding:0 4px; }"
        )
        frm_layout = QVBoxLayout(frm_box)
        frm_layout.setSpacing(9)
        frm_layout.setContentsMargins(10, 12, 10, 10)

        _btn_ss = (
            "QPushButton { background:#1a2a3a; color:#88aadd;"
            "  border:1px solid #2a3a5a; border-radius:5px;"
            "  font-size:13px; font-weight:bold; padding:6px 0; }"
            "QPushButton:hover { background:#2a4a6a; color:#aaccff; border-color:#4466aa; }"
            "QPushButton:disabled { background:#111; color:#252525; border-color:#1a1a1a; }"
        )

        # Preset buttons — 2×2 grid for breathing room
        preset_lbl = QLabel("QUICK PRESETS")
        preset_lbl.setStyleSheet("color:#4a5a7a; font-size:10px; font-weight:bold; letter-spacing:1px;")
        frm_layout.addWidget(preset_lbl)

        self._frm_preset_btns: list[QPushButton] = []
        presets_data = [("0 – 10 s", 0, 10), ("0 – 20 s", 0, 20),
                        ("0 – 30 s", 0, 30), ("0 – 60 s", 0, 60)]
        for row_items in [presets_data[:2], presets_data[2:]]:
            row_w = QHBoxLayout(); row_w.setSpacing(6)
            for label, s, e in row_items:
                btn = QPushButton(label)
                btn.setFixedHeight(34)
                btn.setEnabled(False)
                btn.setStyleSheet(_btn_ss)
                _s, _e = float(s), float(e)
                btn.clicked.connect(lambda _, a=_s, b=_e: self._frm_apply_preset(a, b))
                row_w.addWidget(btn)
                self._frm_preset_btns.append(btn)
            frm_layout.addLayout(row_w)

        # Separator
        sep2 = QFrame(); sep2.setFrameShape(QFrame.HLine)
        sep2.setStyleSheet("color:#2a3a5a;")
        frm_layout.addWidget(sep2)

        # Manual range label
        manual_lbl = QLabel("MANUAL RANGE")
        manual_lbl.setStyleSheet("color:#4a5a7a; font-size:10px; font-weight:bold; letter-spacing:1px;")
        frm_layout.addWidget(manual_lbl)

        # Larger spinboxes — more comfortable to click
        _ss_big = (
            "QSpinBox {"
            "  background:#1a1a1a; color:#f0f0f0;"
            "  border:1px solid #3a3a3a; border-radius:4px;"
            "  font-size:15px; font-weight:bold; padding:5px 6px; }"
            "QSpinBox:focus { border-color:#6688cc; }"
            "QSpinBox:disabled { color:#333; border-color:#222; }"
        )

        def _frm_ms_pair(enabled=False):
            m = QSpinBox(); m.setRange(0, 9999); m.setSuffix(" m")
            m.setMinimumWidth(80); m.setEnabled(enabled); m.setStyleSheet(_ss_big)
            s = QSpinBox(); s.setRange(0, 59); s.setSuffix(" s")
            s.setMinimumWidth(75); s.setEnabled(enabled); s.setStyleSheet(_ss_big)
            return m, s

        self._frm_start_min, self._frm_start_sec = _frm_ms_pair()
        row_fs = QHBoxLayout(); row_fs.setSpacing(8)
        lbl_fs = QLabel("Start")
        lbl_fs.setStyleSheet("color:#aaa; font-size:13px; font-weight:bold;")
        lbl_fs.setFixedWidth(42)
        row_fs.addWidget(lbl_fs)
        row_fs.addWidget(self._frm_start_min, 1)
        row_fs.addWidget(self._frm_start_sec, 1)
        frm_layout.addLayout(row_fs)

        self._frm_end_min, self._frm_end_sec = _frm_ms_pair()
        row_fe = QHBoxLayout(); row_fe.setSpacing(8)
        lbl_fe = QLabel("End")
        lbl_fe.setStyleSheet("color:#aaa; font-size:13px; font-weight:bold;")
        lbl_fe.setFixedWidth(42)
        row_fe.addWidget(lbl_fe)
        row_fe.addWidget(self._frm_end_min, 1)
        row_fe.addWidget(self._frm_end_sec, 1)
        frm_layout.addLayout(row_fe)

        # Duration readout
        self._frm_dur_lbl = QLabel("Duration: —")
        self._frm_dur_lbl.setStyleSheet("color:#4a5a7a; font-size:11px; font-style:italic;")
        frm_layout.addWidget(self._frm_dur_lbl)

        for w in (self._frm_start_min, self._frm_start_sec, self._frm_end_min, self._frm_end_sec):
            w.valueChanged.connect(self._update_frm_dur)

        # Format row
        fmt_row = QHBoxLayout(); fmt_row.setSpacing(10)
        fmt_lbl = QLabel("Format:")
        fmt_lbl.setStyleSheet("color:#aaa; font-size:13px; font-weight:bold;")
        fmt_row.addWidget(fmt_lbl)
        from PySide6.QtWidgets import QComboBox as _CB2
        self._frm_fmt_combo = _CB2()
        self._frm_fmt_combo.addItems(["PNG  (lossless)", "JPG  (smaller files)"])
        self._frm_fmt_combo.setFixedHeight(34)
        self._frm_fmt_combo.setStyleSheet(
            "QComboBox { background:#2a2a2a; color:#f0f0f0; border:1px solid #3a3a5a;"
            "  border-radius:5px; padding:6px 10px; font-size:13px; font-weight:bold; }"
            "QComboBox:hover { border-color:#6688cc; }"
            "QComboBox::drop-down { border:none; width:28px; }"
            "QComboBox QAbstractItemView { background:#2a2a2a; color:#f0f0f0;"
            "  selection-background-color:#2a4a6a; selection-color:#aaccff; padding:4px; }"
        )
        fmt_row.addWidget(self._frm_fmt_combo, 1)
        frm_layout.addLayout(fmt_row)

        # Extract button
        self._extract_btn = QPushButton("⬛  EXTRACT ALL FRAMES")
        self._extract_btn.setEnabled(False)
        self._extract_btn.setFixedHeight(40)
        self._extract_btn.setStyleSheet(
            "QPushButton { background:#1a2a3a; color:#6688cc;"
            "  border:1px solid #2a3a5a; border-radius:6px;"
            "  font-weight:bold; font-size:13px; letter-spacing:0.5px; }"
            "QPushButton:hover { background:#2a4a6a; color:#aaccff; border-color:#4466aa; }"
            "QPushButton:disabled { background:#111; color:#252525; border-color:#1a1a1a; }"
        )
        self._extract_btn.clicked.connect(self._on_extract_frames)
        frm_layout.addWidget(self._extract_btn)

        self._extract_status_lbl = QLabel("Load a video to enable frame extraction")
        self._extract_status_lbl.setWordWrap(True)
        self._extract_status_lbl.setStyleSheet("color:#2a3a5a; font-size:10px; font-style:italic;")
        frm_layout.addWidget(self._extract_status_lbl)

        layout.addWidget(frm_box)
        layout.addStretch()

        # Put scrollable content into the scroll area
        scroll_area.setWidget(panel)
        outer_layout.addWidget(scroll_area, 1)

        # Analyze button pinned BELOW the scroll area — always visible
        self._analyze_btn = QPushButton("ANALYZE VIDEO")
        self._analyze_btn.setEnabled(False)
        self._analyze_btn.setFixedHeight(42)
        self._analyze_btn.setStyleSheet(self._btn_style("#ff3c00"))
        self._analyze_btn.clicked.connect(self._on_analyze)
        outer_layout.addWidget(self._analyze_btn)

        return outer

    def _make_right_panel(self) -> QWidget:
        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)

        # Header row
        hdr = QHBoxLayout()
        clips_title = QLabel("CLIPS")
        clips_title.setStyleSheet(
            "color:#f0f0f0; font-size:15px; font-weight:bold; letter-spacing:2px;"
        )
        hdr.addWidget(clips_title)
        hdr.addStretch()

        self._sel_all_btn  = QPushButton("Select All")
        self._desel_all_btn = QPushButton("Deselect All")
        for btn in (self._sel_all_btn, self._desel_all_btn):
            btn.setFixedHeight(26)
            btn.setStyleSheet(self._btn_style("#3a3a3a", text_color="#ccc", small=True))
        self._sel_all_btn.clicked.connect(lambda: self._set_all(True))
        self._desel_all_btn.clicked.connect(lambda: self._set_all(False))
        hdr.addWidget(self._sel_all_btn)
        hdr.addWidget(self._desel_all_btn)
        layout.addLayout(hdr)

        # Filter tabs
        self._tab_bar = QTabBar()
        for t in ("ALL", "TEASERS 15s", "SHORTS 30s", "DEEP DIVES 60s", "✂  CUSTOM CUTS"):
            self._tab_bar.addTab(t)
        self._tab_bar.setStyleSheet(
            "QTabBar::tab { background:#2a2a2a; color:#888; padding:6px 14px;"
            "  border-radius:4px; margin-right:3px; font-size:11px; font-weight:bold; }"
            "QTabBar::tab:selected { background:#ff3c00; color:#fff; }"
            "QTabBar::tab:hover:!selected { color:#ccc; }"
            # Custom Cuts tab gets a green tint when selected
            "QTabBar::tab:last:selected { background:#1a6a1a; color:#88ff88; }"
            "QTabBar::tab:last:hover:!selected { color:#66cc66; }"
        )
        self._tab_bar.currentChanged.connect(self._filter_cards)
        layout.addWidget(self._tab_bar)

        # ----------------------------------------------------------------
        # Scanning log panel — visible while analysis is running
        # ----------------------------------------------------------------
        self._scan_frame = QFrame()
        self._scan_frame.setStyleSheet(
            "QFrame#ScanFrame {"
            "  background:#111;"
            "  border:1px solid #ff3c00;"
            "  border-radius:8px;"
            "}"
        )
        self._scan_frame.setObjectName("ScanFrame")
        sf_layout = QVBoxLayout(self._scan_frame)
        sf_layout.setContentsMargins(14, 12, 14, 12)
        sf_layout.setSpacing(10)

        scan_hdr = QHBoxLayout()
        self._scan_title = QLabel("⚙  SCANNING VIDEO")
        self._scan_title.setStyleSheet(
            "color:#ff3c00; font-size:16px; font-weight:900; letter-spacing:3px;"
        )
        scan_hdr.addWidget(self._scan_title)
        scan_hdr.addStretch()

        # Indeterminate spinner bar
        self._scan_spinner = QProgressBar()
        self._scan_spinner.setRange(0, 0)
        self._scan_spinner.setFixedSize(80, 12)
        self._scan_spinner.setTextVisible(False)
        self._scan_spinner.setStyleSheet(
            "QProgressBar { background:#2a2a2a; border-radius:6px; }"
            "QProgressBar::chunk { background:#ff3c00; border-radius:6px; }"
        )
        scan_hdr.addWidget(self._scan_spinner)
        sf_layout.addLayout(scan_hdr)

        # Current operation label (large, prominent)
        self._scan_op = QLabel("Initializing…")
        self._scan_op.setWordWrap(True)
        self._scan_op.setStyleSheet(
            "color:#f0f0f0; font-size:14px; font-style:italic; padding:4px 0;"
        )
        sf_layout.addWidget(self._scan_op)

        # Scrollable log of all messages
        from PySide6.QtWidgets import QPlainTextEdit
        self._scan_log = QPlainTextEdit()
        self._scan_log.setReadOnly(True)
        self._scan_log.setMinimumHeight(200)
        self._scan_log.setMaximumHeight(320)
        self._scan_log.setStyleSheet(
            "QPlainTextEdit {"
            "  background:#1a1a1a;"
            "  color:#888;"
            "  font-size:12px;"
            "  font-family: Consolas, monospace;"
            "  border:1px solid #2a2a2a;"
            "  border-radius:4px;"
            "  padding:6px;"
            "}"
        )
        sf_layout.addWidget(self._scan_log)

        self._scan_frame.setVisible(False)
        layout.addWidget(self._scan_frame)

        # Scroll area for cards
        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setStyleSheet(
            "QScrollArea { border:none; background:transparent; }"
            "QScrollBar:vertical { background:#2a2a2a; width:8px; border-radius:4px; }"
            "QScrollBar::handle:vertical { background:#555; border-radius:4px; }"
        )
        self._card_container = QWidget()
        self._card_layout    = QVBoxLayout(self._card_container)
        self._card_layout.setSpacing(6)
        self._card_layout.addStretch()
        self._scroll.setWidget(self._card_container)
        layout.addWidget(self._scroll, 1)

        # Selected count
        self._sel_count_lbl = QLabel("No clips detected yet.")
        self._sel_count_lbl.setStyleSheet("color:#555; font-size:11px;")
        layout.addWidget(self._sel_count_lbl)

        # Export button
        self._export_btn = QPushButton("EXPORT SELECTED CLIPS")
        self._export_btn.setEnabled(False)
        self._export_btn.setFixedHeight(46)
        self._export_btn.setStyleSheet(self._btn_style("#ff9900"))
        self._export_btn.clicked.connect(self._on_export)
        layout.addWidget(self._export_btn)

        return panel

    # ------------------------------------------------------------------
    # Theme
    # ------------------------------------------------------------------
    def _apply_theme(self):
        self.setStyleSheet(
            "QMainWindow, QWidget { background:#1a1a1a; color:#f0f0f0; }"
            "QStatusBar { background:#111; color:#888; border-top:1px solid #2a2a2a; }"
            "QGroupBox { border:1px solid #3a3a3a; border-radius:6px; margin-top:8px;"
            "  font-size:11px; font-weight:bold; color:#888; letter-spacing:1px; padding-top:6px; }"
            "QGroupBox::title { subcontrol-origin:margin; left:10px; padding:0 4px; }"
            "QCheckBox { color:#ccc; }"
        )

    @staticmethod
    def _group_style() -> str:
        return (
            "QGroupBox { border:1px solid #3a3a3a; border-radius:6px; margin-top:8px;"
            "  font-size:11px; color:#666; letter-spacing:1px; padding-top:4px; }"
            "QGroupBox::title { subcontrol-origin:margin; left:8px; padding:0 4px; }"
        )

    @staticmethod
    def _btn_style(
        bg: str, text_color: str = "#fff", small: bool = False
    ) -> str:
        fs = "11px" if small else "13px"
        pad = "4px 12px" if small else "8px"
        return (
            f"QPushButton {{ background:{bg}; color:{text_color}; border:none;"
            f"  border-radius:5px; font-weight:bold; font-size:{fs}; padding:{pad}; }}"
            f"QPushButton:hover {{ background: #ff5500; color:#fff; }}"
            f"QPushButton:disabled {{ background:#2a2a2a; color:#555; }}"
        )

    # ------------------------------------------------------------------
    # Slots
    # ------------------------------------------------------------------
    @Slot(str)
    def _on_preset_changed(self, name: str):
        p = PRESETS.get(name)
        if not p:
            return
        # Push preset values into sliders (block signals to avoid recursion)
        for widget in (self._noise_slider, self._dur_slider,
                       self._scene_slider, self._fade_slider):
            widget.blockSignals(True)
        self._noise_slider.setValue(p["noise_db"])
        self._dur_slider.setValue(p["silence_dur"])
        self._scene_slider.setValue(p["scene_thresh"])
        self._fade_slider.setValue(p["audio_fade"])
        for widget in (self._noise_slider, self._dur_slider,
                       self._scene_slider, self._fade_slider):
            widget.blockSignals(False)
            widget.valueChanged.emit(widget.value())   # refresh value labels
        self._preset_desc.setText(p["desc"])

    # ------------------------------------------------------------------
    # Output folder
    # ------------------------------------------------------------------
    def _load_config(self):
        import json
        try:
            data = json.loads(self._config_file.read_text(encoding="utf-8"))
            saved = Path(data.get("output_dir", ""))
            if saved.is_absolute():
                self.out_dir = saved
        except Exception:
            pass

    def _save_config(self):
        import json
        try:
            self._config_file.write_text(
                json.dumps({"output_dir": str(self.out_dir)}, indent=2),
                encoding="utf-8",
            )
        except Exception:
            pass

    @Slot()
    def _on_browse_output(self):
        from PySide6.QtWidgets import QFileDialog
        chosen = QFileDialog.getExistingDirectory(
            self, "Select Output Folder", str(self.out_dir)
        )
        if chosen:
            self.out_dir = Path(chosen)
            self._out_path_lbl.setText(str(self.out_dir))
            self._save_config()

    @Slot()
    def _on_reset_output(self):
        self.out_dir = self.app_dir / "output"
        self._out_path_lbl.setText(str(self.out_dir))
        self._save_config()

    def _on_file_dropped(self, path: str):
        p = Path(path)
        if not p.exists():
            return

        ext = p.suffix.lower()
        if ext not in {".mp4", ".mov", ".mkv", ".avi", ".webm", ".m4v"}:
            self._set_status(f"Unsupported format: {ext}. Try again.")
            return

        try:
            self.vi = self.analyzer.probe(p)
        except Exception as e:
            QMessageBox.critical(self, "Probe Failed", str(e))
            return

        mins = int(self.vi.duration) // 60
        secs = int(self.vi.duration) % 60
        orient = "Portrait (9:16)" if self.vi.is_portrait else "Landscape (16:9)"
        self._video_info_lbl.setText(
            f"{p.name}\n"
            f"{self.vi.width}×{self.vi.height}  |  {mins}:{secs:02d}  |  "
            f"{self.vi.fps:.2f} fps  |  {orient}"
        )
        self._drop.setText(f"✓ {p.name}")
        self._drop.setStyleSheet(
            "DropZone { border:2px solid #ff3c00; border-radius:8px;"
            "  color:#ff3c00; font-size:11px; font-weight:bold; }"
        )
        self._analyze_btn.setEnabled(True)

        # Enable and calibrate the custom cutter for this video
        max_min = int(self.vi.duration // 60) + 1
        for w in (self._custom_start_min, self._custom_end_min):
            w.setRange(0, max_min)
            w.setEnabled(True)
        for w in (self._custom_start_sec, self._custom_end_sec):
            w.setEnabled(True)
        self._custom_start_min.setValue(0)
        self._custom_start_sec.setValue(0)
        default_end = min(30, int(self.vi.duration))
        self._custom_end_min.setValue(default_end // 60)
        self._custom_end_sec.setValue(default_end % 60)
        self._update_custom_dur()

        # Enable frame extractor controls
        max_min = int(self.vi.duration // 60) + 1
        for w in (self._frm_start_min, self._frm_end_min):
            w.setRange(0, max_min)
        self._frm_enable_controls(True)
        self._frm_apply_preset(0, min(10, self.vi.duration))
        self._extract_status_lbl.setText("Pick a range or use a preset, then extract.")
        self._extract_status_lbl.setStyleSheet("color:#2a4a6a; font-size:10px; font-style:italic;")

        self._clear_cards()
        self._set_status("Video loaded. Hit ANALYZE when ready.")

    @Slot()
    def _on_analyze(self):
        if not self.vi:
            return
        if self._analyze_worker and self._analyze_worker.isRunning():
            self._analyze_worker.abort()
            return

        self._analyze_btn.setText("STOP ANALYSIS")
        self._analyze_btn.setStyleSheet(self._btn_style("#aa0000"))
        self._export_btn.setEnabled(False)
        self._clear_cards()
        self._progress.setValue(0)

        # Reset and show scanning log panel
        self._scan_log.clear()
        self._scan_op.setText("Starting up the Butcher…")
        self._scan_op.setStyleSheet(
            "color:#f0f0f0; font-size:14px; font-style:italic; padding:4px 0;"
        )
        self._scan_title.setText("⚙  SCANNING VIDEO")
        self._scan_title.setStyleSheet(
            "color:#ff3c00; font-size:16px; font-weight:900; letter-spacing:3px;"
        )
        self._scan_spinner.setRange(0, 0)   # back to indeterminate
        self._scan_frame.setVisible(True)

        noise_db    = float(self._noise_slider.value())
        silence_dur = self._dur_slider.value() / 10.0
        scene_thr   = self._scene_slider.value() / 10.0

        preset      = PRESETS.get(self._preset_combo.currentText(), PRESETS["Auto (Default)"])
        audio_w     = preset["audio_weight"]
        scene_w     = preset["scene_weight"]
        clip_tgts   = preset["clip_targets"]

        self._analyze_worker = AnalyzeWorker(
            self.analyzer, self.vi, noise_db, silence_dur, scene_thr,
            self.cache_dir,
            audio_weight=audio_w,
            scene_weight=scene_w,
            clip_targets=clip_tgts,
        )
        self._analyze_worker.progress_msg.connect(self._set_status)
        self._analyze_worker.thumb_ready.connect(self._on_thumb_ready)
        self._analyze_worker.done.connect(self._on_analysis_done)
        self._analyze_worker.error.connect(self._on_analysis_error)
        self._analyze_worker.finished.connect(self._on_analyze_finished)
        self._analyze_worker.start()

    def _on_analysis_done(self, clips):
        self._clear_cards()     # clears OLD self.clips first
        self.clips = clips      # then assign the new list — never the same object

        max_dur = self.vi.duration if self.vi else 86400.0
        for i, clip in enumerate(clips):
            card = ClipCard(clip, max_duration=max_dur)
            card.selection_changed.connect(self._update_sel_count)
            self._card_layout.insertWidget(self._card_layout.count() - 1, card)
            self.cards.append(card)

        self._filter_cards(self._tab_bar.currentIndex())
        self._update_sel_count()
        self._export_btn.setEnabled(True)

        if clips:
            # Results ready — hide scan panel, show cards
            self._scan_frame.setVisible(False)
            self._set_status(
                f"Found {len(clips)} candidate clips. Deselect any you don't want, then EXPORT."
            )
        else:
            # Fallback produced nothing — keep log visible so user can diagnose
            self._scan_title.setText("⚠  NO CLIPS FOUND")
            self._scan_title.setStyleSheet(
                "color:#ff9900; font-size:16px; font-weight:900; letter-spacing:3px;"
            )
            self._scan_op.setText(
                "No clips generated. Check the log above — try lowering scene threshold or silence threshold."
            )
            self._scan_op.setStyleSheet(
                "color:#ff9900; font-size:13px; font-style:italic; padding:4px 0;"
            )
            self._set_status("No clips found. See the scan log for details.")

        self._progress.setValue(100)

    @Slot(int, str)
    def _on_thumb_ready(self, index: int, path: str):
        if 0 <= index < len(self.cards):
            self.cards[index].set_thumbnail(Path(path))

    @Slot(str)
    def _on_analysis_error(self, msg: str):
        # Keep scan frame visible so user can read the log
        self._scan_title.setText("✖  ANALYSIS FAILED")
        self._scan_title.setStyleSheet(
            "color:#ff4444; font-size:16px; font-weight:900; letter-spacing:3px;"
        )
        self._scan_spinner.setRange(0, 1)
        self._scan_spinner.setValue(0)
        self._scan_op.setText(msg)
        self._scan_op.setStyleSheet(
            "color:#ff4444; font-size:13px; font-style:italic; padding:4px 0;"
        )
        self._set_status(f"Analysis failed: {msg}")

    @Slot()
    def _on_analyze_finished(self):
        self._analyze_btn.setText("ANALYZE VIDEO")
        self._analyze_btn.setStyleSheet(self._btn_style("#ff3c00"))
        # Stop indeterminate spinner
        self._scan_spinner.setRange(0, 1)
        self._scan_spinner.setValue(1)

    @Slot()
    def _on_export(self):
        if not self.vi:
            return
        if self._export_worker and self._export_worker.isRunning():
            self._export_worker.abort()
            return

        selected = [c.clip for c in self.cards if c.is_selected()]
        if not selected:
            QMessageBox.information(self, "Nothing Selected", "Check at least one clip first.")
            return

        # Disk check (bug #9)
        self.out_dir.mkdir(parents=True, exist_ok=True)
        if not self.exporter.check_disk(self.out_dir):
            QMessageBox.critical(
                self, "Low Disk Space",
                "Less than 5 GB free. Free up some space before exporting.\n\n"
                "(Yes, video takes up a lot of room. No, I won't shrink the universe for you.)"
            )
            return

        settings = ExportSettings(
            export_16x9=self._cb_16x9.isChecked(),
            export_9x16=self._cb_9x16.isChecked(),
            audio_fade_ms=self._fade_slider.value(),
        )

        if not settings.export_16x9 and not settings.export_9x16:
            QMessageBox.warning(
                self, "Nothing to Export",
                "You unchecked both 16:9 and 9:16. Pick at least one."
            )
            return

        self._export_btn.setText("STOP EXPORT")
        self._export_btn.setStyleSheet(self._btn_style("#aa0000"))
        self._analyze_btn.setEnabled(False)
        self._progress.setValue(0)
        self._set_status(random.choice(EXPORT_MSGS))

        self._export_worker = ExportWorker(
            self.exporter, self.vi, selected, self.out_dir, settings
        )
        self._export_worker.progress_pct.connect(self._progress.setValue)
        self._export_worker.status_msg.connect(self._set_status)
        self._export_worker.done.connect(self._on_export_done)
        self._export_worker.error.connect(self._on_export_error)
        self._export_worker.finished.connect(self._on_export_finished)
        self._export_worker.start()

    @Slot(int)
    def _on_export_done(self, count: int):
        msg = random.choice(DONE_MSGS)
        self._set_status(f"{msg}  ({count} files in output\\)")
        self._progress.setValue(100)
        QMessageBox.information(
            self, "Export Complete",
            f"{count} file(s) exported to:\n{self.out_dir}\n\n{msg}"
        )

    @Slot(str)
    def _on_export_error(self, msg: str):
        QMessageBox.critical(self, "Export Failed", msg)
        self._set_status(f"Export failed: {msg}")

    @Slot()
    def _on_export_finished(self):
        self._export_btn.setText("EXPORT SELECTED CLIPS")
        self._export_btn.setStyleSheet(self._btn_style("#ff9900"))
        self._analyze_btn.setEnabled(True)

    @Slot(int)
    def _filter_cards(self, tab_idx: int):
        # 0=ALL  1=TEASERS  2=SHORTS  3=DEEP DIVES  4=CUSTOM CUTS
        type_map = {1: "teaser", 2: "short", 3: "deep_dive"}
        for card in self.cards:
            if tab_idx == 0:                          # ALL — show everything
                card.setVisible(True)
            elif tab_idx == 4:                        # CUSTOM — only manually added
                card.setVisible(card._is_custom)
            else:                                     # type tabs — auto-detected only
                card.setVisible(
                    not card._is_custom
                    and card.clip.clip_type == type_map.get(tab_idx)
                )

    def _set_all(self, state: bool):
        # Operate only on cards that are currently visible (respects active tab)
        for card in self.cards:
            if card.isVisible():
                card._check.setChecked(state)
        self._update_sel_count()

    def _update_sel_count(self):
        total = len(self.cards)
        sel   = sum(1 for c in self.cards if c.is_selected())
        n_t   = sum(1 for c in self.cards if c.is_selected() and not c._is_custom and c.clip.clip_type == "teaser")
        n_s   = sum(1 for c in self.cards if c.is_selected() and not c._is_custom and c.clip.clip_type == "short")
        n_d   = sum(1 for c in self.cards if c.is_selected() and not c._is_custom and c.clip.clip_type == "deep_dive")
        n_c   = sum(1 for c in self.cards if c.is_selected() and c._is_custom)
        parts = []
        if n_t: parts.append(f"{n_t} teaser{'s' if n_t != 1 else ''}")
        if n_s: parts.append(f"{n_s} short{'s' if n_s != 1 else ''}")
        if n_d: parts.append(f"{n_d} deep dive{'s' if n_d != 1 else ''}")
        if n_c: parts.append(f"{n_c} custom")
        self._sel_count_lbl.setText(
            f"{sel} of {total} clips selected"
            + (f"  —  {'  '.join(parts)}" if parts else "")
        )
        self._export_btn.setEnabled(sel > 0)

    # ------------------------------------------------------------------
    # Custom cutter helpers
    # ------------------------------------------------------------------
    @Slot()
    def _update_custom_dur(self):
        start = self._custom_start_min.value() * 60 + self._custom_start_sec.value()
        end   = self._custom_end_min.value()   * 60 + self._custom_end_sec.value()
        dur   = end - start
        if dur >= 1:
            h, rem = divmod(dur, 3600)
            m, s   = divmod(rem, 60)
            if h:
                dur_str = f"{h}h {m}m {s:02d}s"
            elif m:
                dur_str = f"{m}m {s:02d}s"
            else:
                dur_str = f"{s}s"
            self._custom_dur_lbl.setText(f"Duration: {dur_str}")
            self._add_custom_btn.setEnabled(bool(self.vi))
        else:
            self._custom_dur_lbl.setText("⚠  End must be after Start (min 1 s)")
            self._add_custom_btn.setEnabled(False)

    @Slot()
    def _on_add_custom(self):
        if not self.vi:
            return
        start = float(self._custom_start_min.value() * 60 + self._custom_start_sec.value())
        end   = float(self._custom_end_min.value()   * 60 + self._custom_end_sec.value())
        dur   = round(end - start, 3)

        if dur < 1.0:
            QMessageBox.warning(self, "Too Short",
                                "Clip must be at least 1 second long.")
            return

        if dur < 20:
            clip_type = "teaser"
        elif dur < 45:
            clip_type = "short"
        else:
            clip_type = "deep_dive"

        clip = CandidateClip(
            start=start,
            end=end,
            duration=dur,
            clip_type=clip_type,
            audio_score=0.0,
            scene_score=0.0,
            combined_score=0.0,
            selected=True,
            is_custom=True,
        )
        card = ClipCard(clip, max_duration=self.vi.duration, is_custom=True)
        card.selection_changed.connect(self._update_sel_count)
        self._card_layout.insertWidget(self._card_layout.count() - 1, card)
        self.cards.append(card)
        self._update_sel_count()

        # Switch to the CUSTOM CUTS tab so the user sees their clip immediately
        self._tab_bar.setCurrentIndex(4)

        # Update the counter label
        n = sum(1 for c in self.cards if c._is_custom)
        self._custom_count_lbl.setText(
            f"✓ {n} custom clip{'s' if n != 1 else ''} added — keep going!"
        )
        self._custom_count_lbl.setStyleSheet(
            "color:#66cc66; font-size:10px; font-style:italic;"
        )

        # Advance start pointer so the next clip begins where this one ended
        next_start = int(min(end, self.vi.duration - 1.0))
        next_end   = int(min(end + dur, self.vi.duration))
        self._custom_start_min.setValue(next_start // 60)
        self._custom_start_sec.setValue(next_start % 60)
        self._custom_end_min.setValue(next_end // 60)
        self._custom_end_sec.setValue(next_end % 60)

        from PySide6.QtCore import QTimer
        QTimer.singleShot(50, lambda: self._scroll.verticalScrollBar().setValue(
            self._scroll.verticalScrollBar().maximum()
        ))

        def _fmt(secs: float) -> str:
            return f"{int(secs)//60}:{int(secs)%60:02d}"
        self._set_status(
            f"Custom clip #{n} added: {_fmt(start)} → {_fmt(end)}  ({dur:.0f}s) — "
            f"set new times and click ADD again for more"
        )

    # ------------------------------------------------------------------
    # Frame extractor helpers
    # ------------------------------------------------------------------
    def _frm_apply_preset(self, start: float, end: float):
        if self.vi:
            end = min(end, self.vi.duration)
        self._frm_start_min.setValue(int(start) // 60)
        self._frm_start_sec.setValue(int(start) % 60)
        self._frm_end_min.setValue(int(end) // 60)
        self._frm_end_sec.setValue(int(end) % 60)
        self._update_frm_dur()

    @Slot()
    def _update_frm_dur(self):
        start = self._frm_start_min.value() * 60 + self._frm_start_sec.value()
        end   = self._frm_end_min.value()   * 60 + self._frm_end_sec.value()
        dur   = end - start
        if dur >= 1:
            m, s = divmod(dur, 60)
            dur_str = f"{m}m {s:02d}s" if m else f"{s}s"
            self._frm_dur_lbl.setText(f"Duration: {dur_str}")
            self._extract_btn.setEnabled(bool(self.vi))
        else:
            self._frm_dur_lbl.setText("⚠  End must be after Start (min 1 s)")
            self._extract_btn.setEnabled(False)

    def _frm_enable_controls(self, enabled: bool):
        for w in (self._frm_start_min, self._frm_start_sec,
                  self._frm_end_min,   self._frm_end_sec):
            w.setEnabled(enabled)
        for btn in self._frm_preset_btns:
            btn.setEnabled(enabled)

    @Slot()
    def _on_extract_frames(self):
        if not self.vi:
            return

        if self._extract_worker and self._extract_worker.isRunning():
            self._extract_worker.abort()
            return

        start = float(self._frm_start_min.value() * 60 + self._frm_start_sec.value())
        end   = float(self._frm_end_min.value()   * 60 + self._frm_end_sec.value())
        if end - start < 1.0:
            QMessageBox.warning(self, "Bad Range", "End must be at least 1 second after Start.")
            return

        fmt = "jpg" if "JPG" in self._frm_fmt_combo.currentText() else "png"

        stem = self.vi.path.stem
        folder_name = f"{stem}_{int(start)}s-{int(end)}s"
        out_dir = self.out_dir / "frames" / folder_name

        self._extract_btn.setText("STOP EXTRACTION")
        self._extract_btn.setStyleSheet(
            "QPushButton { background:#3a1a1a; color:#cc4444;"
            "  border:1px solid #5a2a2a; border-radius:5px;"
            "  font-weight:bold; font-size:12px; }"
            "QPushButton:hover { background:#5a2a2a; color:#ff8888; }"
        )
        self._extract_status_lbl.setStyleSheet("color:#6688cc; font-size:10px; font-style:italic;")
        self._extract_status_lbl.setText(f"Extracting to frames/{folder_name}/…")

        self._extract_worker = FrameExtractWorker(
            self.mgr, self.vi.path, start, end, out_dir, fmt
        )
        def _frm_progress(m: str):
            self._extract_status_lbl.setText(m)
            self._set_status(m)
        self._extract_worker.progress_msg.connect(_frm_progress)
        self._extract_worker.done.connect(self._on_extract_done)
        self._extract_worker.error.connect(self._on_extract_error)
        self._extract_worker.finished.connect(self._on_extract_finished)
        self._extract_worker.start()

    @Slot(str, int)
    def _on_extract_done(self, out_dir: str, count: int):
        self._extract_status_lbl.setStyleSheet("color:#66cc66; font-size:10px; font-style:italic;")
        self._extract_status_lbl.setText(f"✓ {count} frames saved to frames/{Path(out_dir).name}/")
        self._set_status(f"Frame extraction complete — {count} frames in {out_dir}")
        QMessageBox.information(
            self, "Frames Extracted",
            f"{count} frame(s) saved to:\n{out_dir}"
        )

    @Slot(str)
    def _on_extract_error(self, msg: str):
        self._extract_status_lbl.setStyleSheet("color:#ff4444; font-size:10px; font-style:italic;")
        self._extract_status_lbl.setText("Extraction failed — see popup for details")
        self._set_status("Frame extraction failed")
        QMessageBox.critical(self, "Frame Extraction Failed", msg)

    @Slot()
    def _on_extract_finished(self):
        self._extract_btn.setText("EXTRACT ALL FRAMES")
        self._extract_btn.setStyleSheet(
            "QPushButton { background:#1a2a3a; color:#6688cc;"
            "  border:1px solid #2a3a5a; border-radius:5px;"
            "  font-weight:bold; font-size:12px; letter-spacing:0.5px; }"
            "QPushButton:hover { background:#2a4a6a; color:#aaccff; border-color:#4466aa; }"
            "QPushButton:disabled { background:#111; color:#2a2a2a; border-color:#1a1a1a; }"
        )
        self._update_frm_dur()

    def _clear_cards(self):
        for card in self.cards:
            self._card_layout.removeWidget(card)
            card.deleteLater()
        self.cards.clear()
        self.clips = []     # reassign, never mutate — avoids clearing the incoming list
        self._sel_count_lbl.setText("No clips detected yet.")
        self._export_btn.setEnabled(False)
        self._custom_count_lbl.setText("No custom clips yet — add as many as you like")
        self._custom_count_lbl.setStyleSheet(
            "color:#2a5a2a; font-size:10px; font-style:italic;"
        )

    def _set_status(self, msg: str):
        self._status_lbl.setText(msg)

        # Mirror into the scanning log panel while it's visible
        if self._scan_frame.isVisible():
            self._scan_op.setText(msg)
            self._scan_log.appendPlainText(f"▸  {msg}")
            sb = self._scan_log.verticalScrollBar()
            sb.setValue(sb.maximum())

    # ------------------------------------------------------------------
    # Close / cleanup
    # ------------------------------------------------------------------
    def closeEvent(self, event):
        if self._analyze_worker and self._analyze_worker.isRunning():
            self._analyze_worker.abort()
            self._analyze_worker.wait(3000)

        if self._export_worker and self._export_worker.isRunning():
            self._export_worker.abort()
            self._export_worker.wait(3000)

        if self._extract_worker and self._extract_worker.isRunning():
            self._extract_worker.abort()
            self._extract_worker.wait(3000)

        self.mgr.kill_all()   # bug #8: kill zombie ffmpeg processes
        event.accept()
