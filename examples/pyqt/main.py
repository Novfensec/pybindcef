import os
import sys

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtGui import QImage, QPainter
from PyQt6.QtWidgets import QApplication, QWidget
import pybindcef


def init_cef(worker_exe=None, resources_dir=None, base_dir=None):
    if base_dir is None:
        base_dir = os.path.dirname(os.path.abspath(__file__))

    worker_exe = worker_exe or pybindcef.WORKER_EXE
    resources_dir = resources_dir or pybindcef.RESOURCES_DIR

    worker_path = (
        worker_exe if os.path.isabs(worker_exe) else os.path.join(base_dir, worker_exe)
    )
    res_path = (
        resources_dir
        if os.path.isabs(resources_dir)
        else os.path.join(base_dir, resources_dir)
    )

    pybindcef.initialize(worker_path, res_path)


class PyQtCefTest(QWidget):
    def __init__(self, start_url="https://testufo.com"):
        super().__init__()
        self.setWindowTitle("PyQt6 CEF Test")
        self.browser = None
        self._image = None

        self.resize(800, 600)

        self.browser = pybindcef.create_browser(
            url=start_url,
            on_cpu_paint=self._on_cpu_paint,
            on_gpu_paint=lambda handle_id, width, height: None,
            shared_texture_enabled=False,
            fps=60,
            on_title_change=self.setWindowTitle,
        )
        self.browser.resize(self.width(), self.height())

        self.timer = QTimer(self)
        self.timer.timeout.connect(pybindcef.do_work)
        self.timer.start(0)

    def _on_cpu_paint(self, buffer_view, width, height, dirty_rects):
        src = None
        painter = None
        try:
            if width <= 0 or height <= 0:
                return

            stride = width * 4
            resized = (
                self._image is None
                or self._image.width() != width
                or self._image.height() != height
            )
            is_full = (
                resized
                or not dirty_rects
                or (
                    len(dirty_rects) == 1
                    and tuple(dirty_rects[0]) == (0, 0, width, height)
                )
            )

            src = QImage(
                buffer_view, width, height, stride, QImage.Format.Format_ARGB32
            )

            if is_full:
                self._image = src.copy()
            else:
                painter = QPainter(self._image)
                painter.setCompositionMode(
                    QPainter.CompositionMode.CompositionMode_Source
                )
                for rx, ry, rw, rh in dirty_rects:
                    rx = max(0, min(rx, width))
                    ry = max(0, min(ry, height))
                    rw = max(0, min(rw, width - rx))
                    rh = max(0, min(rh, height - ry))
                    if rw > 0 and rh > 0:
                        painter.drawImage(rx, ry, src, rx, ry, rw, rh)
                painter.end()
                painter = None

            self.update()
        except Exception as e:
            print(f"Paint error: {e}")
        finally:
            if painter is not None and painter.isActive():
                painter.end()
            src = None
            if hasattr(buffer_view, "release"):
                buffer_view.release()

    def paintEvent(self, event):
        painter = QPainter(self)
        if self._image is not None:
            painter.drawImage(0, 0, self._image)
        else:
            painter.drawText(
                self.rect(), Qt.AlignmentFlag.AlignCenter, "Loading..."
            )
        painter.end()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        size = event.size()
        w, h = size.width(), size.height()
        if self.browser is not None and w > 0 and h > 0:
            self.browser.resize(w, h)

    def closeEvent(self, event):
        self.timer.stop()
        if self.browser is not None:
            self.browser.close()
            self.browser = None
        pybindcef.shutdown()
        event.accept()


if __name__ == "__main__":
    app = QApplication(sys.argv)
    init_cef()
    window = PyQtCefTest()
    window.show()
    sys.exit(app.exec())
