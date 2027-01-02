import os
import sys

# Ensure examples/pyqt directory is on sys.path
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from PyQt6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QPushButton,
    QVBoxLayout,
    QWidget,
)
import pybindcef
from cef_webview import CefWebView, init_cef, set_process_dpi_aware


class MainWindow(QMainWindow):
    def __init__(self, start_url="https://google.com"):
        super().__init__()
        self.setWindowTitle("Browser in PyQt6")
        self.resize(1200, 800)

        central = QWidget(self)
        self.setCentralWidget(central)
        layout = QVBoxLayout(central)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        # Toolbar
        self.toolbar = QWidget(central)
        tb = QHBoxLayout(self.toolbar)
        tb.setContentsMargins(8, 6, 8, 6)
        tb.setSpacing(6)

        self.btn_back = QPushButton("<")
        self.btn_back.setFixedWidth(32)
        self.btn_fwd = QPushButton(">")
        self.btn_fwd.setFixedWidth(32)
        self.btn_reload = QPushButton("Reload")
        self.btn_stop = QPushButton("Stop")

        self.url_input = QLineEdit(start_url)
        self.url_input.setPlaceholderText("Enter URL and press Enter")

        self.find_input = QLineEdit()
        self.find_input.setPlaceholderText("Find in page...")
        self.find_input.setFixedWidth(180)

        self.btn_devtools = QPushButton("DevTools")

        tb.addWidget(self.btn_back)
        tb.addWidget(self.btn_fwd)
        tb.addWidget(self.btn_reload)
        tb.addWidget(self.btn_stop)
        tb.addWidget(self.url_input, stretch=1)
        tb.addWidget(self.find_input)
        tb.addWidget(self.btn_devtools)

        # Status row
        self.status_bar_widget = QWidget(central)
        sb = QHBoxLayout(self.status_bar_widget)
        sb.setContentsMargins(10, 2, 10, 4)
        sb.setSpacing(12)

        self.title_label = QLabel("Browser in PyQt6")
        self.loading_label = QLabel("")
        sb.addWidget(self.title_label, stretch=1)
        sb.addWidget(self.loading_label)

        # Browser widget
        self.browser = CefWebView(
            parent=central,
            start_url=start_url,
            on_before_download=self._on_before_download,
            on_console_message=self._on_console,
        )
        self.browser.enable_adblock()

        layout.addWidget(self.toolbar)
        layout.addWidget(self.status_bar_widget)
        layout.addWidget(self.browser, stretch=1)

        # Wire toolbar controls
        self.btn_back.clicked.connect(self.browser.go_back)
        self.btn_fwd.clicked.connect(self.browser.go_forward)
        self.btn_reload.clicked.connect(self.browser.reload)
        self.btn_stop.clicked.connect(self.browser.stop)
        self.url_input.returnPressed.connect(
            lambda: self.browser.load(self.url_input.text())
        )
        self.find_input.returnPressed.connect(
            lambda: self.browser.find(self.find_input.text())
        )
        self.btn_devtools.clicked.connect(self.browser.open_dev_tools)

        # Wire browser signals
        self.browser.title_changed.connect(self._on_title)
        self.browser.address_changed.connect(self.url_input.setText)
        self.browser.loading_state_changed.connect(self._on_loading_state)
        self.browser.load_error.connect(
            lambda code, text, url: print(f"[CEF] Load error {code} on {url}: {text}")
        )
        self.browser.before_popup.connect(
            lambda url, frame, disp, gesture: self.browser.load(url)
        )
        self.browser.download_updated.connect(self._on_download_updated)
        self.browser.find_result.connect(self._on_find_result)
        self.browser.fullscreen_mode_changed.connect(self._on_fullscreen_mode_change)

    def _on_title(self, title):
        self.setWindowTitle(title or "Browser in PyQt6")
        self.title_label.setText(title)

    def _on_loading_state(self, is_loading, can_back, can_fwd):
        self.loading_label.setText("Loading..." if is_loading else "")
        self.btn_back.setEnabled(can_back)
        self.btn_fwd.setEnabled(can_fwd)

    def _on_before_download(self, name, url, mime):
        downloads = os.path.join(os.path.expanduser("~"), "Downloads", name)
        print(f"[CEF] Downloading -> {downloads}")
        return downloads

    def _on_download_updated(self, path, total, recv, done, canceled):
        if done:
            print(f"[CEF] Download complete: {path}")
        elif canceled:
            print(f"[CEF] Download canceled: {path}")

    def _on_console(self, level, msg, src, line):
        labels = {0: "DBG", 1: "INF", 2: "WRN", 3: "ERR"}
        print(f"[JS {labels.get(level, '?')}] {src}:{line}  {msg}")
        return False

    def _on_find_result(self, identifier, count, final):
        if final:
            self.find_input.setPlaceholderText(f"{count} match(es)")

    def _on_fullscreen_mode_change(self, fullscreen):
        self.toolbar.setVisible(not fullscreen)
        self.status_bar_widget.setVisible(not fullscreen)
        if fullscreen:
            self.showFullScreen()
        else:
            self.showNormal()

    def closeEvent(self, event):
        self.browser.close_browser()
        pybindcef.shutdown()
        event.accept()


if __name__ == "__main__":
    set_process_dpi_aware()
    app = QApplication(sys.argv)
    init_cef()
    window = MainWindow()
    window.show()
    sys.exit(app.exec())
