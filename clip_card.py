"""
ClipCard widget — thumbnail + metadata + score + checkbox.
Used in the scrollable results list inside MainWindow.
"""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QPixmap, QValidator
from PySide6.QtWidgets import (
    QCheckBox,
    QDoubleSpinBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QVBoxLayout,
    QWidget,
)

from analyzer import CandidateClip


class TimeSpinBox(QDoubleSpinBox):
    """Spinbox that displays and accepts time as M:SS or H:MM:SS."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setRange(0.0, 86400.0)
        self.setDecimals(1)
        self.setSingleStep(1.0)
        self.setButtonSymbols(QDoubleSpinBox.NoButtons)
        self.setFixedWidth(70)
        self.setStyleSheet(
            "QDoubleSpinBox {"
            "  background:#1a1a1a; color:#f0f0f0;"
            "  border:1px solid #3a3a3a; border-radius:3px;"
            "  font-size:12px; padding:2px 5px;"
            "}"
            "QDoubleSpinBox:focus { border-color:#ff3c00; }"
        )

    def textFromValue(self, val: float) -> str:
        val = max(0.0, val)
        total = int(val)
        frac = round(val - total, 1)
        h = total // 3600
        m = (total % 3600) // 60
        s = total % 60
        frac_str = f".{int(frac * 10)}" if frac >= 0.05 else ""
        if h:
            return f"{h}:{m:02d}:{s:02d}{frac_str}"
        return f"{m}:{s:02d}{frac_str}"

    def valueFromText(self, text: str) -> float:
        try:
            parts = text.strip().split(":")
            if len(parts) == 1:
                return float(parts[0])
            elif len(parts) == 2:
                return float(parts[0]) * 60 + float(parts[1])
            else:
                return float(parts[0]) * 3600 + float(parts[1]) * 60 + float(parts[2])
        except (ValueError, IndexError):
            return self.value()

    def validate(self, text: str, pos: int):
        return (QValidator.Acceptable, text, pos)

TYPE_COLORS = {
    "teaser":    "#ff3c00",
    "short":     "#ff9900",
    "deep_dive": "#00aaff",
}

TYPE_LABELS = {
    "teaser":    "15s TEASER",
    "short":     "30s SHORT",
    "deep_dive": "60s DEEP DIVE",
}


def _fmt_time(seconds: float) -> str:
    m = int(seconds) // 60
    s = int(seconds) % 60
    return f"{m}:{s:02d}"


class ClipCard(QFrame):
    selection_changed = Signal()

    def __init__(
        self,
        clip: CandidateClip,
        max_duration: float = 86400.0,
        is_custom: bool = False,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.clip = clip
        self._max_duration = max_duration
        self._is_custom = is_custom
        self._build_ui()
        self.setObjectName("ClipCard")

    # ------------------------------------------------------------------
    # Public helpers
    # ------------------------------------------------------------------
    def is_selected(self) -> bool:
        return self._check.isChecked()

    def set_thumbnail(self, path: Path | None):
        if path and path.exists():
            pix = QPixmap(str(path))
            if not pix.isNull():
                self._thumb.setPixmap(
                    pix.scaled(
                        self._thumb.width(),
                        self._thumb.height(),
                        Qt.KeepAspectRatio,
                        Qt.SmoothTransformation,
                    )
                )

    # ------------------------------------------------------------------
    # UI construction
    # ------------------------------------------------------------------
    def _build_ui(self):
        self.setFixedHeight(118)
        self.setStyleSheet(
            "ClipCard {"
            "  background: #242424;"
            "  border: 1px solid #3a3a3a;"
            "  border-radius: 6px;"
            "}"
            "ClipCard:hover { border-color: #555; }"
        )

        root = QHBoxLayout(self)
        root.setContentsMargins(8, 8, 8, 8)
        root.setSpacing(10)

        # Thumbnail
        self._thumb = QLabel()
        self._thumb.setFixedSize(142, 80)
        self._thumb.setAlignment(Qt.AlignCenter)
        self._thumb.setStyleSheet(
            "background:#1a1a1a; border-radius:4px; color:#555;"
        )
        self._thumb.setText("…")
        root.addWidget(self._thumb)

        # Info column
        info = QVBoxLayout()
        info.setSpacing(4)

        # Row 1: type badge + duration chip
        badge_row = QHBoxLayout()
        badge_row.setSpacing(6)
        color = TYPE_COLORS.get(self.clip.clip_type, "#888")
        label_text = TYPE_LABELS.get(self.clip.clip_type, self.clip.clip_type.upper())
        self._badge = QLabel(label_text)
        self._badge.setStyleSheet(
            f"color:{color}; font-size:10px; font-weight:bold; letter-spacing:1px;"
        )
        badge_row.addWidget(self._badge)

        if self._is_custom:
            custom_tag = QLabel("CUSTOM")
            custom_tag.setStyleSheet(
                "color:#111; background:#66cc66; font-size:8px; font-weight:bold;"
                " border-radius:3px; padding:1px 5px; letter-spacing:0.5px;"
            )
            badge_row.addWidget(custom_tag)

        badge_row.addStretch()
        self._dur_lbl = QLabel(f"{self.clip.duration:.0f}s")
        self._dur_lbl.setStyleSheet("color:#555; font-size:10px;")
        badge_row.addWidget(self._dur_lbl)
        info.addLayout(badge_row)

        # Row 2: editable start / end spinboxes
        time_row = QHBoxLayout()
        time_row.setSpacing(4)

        start_lbl = QLabel("Start")
        start_lbl.setStyleSheet("color:#666; font-size:10px;")
        start_lbl.setFixedWidth(28)
        time_row.addWidget(start_lbl)

        self._start_spin = TimeSpinBox()
        self._start_spin.setRange(0.0, self._max_duration)
        self._start_spin.setValue(self.clip.start)
        time_row.addWidget(self._start_spin)

        arr = QLabel("→")
        arr.setStyleSheet("color:#555; font-size:11px;")
        time_row.addWidget(arr)

        self._end_spin = TimeSpinBox()
        self._end_spin.setRange(0.0, self._max_duration)
        self._end_spin.setValue(self.clip.end)
        time_row.addWidget(self._end_spin)

        end_lbl = QLabel("End")
        end_lbl.setStyleSheet("color:#666; font-size:10px;")
        end_lbl.setFixedWidth(24)
        time_row.addWidget(end_lbl)

        time_row.addStretch()
        info.addLayout(time_row)

        self._start_spin.valueChanged.connect(self._on_start_changed)
        self._end_spin.valueChanged.connect(self._on_end_changed)

        # Row 3: score bar
        score_row = QHBoxLayout()
        score_row.setSpacing(6)

        self._score_bar = QProgressBar()
        self._score_bar.setRange(0, 100)
        self._score_bar.setValue(int(self.clip.combined_score * 100))
        self._score_bar.setFixedHeight(6)
        self._score_bar.setTextVisible(False)
        self._score_bar.setStyleSheet(
            f"QProgressBar {{ background:#3a3a3a; border-radius:3px; }}"
            f"QProgressBar::chunk {{ background:{color}; border-radius:3px; }}"
        )
        score_row.addWidget(self._score_bar, 1)

        score_val = QLabel(f"{self.clip.combined_score:.0%}")
        score_val.setStyleSheet("color:#888; font-size:10px;")
        score_val.setFixedWidth(36)
        score_row.addWidget(score_val)

        info.addLayout(score_row)
        root.addLayout(info, 1)

        # Checkbox
        self._check = QCheckBox()
        self._check.setChecked(self.clip.selected)
        self._check.setStyleSheet(
            "QCheckBox::indicator { width:20px; height:20px; }"
            "QCheckBox::indicator:unchecked { background:#3a3a3a; border:2px solid #555; border-radius:4px; }"
            "QCheckBox::indicator:checked   { background:#ff3c00; border:2px solid #ff3c00; border-radius:4px; }"
        )
        self._check.stateChanged.connect(lambda _: self.selection_changed.emit())
        root.addWidget(self._check, 0, Qt.AlignTop)

    # ------------------------------------------------------------------
    # Time edit handlers
    # ------------------------------------------------------------------
    def _on_start_changed(self, val: float):
        val = max(0.0, min(val, self._end_spin.value() - 1.0))
        self._start_spin.blockSignals(True)
        self._start_spin.setValue(val)
        self._start_spin.blockSignals(False)
        self.clip.start = round(val, 3)
        self.clip.duration = round(self.clip.end - self.clip.start, 3)
        self._refresh_duration()

    def _on_end_changed(self, val: float):
        val = min(self._max_duration, max(val, self._start_spin.value() + 1.0))
        self._end_spin.blockSignals(True)
        self._end_spin.setValue(val)
        self._end_spin.blockSignals(False)
        self.clip.end = round(val, 3)
        self.clip.duration = round(self.clip.end - self.clip.start, 3)
        self._refresh_duration()

    def _refresh_duration(self):
        dur = self.clip.duration
        self._dur_lbl.setText(f"{dur:.0f}s")
        if dur < 20:
            new_type = "teaser"
        elif dur < 45:
            new_type = "short"
        else:
            new_type = "deep_dive"
        if new_type != self.clip.clip_type:
            self.clip.clip_type = new_type
            color = TYPE_COLORS[new_type]
            self._badge.setText(TYPE_LABELS[new_type])
            self._badge.setStyleSheet(
                f"color:{color}; font-size:10px; font-weight:bold; letter-spacing:1px;"
            )
