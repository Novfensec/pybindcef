"""
cef_webview.py
==============

A reusable, self-contained CEF-backed webview widget for PyQt6, built on
top of `pybindcef` with persistent VRAM GPU rendering (Windows D3D11 +
WGL_NV_DX_interop2, Linux DMA-BUF + EGLImage) and automatic CPU fallback.

Matches the feature set of `examples/kivy/cef_webview.py`:
- Mouse (move/hover, press, release, double-click, drag modifiers, wheel)
- Touch (single-finger tap/drag, two-finger scroll)
- Keyboard (VK mapping, modifiers, Tab/Shift+Tab, printable text, repeats)
- Full Qt signals + optional constructor callbacks
- Navigation, JS execution, find-in-page, DevTools, zoom, ad blocking

Usage
-----
    import sys
    from PyQt6.QtWidgets import QApplication
    import pybindcef
    from cef_webview import CefWebView, init_cef

    app = QApplication(sys.argv)
    init_cef()

    browser = CefWebView(start_url="https://google.com")
    browser.title_changed.connect(browser.setWindowTitle)
    browser.resize(1200, 800)
    browser.show()

    code = app.exec()
    pybindcef.shutdown()
    sys.exit(code)
"""

import ctypes
import os
import struct
import sys
import threading
import urllib.request

from PyQt6.QtCore import QEvent, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QEventPoint, QImage, QInputDevice, QPainter, QSurfaceFormat, QVector2D
from PyQt6.QtOpenGL import (
    QOpenGLBuffer,
    QOpenGLShader,
    QOpenGLShaderProgram,
    QOpenGLVertexArrayObject,
)
from PyQt6.QtOpenGLWidgets import QOpenGLWidget
import pybindcef

# ---------------------------------------------------------------------------
# OpenGL constants (no PyOpenGL dependency required)
# ---------------------------------------------------------------------------
GL_COLOR_BUFFER_BIT = 0x4000
GL_VIEWPORT = 0x0BA2
GL_TRIANGLE_STRIP = 0x0005
GL_TEXTURE_2D = 0x0DE1
GL_TEXTURE0 = 0x84C0
GL_FLOAT = 0x1406

# ---------------------------------------------------------------------------
# CEF modifier flag bitmask constants (cef_event_flags_t)
# ---------------------------------------------------------------------------
CEF_CAPSLOCK = 1 << 0
CEF_SHIFT = 1 << 1
CEF_CTRL = 1 << 2
CEF_ALT = 1 << 3
CEF_MB_LEFT = 1 << 4
CEF_MB_MIDDLE = 1 << 5
CEF_MB_RIGHT = 1 << 6
CEF_META = 1 << 7
CEF_NUMLOCK = 1 << 8
CEF_IS_KEY_PAD = 1 << 9

_BUTTON_TO_CEF = {
    Qt.MouseButton.LeftButton: 0,
    Qt.MouseButton.MiddleButton: 1,
    Qt.MouseButton.RightButton: 2,
}
_BUTTON_TO_MB_FLAG = {0: CEF_MB_LEFT, 1: CEF_MB_MIDDLE, 2: CEF_MB_RIGHT}

# ---------------------------------------------------------------------------
# Qt.Key -> Windows Virtual-Key code map
# ---------------------------------------------------------------------------
QT_TO_VK = {
    # Special / control keys
    Qt.Key.Key_Backspace: 8,
    Qt.Key.Key_Tab: 9,
    Qt.Key.Key_Backtab: 9,
    Qt.Key.Key_Return: 13,
    Qt.Key.Key_Enter: 13,
    Qt.Key.Key_Escape: 27,
    Qt.Key.Key_Space: 32,
    Qt.Key.Key_PageUp: 33,
    Qt.Key.Key_PageDown: 34,
    Qt.Key.Key_End: 35,
    Qt.Key.Key_Home: 36,
    Qt.Key.Key_Left: 37,
    Qt.Key.Key_Up: 38,
    Qt.Key.Key_Right: 39,
    Qt.Key.Key_Down: 40,
    Qt.Key.Key_Insert: 45,
    Qt.Key.Key_Delete: 46,
    # Modifier keys themselves
    Qt.Key.Key_Shift: 16,
    Qt.Key.Key_Control: 17,
    Qt.Key.Key_Alt: 18,
    Qt.Key.Key_CapsLock: 20,
    Qt.Key.Key_Meta: 91,
    Qt.Key.Key_NumLock: 144,
    Qt.Key.Key_ScrollLock: 145,
    # Function keys
    Qt.Key.Key_F1: 112,
    Qt.Key.Key_F2: 113,
    Qt.Key.Key_F3: 114,
    Qt.Key.Key_F4: 115,
    Qt.Key.Key_F5: 116,
    Qt.Key.Key_F6: 117,
    Qt.Key.Key_F7: 118,
    Qt.Key.Key_F8: 119,
    Qt.Key.Key_F9: 120,
    Qt.Key.Key_F10: 121,
    Qt.Key.Key_F11: 122,
    Qt.Key.Key_F12: 123,
    # OEM symbols (unshifted + shifted mapped to the base VK code)
    Qt.Key.Key_Semicolon: 186,
    Qt.Key.Key_Colon: 186,
    Qt.Key.Key_Equal: 187,
    Qt.Key.Key_Plus: 187,
    Qt.Key.Key_Comma: 188,
    Qt.Key.Key_Less: 188,
    Qt.Key.Key_Minus: 189,
    Qt.Key.Key_Underscore: 189,
    Qt.Key.Key_Period: 190,
    Qt.Key.Key_Greater: 190,
    Qt.Key.Key_Slash: 191,
    Qt.Key.Key_Question: 191,
    Qt.Key.Key_QuoteLeft: 192,
    Qt.Key.Key_AsciiTilde: 192,
    Qt.Key.Key_BracketLeft: 219,
    Qt.Key.Key_BraceLeft: 219,
    Qt.Key.Key_Backslash: 220,
    Qt.Key.Key_Bar: 220,
    Qt.Key.Key_BracketRight: 221,
    Qt.Key.Key_BraceRight: 221,
    Qt.Key.Key_Apostrophe: 222,
    Qt.Key.Key_QuoteDbl: 222,
}

NEEDS_CHAR = {
    Qt.Key.Key_Backspace: 8,
    Qt.Key.Key_Tab: 9,
    Qt.Key.Key_Backtab: 9,
    Qt.Key.Key_Return: 13,
    Qt.Key.Key_Enter: 13,
    Qt.Key.Key_Escape: 27,
}

# ---------------------------------------------------------------------------
# Optional AdBlocker (requires `pip install adblock`)
# ---------------------------------------------------------------------------
_DEFAULT_FILTER_LISTS = [
    "https://easylist.to/easylist/easylist.txt",
    "https://easylist.to/easylist/easyprivacy.txt",
    "https://raw.githubusercontent.com/uBlockOrigin/uAssets/master/filters/filters.txt",
    "https://raw.githubusercontent.com/uBlockOrigin/uAssets/master/filters/privacy.txt",
    "https://raw.githubusercontent.com/uBlockOrigin/uAssets/master/filters/annoyances-cookies.txt",
    "https://raw.githubusercontent.com/AdguardTeam/FiltersRegistry/master/filters/filter_2_Base/filter.txt",
]

_BLOCKABLE_TYPES = {1, 3, 4, 5, 6, 7, 8, 13, 14}
_CEF_TYPE_TO_ADBLOCK = {
    1: "subdocument",
    3: "script",
    4: "image",
    5: "font",
    6: "other",
    7: "object",
    8: "media",
    13: "xmlhttprequest",
    14: "ping",
}

_YT_ADSKIP_JS = """
(function() {
    'use strict';
    function skipAds() {
        var skip = document.querySelector(
            '.ytp-skip-ad-button, .ytp-ad-skip-button, .ytp-ad-skip-button-modern'
        );
        if (skip) { skip.click(); return; }

        var video = document.querySelector('video');
        if (video && document.querySelector('.ad-showing')) {
            video.currentTime = video.duration;
            video.playbackRate = 16;
            return;
        }

        [
            '.ytp-ad-overlay-container',
            '.ytp-ad-text-overlay',
            'ytd-banner-promo-renderer',
            'ytd-statement-banner-renderer',
            'ytd-ad-slot-renderer',
            'ytd-in-feed-ad-layout-renderer',
            'ytd-primetime-promo-renderer',
            'ytd-promoted-sparkles-web-renderer',
            '#player-ads',
            '#masthead-ad',
        ].forEach(function(sel) {
            document.querySelectorAll(sel).forEach(function(el) { el.remove(); });
        });
    }
    setInterval(skipAds, 250);
    skipAds();
})();
"""


class AdBlocker:
    """Ad / tracker blocker backed by the optional `adblock` package."""

    _CACHE_VERSION = 2

    def __init__(self, filter_urls=None, cache_path=None):
        self._engine = None
        self._filter_urls = filter_urls or _DEFAULT_FILTER_LISTS
        self._cache_path = cache_path or os.path.join(
            os.path.expanduser("~"),
            ".cache",
            f"pybindcef_adblock_v{self._CACHE_VERSION}.bin",
        )

    def load(self):
        try:
            import adblock
        except ImportError:
            print(
                "[AdBlocker] 'adblock' package not found — run: pip install adblock\n"
                "            Ad blocking will be DISABLED."
            )
            return

        if os.path.exists(self._cache_path):
            try:
                with open(self._cache_path, "rb") as f:
                    data = f.read()
                engine = adblock.Engine(adblock.FilterSet())
                engine.deserialize(data)
                self._engine = engine
                print(f"[AdBlocker] Loaded cached filter set from {self._cache_path}")
                return
            except Exception as e:
                print(f"[AdBlocker] Cache load failed ({e}), rebuilding...")

        self._engine = self._build_engine(adblock)

    def should_block(self, url, source_url="", resource_type=6):
        if self._engine is None or resource_type not in _BLOCKABLE_TYPES:
            return False
        try:
            rtype = _CEF_TYPE_TO_ADBLOCK.get(resource_type, "other")
            return self._engine.check_network_urls(url, source_url, rtype).matched
        except Exception:
            return False

    def _build_engine(self, adblock):
        filter_set = adblock.FilterSet()
        for list_url in self._filter_urls:
            try:
                print(f"[AdBlocker] Fetching {list_url} ...")
                with urllib.request.urlopen(list_url, timeout=15) as resp:
                    rules = resp.read().decode("utf-8", errors="replace")
                filter_set.add_filter_list(rules)
                print(f"[AdBlocker] OK {list_url}")
            except Exception as e:
                print(f"[AdBlocker] FAILED {list_url}: {e}")

        engine = adblock.Engine(filter_set)
        try:
            os.makedirs(os.path.dirname(self._cache_path), exist_ok=True)
            with open(self._cache_path, "wb") as f:
                f.write(engine.serialize())
            print(f"[AdBlocker] Saved filter set to {self._cache_path}")
        except Exception as e:
            print(f"[AdBlocker] Could not save cache: {e}")
        return engine


# ---------------------------------------------------------------------------
# Windows DPI awareness & CEF initialization helpers
# ---------------------------------------------------------------------------
def set_process_dpi_aware():
    """Enable Per-Monitor v2 DPI awareness on Windows (call before creating windows)."""
    if sys.platform != "win32":
        return
    try:
        # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = (DPI_AWARENESS_CONTEXT)-4
        ctypes.windll.user32.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
        ctypes.windll.user32.SetProcessDpiAwarenessContext.restype = ctypes.c_bool
        if ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
            return
    except (AttributeError, OSError):
        pass
    try:
        # PROCESS_PER_MONITOR_DPI_AWARE = 2
        if ctypes.windll.shcore.SetProcessDpiAwareness(2) == 0:
            return
    except (AttributeError, OSError):
        pass
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except (AttributeError, OSError):
        pass


def init_cef(
    worker_exe=None,
    resources_dir=None,
    base_dir=None,
    cache_path="",
    disable_gpu=False,
):
    """Initialize CEF once before creating any CefWebView widgets."""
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

    pybindcef.initialize(worker_path, res_path, cache_path, disable_gpu)


# ---------------------------------------------------------------------------
# Minimal OpenGL helpers (no PyOpenGL dependency required)
# ---------------------------------------------------------------------------
def _load_gl_procs(gl_context):
    if os.name == "nt":
        lib = ctypes.WinDLL("opengl32")
    elif gl_context.isOpenGLES():
        lib = ctypes.CDLL("libGLESv2.so.2")
    else:
        lib = ctypes.CDLL("libGL.so.1")

    def resolve(name, restype, argtypes):
        fn = getattr(lib, name, None)
        if fn is None:
            addr = gl_context.getProcAddress(name.encode("ascii"))
            if addr is not None:
                ptr = int(addr)
                if ptr:
                    functype = (
                        ctypes.WINFUNCTYPE if os.name == "nt" else ctypes.CFUNCTYPE
                    )
                    fn = functype(restype, *argtypes)(ptr)
            return fn
        fn.restype = restype
        fn.argtypes = argtypes
        return fn

    return {
        "glClearColor": resolve(
            "glClearColor",
            None,
            [ctypes.c_float, ctypes.c_float, ctypes.c_float, ctypes.c_float],
        ),
        "glClear": resolve("glClear", None, [ctypes.c_uint]),
        "glActiveTexture": resolve("glActiveTexture", None, [ctypes.c_uint]),
        "glBindTexture": resolve(
            "glBindTexture", None, [ctypes.c_uint, ctypes.c_uint]
        ),
        "glDrawArrays": resolve(
            "glDrawArrays", None, [ctypes.c_uint, ctypes.c_int, ctypes.c_int]
        ),
        "glGetIntegerv": resolve(
            "glGetIntegerv", None, [ctypes.c_uint, ctypes.POINTER(ctypes.c_int)]
        ),
    }


def _build_shaders(gl_context):
    fmt = gl_context.format()
    if gl_context.isOpenGLES():
        vert = """
            attribute vec2 aPos;
            attribute vec2 aUV;
            uniform vec2 uScale;
            varying vec2 vUV;
            void main() {
                vUV = aUV;
                vec2 pos = vec2(
                    -1.0 + (aPos.x + 1.0) * uScale.x,
                    1.0 - (1.0 - aPos.y) * uScale.y
                );
                gl_Position = vec4(pos, 0.0, 1.0);
            }
        """
        frag = """
            precision mediump float;
            varying vec2 vUV;
            uniform sampler2D uTex;
            void main() {
                gl_FragColor = texture2D(uTex, vUV);
            }
        """
    elif (
        fmt.majorVersion() >= 3
        and fmt.profile() == QSurfaceFormat.OpenGLContextProfile.CoreProfile
    ):
        vert = """
            #version 330 core
            layout(location = 0) in vec2 aPos;
            layout(location = 1) in vec2 aUV;
            uniform vec2 uScale;
            out vec2 vUV;
            void main() {
                vUV = aUV;
                vec2 pos = vec2(
                    -1.0 + (aPos.x + 1.0) * uScale.x,
                    1.0 - (1.0 - aPos.y) * uScale.y
                );
                gl_Position = vec4(pos, 0.0, 1.0);
            }
        """
        frag = """
            #version 330 core
            in vec2 vUV;
            out vec4 FragColor;
            uniform sampler2D uTex;
            void main() {
                FragColor = texture(uTex, vUV);
            }
        """
    else:
        vert = """
            #version 120
            attribute vec2 aPos;
            attribute vec2 aUV;
            uniform vec2 uScale;
            varying vec2 vUV;
            void main() {
                vUV = aUV;
                vec2 pos = vec2(
                    -1.0 + (aPos.x + 1.0) * uScale.x,
                    1.0 - (1.0 - aPos.y) * uScale.y
                );
                gl_Position = vec4(pos, 0.0, 1.0);
            }
        """
        frag = """
            #version 120
            varying vec2 vUV;
            uniform sampler2D uTex;
            void main() {
                gl_FragColor = texture2D(uTex, vUV);
            }
        """
    return vert, frag


# ---------------------------------------------------------------------------
# CefWebView Widget
# ---------------------------------------------------------------------------
class CefWebView(QOpenGLWidget):
    """
    A PyQt6 widget backed by CEF off-screen rendering with persistent VRAM
    texture interop (and automatic CPU fallback), plus mouse, touch, wheel,
    and keyboard forwarding.
    """

    # Qt signals for all browser events
    load_started = pyqtSignal(int, str)
    load_ended = pyqtSignal(int, str)
    load_error = pyqtSignal(int, str, str)
    address_changed = pyqtSignal(str)
    title_changed = pyqtSignal(str)
    loading_state_changed = pyqtSignal(bool, bool, bool)
    favicon_url_changed = pyqtSignal(str)
    console_message = pyqtSignal(int, str, str, int)
    before_popup = pyqtSignal(str, str, int, bool)
    download_updated = pyqtSignal(str, int, int, bool, bool)
    find_result = pyqtSignal(int, int, bool)
    fullscreen_mode_changed = pyqtSignal(bool)

    def __init__(
        self,
        parent=None,
        start_url="https://google.com",
        fps=60,
        initial_zoom=1.0,
        shared_texture_enabled=None,
        manage_loop=True,
        on_load_start=None,
        on_load_end=None,
        on_load_error=None,
        on_address_change=None,
        on_title_change=None,
        on_loading_state_change=None,
        on_favicon_url_change=None,
        on_console_message=None,
        on_before_popup=None,
        on_before_download=None,
        on_download_updated=None,
        on_context_menu=None,
        on_js_alert=None,
        on_js_confirm=None,
        on_js_prompt=None,
        on_find_result=None,
        on_fullscreen_mode_change=None,
    ):
        super().__init__(parent)

        self._start_url = start_url
        self._fps = fps
        self._initial_zoom = initial_zoom
        if shared_texture_enabled is None:
            shared_texture_enabled = sys.platform.startswith(("win", "linux"))
        self._want_gpu = bool(shared_texture_enabled)
        self._using_gpu = False
        self._manage_loop = manage_loop

        # Optional callbacks (in addition to Qt signals; required for return values)
        self.on_load_start = on_load_start
        self.on_load_end = on_load_end
        self.on_load_error = on_load_error
        self.on_address_change = on_address_change
        self.on_title_change = on_title_change
        self.on_loading_state_change = on_loading_state_change
        self.on_favicon_url_change = on_favicon_url_change
        self.on_console_message = on_console_message
        self.on_before_popup = on_before_popup
        self.on_before_download = on_before_download
        self.on_download_updated = on_download_updated
        self.on_context_menu = on_context_menu
        self.on_js_alert = on_js_alert
        self.on_js_confirm = on_js_confirm
        self.on_js_prompt = on_js_prompt
        self.on_find_result = on_find_result
        self.on_fullscreen_mode_change = on_fullscreen_mode_change

        self.browser = None
        self._is_closing = False
        self._image = None
        self._last_browser_size = (0, 0)
        self._last_dpr = 1.0
        self._gpu_tex_size = (0, 0)
        self._viewport_buf = (ctypes.c_int * 4)()

        # OpenGL state
        self._gl = None
        self._shader = None
        self._vbo = None
        self._vao = None

        # Input state
        self._mouse_mods = 0
        self._click_counts = {0: 1, 1: 1, 2: 1}
        self._touch_points = {}  # point_id -> (x, y)
        self._touch_scrolling = False
        self._touch_left_down = False
        self._last_touch_pos = (0, 0)

        # Adblock state (can be enabled before initializeGL runs)
        self._adblocker = None
        self._yt_adskip = False
        self._pending_adblock = None

        # Enable hover tracking, keyboard focus, and native multi-touch events.
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_AcceptTouchEvents, True)

        self._timer = QTimer(self)
        self._timer.timeout.connect(self._pump_cef)

    # ------------------------------------------------------------------
    # OpenGL lifecycle
    # ------------------------------------------------------------------
    def initializeGL(self):
        ctx = self.context()
        self._using_gpu = self._want_gpu and pybindcef.is_gpu_interop_supported()

        if self._using_gpu:
            self._init_gl_resources(ctx)

        dpr = float(self.devicePixelRatioF()) or 1.0
        self._last_dpr = dpr

        self.browser = pybindcef.create_browser(
            url=self._start_url,
            on_cpu_paint=self._on_cpu_paint,
            on_gpu_paint=self._on_gpu_paint,
            shared_texture_enabled=self._using_gpu,
            fps=self._fps,
            device_scale_factor=dpr,
            on_load_start=self._dispatch_load_start,
            on_load_end=self._dispatch_load_end,
            on_load_error=self._dispatch_load_error,
            on_address_change=self._dispatch_address_change,
            on_title_change=self._dispatch_title_change,
            on_loading_state_change=self._dispatch_loading_state_change,
            on_favicon_url_change=self._dispatch_favicon_url_change,
            on_console_message=self._dispatch_console_message,
            on_before_popup=self._dispatch_before_popup,
            on_before_download=self._dispatch_before_download,
            on_download_updated=self._dispatch_download_updated,
            on_context_menu=self._dispatch_context_menu,
            on_js_alert=self._dispatch_js_alert,
            on_js_confirm=self._dispatch_js_confirm,
            on_js_prompt=self._dispatch_js_prompt,
            on_find_result=self._dispatch_find_result,
            on_fullscreen_mode_change=self._dispatch_fullscreen_mode_change,
        )

        self._sync_size()

        if self._pending_adblock is not None:
            blocker, load_async, yt_adskip = self._pending_adblock
            self._pending_adblock = None
            self.enable_adblock(blocker=blocker, load_async=load_async, yt_adskip=yt_adskip)

        if self._initial_zoom != 1.0:
            QTimer.singleShot(1500, lambda: self.set_zoom_level(self._initial_zoom))

        if self._manage_loop:
            self._timer.start(0)

    def _init_gl_resources(self, ctx):
        self._gl = _load_gl_procs(ctx)

        vert_src, frag_src = _build_shaders(ctx)
        self._shader = QOpenGLShaderProgram(self)
        if not self._shader.addShaderFromSourceCode(
            QOpenGLShader.ShaderTypeBit.Vertex, vert_src
        ):
            raise RuntimeError(f"Vertex shader error: {self._shader.log()}")
        if not self._shader.addShaderFromSourceCode(
            QOpenGLShader.ShaderTypeBit.Fragment, frag_src
        ):
            raise RuntimeError(f"Fragment shader error: {self._shader.log()}")
        if not self._shader.link():
            raise RuntimeError(f"Shader link error: {self._shader.log()}")

        # Fullscreen quad (x, y, u, v) with top-down UVs matching D3D11 / DMA-BUF.
        quad_data = struct.pack(
            "16f",
            -1.0, -1.0, 0.0, 1.0,
            1.0, -1.0, 1.0, 1.0,
            -1.0, 1.0, 0.0, 0.0,
            1.0, 1.0, 1.0, 0.0,
        )

        self._vao = QOpenGLVertexArrayObject(self)
        self._vao.create()
        self._vao.bind()

        self._vbo = QOpenGLBuffer(QOpenGLBuffer.Type.VertexBuffer)
        self._vbo.create()
        self._vbo.bind()
        self._vbo.allocate(quad_data, len(quad_data))

        self._shader.bind()
        pos_loc = self._shader.attributeLocation("aPos")
        uv_loc = self._shader.attributeLocation("aUV")
        stride = 4 * 4
        self._shader.enableAttributeArray(pos_loc)
        self._shader.setAttributeBuffer(pos_loc, GL_FLOAT, 0, 2, stride)
        self._shader.enableAttributeArray(uv_loc)
        self._shader.setAttributeBuffer(uv_loc, GL_FLOAT, 2 * 4, 2, stride)
        self._shader.setUniformValue("uTex", 0)
        self._shader.setUniformValue("uScale", QVector2D(1.0, 1.0))
        self._shader.release()

        self._vbo.release()
        self._vao.release()

    def _pump_cef(self):
        if self._is_closing:
            return
        if self._using_gpu and self.isValid():
            self.makeCurrent()
            try:
                pybindcef.do_work()
            finally:
                self.doneCurrent()
        else:
            pybindcef.do_work()

    def _on_gpu_paint(self, tex_id, width, height):
        if not self._is_closing:
            if width > 0 and height > 0:
                self._gpu_tex_size = (width, height)
            self.update()

    def _on_cpu_paint(self, buffer_view, width, height, dirty_rects):
        src = None
        painter = None
        try:
            if self._is_closing or width <= 0 or height <= 0:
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
                self._image.setDevicePixelRatio(1.0)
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

            self._image.setDevicePixelRatio(self._last_dpr)

            self.update()
        except Exception as e:
            print(f"Paint error: {e}")
        finally:
            if painter is not None and painter.isActive():
                painter.end()
            src = None
            if hasattr(buffer_view, "release"):
                buffer_view.release()

    def paintGL(self):
        if self._using_gpu:
            self._gl["glClearColor"](0.0, 0.0, 0.0, 1.0)
            self._gl["glClear"](GL_COLOR_BUFFER_BIT)

            if self.browser is not None and self.browser.lock_texture():
                tex_id = self.browser.get_gpu_texture_id()
                try:
                    if tex_id:
                        self._gl["glGetIntegerv"](GL_VIEWPORT, self._viewport_buf)
                        fbo_w = self._viewport_buf[2]
                        fbo_h = self._viewport_buf[3]
                        tex_w, tex_h = self._gpu_tex_size
                        if fbo_w > 0 and fbo_h > 0 and tex_w > 0 and tex_h > 0:
                            # Anchor top-left at exact 1:1 physical pixel scale so
                            # fractional DPR rounding (e.g. CEF ceil() vs Qt round())
                            # never stretches the texture and smears text/1px lines.
                            scale = QVector2D(tex_w / fbo_w, tex_h / fbo_h)
                        else:
                            scale = QVector2D(1.0, 1.0)
                        self._shader.bind()
                        self._shader.setUniformValue("uScale", scale)
                        self._vao.bind()
                        if self._gl["glActiveTexture"] is not None:
                            self._gl["glActiveTexture"](GL_TEXTURE0)
                        self._gl["glBindTexture"](GL_TEXTURE_2D, tex_id)
                        self._gl["glDrawArrays"](GL_TRIANGLE_STRIP, 0, 4)
                        self._gl["glBindTexture"](GL_TEXTURE_2D, 0)
                        self._vao.release()
                        self._shader.release()
                finally:
                    self.browser.unlock_texture()
            return

        painter = QPainter(self)
        if self._image is not None:
            painter.drawImage(0, 0, self._image)
        else:
            painter.drawText(
                self.rect(), Qt.AlignmentFlag.AlignCenter, "Loading..."
            )
        painter.end()

    # ------------------------------------------------------------------
    # Resize & focus
    # ------------------------------------------------------------------
    def _sync_size(self):
        if self._is_closing or self.browser is None:
            return
        dpr = float(self.devicePixelRatioF()) or 1.0
        if abs(dpr - self._last_dpr) >= 0.001:
            self._last_dpr = dpr
            self.browser.set_device_scale_factor(dpr)
        w, h = self.width(), self.height()
        if w > 0 and h > 0 and (w, h) != self._last_browser_size:
            self._last_browser_size = (w, h)
            self.browser.resize(w, h)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._sync_size()

    def focusInEvent(self, event):
        super().focusInEvent(event)
        if not self._is_closing and self.browser is not None:
            self.browser.set_focus(True)

    def focusOutEvent(self, event):
        super().focusOutEvent(event)
        if not self._is_closing and self.browser is not None:
            self.browser.set_focus(False)

    # ------------------------------------------------------------------
    # Modifier & key translation
    # ------------------------------------------------------------------
    def _qt_mods_to_cef(self, modifiers):
        flags = self._mouse_mods
        if modifiers & Qt.KeyboardModifier.ShiftModifier:
            flags |= CEF_SHIFT
        if modifiers & Qt.KeyboardModifier.ControlModifier:
            flags |= CEF_CTRL
        if modifiers & Qt.KeyboardModifier.AltModifier:
            flags |= CEF_ALT
        if modifiers & Qt.KeyboardModifier.MetaModifier:
            flags |= CEF_META
        if modifiers & Qt.KeyboardModifier.KeypadModifier:
            flags |= CEF_IS_KEY_PAD
        return flags

    def _qt_key_to_vk(self, key):
        if key in QT_TO_VK:
            return QT_TO_VK[key]
        if 0 <= key <= 0x7F:
            return key
        return key

    # ------------------------------------------------------------------
    # Qt event override for Tab interception & multi-touch handling
    # ------------------------------------------------------------------
    def event(self, ev):
        etype = ev.type()
        if etype in (
            QEvent.Type.TouchBegin,
            QEvent.Type.TouchUpdate,
            QEvent.Type.TouchEnd,
            QEvent.Type.TouchCancel,
        ):
            self._handle_touch(ev)
            ev.accept()
            return True

        if etype == QEvent.Type.DevicePixelRatioChange:
            self._sync_size()

        # Intercept Tab / Shift+Tab so Qt does not move focus away from the page.
        if etype == QEvent.Type.KeyPress and ev.key() in (
            Qt.Key.Key_Tab,
            Qt.Key.Key_Backtab,
        ):
            self.keyPressEvent(ev)
            return True

        return super().event(ev)

    # ------------------------------------------------------------------
    # Touch forwarding (single-finger tap/drag, two-finger scroll)
    # ------------------------------------------------------------------
    def _handle_touch(self, ev):
        if self._is_closing or self.browser is None:
            return

        etype = ev.type()
        if etype == QEvent.Type.TouchCancel:
            if self._touch_left_down:
                self._touch_left_down = False
                self._mouse_mods &= ~CEF_MB_LEFT
                lx, ly = self._last_touch_pos
                self.browser.send_mouse_event(
                    lx, ly, 1, True, 0, 1, self._mouse_mods
                )
            self._touch_points.clear()
            self._touch_scrolling = False
            return

        points = ev.points()
        total_dx = 0.0
        total_dy = 0.0
        cx = 0.0
        cy = 0.0
        moving_count = 0

        for pt in points:
            pid = pt.id()
            pos = pt.position()
            state = pt.state()
            if state == QEventPoint.State.Released:
                self._touch_points.pop(pid, None)
            else:
                prev = self._touch_points.get(pid)
                if prev is None:
                    last = pt.lastPosition()
                    prev = (last.x(), last.y())
                total_dx += pos.x() - prev[0]
                total_dy += pos.y() - prev[1]
                cx += pos.x()
                cy += pos.y()
                moving_count += 1
                self._touch_points[pid] = (pos.x(), pos.y())

        if moving_count >= 2:
            # Transitioning into a two-finger scroll: release any pending drag.
            if self._touch_left_down:
                self._touch_left_down = False
                self._mouse_mods &= ~CEF_MB_LEFT
                lx, ly = self._last_touch_pos
                self.browser.send_mouse_event(
                    lx, ly, 1, True, 0, 1, self._mouse_mods
                )
            self._touch_scrolling = True
            avg_x = int(cx / moving_count)
            avg_y = int(cy / moving_count)
            dx = int(round(total_dx / moving_count))
            dy = int(round(total_dy / moving_count))
            self._last_touch_pos = (avg_x, avg_y)
            if dx != 0 or dy != 0:
                self.browser.send_mouse_wheel(avg_x, avg_y, dx, dy)
            return

        if not self._touch_scrolling:
            for pt in points:
                pos = pt.position()
                x, y = int(pos.x()), int(pos.y())
                state = pt.state()
                self._last_touch_pos = (x, y)
                if state == QEventPoint.State.Pressed:
                    self.setFocus()
                    self.browser.set_focus(True)
                    self._touch_left_down = True
                    self._mouse_mods |= CEF_MB_LEFT
                    self.browser.send_mouse_event(
                        x, y, 1, False, 0, 1, self._mouse_mods
                    )
                elif state == QEventPoint.State.Updated and self._touch_left_down:
                    self.browser.send_mouse_event(
                        x, y, 0, False, 0, 1, self._mouse_mods
                    )
                elif state == QEventPoint.State.Released and self._touch_left_down:
                    self._touch_left_down = False
                    self._mouse_mods &= ~CEF_MB_LEFT
                    self.browser.send_mouse_event(
                        x, y, 1, True, 0, 1, self._mouse_mods
                    )

        if not self._touch_points:
            self._touch_scrolling = False
            if self._touch_left_down:
                self._touch_left_down = False
                self._mouse_mods &= ~CEF_MB_LEFT
                lx, ly = self._last_touch_pos
                self.browser.send_mouse_event(
                    lx, ly, 1, True, 0, 1, self._mouse_mods
                )

    # ------------------------------------------------------------------
    # Mouse & wheel forwarding
    # ------------------------------------------------------------------
    def _is_synthesized_mouse(self, event):
        # Qt6 removed QMouseEvent.source(); inspect the originating device instead.
        device = event.device()
        return device is not None and device.type() == QInputDevice.DeviceType.TouchScreen

    def mouseMoveEvent(self, event):
        if self._is_closing or self.browser is None or self._is_synthesized_mouse(event):
            return
        pos = event.position()
        self.browser.send_mouse_event(
            int(pos.x()),
            int(pos.y()),
            0,
            False,
            0,
            1,
            self._qt_mods_to_cef(event.modifiers()),
        )

    def mousePressEvent(self, event):
        if self._is_closing or self.browser is None or self._is_synthesized_mouse(event):
            return
        button = _BUTTON_TO_CEF.get(event.button())
        if button is None:
            return
        self.setFocus()
        self.browser.set_focus(True)
        self._click_counts[button] = 1
        self._mouse_mods |= _BUTTON_TO_MB_FLAG[button]
        pos = event.position()
        self.browser.send_mouse_event(
            int(pos.x()),
            int(pos.y()),
            1,
            False,
            button,
            1,
            self._qt_mods_to_cef(event.modifiers()),
        )

    def mouseDoubleClickEvent(self, event):
        if self._is_closing or self.browser is None or self._is_synthesized_mouse(event):
            return
        button = _BUTTON_TO_CEF.get(event.button())
        if button is None:
            return
        self.setFocus()
        self.browser.set_focus(True)
        self._click_counts[button] = 2
        self._mouse_mods |= _BUTTON_TO_MB_FLAG[button]
        pos = event.position()
        self.browser.send_mouse_event(
            int(pos.x()),
            int(pos.y()),
            1,
            False,
            button,
            2,
            self._qt_mods_to_cef(event.modifiers()),
        )

    def mouseReleaseEvent(self, event):
        if self._is_closing or self.browser is None or self._is_synthesized_mouse(event):
            return
        button = _BUTTON_TO_CEF.get(event.button())
        if button is None:
            return
        click_count = self._click_counts.get(button, 1)
        self._mouse_mods &= ~_BUTTON_TO_MB_FLAG[button]
        pos = event.position()
        self.browser.send_mouse_event(
            int(pos.x()),
            int(pos.y()),
            1,
            True,
            button,
            click_count,
            self._qt_mods_to_cef(event.modifiers()),
        )

    def wheelEvent(self, event):
        if self._is_closing or self.browser is None:
            return
        pos = event.position()
        pixel = event.pixelDelta()
        if not pixel.isNull():
            dx, dy = pixel.x(), pixel.y()
        else:
            angle = event.angleDelta()
            dx, dy = angle.x(), angle.y()
        if dx != 0 or dy != 0:
            self.browser.send_mouse_wheel(int(pos.x()), int(pos.y()), dx, dy)
        event.accept()

    # ------------------------------------------------------------------
    # Keyboard forwarding
    # ------------------------------------------------------------------
    def keyPressEvent(self, event):
        if self._is_closing or self.browser is None:
            return
        key = event.key()
        vk = self._qt_key_to_vk(key)
        mods = self._qt_mods_to_cef(event.modifiers())
        if key == Qt.Key.Key_Backtab:
            mods |= CEF_SHIFT
        native = 0 if sys.platform.startswith("linux") else vk

        self.browser.send_key_event(vk, native, mods, 0)

        if key in NEEDS_CHAR:
            self.browser.send_key_event(NEEDS_CHAR[key], native, mods, 2)
        elif not (mods & (CEF_CTRL | CEF_ALT)):
            for ch in event.text():
                code = ord(ch)
                if code >= 32 and code != 127:
                    self.browser.send_key_event(code, 0, mods, 2)
        event.accept()

    def keyReleaseEvent(self, event):
        if self._is_closing or self.browser is None:
            return
        key = event.key()
        vk = self._qt_key_to_vk(key)
        mods = self._qt_mods_to_cef(event.modifiers())
        if key == Qt.Key.Key_Backtab:
            mods |= CEF_SHIFT
        native = 0 if sys.platform.startswith("linux") else vk
        self.browser.send_key_event(vk, native, mods, 1)
        event.accept()

    # ------------------------------------------------------------------
    # Callback dispatchers (invoke optional callback + emit Qt signal)
    # ------------------------------------------------------------------
    def _dispatch_load_start(self, status, url):
        if self.on_load_start:
            self.on_load_start(status, url)
        self.load_started.emit(status, url)

    def _dispatch_load_end(self, status, url):
        if self._yt_adskip and self.browser and "youtube.com/watch" in url:
            self.browser.execute_js(_YT_ADSKIP_JS)
        if self.on_load_end:
            self.on_load_end(status, url)
        self.load_ended.emit(status, url)

    def _dispatch_load_error(self, code, text, url):
        if self.on_load_error:
            self.on_load_error(code, text, url)
        self.load_error.emit(code, text, url)

    def _dispatch_address_change(self, url):
        if self.on_address_change:
            self.on_address_change(url)
        self.address_changed.emit(url)

    def _dispatch_title_change(self, title):
        if self.on_title_change:
            self.on_title_change(title)
        self.title_changed.emit(title)

    def _dispatch_loading_state_change(self, loading, can_back, can_fwd):
        if self.on_loading_state_change:
            self.on_loading_state_change(loading, can_back, can_fwd)
        self.loading_state_changed.emit(loading, can_back, can_fwd)

    def _dispatch_favicon_url_change(self, url):
        if self.on_favicon_url_change:
            self.on_favicon_url_change(url)
        self.favicon_url_changed.emit(url)

    def _dispatch_console_message(self, level, message, source, line):
        self.console_message.emit(level, message, source, line)
        if self.on_console_message:
            return bool(self.on_console_message(level, message, source, line))
        return False

    def _dispatch_before_popup(self, url, frame, disposition, user_gesture):
        if self.on_before_popup:
            self.on_before_popup(url, frame, disposition, user_gesture)
        self.before_popup.emit(url, frame, disposition, user_gesture)

    def _dispatch_before_download(self, name, url, mime):
        if self.on_before_download:
            return self.on_before_download(name, url, mime)
        return ""

    def _dispatch_download_updated(self, path, total, received, complete, canceled):
        if self.on_download_updated:
            self.on_download_updated(path, total, received, complete, canceled)
        self.download_updated.emit(path, total, received, complete, canceled)

    def _dispatch_context_menu(
        self, x, y, link_url, selection_text, source_url, media_type
    ):
        if self.on_context_menu:
            return bool(
                self.on_context_menu(
                    x, y, link_url, selection_text, source_url, media_type
                )
            )
        return False

    def _dispatch_js_alert(self, msg):
        if self.on_js_alert:
            return bool(self.on_js_alert(msg))
        return False

    def _dispatch_js_confirm(self, msg):
        if self.on_js_confirm:
            return bool(self.on_js_confirm(msg))
        return False

    def _dispatch_js_prompt(self, msg, default_value):
        if self.on_js_prompt:
            return bool(self.on_js_prompt(msg, default_value))
        return False

    def _dispatch_find_result(self, identifier, count, final_update):
        if self.on_find_result:
            self.on_find_result(identifier, count, final_update)
        self.find_result.emit(identifier, count, final_update)

    def _dispatch_fullscreen_mode_change(self, fullscreen):
        if self.on_fullscreen_mode_change:
            self.on_fullscreen_mode_change(fullscreen)
        self.fullscreen_mode_changed.emit(fullscreen)

    # ------------------------------------------------------------------
    # Public browser API
    # ------------------------------------------------------------------
    def load(self, url):
        self._start_url = url
        if self.browser is not None:
            self.browser.load_url(url)

    def go_back(self):
        if self.browser is not None:
            self.browser.go_back()

    def go_forward(self):
        if self.browser is not None:
            self.browser.go_forward()

    def reload(self):
        if self.browser is not None:
            self.browser.reload()

    def stop(self):
        if self.browser is not None:
            self.browser.stop_load()

    def is_loading(self):
        return self.browser.is_loading() if self.browser is not None else False

    def can_go_back(self):
        return self.browser.can_go_back() if self.browser is not None else False

    def can_go_forward(self):
        return self.browser.can_go_forward() if self.browser is not None else False

    def get_url(self):
        return self.browser.get_url() if self.browser is not None else ""

    def set_zoom_level(self, level):
        if self.browser is not None:
            self.browser.set_zoom_level(level)

    def execute_js(self, code):
        if self.browser is not None:
            self.browser.execute_js(code)

    def find(self, text, forward=True, case_sensitive=False):
        if self.browser is not None:
            self.browser.find(0, text, forward, case_sensitive)

    def stop_find(self):
        if self.browser is not None:
            self.browser.stop_find()

    def open_dev_tools(self):
        if self.browser is not None:
            self.browser.open_dev_tools()

    def close_dev_tools(self):
        if self.browser is not None:
            self.browser.close_dev_tools()

    def enable_adblock(self, blocker=None, load_async=True, yt_adskip=True):
        if self.browser is None:
            self._pending_adblock = (blocker, load_async, yt_adskip)
            return

        if blocker is None:
            blocker = AdBlocker()

        self._adblocker = blocker
        self._yt_adskip = yt_adskip

        def _hook(url, resource_type):
            source = self.browser.get_url() if self.browser else ""
            return self._adblocker.should_block(url, source, resource_type)

        self.browser.on_before_resource_load = _hook

        if blocker._engine is None:
            if load_async:
                threading.Thread(target=blocker.load, daemon=True).start()
            else:
                blocker.load()

    def disable_adblock(self):
        self._pending_adblock = None
        if self.browser is not None:
            self.browser.on_before_resource_load = None
        self._adblocker = None
        self._yt_adskip = False

    def close_browser(self):
        if self._is_closing:
            return
        self._is_closing = True
        self._timer.stop()
        if self.browser is not None:
            if self._using_gpu and self.isValid():
                self.makeCurrent()
                try:
                    self.browser.release_gpu_texture()
                    if self._vbo is not None:
                        self._vbo.destroy()
                    if self._vao is not None:
                        self._vao.destroy()
                finally:
                    self.doneCurrent()
            self.browser.close()
            self.browser = None

    def closeEvent(self, event):
        self.close_browser()
        super().closeEvent(event)
