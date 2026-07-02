"""
Snippet Butcher — entry point.
Everything runs from APP_DIR (next to the exe or the script).
All output/cache/bin stays in APP_DIR to keep things portable.
"""
import atexit
import os
import sys
from pathlib import Path

# Resolve APP_DIR whether running as script or PyInstaller one-file exe
if getattr(sys, "frozen", False):
    APP_DIR = Path(sys.executable).parent
else:
    APP_DIR = Path(__file__).parent

# Make relative imports/open() calls resolve against APP_DIR
os.chdir(APP_DIR)
sys.path.insert(0, str(APP_DIR))

from PySide6.QtWidgets import QApplication
from PySide6.QtGui import QPalette, QColor

from ffmpeg_mgr import FFmpegManager
from ui_window import MainWindow


def dark_palette() -> QPalette:
    p = QPalette()
    p.setColor(QPalette.Window,          QColor("#1a1a1a"))
    p.setColor(QPalette.WindowText,      QColor("#f0f0f0"))
    p.setColor(QPalette.Base,            QColor("#242424"))
    p.setColor(QPalette.AlternateBase,   QColor("#2a2a2a"))
    p.setColor(QPalette.Text,            QColor("#f0f0f0"))
    p.setColor(QPalette.Button,          QColor("#2a2a2a"))
    p.setColor(QPalette.ButtonText,      QColor("#f0f0f0"))
    p.setColor(QPalette.Highlight,       QColor("#ff3c00"))
    p.setColor(QPalette.HighlightedText, QColor("#ffffff"))
    p.setColor(QPalette.Link,            QColor("#ff9900"))
    p.setColor(QPalette.Disabled, QPalette.Text,       QColor("#555"))
    p.setColor(QPalette.Disabled, QPalette.ButtonText, QColor("#555"))
    return p


def main():
    app = QApplication(sys.argv)
    app.setApplicationName("Snippet Butcher")
    app.setStyle("Fusion")
    app.setPalette(dark_palette())

    mgr    = FFmpegManager(APP_DIR)
    window = MainWindow(mgr, APP_DIR)
    window.show()

    atexit.register(mgr.kill_all)   # belt-and-suspenders zombie kill (bug #8)

    ret = app.exec()
    mgr.kill_all()
    sys.exit(ret)


if __name__ == "__main__":
    main()
