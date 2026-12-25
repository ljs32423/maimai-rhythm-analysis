"""把本次启动的 MajdataViewX 窗口交给 Windows DWM 合成，无需逐帧截图。

Unity 保留独立的顶层窗口。DWM 接收目标窗口客户区内的物理像素坐标，
调用方负责将 QML 布局坐标乘以当前窗口的 devicePixelRatio。
"""
from __future__ import annotations

import ctypes as ct
from ctypes import wintypes as wt
import os

from PySide6.QtGui import QImage

from .playfield import MaskWindow
from .viewer_clock import STAMP_HEIGHT, STAMP_TOP, STAMP_WIDTH


class _Properties(ct.Structure):
    # Windows SDK dwmapi.h 用 pshpack1.h 包裹该结构，opacity 后没有填充字节。
    _pack_ = 1
    _fields_ = [
        ("dwFlags", wt.DWORD),
        ("rcDestination", wt.RECT),
        ("rcSource", wt.RECT),
        ("opacity", wt.BYTE),
        ("fVisible", wt.BOOL),
        ("fSourceClientAreaOnly", wt.BOOL),
    ]


_user = _dwm = None
if os.name == "nt":
    _user = ct.WinDLL("user32", use_last_error=True)
    _dwm = ct.WinDLL("dwmapi")
    _EnumProc = ct.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
    _user.EnumWindows.argtypes = [_EnumProc, wt.LPARAM]
    _user.EnumWindows.restype = wt.BOOL
    _user.GetWindowThreadProcessId.argtypes = [wt.HWND, ct.POINTER(wt.DWORD)]
    _user.GetWindowThreadProcessId.restype = wt.DWORD
    _user.GetClientRect.argtypes = [wt.HWND, ct.POINTER(wt.RECT)]
    _user.GetDC.argtypes = [wt.HWND]
    _user.GetDC.restype = wt.HDC
    _user.ReleaseDC.argtypes = [wt.HWND, wt.HDC]
    _user.PrintWindow.argtypes = [wt.HWND, wt.HDC, wt.UINT]
    _gdi = ct.WinDLL("gdi32")
    _gdi.CreateCompatibleDC.argtypes = [wt.HDC]
    _gdi.CreateCompatibleDC.restype = wt.HDC
    _gdi.CreateCompatibleBitmap.argtypes = [wt.HDC, ct.c_int, ct.c_int]
    _gdi.CreateCompatibleBitmap.restype = wt.HBITMAP
    _gdi.SelectObject.argtypes = [wt.HDC, wt.HANDLE]
    _gdi.SelectObject.restype = wt.HANDLE
    _gdi.DeleteObject.argtypes = [wt.HANDLE]
    _gdi.DeleteDC.argtypes = [wt.HDC]
    _user.GetClassNameW.argtypes = [wt.HWND, wt.LPWSTR, ct.c_int]
    _user.GetClassNameW.restype = ct.c_int
    _user.GetSystemMetrics.argtypes = [ct.c_int]
    _user.GetSystemMetrics.restype = ct.c_int
    _user.GetWindowRect.argtypes = [wt.HWND, ct.POINTER(wt.RECT)]
    _user.GetWindowRect.restype = wt.BOOL
    _user.GetWindowLongW.argtypes = [wt.HWND, ct.c_int]
    _user.GetWindowLongW.restype = wt.LONG
    _user.SetWindowLongW.argtypes = [wt.HWND, ct.c_int, wt.LONG]
    _user.SetWindowLongW.restype = wt.LONG
    _user.IsWindowVisible.argtypes = [wt.HWND]
    _user.IsWindowVisible.restype = wt.BOOL
    _user.IsIconic.argtypes = [wt.HWND]
    _user.IsIconic.restype = wt.BOOL
    _user.ShowWindowAsync.argtypes = [wt.HWND, ct.c_int]
    _user.ShowWindowAsync.restype = wt.BOOL
    _user.SetWindowPos.argtypes = [wt.HWND, wt.HWND, ct.c_int, ct.c_int, ct.c_int, ct.c_int, wt.UINT]
    _user.SetWindowPos.restype = wt.BOOL
    if hasattr(_user, "SetThreadDpiAwarenessContext"):
        _user.SetThreadDpiAwarenessContext.argtypes = [wt.HANDLE]
        _user.SetThreadDpiAwarenessContext.restype = wt.HANDLE

    # HTHUMBNAIL 和 HWND 均是指针宽度。HRESULT 是有符号的 32 位值。
    _dwm.DwmRegisterThumbnail.argtypes = [wt.HWND, wt.HWND, ct.POINTER(wt.HANDLE)]
    _dwm.DwmRegisterThumbnail.restype = wt.LONG
    _dwm.DwmQueryThumbnailSourceSize.argtypes = [wt.HANDLE, ct.POINTER(wt.SIZE)]
    _dwm.DwmQueryThumbnailSourceSize.restype = wt.LONG
    _dwm.DwmUpdateThumbnailProperties.argtypes = [wt.HANDLE, ct.POINTER(_Properties)]
    _dwm.DwmUpdateThumbnailProperties.restype = wt.LONG
    _dwm.DwmUnregisterThumbnail.argtypes = [wt.HANDLE]
    _dwm.DwmUnregisterThumbnail.restype = wt.LONG


def _park(hwnd: int) -> bool:
    """只移动已确认归属的源窗口，不隐藏或最小化，以便 Unity 继续提交画面。"""
    GWL_EXSTYLE = -20
    WS_EX_TOOLWINDOW, WS_EX_APPWINDOW, WS_EX_NOACTIVATE = 0x80, 0x40000, 0x08000000
    SWP_NOSIZE, SWP_NOACTIVATE, SWP_FRAMECHANGED = 0x01, 0x10, 0x20
    SWP_SHOWWINDOW, SWP_ASYNCWINDOWPOS = 0x40, 0x4000
    SM_XVIRTUALSCREEN, SM_YVIRTUALSCREEN = 76, 77
    HWND_BOTTOM, SW_SHOWNOACTIVATE = 1, 4
    rect = wt.RECT()
    if not _user.GetWindowRect(hwnd, ct.byref(rect)):
        return False
    style = _user.GetWindowLongW(hwnd, GWL_EXSTYLE)
    hidden_style = (style | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE) & ~WS_EX_APPWINDOW
    flags = SWP_NOSIZE | SWP_NOACTIVATE | SWP_ASYNCWINDOWPOS | SWP_SHOWWINDOW
    if style != hidden_style:
        _user.SetWindowLongW(hwnd, GWL_EXSTYLE, hidden_style)
        flags |= SWP_FRAMECHANGED
    left = _user.GetSystemMetrics(SM_XVIRTUALSCREEN)
    if _user.IsIconic(hwnd):
        _user.ShowWindowAsync(hwnd, SW_SHOWNOACTIVATE)
    elif style == hidden_style and _user.IsWindowVisible(hwnd) and rect.right < left:
        return True
    # 左侧可能有副屏。把整个窗口放在虚拟桌面左界以外，并留出边框空间。
    x = left - max(1, rect.right - rect.left) - 128
    y = _user.GetSystemMetrics(SM_YVIRTUALSCREEN)
    return bool(_user.SetWindowPos(hwnd, HWND_BOTTOM, x, y, 0, 0, flags))


def locate_viewer(pid: int) -> int:
    """按 PID 和 Unity 顶层窗口类同时匹配。窗口未建立时可重试。"""
    if _user is None or pid <= 0:
        return 0
    found = 0

    @_EnumProc
    def match(hwnd, _):
        nonlocal found
        owner = wt.DWORD()
        _user.GetWindowThreadProcessId(hwnd, ct.byref(owner))
        if owner.value == pid:
            name = ct.create_unicode_buffer(128)
            _user.GetClassNameW(hwnd, name, len(name))
            if name.value == "UnityWndClass":
                found = hwnd
                return False
        return True

    _user.EnumWindows(match, 0)
    if not found:
        return 0
    # 只在本线程查询和摆放窗口时使用 PER_MONITOR_AWARE_V2，保持 Qt 原有 DPI 设置。
    set_dpi = getattr(_user, "SetThreadDpiAwarenessContext", None)
    previous = set_dpi(-4) if set_dpi else None
    try:
        return found if _park(found) else 0
    finally:
        if previous:
            set_dpi(previous)


def paused_timestamp(hwnd: int, pid: int) -> QImage:
    """只在后台读取本次启动的预览窗口。取不到时间时仍可用本地时钟。"""
    owner, rect = wt.DWORD(), wt.RECT()
    if not _user or not hwnd or not pid:
        return QImage()
    _user.GetWindowThreadProcessId(hwnd, ct.byref(owner))
    if (owner.value != pid or not _user.GetClientRect(hwnd, ct.byref(rect))
            or (rect.right, rect.bottom) != (1080, 1080)):
        return QImage()

    # Unity 在虚拟桌面外，普通 BitBlt 读不到画面。PrintWindow 从窗口原点绘制，
    # 限制目标位图宽度，只保留左下角时码所在的 27 行。
    source = _user.GetDC(hwnd)
    if not source:
        return QImage()
    dc = _gdi.CreateCompatibleDC(source)
    bitmap = _gdi.CreateCompatibleBitmap(source, STAMP_WIDTH, 1080)
    try:
        if not dc or not bitmap:
            return QImage()
        old = _gdi.SelectObject(dc, bitmap)
        if not old:
            return QImage()
        try:
            if not _user.PrintWindow(hwnd, dc, 0x03):  # PW_CLIENTONLY | PW_RENDERFULLCONTENT
                return QImage()
        finally:
            _gdi.SelectObject(dc, old)
        return QImage.fromHBITMAP(bitmap).copy(0, STAMP_TOP, STAMP_WIDTH, STAMP_HEIGHT)
    finally:
        if bitmap:
            _gdi.DeleteObject(bitmap)
        if dc:
            _gdi.DeleteDC(dc)
        _user.ReleaseDC(hwnd, source)


def _square(x: int, y: int, width: int, height: int) -> wt.RECT:
    side = min(width, height)
    left = x + (width - side) // 2
    top = y + (height - side) // 2
    return wt.RECT(left, top, left + side, top + side)


def _check(result: int, operation: str) -> None:
    if result < 0:
        raise OSError(f"{operation} 失败 (HRESULT 0x{result & 0xffffffff:08X})")


class Thumbnail:
    """先合成原始谱面，再用静态透明层裁圆。源窗仍保留暂停校时所需的角落。"""

    def __init__(self):
        self._handle = wt.HANDLE()
        self._mask = wt.HANDLE()
        self._window = None
        self._pair = self._layout = None

    def show(self, destination_hwnd: int, source_hwnd: int,
             x: int, y: int, width: int, height: int) -> None:
        if not destination_hwnd or not source_hwnd or min(width, height) <= 0:
            self.hide()
            return
        if _dwm is None:
            raise OSError("实时窗口合成需要 Windows DWM")
        pair = destination_hwnd, source_hwnd
        try:
            if pair != self._pair:
                self.hide()
                _check(_dwm.DwmRegisterThumbnail(*pair, ct.byref(self._handle)), "DwmRegisterThumbnail")
                self._window = MaskWindow()
                _check(_dwm.DwmRegisterThumbnail(destination_hwnd, int(self._window.winId()),
                                                ct.byref(self._mask)), "DwmRegisterThumbnail")
                self._pair = pair
            # Unity 在初始化后可能重新选择分辨率。只在实际源尺寸或布局变化时更新。
            size = wt.SIZE()
            _check(_dwm.DwmQueryThumbnailSourceSize(self._handle, ct.byref(size)),
                   "DwmQueryThumbnailSourceSize")
            if min(size.cx, size.cy) <= 0:
                raise OSError("MajdataViewX 尚无可用画面")
            layout = x, y, width, height, size.cx, size.cy
            if layout == self._layout:
                return
            # -popupwindow 无标题栏或边框，rcSource 直接取图像的中心正方形。
            # DWM_TNP_RECTDESTINATION | RECTSOURCE | OPACITY | VISIBLE
            target = _square(x, y, width, height)
            props = _Properties(0x0F, target,
                                _square(0, 0, size.cx, size.cy), 255, True, False)
            _check(_dwm.DwmUpdateThumbnailProperties(self._handle, ct.byref(props)),
                   "DwmUpdateThumbnailProperties")
            # 蒙版本身就是正方形，省略 RECTSOURCE，始终缩放完整的透明表面。
            corners = _Properties(0x0D, target, wt.RECT(), 255, True, False)
            _check(_dwm.DwmUpdateThumbnailProperties(self._mask, ct.byref(corners)),
                   "DwmUpdateThumbnailProperties")
            self._layout = layout
        except OSError:
            self.hide()
            raise

    def hide(self) -> None:
        if self._handle.value:
            # 关闭时源窗口可能已消失，失效的关系不需要重试。
            _dwm.DwmUnregisterThumbnail(self._handle)
        if self._mask.value:
            _dwm.DwmUnregisterThumbnail(self._mask)
        if self._window is not None:
            self._window.close()
            self._window = None
        self._handle = wt.HANDLE()
        self._mask = wt.HANDLE()
        self._pair = self._layout = None
