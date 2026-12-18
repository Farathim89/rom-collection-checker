"""ROM Collection Checker - what you have, what's missing and what's a mess in your game collection."""
import os
import sys


def main() -> int:
    if "--finish-update" in sys.argv:   # the downloaded new exe putting itself in place: no window (app/core/update.py)
        from app.core import update
        return update.finish(sys.argv)

    from PySide6.QtCore import QTimer
    from PySide6.QtGui import QIcon
    from PySide6.QtWidgets import QApplication, QMessageBox

    from app import __version__
    from app.config import load_settings
    from app.core import update
    from app.portable import app_dir
    from app.ui import theme
    from app.ui.main_window import MainWindow

    app = QApplication(sys.argv)
    app.setApplicationName("ROM Collection Checker")
    app.setStyle("Fusion")
    base = getattr(sys, "_MEIPASS", None) or str(app_dir())
    app.setWindowIcon(QIcon(f"{base}/assets/icon.png"))
    theme.apply(load_settings().theme, app)
    w = MainWindow()
    w.show()
    update.after_start(sys.argv)        # after an update: tell the swap this version runs; old leftovers go
    if update.FAILED_FLAG in sys.argv:
        QTimer.singleShot(500, lambda: QMessageBox.warning(
            w, "Update", f"The update didn't finish, so this version ({__version__}) was started again.\n\n"
            f"What happened is in {update.log_file()}"))
    if "--update" in sys.argv:          # ROMCollectionChecker.exe --update: update to the newest release now
        QTimer.singleShot(1500, lambda: w.check_updates(manual=True, ask=False))
    return app.exec()


if __name__ == "__main__":
    code = main()
    if "--finish-update" in sys.argv:
        os._exit(code)      # the exe was renamed under this process: nothing more may be loaded from it
    sys.exit(code)
