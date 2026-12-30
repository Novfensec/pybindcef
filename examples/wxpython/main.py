import os
import sys
import threading

import numpy as np
import wx
import pybindcef


# CEF modifier flag bitmask constants
CEF_SHIFT = 1 << 1
CEF_CTRL = 1 << 2
CEF_ALT = 1 << 3
CEF_META = 1 << 7

CEF_MB_LEFT = 1 << 4
CEF_MB_MIDDLE = 1 << 5
CEF_MB_RIGHT = 1 << 6

_BUTTON_TO_MB_FLAG = {0: CEF_MB_LEFT, 1: CEF_MB_MIDDLE, 2: CEF_MB_RIGHT}

# wx keycode -> Windows Virtual-Key code map
WX_TO_VK = {
    wx.WXK_BACK: 8,
    wx.WXK_TAB: 9,
    wx.WXK_RETURN: 13,
    wx.WXK_NUMPAD_ENTER: 13,
    wx.WXK_ESCAPE: 27,
    wx.WXK_SPACE: 32,
    wx.WXK_DELETE: 46,
    wx.WXK_UP: 38,
    wx.WXK_DOWN: 40,
    wx.WXK_RIGHT: 39,
    wx.WXK_LEFT: 37,
    wx.WXK_HOME: 36,
    wx.WXK_END: 35,
    wx.WXK_PAGEUP: 33,
    wx.WXK_PAGEDOWN: 34,
    wx.WXK_INSERT: 45,
    # Function keys
    wx.WXK_F1: 112,
    wx.WXK_F2: 113,
    wx.WXK_F3: 114,
    wx.WXK_F4: 115,
    wx.WXK_F5: 116,
    wx.WXK_F6: 117,
    wx.WXK_F7: 118,
    wx.WXK_F8: 119,
    wx.WXK_F9: 120,
    wx.WXK_F10: 121,
    wx.WXK_F11: 122,
    wx.WXK_F12: 123,
    # OEM symbols
    ord("'"): 222,
    ord(","): 188,
    ord("-"): 189,
    ord("."): 190,
    ord("/"): 191,
    ord(";"): 186,
    ord("="): 187,
    ord("["): 219,
    ord("\\"): 220,
    ord("]"): 221,
    ord("`"): 192,
}

NEEDS_CHAR = {
    wx.WXK_BACK: 8,
    wx.WXK_RETURN: 13,
    wx.WXK_NUMPAD_ENTER: 13,
    wx.WXK_TAB: 9,
    wx.WXK_ESCAPE: 27,
}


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


class CefBrowserPanel(wx.Panel):
    def __init__(self, parent, start_url="https://www.google.com", on_title_change=None):
        super().__init__(parent, style=wx.WANTS_CHARS | wx.FULL_REPAINT_ON_RESIZE)

        self.bitmap = None
        self._rgb_buf = None
        self._buf_lock = threading.Lock()
        self._is_closing = False
        self._mouse_mods = 0
        self._click_counts = {0: 1, 1: 1, 2: 1}
        self._cb_title_change = on_title_change
        self.browser = None

        self.SetBackgroundStyle(wx.BG_STYLE_PAINT)

        self.browser = pybindcef.create_browser(
            url=start_url,
            on_cpu_paint=self.on_cpu_paint,
            on_gpu_paint=lambda handle_id, width, height: None,
            shared_texture_enabled=False,
            fps=60,
            on_title_change=self._dispatch_title_change,
        )

        self.Bind(wx.EVT_PAINT, self.OnPaint)
        self.Bind(wx.EVT_SIZE, self.OnSize)
        self.Bind(wx.EVT_SET_FOCUS, self.OnGainFocus)
        self.Bind(wx.EVT_KILL_FOCUS, self.OnLoseFocus)

        self.Bind(wx.EVT_LEFT_DOWN, lambda e: self.on_mouse(e, 1, False, 0, 1))
        self.Bind(wx.EVT_LEFT_DCLICK, lambda e: self.on_mouse(e, 1, False, 0, 2))
        self.Bind(wx.EVT_LEFT_UP, lambda e: self.on_mouse(e, 1, True, 0))
        self.Bind(wx.EVT_MIDDLE_DOWN, lambda e: self.on_mouse(e, 1, False, 1, 1))
        self.Bind(wx.EVT_MIDDLE_UP, lambda e: self.on_mouse(e, 1, True, 1))
        self.Bind(wx.EVT_RIGHT_DOWN, lambda e: self.on_mouse(e, 1, False, 2, 1))
        self.Bind(wx.EVT_RIGHT_UP, lambda e: self.on_mouse(e, 1, True, 2))
        self.Bind(wx.EVT_MOTION, lambda e: self.on_mouse(e, 0, False, 0))
        self.Bind(wx.EVT_MOUSEWHEEL, self.on_wheel)
        self.Bind(wx.EVT_MOUSE_CAPTURE_LOST, self.on_capture_lost)

        self.Bind(wx.EVT_KEY_DOWN, self.on_key_down)
        self.Bind(wx.EVT_KEY_UP, self.on_key_up)
        self.Bind(wx.EVT_CHAR, self.on_char)

    def _dispatch_title_change(self, title):
        if not self._is_closing and self._cb_title_change:
            wx.CallAfter(self._cb_title_change, title)

    def _get_modifiers(self, event):
        flags = self._mouse_mods
        if event.ShiftDown():
            flags |= CEF_SHIFT
        if event.ControlDown():
            flags |= CEF_CTRL
        if event.AltDown():
            flags |= CEF_ALT
        if event.MetaDown():
            flags |= CEF_META
        return flags

    def _wx_key_to_vk(self, key):
        if key in WX_TO_VK:
            return WX_TO_VK[key]
        if 97 <= key <= 122:
            return key - 32
        return key

    def OnGainFocus(self, event):
        if not self._is_closing and self.browser is not None:
            self.browser.set_focus(True)
        event.Skip()

    def OnLoseFocus(self, event):
        if not self._is_closing and self.browser is not None:
            self.browser.set_focus(False)
        event.Skip()

    def on_cpu_paint(self, buffer_view, width, height, dirty_rects):
        try:
            if self._is_closing or width <= 0 or height <= 0:
                return

            arr = np.frombuffer(buffer_view, dtype=np.uint8).reshape(height, width, 4)

            with self._buf_lock:
                resized = (
                    self._rgb_buf is None
                    or self._rgb_buf.shape[0] != height
                    or self._rgb_buf.shape[1] != width
                )
                is_full = (
                    resized
                    or not dirty_rects
                    or (
                        len(dirty_rects) == 1
                        and tuple(dirty_rects[0]) == (0, 0, width, height)
                    )
                )

                if resized:
                    self._rgb_buf = np.empty((height, width, 3), dtype=np.uint8)

                if is_full:
                    np.copyto(self._rgb_buf, arr[:, :, 2::-1])
                else:
                    for rx, ry, rw, rh in dirty_rects:
                        rx = max(0, min(rx, width))
                        ry = max(0, min(ry, height))
                        rw = max(0, min(rw, width - rx))
                        rh = max(0, min(rh, height - ry))
                        if rw > 0 and rh > 0:
                            self._rgb_buf[ry : ry + rh, rx : rx + rw] = arr[
                                ry : ry + rh, rx : rx + rw, 2::-1
                            ]

            if wx.IsMainThread():
                self._update_bitmap(width, height)
            else:
                wx.CallAfter(self._update_bitmap, width, height)
        except Exception as e:
            print(f"Paint error: {e}")
        finally:
            if hasattr(buffer_view, "release"):
                buffer_view.release()

    def _update_bitmap(self, w, h):
        if self._is_closing or not self:
            return
        with self._buf_lock:
            if (
                self._rgb_buf is None
                or self._rgb_buf.shape[0] != h
                or self._rgb_buf.shape[1] != w
            ):
                return
            self.bitmap = wx.Bitmap.FromBuffer(w, h, self._rgb_buf)
        self.Refresh(False)

    def OnPaint(self, event):
        dc = wx.AutoBufferedPaintDC(self)
        if self.bitmap is not None:
            dc.DrawBitmap(self.bitmap, 0, 0)
        else:
            dc.SetBackground(wx.Brush(self.GetBackgroundColour()))
            dc.Clear()

    def sync_size(self):
        if self._is_closing or not self or self.browser is None:
            return
        w, h = self.GetClientSize()
        if w > 0 and h > 0:
            self.browser.resize(w, h)

    def OnSize(self, event):
        self.sync_size()
        event.Skip()

    def on_mouse(self, event, event_type, is_up, button, click_count=None):
        if self._is_closing or self.browser is None:
            return
        x, y = event.GetPosition()

        if event_type != 0:
            flag = _BUTTON_TO_MB_FLAG.get(button, 0)
            if is_up:
                count = self._click_counts.get(button, 1)
                self._mouse_mods &= ~flag
                if self._mouse_mods == 0 and self.HasCapture():
                    self.ReleaseMouse()
            else:
                count = click_count if click_count is not None else 1
                self._click_counts[button] = count
                self._mouse_mods |= flag
                self.SetFocus()
                self.browser.set_focus(True)
                if not self.HasCapture():
                    self.CaptureMouse()
        else:
            count = 1

        self.browser.send_mouse_event(
            x, y, event_type, is_up, button, count, self._get_modifiers(event)
        )

    def on_capture_lost(self, event):
        self._mouse_mods = 0

    def on_wheel(self, event):
        if self._is_closing or self.browser is None:
            return
        x, y = event.GetPosition()
        delta = event.GetWheelRotation()
        if event.GetWheelAxis() == wx.MOUSE_WHEEL_HORIZONTAL:
            dx, dy = delta, 0
        else:
            dx, dy = 0, delta
        self.browser.send_mouse_wheel(x, y, dx, dy)

    def on_key_down(self, event):
        if self._is_closing or self.browser is None:
            return
        key = event.GetKeyCode()

        if key == wx.WXK_F11:
            top = self.GetTopLevelParent()
            if hasattr(top, "ToggleFullscreen"):
                top.ToggleFullscreen()
            return

        vk = self._wx_key_to_vk(key)
        mods = self._get_modifiers(event)
        native = 0 if sys.platform.startswith("linux") else vk
        self.browser.send_key_event(vk, native, mods, 0)

        if key in NEEDS_CHAR:
            self.browser.send_key_event(NEEDS_CHAR[key], native, mods, 2)
            return

        if key == wx.WXK_DELETE:
            return

        event.Skip()

    def on_key_up(self, event):
        if self._is_closing or self.browser is None:
            return
        key = event.GetKeyCode()
        vk = self._wx_key_to_vk(key)
        mods = self._get_modifiers(event)
        native = 0 if sys.platform.startswith("linux") else vk
        self.browser.send_key_event(vk, native, mods, 1)
        event.Skip()

    def on_char(self, event):
        if self._is_closing or self.browser is None:
            return
        mods = self._get_modifiers(event)
        if mods & (CEF_CTRL | CEF_ALT):
            return
        code = event.GetUnicodeKey()
        if code != wx.WXK_NONE and code >= 32 and code != 127:
            self.browser.send_key_event(code, 0, mods, 2)

    def close(self):
        self._is_closing = True
        if self.HasCapture():
            self.ReleaseMouse()
        if self.browser is not None:
            self.browser.close()
            self.browser = None


class MainFrame(wx.Frame):
    def __init__(self):
        super().__init__(None, title="pybindcef OSR", size=(1024, 768))
        self.is_fullscreen = False
        self.browser_panel = CefBrowserPanel(
            self,
            start_url="https://www.google.com",
            on_title_change=self._on_title_change,
        )

        sizer = wx.BoxSizer(wx.VERTICAL)
        sizer.Add(self.browser_panel, proportion=1, flag=wx.EXPAND)
        self.SetSizer(sizer)

        self.timer = wx.Timer(self)
        self.Bind(wx.EVT_TIMER, lambda e: pybindcef.do_work(), self.timer)
        self.timer.Start(10)

        self.Bind(wx.EVT_CLOSE, self.on_close)

        self.Layout()
        wx.CallLater(100, self.browser_panel.sync_size)

    def _on_title_change(self, title):
        if self and not self.browser_panel._is_closing:
            self.SetTitle(title)

    def ToggleFullscreen(self):
        self.is_fullscreen = not self.is_fullscreen
        self.ShowFullScreen(self.is_fullscreen, wx.FULLSCREEN_ALL)

    def on_close(self, event):
        self.timer.Stop()
        self.browser_panel.close()
        pybindcef.shutdown()
        self.Destroy()


class App(wx.App):
    def OnInit(self):
        init_cef()
        MainFrame().Show()
        return True


if __name__ == "__main__":
    App(False).MainLoop()
