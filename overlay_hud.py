#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
键鼠悬浮 HUD + 平板遥控（终末地跟跑用）

两件事一起做：
  1) 在游戏上层显示一个半透明悬浮窗，实时把按下的键打出来 —— 这就是“键盘监控能不能收到”
     的可视化答案；窗口点击穿透，完全不挡操作，也不影响游戏。
  2) 可选：把指定热键通过 adb 发给平板（暂停/播放攻略视频）。

为什么悬浮窗能盖住游戏：用 WS_EX_TOPMOST + WS_EX_LAYERED + WS_EX_TOOLWINDOW，
并且每 2 秒重新置顶一次（防止游戏抢回 Z 序）。global speed 的小窗也是这个原理。
前提是游戏跑在【窗口化/无边框窗口】；独占全屏（Exclusive Fullscreen）任何程序都盖不上，
终末地默认是无边框窗口，所以可行。

用法（★ 必须由你在普通 PowerShell/终端里运行，不要通过 AI 的沙箱 ★）：

  python overlay_hud.py                    # 只显示悬浮窗，纯键盘监控
  python overlay_hud.py --console          # 不开窗，只在终端打印按键（最快排错）
  python overlay_hud.py --send --hotkey F8 --key playpause
                                           # F8 → 平板播放/暂停
  python overlay_hud.py --x 40 --y 40 --w 380 --h 300 --alpha 210
  python overlay_hud.py --interactive      # 允许鼠标拖动窗口（默认点击穿透）

排错顺序：
  1. --console 跑起来按键盘。终端出现按键 → 监控没问题，问题只在窗口显示。
  2. --console 按键盘也没反应 → 你的终端进程没权限/被安全软件拦，换管理员终端再试。
  3. 悬浮窗看不见但 --console 有输出 → 游戏是独占全屏，改成无边框窗口。

零第三方依赖，只要 Python 3.8+ 和（可选的）adb。
"""

from __future__ import annotations

import argparse
import collections
import ctypes
import ctypes.wintypes as wt
import glob
import os
import queue
import shutil
import subprocess
import sys
import threading
import time

if sys.platform != "win32":
    sys.exit("只支持 Windows。")

u32 = ctypes.WinDLL("user32", use_last_error=True)
g32 = ctypes.WinDLL("gdi32", use_last_error=True)
k32 = ctypes.WinDLL("kernel32", use_last_error=True)

CREATE_NO_WINDOW = 0x08000000

# ------------------------------------------------------------------ 常量
WS_POPUP = 0x80000000
WS_VISIBLE = 0x10000000
WS_EX_TOPMOST = 0x00000008
WS_EX_LAYERED = 0x00080000
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_TRANSPARENT = 0x00000020
WS_EX_NOACTIVATE = 0x08000000

LWA_ALPHA = 0x00000002
HWND_TOPMOST = -1
SWP_NOMOVE, SWP_NOSIZE, SWP_NOACTIVATE = 0x0002, 0x0001, 0x0010

WM_DESTROY = 0x0002
WM_CLOSE = 0x0010
WM_PAINT = 0x000F
WM_ERASEBKGND = 0x0014
WM_TIMER = 0x0113
WM_LBUTTONDOWN = 0x0201
WM_NCLBUTTONDOWN = 0x00A1
WM_KEYDOWN, WM_KEYUP = 0x0100, 0x0101
WM_SYSKEYDOWN, WM_SYSKEYUP = 0x0104, 0x0105
HTCAPTION = 2
DT_LEFT, DT_SINGLELINE, DT_END_ELLIPSIS = 0x0000, 0x0020, 0x00008000
TRANSPARENT = 1

WH_KEYBOARD_LL = 13
WH_MOUSE_LL = 14
LLKHF_INJECTED = 0x00000010
LLMHF_INJECTED = 0x00000001

# Raw Input
WM_INPUT = 0x00FF
RIDEV_INPUTSINK = 0x00000100
RID_INPUT = 0x10000003
RIM_TYPEKEYBOARD = 1
RI_KEY_BREAK = 0x01   # 置位表示抬起
RI_KEY_E0 = 0x02

# ------------------------------------------------------------------ 按键名
VK_NAMES = {
    0x08: "Backspace", 0x09: "Tab", 0x0D: "Enter", 0x10: "Shift", 0x11: "Ctrl",
    0x12: "Alt", 0x13: "Pause", 0x14: "CapsLock", 0x1B: "Esc", 0x20: "Space",
    0x21: "PgUp", 0x22: "PgDn", 0x23: "End", 0x24: "Home",
    0x25: "Left", 0x26: "Up", 0x27: "Right", 0x28: "Down",
    0x2C: "PrtSc", 0x2D: "Insert", 0x2E: "Delete",
    0x5B: "LWin", 0x5C: "RWin", 0x5D: "Menu",
    0x60: "Num0", 0x61: "Num1", 0x62: "Num2", 0x63: "Num3", 0x64: "Num4",
    0x65: "Num5", 0x66: "Num6", 0x67: "Num7", 0x68: "Num8", 0x69: "Num9",
    0x6A: "Num*", 0x6B: "Num+", 0x6D: "Num-", 0x6E: "Num.", 0x6F: "Num/",
    0x90: "NumLock", 0x91: "ScrollLock",
    0xA0: "LShift", 0xA1: "RShift", 0xA2: "LCtrl", 0xA3: "RCtrl",
    0xA4: "LAlt", 0xA5: "RAlt",
    0xBA: ";", 0xBB: "=", 0xBC: ",", 0xBD: "-", 0xBE: ".", 0xBF: "/",
    0xC0: "`", 0xDB: "[", 0xDC: "\\", 0xDD: "]", 0xDE: "'",
    0x05: "XButton1", 0x06: "XButton2",
}
for _i in range(0x70, 0x88):  # F1..F24
    VK_NAMES[_i] = f"F{_i - 0x6F}"
for _i in range(0x30, 0x3A):  # 0..9
    VK_NAMES[_i] = chr(_i)
for _i in range(0x41, 0x5B):  # A..Z
    VK_NAMES[_i] = chr(_i)


def vk_name(vk: int) -> str:
    return VK_NAMES.get(vk, f"VK_{vk:02X}")


def parse_vk(text: str) -> int:
    """把 'F8' / 'F1' / 'A' / '0x77' / '119' 解析成 vk code。"""
    t = text.strip()
    up = t.upper()
    for vk, name in VK_NAMES.items():
        if name.upper() == up:
            return vk
    if up.startswith("0X"):
        return int(up, 16)
    if up.isdigit():
        return int(up)
    if len(t) == 1:
        o = ord(t.upper())
        if 0x30 <= o <= 0x5A:
            return o
    raise SystemExit(f"无法识别的按键：{text}")

# ------------------------------------------------------------------ 结构
LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, wt.WPARAM, wt.LPARAM)


class WNDCLASSEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wt.UINT), ("style", wt.UINT), ("lpfnWndProc", WNDPROC),
        ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int),
        ("hInstance", wt.HINSTANCE), ("hIcon", wt.HICON), ("hCursor", wt.HANDLE),
        ("hbrBackground", wt.HBRUSH), ("lpszMenuName", wt.LPCWSTR),
        ("lpszClassName", wt.LPCWSTR), ("hIconSm", wt.HICON),
    ]


class KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [("vkCode", wt.DWORD), ("scanCode", wt.DWORD), ("flags", wt.DWORD),
                ("time", wt.DWORD), ("dwExtraInfo", ctypes.c_size_t)]


class MSLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [("pt", wt.POINT), ("mouseData", wt.DWORD), ("flags", wt.DWORD),
                ("time", wt.DWORD), ("dwExtraInfo", ctypes.c_size_t)]


class RAWINPUTDEVICE(ctypes.Structure):
    _fields_ = [("usUsagePage", wt.USHORT), ("usUsage", wt.USHORT),
                ("dwFlags", wt.DWORD), ("hwndTarget", wt.HWND)]


class RAWINPUTHEADER(ctypes.Structure):
    _fields_ = [("dwType", wt.DWORD), ("dwSize", wt.DWORD),
                ("hDevice", wt.HANDLE), ("wParam", wt.WPARAM)]


class RAWKEYBOARD(ctypes.Structure):
    _fields_ = [("MakeCode", wt.USHORT), ("Flags", wt.USHORT),
                ("Reserved", wt.USHORT), ("VKey", wt.USHORT),
                ("Message", wt.UINT), ("ExtraInformation", wt.ULONG)]


class RAWINPUT_KB(ctypes.Structure):
    _fields_ = [("header", RAWINPUTHEADER), ("keyboard", RAWKEYBOARD)]


class RAWINPUT_MOUSE(ctypes.Structure):
    _fields_ = [("header", RAWINPUTHEADER), ("mouse", MSLLHOOKSTRUCT)]

# 显式声明签名，避免 64 位句柄被截断
u32.CreateWindowExW.restype = wt.HWND
u32.CreateWindowExW.argtypes = [wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD,
                                ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                wt.HWND, wt.HMENU, wt.HINSTANCE, ctypes.c_void_p]
u32.DefWindowProcW.restype = LRESULT
u32.DefWindowProcW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
u32.SetLayeredWindowAttributes.argtypes = [wt.HWND, wt.DWORD, ctypes.c_ubyte, wt.DWORD]
u32.SetWindowPos.argtypes = [wt.HWND, wt.HWND, ctypes.c_int, ctypes.c_int,
                             ctypes.c_int, ctypes.c_int, wt.UINT]
u32.CallNextHookEx.argtypes = [wt.HANDLE, ctypes.c_int, wt.WPARAM, wt.LPARAM]
u32.CallNextHookEx.restype = LRESULT
u32.SetWindowsHookExW.restype = wt.HANDLE
u32.SetWindowsHookExW.argtypes = [ctypes.c_int, ctypes.c_void_p, wt.HINSTANCE, wt.DWORD]
u32.SetTimer.argtypes = [wt.HWND, ctypes.c_size_t, wt.UINT, ctypes.c_void_p]
u32.SetTimer.restype = ctypes.c_size_t
g32.CreateFontW.restype = wt.HFONT
g32.CreateFontW.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                            ctypes.c_int, wt.DWORD, wt.DWORD, wt.DWORD, wt.DWORD,
                            wt.DWORD, wt.DWORD, wt.DWORD, wt.DWORD, wt.LPCWSTR]
g32.CreateSolidBrush.restype = wt.HBRUSH
g32.CreateSolidBrush.argtypes = [wt.DWORD]
g32.CreateCompatibleDC.restype = wt.HDC
g32.CreateCompatibleDC.argtypes = [wt.HDC]
g32.CreateCompatibleBitmap.restype = wt.HBITMAP
g32.CreateCompatibleBitmap.argtypes = [wt.HDC, ctypes.c_int, ctypes.c_int]
g32.SelectObject.restype = wt.HGDIOBJ
g32.SelectObject.argtypes = [wt.HDC, wt.HGDIOBJ]
g32.TextOutW.argtypes = [wt.HDC, ctypes.c_int, ctypes.c_int, wt.LPCWSTR, ctypes.c_int]
g32.SetBkMode.argtypes = [wt.HDC, ctypes.c_int]
g32.SetTextColor.argtypes = [wt.HDC, wt.DWORD]
g32.BitBlt.argtypes = [wt.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                       wt.HDC, ctypes.c_int, ctypes.c_int, wt.DWORD]
u32.FillRect.argtypes = [wt.HDC, ctypes.POINTER(wt.RECT), wt.HBRUSH]
# 下面几个必须声明，否则 64 位句柄回传时会被当成超长 int 而抛 OverflowError
g32.DeleteObject.argtypes = [wt.HGDIOBJ]
g32.DeleteObject.restype = wt.BOOL
g32.DeleteDC.argtypes = [wt.HDC]
g32.DeleteDC.restype = wt.BOOL
u32.GetDC.argtypes = [wt.HWND]
u32.GetDC.restype = wt.HDC
u32.ReleaseDC.argtypes = [wt.HWND, wt.HDC]
u32.ReleaseDC.restype = ctypes.c_int
u32.InvalidateRect.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT), wt.BOOL]
u32.GetSystemMetrics.argtypes = [ctypes.c_int]
u32.GetSystemMetrics.restype = ctypes.c_int
u32.LoadCursorW.argtypes = [wt.HINSTANCE, wt.LPCWSTR]
u32.LoadCursorW.restype = wt.HANDLE
u32.RegisterClassExW.argtypes = [ctypes.c_void_p]
u32.RegisterClassExW.restype = wt.WORD
u32.CreateWindowExW.restype = wt.HWND
u32.ShowWindow.argtypes = [wt.HWND, ctypes.c_int]
u32.PostMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
u32.PostQuitMessage.argtypes = [ctypes.c_int]
u32.ReleaseCapture.restype = wt.BOOL
u32.SendMessageW.restype = LRESULT
u32.SendMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
u32.UnhookWindowsHookEx.argtypes = [wt.HANDLE]
u32.UnhookWindowsHookEx.restype = wt.BOOL
u32.DestroyWindow.argtypes = [wt.HWND]
k32.GetModuleHandleW.restype = wt.HMODULE
k32.GetModuleHandleW.argtypes = [wt.LPCWSTR]
u32.GetRawInputData.restype = wt.UINT
u32.GetRawInputData.argtypes = [wt.HANDLE, wt.UINT, ctypes.c_void_p,
                                ctypes.POINTER(wt.UINT), wt.UINT]
u32.RegisterRawInputDevices.restype = wt.BOOL
u32.RegisterRawInputDevices.argtypes = [ctypes.c_void_p, wt.UINT, wt.UINT]


def rgb(r: int, g: int, b: int) -> int:
    return r | (g << 8) | (b << 16)


# 配色
C_BG = rgb(24, 26, 32)
C_BG_HEAD = rgb(38, 42, 52)
C_DIM = rgb(110, 118, 132)
C_TEXT = rgb(222, 226, 234)
C_DOWN = rgb(120, 220, 150)
C_UP = rgb(120, 140, 170)
C_HOT = rgb(255, 205, 90)
C_WARN = rgb(255, 120, 120)


class HUD:
    CLASS_NAME = "SideButtonKeyHUD"

    def __init__(self, args):
        self.args = args
        self.hwnd = None
        self.events: collections.deque = collections.deque(maxlen=400)
        self.held: dict[int, float] = {}
        self.total = 0
        self._dirty = True
        self._t0 = time.perf_counter()
        self._deadline = (time.time() + args.duration) if args.duration else None
        self._last_topmost = 0.0
        self._wndproc = WNDPROC(self._on_msg)
        self._kbd_proc = HOOKPROC(self._kbd_cb)
        self._mouse_proc = HOOKPROC(self._mouse_cb)
        self._h_kbd = None
        self._h_mouse = None
        self._font = None
        self._font_small = None
        self._memdc = None
        self._membmp = None
        self._memsize = (0, 0)
        self._hotkey = parse_vk(args.hotkey) if args.send else None
        self._sender = None
        self.sent = 0
        self._raw_echo: dict[int, float] = {}
        self._ll_seen: dict[int, tuple[float, bool]] = {}
        self._raw_seen: dict[int, tuple[float, bool]] = {}
        self.raw_ok = None

    # ---------------------------------------------------------- 事件
    def _push(self, label: str, down: bool, hot: bool = False) -> None:
        self.events.append((time.perf_counter() - self._t0, label, down))
        self.total += 1
        self._dirty = True
        if self.args.console:
            mark = "DOWN" if down else "UP  "
            print(f"[{time.strftime('%H:%M:%S')}] {label:12s} {mark}", flush=True)

    def _maybe_send(self, vk: int) -> None:
        if self._hotkey is not None and vk == self._hotkey and self._sender is not None:
            self._sender.submit()
            self.sent += 1

    def _kbd_cb(self, n_code, w_param, l_param):
        if n_code == 0:
            try:
                ks = ctypes.cast(l_param, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
                if self.args.ignore_injected and (ks.flags & LLKHF_INJECTED):
                    pass
                else:
                    down = int(w_param) in (WM_KEYDOWN, WM_SYSKEYDOWN)
                    vk = int(ks.vkCode)
                    name = vk_name(vk)
                    self._ll_seen[vk] = (time.perf_counter(), down)
                    self._emit_key(vk, down)
            except Exception as e:
                print(f"[hook err] {e}", file=sys.stderr, flush=True)
        return u32.CallNextHookEx(None, n_code, wt.WPARAM(w_param), wt.LPARAM(l_param))

    def _mouse_cb(self, n_code, w_param, l_param):
        if n_code == 0:
            try:
                msg = int(w_param)
                if msg in (0x020B, 0x020C):  # XBUTTONDOWN / UP
                    ms = ctypes.cast(l_param, ctypes.POINTER(MSLLHOOKSTRUCT)).contents
                    which = (ms.mouseData >> 16) & 0xFFFF
                    name = {1: "XButton1", 2: "XButton2"}.get(which, f"XBtn{which}")
                    down = msg == 0x020B
                    vk = 0x05 if which == 1 else (0x06 if which == 2 else 0)
                    self._push(name, down, hot=(vk == self._hotkey))
                    if vk:
                        if down:
                            self.held[vk] = time.perf_counter()
                            self._maybe_send(vk)
                        else:
                            self.held.pop(vk, None)
                elif msg in (0x0201, 0x0202, 0x0204, 0x0205, 0x0207, 0x0208) \
                        and self.args.verbose_mouse:
                    name, down = {
                        0x0201: ("LMB", True), 0x0202: ("LMB", False),
                        0x0204: ("RMB", True), 0x0205: ("RMB", False),
                        0x0207: ("MMB", True), 0x0208: ("MMB", False),
                    }[msg]
                    self._push(name, down)
            except Exception as e:
                print(f"[mouse hook err] {e}", file=sys.stderr, flush=True)
        return u32.CallNextHookEx(None, n_code, wt.WPARAM(w_param), wt.LPARAM(l_param))

    def _emit_key(self, vk: int, down: bool, source: str = "ll") -> None:
        """统一的按键出口。同一物理按键会被低级钩子和 Raw Input 各报一遍，
        这里用 40ms 窗口去重，避免悬浮窗把一个键显示成两次。"""
        now = time.perf_counter()
        if source == "raw":
            # 若低级钩子刚刚也报过同一个键，说明钩子活着，丢弃 raw 这条
            prev = self._ll_seen.get(vk)
            if prev and (now - prev[0]) < 0.04 and prev[1] == down:
                return
        else:
            prev = self._raw_seen.get(vk)
            if prev and (now - prev[0]) < 0.04 and prev[1] == down:
                return
        if source == "raw":
            self._raw_seen[vk] = (now, down)

        self._push(vk_name(vk), down, hot=(vk == self._hotkey))
        if down:
            self.held[vk] = now
            self._maybe_send(vk)
        else:
            self.held.pop(vk, None)

    # ---------------------------------------------------------- 窗口
    def _handle_raw_input(self, l_param) -> None:
        """Raw Input 键盘兜底通道：低级钩子被反作弊过滤时，这条路仍能收到。"""
        try:
            size = wt.UINT(0)
            u32.GetRawInputData(wt.HANDLE(l_param), RID_INPUT, None,
                                ctypes.byref(size), ctypes.sizeof(RAWINPUTHEADER))
            if not size.value:
                return
            buf = ctypes.create_string_buffer(size.value)
            got = u32.GetRawInputData(wt.HANDLE(l_param), RID_INPUT, buf,
                                      ctypes.byref(size), ctypes.sizeof(RAWINPUTHEADER))
            if got != size.value:
                return
            raw = ctypes.cast(buf, ctypes.POINTER(RAWINPUT_KB)).contents
            if raw.header.dwType != RIM_TYPEKEYBOARD:
                return
            kb = raw.keyboard
            vk = int(kb.VKey)
            if vk in (0, 0xFF):  # 部分键盘发 255 表示“假键”，用扫描码兜底
                return
            down = not (int(kb.Flags) & RI_KEY_BREAK)
            self._emit_key(vk, down, source="raw")
        except Exception as e:
            print(f"[raw input err] {e}", file=sys.stderr, flush=True)

    def _on_msg(self, hwnd, msg, w_param, l_param):
        if msg == WM_INPUT:
            self._handle_raw_input(l_param)
            return 0
        if msg == WM_PAINT:
            self._paint(hwnd)
            return 0
        if msg == WM_ERASEBKGND:
            return 1
        if msg == WM_TIMER:
            self._tick()
            return 0
        if msg == WM_LBUTTONDOWN and not self.args.click_through:
            u32.ReleaseCapture()
            u32.SendMessageW(hwnd, WM_NCLBUTTONDOWN, HTCAPTION, 0)
            return 0
        if msg in (WM_CLOSE, WM_DESTROY):
            u32.PostQuitMessage(0)
            return 0
        return u32.DefWindowProcW(hwnd, wt.UINT(msg), wt.WPARAM(w_param), wt.LPARAM(l_param))

    def _tick(self) -> None:
        now = time.time()
        if self._deadline and now >= self._deadline:
            u32.PostMessageW(self.hwnd, WM_CLOSE, 0, 0)
            return
        # 每 2 秒抢回置顶，防止游戏把自己抬到上面
        if self.args.topmost and now - self._last_topmost > 2.0:
            self._last_topmost = now
            u32.SetWindowPos(self.hwnd, wt.HWND(HWND_TOPMOST), 0, 0, 0, 0,
                             SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE)
        if self._dirty:
            self._dirty = False
            u32.InvalidateRect(self.hwnd, None, False)

    def _ensure_resources(self, hwnd) -> None:
        if self._font is None:
            fs = self.args.font_size
            self._font = g32.CreateFontW(-fs, 0, 0, 0, 500, 0, 0, 0, 1, 0, 0, 5, 0, "Consolas")
            self._font_small = g32.CreateFontW(-int(fs * 0.85), 0, 0, 0, 400, 0, 0, 0, 1, 0, 0, 5,
                                               0, "Microsoft YaHei")
        w, h = self.args.w, self.args.h
        if self._memdc is None or self._memsize != (w, h):
            dc = u32.GetDC(hwnd)
            if self._memdc:
                g32.DeleteDC(self._memdc)
            if self._membmp:
                g32.DeleteObject(self._membmp)
            self._memdc = g32.CreateCompatibleDC(dc)
            self._membmp = g32.CreateCompatibleBitmap(dc, w, h)
            g32.SelectObject(self._memdc, self._membmp)
            u32.ReleaseDC(hwnd, dc)
            self._memsize = (w, h)

    def _paint(self, hwnd) -> None:
        self._ensure_resources(hwnd)
        a = self.args
        w, h = a.w, a.h
        dc = self._memdc
        g32.SetBkMode(dc, TRANSPARENT)

        # 背景
        bg = g32.CreateSolidBrush(C_BG)
        r = wt.RECT(0, 0, w, h)
        u32.FillRect(dc, ctypes.byref(r), bg)
        g32.DeleteObject(bg)

        pad = 12
        head_h = 30
        head_bg = g32.CreateSolidBrush(C_BG_HEAD)
        r2 = wt.RECT(0, 0, w, head_h)
        u32.FillRect(dc, ctypes.byref(r2), head_bg)
        g32.DeleteObject(head_bg)

        g32.SelectObject(dc, self._font_small)
        g32.SetTextColor(dc, C_TEXT)
        g32.TextOutW(dc, pad, 7, "KEY / MOUSE MONITOR", 19)
        g32.SetTextColor(dc, C_HOT if a.send else C_DIM)
        tail = f"  events={self.total}"
        if a.send:
            tail += f"  sent={self.sent}"
        g32.TextOutW(dc, w - 12 - (len(tail) * 7), 8, tail, len(tail))

        # 状态行
        y = head_h + 8
        g32.SelectObject(dc, self._font_small)
        if self.total == 0:
            g32.SetTextColor(dc, C_WARN)
            g32.TextOutW(dc, pad, y, "还没有收到任何按键 —— 按几下试试", 30)
        else:
            held_names = [vk_name(v) for v in sorted(self.held, key=lambda k: self.held[k])]
            s = ("按住: " + " + ".join(held_names)) if held_names else "按住: —"
            g32.SetTextColor(dc, C_DIM)
            g32.TextOutW(dc, pad, y, s[:60], len(s[:60]))
        y += 22

        # 分隔线
        line = g32.CreateSolidBrush(rgb(60, 66, 80))
        rl = wt.RECT(pad, y, w - pad, y + 1)
        u32.FillRect(dc, ctypes.byref(rl), line)
        g32.DeleteObject(line)
        y += 8

        # 事件列表（最新在上）
        g32.SelectObject(dc, self._font)
        line_h = a.font_size + 8
        max_lines = max(1, (h - y - 8) // line_h)
        recent = list(self.events)[-max_lines:][::-1]
        for dt, label, down in recent:
            is_hot = a.send and label == vk_name(self._hotkey)
            g32.SetTextColor(dc, C_HOT if is_hot else (C_DOWN if down else C_UP))
            txt = f"{label:<12s}"
            g32.TextOutW(dc, pad, y, txt, len(txt))
            g32.SetTextColor(dc, C_HOT if is_hot else C_DIM)
            arrow = "DOWN" if down else "up"
            g32.TextOutW(dc, pad + 108, y, arrow, len(arrow))
            g32.SetTextColor(dc, C_DIM)
            ts = f"{dt:7.2f}s"
            g32.TextOutW(dc, w - pad - len(ts) * a.font_size // 2 - 6, y, ts, len(ts))
            y += line_h
            if y + line_h > h:
                break

        # 输出
        hdc = u32.GetDC(hwnd)
        g32.BitBlt(hdc, 0, 0, w, h, dc, 0, 0, 0x00CC0020)  # SRCCOPY
        u32.ReleaseDC(hwnd, hdc)

    def create(self) -> None:
        """建窗口。console 模式下建一个不可见的消息窗口，只为接收 Raw Input。"""
        hinst = k32.GetModuleHandleW(None)
        wc = WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
        wc.lpfnWndProc = self._wndproc
        wc.hInstance = hinst
        wc.lpszClassName = self.CLASS_NAME
        wc.hCursor = u32.LoadCursorW(None, wt.LPCWSTR(32512))  # IDC_ARROW
        if not u32.RegisterClassExW(ctypes.byref(wc)):
            err = ctypes.get_last_error()
            if err != 1410:
                raise SystemExit(f"RegisterClassExW 失败 WinError={err}")

        if self.args.console:
            # 隐藏消息窗口：不可见、不置顶、不参与布局，仅用于收 WM_INPUT
            self.hwnd = u32.CreateWindowExW(
                WS_EX_TOOLWINDOW, self.CLASS_NAME, "KeyHUDHidden", WS_POPUP,
                0, 0, 1, 1, None, None, hinst, None)
            if not self.hwnd:
                raise SystemExit(f"隐藏消息窗口创建失败 WinError={ctypes.get_last_error()}")
        else:
            ex = WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_LAYERED | WS_EX_NOACTIVATE
            if self.args.click_through:
                ex |= WS_EX_TRANSPARENT
            sw = u32.GetSystemMetrics(0)
            x = self.args.x if self.args.x is not None else sw - self.args.w - 24
            y = self.args.y if self.args.y is not None else 24
            self.hwnd = u32.CreateWindowExW(ex, self.CLASS_NAME, "KeyHUD",
                                            WS_POPUP | WS_VISIBLE,
                                            x, y, self.args.w, self.args.h,
                                            None, None, hinst, None)
            if not self.hwnd:
                raise SystemExit(f"CreateWindowExW 失败 WinError={ctypes.get_last_error()}")

            u32.SetLayeredWindowAttributes(self.hwnd, 0, self.args.alpha, LWA_ALPHA)
            if self.args.topmost:
                u32.SetWindowPos(self.hwnd, wt.HWND(HWND_TOPMOST), 0, 0, 0, 0,
                                 SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE)
            u32.ShowWindow(self.hwnd, 5)  # SW_SHOW
            u32.SetTimer(self.hwnd, 1, 50, None)

        # Raw Input 键盘兜底通道。两种模式都要注册：console 模式下这条往往是唯一的活路。
        rid = RAWINPUTDEVICE(0x01, 0x06, RIDEV_INPUTSINK, self.hwnd)  # Generic Desktop / Keyboard
        self.raw_ok = bool(u32.RegisterRawInputDevices(ctypes.byref(rid), 1,
                                                       ctypes.sizeof(rid)))
        if not self.raw_ok:
            print(f"⚠ Raw Input 键盘注册失败 WinError={ctypes.get_last_error()}",
                  file=sys.stderr, flush=True)

    def install_hooks(self) -> None:
        # 必须先建消息队列，否则 LL 钩子装不上
        m = wt.MSG()
        u32.PeekMessageW(ctypes.byref(m), None, 0, 0, 0)

        self._h_kbd = u32.SetWindowsHookExW(WH_KEYBOARD_LL, self._kbd_proc, None, 0)
        if not self._h_kbd:
            raise SystemExit(f"键盘钩子安装失败 WinError={ctypes.get_last_error()}")
        self._h_mouse = u32.SetWindowsHookExW(WH_MOUSE_LL, self._mouse_proc, None, 0)
        if not self._h_mouse:
            print(f"⚠ 鼠标钩子安装失败 WinError={ctypes.get_last_error()}（键盘仍可用）",
                  file=sys.stderr, flush=True)

    def run(self) -> int:
        self.create()   # console 模式下建的是隐藏窗口，只为收 Raw Input
        self.install_hooks()

        print(f"已就绪。键盘钩子=OK  鼠标钩子={'OK' if self._h_mouse else 'FAIL'}"
              f"  Raw键盘={'OK' if self.raw_ok else 'FAIL'}")
        check_elevation_warning()
        if not self.args.console:
            print(f"悬浮窗 hwnd={self.hwnd}  位置=({self.args.x},{self.args.y}) "
                  f"尺寸={self.args.w}x{self.args.h}  透明度={self.args.alpha}")
        if self.args.send:
            print(f"热键 {vk_name(self._hotkey)} → 平板 keyevent {self.args.key}")
        print("按 Ctrl+C 或关闭窗口退出。\n", flush=True)

        # 统一用 PeekMessage 泵消息：console 模式下没有窗口，GetMessageW 会永久阻塞，
        # 导致 --duration 不生效、Ctrl+C 也醒不过来。有窗口时再挂个定时器刷新重绘。
        if self.hwnd:
            u32.SetTimer(self.hwnd, 2, 100, None)

        m = wt.MSG()
        try:
            while True:
                if self._deadline and time.time() >= self._deadline:
                    break
                if u32.PeekMessageW(ctypes.byref(m), None, 0, 0, 1):  # PM_REMOVE
                    if m.message == 0x0012:  # WM_QUIT
                        break
                    u32.TranslateMessage(ctypes.byref(m))
                    u32.DispatchMessageW(ctypes.byref(m))
                else:
                    time.sleep(0.004)
        except KeyboardInterrupt:
            pass
        finally:
            if self._h_kbd:
                u32.UnhookWindowsHookEx(self._h_kbd)
            if self._h_mouse:
                u32.UnhookWindowsHookEx(self._h_mouse)
            if self.hwnd:
                u32.DestroyWindow(self.hwnd)
            if self._sender:
                self._sender.stop()

        print(f"\n结束：共收到 {self.total} 个事件，发往平板 {self.sent} 次。")
        if self.total == 0:
            print("一个事件都没有 —— 说明这个进程完全收不到输入。")
            print("请换一个普通（非沙箱）的 PowerShell 窗口，必要时用管理员身份再运行一次。")
        return 0

    def attach_sender(self, sender) -> None:
        self._sender = sender


# ------------------------------------------------------------------ adb
def is_elevated() -> bool:
    """本进程是否以管理员运行。UIPI 下与游戏同级别才能收到它的按键。"""
    try:
        adv = ctypes.WinDLL("advapi32", use_last_error=True)
        adv.OpenProcessToken.argtypes = [wt.HANDLE, wt.DWORD, ctypes.POINTER(wt.HANDLE)]
        adv.OpenProcessToken.restype = wt.BOOL
        adv.GetTokenInformation.argtypes = [wt.HANDLE, ctypes.c_int, ctypes.c_void_p,
                                            wt.DWORD, ctypes.POINTER(wt.DWORD)]
        adv.GetTokenInformation.restype = wt.BOOL
        k32.GetCurrentProcess.restype = wt.HANDLE
        k32.GetCurrentProcess.argtypes = []
        tok = wt.HANDLE()
        if not adv.OpenProcessToken(k32.GetCurrentProcess(), 0x0008, ctypes.byref(tok)):
            return False
        try:
            val = wt.DWORD(0)
            size = wt.DWORD(4)
            if adv.GetTokenInformation(tok, 20, ctypes.byref(val), 4, ctypes.byref(size)):
                return bool(val.value)
            return False
        finally:
            k32.CloseHandle(tok)
    except Exception:
        return False


def check_elevation_warning() -> None:
    if is_elevated():
        print("权限：管理员 ✓（与游戏同级别，钩子能收到游戏内的按键）")
        return
    print("权限：普通用户 ⚠")
    print("  Windows 的 UIPI 规则：低权限进程的低级钩子收不到发往高权限窗口的按键。")
    print("  终末地（Unity + ACE）通常以管理员/受保护级别运行，这会直接导致"
          "「桌面能收到、游戏里收不到」。")
    print("  → 若游戏里按键盘没反应，请关掉它，右键 PowerShell「以管理员身份运行」再启动本程序。")


def find_adb(explicit):
    if explicit:
        if os.path.isfile(explicit):
            return explicit
        raise SystemExit(f"--adb 路径不存在：{explicit}")
    env = os.environ.get("ADB_PATH")
    if env and os.path.isfile(env):
        return env
    cands = []
    w = shutil.which("adb")
    if w:
        cands.append(w)
    for pat in (r"C:\Program Files\Netease\MuMu\nx_device\*\shell\adb.exe",
                r"C:\Program Files\Netease\MuMu\nx_main\adb.exe",
                os.path.expandvars(r"%LOCALAPPDATA%\Android\Sdk\platform-tools\adb.exe"),
                os.path.expandvars(r"%USERPROFILE%\Android\Sdk\platform-tools\adb.exe")):
        cands.extend(sorted(glob.glob(pat)))
    for c in cands:
        if os.path.isfile(c):
            return c
    raise SystemExit("找不到 adb.exe，请用 --adb 指定。")


KEY_NAMES = {"playpause": 85, "pause": 127, "play": 126, "mute": 164,
             "next": 87, "prev": 88, "space": 62, "enter": 66,
             "center": 23, "back": 4}


class AdbSender:
    def __init__(self, adb, serial, key):
        self.adb, self.serial, self.key = adb, serial, key
        self.q = queue.Queue()
        self.ok = 0
        self.fail = 0
        threading.Thread(target=self._loop, daemon=True).start()

    def submit(self):
        self.q.put(time.perf_counter())

    def stop(self):
        self.q.put(None)

    def send_sync(self):
        self._do(time.perf_counter())

    def _do(self, t0):
        try:
            p = subprocess.run([self.adb, "-s", self.serial, "shell", "input", "keyevent",
                                str(self.key)],
                               capture_output=True, text=True, timeout=4,
                               encoding="utf-8", errors="replace",
                               creationflags=CREATE_NO_WINDOW)
            if p.returncode == 0 and not (p.stderr or "").strip():
                self.ok += 1
                print(f"           ↳ adb ok {(time.perf_counter()-t0)*1000:.0f}ms", flush=True)
            else:
                self.fail += 1
                print(f"           ↳ adb 失败 {p.returncode} {(p.stderr or '')[:150]}", flush=True)
        except Exception as e:
            self.fail += 1
            print(f"           ↳ adb 异常 {e}", flush=True)

    def _loop(self):
        while True:
            it = self.q.get()
            if it is None:
                return
            self._do(it)


def pick_serial(adb, explicit):
    if explicit:
        return explicit
    out = subprocess.run([adb, "devices"], capture_output=True, text=True, timeout=15,
                         encoding="utf-8", errors="replace", creationflags=CREATE_NO_WINDOW)
    devs = [l.split()[0] for l in out.stdout.splitlines()[1:]
            if len(l.split()) >= 2 and l.split()[1] == "device"]
    if not devs:
        raise SystemExit("没有在线的 adb 设备。")
    if len(devs) > 1:
        raise SystemExit(f"多个设备，请用 --serial 指定：{devs}")
    return devs[0]


# ------------------------------------------------------------------ main
def main() -> int:
    ap = argparse.ArgumentParser(description="键鼠悬浮 HUD + 平板遥控")
    ap.add_argument("--console", action="store_true", help="不开窗，只在终端打印按键（最快排错）")
    ap.add_argument("--send", action="store_true", help="热键触发时给平板发 keyevent")
    ap.add_argument("--hotkey", default="F8", help="触发平板指令的键，默认 F8（也可 XButton1/XButton2）")
    ap.add_argument("--key", default="playpause", help="平板按键名或 keycode，默认 playpause")
    ap.add_argument("--x", type=int, default=None, help="窗口 X（默认右上角）")
    ap.add_argument("--y", type=int, default=None, help="窗口 Y（默认 24）")
    ap.add_argument("--w", type=int, default=360, help="窗口宽，默认 360")
    ap.add_argument("--h", type=int, default=300, help="窗口高，默认 300")
    ap.add_argument("--alpha", type=int, default=205, help="窗口不透明度 0-255，默认 205")
    ap.add_argument("--font-size", type=int, default=15, help="字号，默认 15")
    ap.add_argument("--interactive", dest="click_through", action="store_false",
                    help="允许鼠标拖动窗口（默认点击穿透）")
    ap.add_argument("--no-topmost", dest="topmost", action="store_false", help="不置顶")
    ap.add_argument("--verbose-mouse", action="store_true", help="左右中键也显示")
    ap.add_argument("--ignore-injected", action="store_true", help="忽略模拟输入")
    ap.add_argument("--duration", type=float, default=0, help="运行 N 秒后自动退出（0=一直）")
    ap.add_argument("--adb", default=None)
    ap.add_argument("--serial", default=None)
    ap.add_argument("--adb-test", action="store_true", help="启动时先发一次，验证 adb")
    args = ap.parse_args()

    hud = HUD(args)
    if args.send:
        adb = find_adb(args.adb)
        serial = pick_serial(adb, args.serial)
        key = str(KEY_NAMES.get(args.key.lower(), args.key))
        if not key.isdigit():
            raise SystemExit(f"不认识的 --key：{args.key}")
        sender = AdbSender(adb, serial, key)
        hud.attach_sender(sender)
        print(f"平板 {serial}  按键 {args.key}({key})")
        if args.adb_test:
            print("验证 adb 链路…")
            sender.send_sync()
            time.sleep(0.3)
            print("（平板应已响应一次）\n")

    return hud.run()


if __name__ == "__main__":
    sys.exit(main())
