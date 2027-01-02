import ctypes
import os
import struct
import sys

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtGui import QImage, QPainter, QSurfaceFormat
from PyQt6.QtOpenGL import (
    QOpenGLBuffer,
    QOpenGLShader,
    QOpenGLShaderProgram,
    QOpenGLVertexArrayObject,
)
from PyQt6.QtOpenGLWidgets import QOpenGLWidget
from PyQt6.QtWidgets import QApplication
import pybindcef

GL_COLOR_BUFFER_BIT = 0x4000
GL_TRIANGLE_STRIP = 0x0005
GL_TEXTURE_2D = 0x0DE1
GL_TEXTURE0 = 0x84C0
GL_FLOAT = 0x1406


def init_cef(
    worker_exe=None,
    resources_dir=None,
    base_dir=None,
    cache_path="",
    disable_gpu=False,
):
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


def _load_gl_procs(gl_context):
    """Load the minimal GL functions needed to draw pybindcef's persistent texture."""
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
    }


def _build_shaders(gl_context):
    fmt = gl_context.format()
    if gl_context.isOpenGLES():
        vert = """
            attribute vec2 aPos;
            attribute vec2 aUV;
            varying vec2 vUV;
            void main() {
                vUV = aUV;
                gl_Position = vec4(aPos, 0.0, 1.0);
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
            out vec2 vUV;
            void main() {
                vUV = aUV;
                gl_Position = vec4(aPos, 0.0, 1.0);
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
            varying vec2 vUV;
            void main() {
                vUV = aUV;
                gl_Position = vec4(aPos, 0.0, 1.0);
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


class PyQtCefTest(QOpenGLWidget):
    def __init__(
        self,
        start_url="https://testufo.com",
        shared_texture_enabled=True,
        fps=60,
    ):
        super().__init__()
        self.setWindowTitle("PyQt6 CEF Test")
        self.resize(800, 600)

        self._start_url = start_url
        self._want_gpu = shared_texture_enabled
        self._using_gpu = False
        self._fps = fps

        self.browser = None
        self._image = None

        self._gl = None
        self._shader = None
        self._vbo = None
        self._vao = None

        self.timer = QTimer(self)
        self.timer.timeout.connect(self._pump_cef)

    def initializeGL(self):
        ctx = self.context()
        self._using_gpu = self._want_gpu and pybindcef.is_gpu_interop_supported()

        if self._using_gpu:
            self._init_gl_resources(ctx)

        self.browser = pybindcef.create_browser(
            url=self._start_url,
            on_cpu_paint=self._on_cpu_paint,
            on_gpu_paint=self._on_gpu_paint,
            shared_texture_enabled=self._using_gpu,
            fps=self._fps,
            on_title_change=self.setWindowTitle,
        )
        self.browser.resize(self.width(), self.height())
        self.timer.start(0)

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

        # Fullscreen quad: (x, y, u, v) with top-down UV mapping to match
        # D3D11 / DMA-BUF row-0-at-top textures.
        quad_data = struct.pack(
            "16f",
            -1.0, -1.0, 0.0, 1.0,  # bottom-left
            1.0, -1.0, 1.0, 1.0,   # bottom-right
            -1.0, 1.0, 0.0, 0.0,   # top-left
            1.0, 1.0, 1.0, 0.0,    # top-right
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
        self._shader.release()

        self._vbo.release()
        self._vao.release()

    def _pump_cef(self):
        # Keep the widget's GL/EGL context current during do_work() so both
        # Windows WGL_NV_DX_interop2 and Linux DMA-BUF EGLImage copies run
        # synchronously inside OnAcceleratedPaint without deferral.
        if self._using_gpu and self.isValid():
            self.makeCurrent()
            try:
                pybindcef.do_work()
            finally:
                self.doneCurrent()
        else:
            pybindcef.do_work()

    def _on_gpu_paint(self, tex_id, width, height):
        # pybindcef already copied the frame in VRAM into its single persistent
        # GL texture ID; just schedule a repaint on Qt's frame loop.
        self.update()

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

    def paintGL(self):
        if self._using_gpu:
            self._gl["glClearColor"](0.0, 0.0, 0.0, 1.0)
            self._gl["glClear"](GL_COLOR_BUFFER_BIT)

            if self.browser is not None and self.browser.lock_texture():
                tex_id = self.browser.get_gpu_texture_id()
                try:
                    if tex_id:
                        self._shader.bind()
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

    def resizeEvent(self, event):
        super().resizeEvent(event)
        size = event.size()
        w, h = size.width(), size.height()
        if self.browser is not None and w > 0 and h > 0:
            self.browser.resize(w, h)

    def closeEvent(self, event):
        self.timer.stop()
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
        pybindcef.shutdown()
        event.accept()


if __name__ == "__main__":
    app = QApplication(sys.argv)
    init_cef()
    window = PyQtCefTest()
    window.show()
    sys.exit(app.exec())
