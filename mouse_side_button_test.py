#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
鼠标侧键 → adb → 平板（终末地跟跑用的“暂停”快捷键）

背景：电脑上玩终末地跟跑，平板放攻略视频。手离开键鼠去点平板很麻烦，
      所以把鼠标侧键（前进/后退，即 XBUTTON1/XBUTTON2）当暂停键。

★★ 三条监听通道，遇到问题按顺序换 ★★

  ll    WH_MOUSE_LL 低级鼠标钩子（默认）。能拿到按下/抬起，最省资源。
        缺点：反作弊（如 ACE）可能过滤掉发给本进程的钩子消息 → 一条都收不到。

  poll  GetAsyncKeyState 轮询（推荐先试这个）。完全不装钩子，直接问系统
        “这个键现在按着吗”。反作弊拦不住它，代价是 8ms 轮询的极小开销。
        这是本程序为“游戏里钩子失灵”准备的兜底通道。

  raw   Raw Input + RIDEV_INPUTSINK。注册成接收端，游戏独占鼠标也能收到。

先跑自检，它会告诉你当前环境到底能不能收到输入：
    python mouse_side_button_test.py --diagnose
自检会打印：钩子是否装上、光标是否被游戏锁死、有没有真实输入进来。
然后按下鼠标侧键，看屏幕有没有反应 —— 这一步只能用你的手来验证。

用法：
  python mouse_side_button_test.py --diagnose              # 环境自检
  python mouse_side_button_test.py --list-devices          # 看平板连上没有
  python mouse_side_button_test.py                         # 只听，不发 adb
  python mouse_side_button_test.py --send                  # 听 + 发 playpause
  python mouse_side_button_test.py --send --adb-test       # 顺便验证 adb 链路
  python mouse_side_button_test.py --backend poll --send   # 游戏里钩子失灵时用这个
  python mouse_side_button_test.py --send --key space      # 换按键
  python mouse_side_button_test.py --verbose               # 左右中键也打印

零第三方依赖：只要 Python 3.8+ 和 adb。
"""

from __future__ import annotations

import argparse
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

IS_WIN = sys.platform == "win32"
if not IS_WIN:
    sys.exit("本程序只支持 Windows（用到 WH_MOUSE_LL / Raw Input / GetAsyncKeyState）。")

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

CREATE_NO_WINDOW = 0x08000000

# ---------------------------------------------------------------- 常量

WM_MOUSEMOVE = 0x0200
WM_LBUTTONDOWN, WM_LBUTTONUP = 0x0201, 0x0202
WM_RBUTTONDOWN, WM_RBUTTONUP = 0x0204, 0x0205
WM_MBUTTONDOWN, WM_MBUTTONUP = 0x0207, 0x0208
WM_XBUTTONDOWN, WM_XBUTTONUP = 0x020B, 0x020C

WH_MOUSE_LL = 14
LLMHF_INJECTED = 0x00000001

XBUTTON1, XBUTTON2 = 1, 2

WM_INPUT = 0x00FF
WM_DESTROY = 0x0002
WM_CLOSE = 0x0010
RIDEV_INPUTSINK = 0x00000100
RID_INPUT = 0x10000003
RIM_TYPEMOUSE = 0

RI_MOUSE_BUTTON_4_DOWN = 0x0040
RI_MOUSE_BUTTON_5_DOWN = 0x0080
RI_MOUSE_BUTTON_4_UP = 0x0100
RI_MOUSE_BUTTON_5_UP = 0x0200

VK_XBUTTON1 = 0x05
VK_XBUTTON2 = 0x06

# 平板端 keyevent 名 → keycode
KEY_NAMES = {
    "playpause": 85,   # KEYCODE_MEDIA_PLAY_PAUSE，B 站/播放器/系统媒体都认
    "pause": 127,      # KEYCODE_MEDIA_PAUSE
    "play": 126,       # KEYCODE_MEDIA_PLAY
    "mute": 164,
    "next": 87,
    "prev": 88,
    "space": 62,       # 网页播放器常用
    "enter": 66,
    "center": 23,      # dpad center
    "back": 4,
}


# ---------------------------------------------------------------- 工具

def find_adb(explicit: str | None) -> str:
    if explicit:
        if os.path.isfile(explicit):
            return explicit
        sys.exit(f"--adb 指定的路径不存在：{explicit}")

    env = os.environ.get("ADB_PATH")
    if env and os.path.isfile(env):
        return env

    cands: list[str] = []
    which = shutil.which("adb")
    if which:
        cands.append(which)
    for pat in (
        r"C:\Program Files\Netease\MuMu\nx_device\*\shell\adb.exe",
        r"C:\Program Files\Netease\MuMu\nx_main\adb.exe",
        os.path.expandvars(r"%LOCALAPPDATA%\Android\Sdk\platform-tools\adb.exe"),
        os.path.expandvars(r"%USERPROFILE%\Android\Sdk\platform-tools\adb.exe"),
    ):
        cands.extend(sorted(glob.glob(pat)))
    for c in cands:
        if os.path.isfile(c):
            return c
    sys.exit("找不到 adb.exe。请用 --adb 指定，或把 platform-tools 加进 PATH。")


def adb_devices(adb: str) -> list[tuple[str, str]]:
    try:
        out = subprocess.run(
            [adb, "devices"], capture_output=True, text=True, timeout=15,
            encoding="utf-8", errors="replace",
            creationflags=CREATE_NO_WINDOW,
        )
    except (OSError, subprocess.TimeoutExpired) as e:
        sys.exit(f"无法执行 adb（{adb}）：{e}")
    result = []
    for line in out.stdout.splitlines()[1:]:
        line = line.strip()
        if not line or line.startswith("*"):
            continue
        parts = line.split()
        if len(parts) >= 2 and parts[1] == "device":
            result.append((parts[0], line))
    return result


def pick_serial(adb: str, explicit: str | None) -> str:
    if explicit:
        return explicit
    devs = adb_devices(adb)
    if not devs:
        sys.exit("没有处于 device 状态的 adb 设备。检查 USB 调试授权 / 数据线。")
    if len(devs) == 1:
        return devs[0][0]
    print("检测到多个设备，请用 --serial 指定：")
    for s, line in devs:
        print(f"  {s}   {line}")
    sys.exit(1)


def now_stamp() -> str:
    return time.strftime("%H:%M:%S") + f".{int(time.time() * 1000) % 1000:03d}"


def foreground_info() -> str:
    fg = user32.GetForegroundWindow()
    if not fg:
        return "(无前台窗口)"
    buf = ctypes.create_unicode_buffer(256)
    user32.GetWindowTextW(fg, buf, 256)
    cls = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(fg, cls, 256)
    pid = wt.DWORD(0)
    user32.GetWindowThreadProcessId(fg, ctypes.byref(pid))
    title = buf.value or "(无标题)"
    return f"{title!r}  class={cls.value}  pid={pid.value}"


def cursor_state() -> tuple[tuple[int, int], bool]:
    class CURSORINFO(ctypes.Structure):
        _fields_ = [("cbSize", wt.DWORD), ("flags", wt.DWORD),
                    ("hCursor", wt.HANDLE), ("ptScreenPos", wt.POINT)]
    ci = CURSORINFO()
    ci.cbSize = ctypes.sizeof(CURSORINFO)
    user32.GetCursorInfo(ctypes.byref(ci))
    return (ci.ptScreenPos.x, ci.ptScreenPos.y), bool(ci.flags & 0x01)


def last_input_tick() -> int:
    class LASTINPUTINFO(ctypes.Structure):
        _fields_ = [("cbSize", wt.UINT), ("dwTime", wt.DWORD)]
    li = LASTINPUTINFO()
    li.cbSize = ctypes.sizeof(LASTINPUTINFO)
    user32.GetLastInputInfo(ctypes.byref(li))
    return li.dwTime


# ---------------------------------------------------------------- 事件归一

def make_emit(on: str, debounce_ms: int, button_filter: str):
    """返回 (emit, state)。emit 在三条通道里通用。"""
    lock = threading.Lock()
    state = {
        "last" : (None, None),   # (perf_counter, key_id)
        "counts": {},
        "t0": time.perf_counter(),
        "last_real_input": last_input_tick(),
    }

    def emit(name: str, down: bool, injected: bool = False) -> bool:
        """返回 True 表示这次应当触发动作（供调用方决定发不发 adb）。"""
        t = time.perf_counter()
        if on == "release" and down:
            return False
        if on == "press" and not down:
            return False

        with lock:
            flag = "down" if down else "up"
            key_id = f"{name}.{flag}"
            last_t, last_id = state["last"]
            if last_t is not None and last_id == key_id and (t - last_t) * 1000 < debounce_ms:
                return False
            state["last"] = (t, key_id)
            if down:
                state["counts"][name] = state["counts"].get(name, 0) + 1
            n = state["counts"].get(name, 0)

        mark = " [注入]" if injected else ""
        print(f"[{now_stamp()}] {name:9s} {'DOWN' if down else 'UP  '}  #{n}{mark}", flush=True)
        return down and (button_filter == "both" or button_filter == name)

    return emit, state


# ---------------------------------------------------------------- LL 钩子

class MSLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("pt", wt.POINT),
        ("mouseData", wt.DWORD),
        ("flags", wt.DWORD),
        ("time", wt.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


HOOKPROC = ctypes.WINFUNCTYPE(
    ctypes.c_ssize_t, ctypes.c_int, wt.WPARAM, wt.LPARAM
)


class LLMouseWatcher:
    """WH_MOUSE_LL。注意：钩子必须装在“自己泵消息”的那个线程里。"""

    def __init__(self, emit, verbose: bool = False, ignore_injected: bool = False):
        self._emit = emit
        self._verbose = verbose
        self._ignore_injected = ignore_injected
        self._hook = None
        self._proc = HOOKPROC(self._callback)
        self._ready = threading.Event()
        self.installed_ok = None

    def _callback(self, n_code, w_param, l_param):
        if n_code == 0:  # HC_ACTION
            try:
                ms = ctypes.cast(l_param, ctypes.POINTER(MSLLHOOKSTRUCT)).contents
                self._handle(int(w_param), ms)
            except Exception as e:
                print(f"[hook error] {e}", file=sys.stderr, flush=True)
        return user32.CallNextHookEx(None, n_code, wt.WPARAM(w_param), wt.LPARAM(l_param))

    def _handle(self, msg: int, ms: MSLLHOOKSTRUCT) -> None:
        injected = bool(ms.flags & LLMHF_INJECTED)
        if self._ignore_injected and injected:
            return
        if msg in (WM_XBUTTONDOWN, WM_XBUTTONUP):
            which = (ms.mouseData >> 16) & 0xFFFF
            name = {XBUTTON1: "XBUTTON1", XBUTTON2: "XBUTTON2"}.get(which, f"XBUTTON?{which}")
            self._emit(name, msg == WM_XBUTTONDOWN, injected)
        elif self._verbose:
            names = {
                WM_LBUTTONDOWN: ("LMB", True), WM_LBUTTONUP: ("LMB", False),
                WM_RBUTTONDOWN: ("RMB", True), WM_RBUTTONUP: ("RMB", False),
                WM_MBUTTONDOWN: ("MMB", True), WM_MBUTTONUP: ("MMB", False),
            }
            if msg in names:
                n, down = names[msg]
                self._emit(n, down, injected)

    def install(self) -> None:
        self._hook = user32.SetWindowsHookExW(WH_MOUSE_LL, self._proc, None, 0)
        if not self._hook:
            self.installed_ok = False
            self._ready.set()
            sys.exit(f"SetWindowsHookEx 失败：WinError {ctypes.get_last_error()}")
        self.installed_ok = True
        self._ready.set()

    def run(self, stop: threading.Event) -> None:
        self.install()
        msg = wt.MSG()
        while not stop.is_set():
            if user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
            else:
                stop.wait(0.004)
        if self._hook:
            user32.UnhookWindowsHookEx(self._hook)
            self._hook = None


# ---------------------------------------------------------------- Raw Input

class RAWINPUTDEVICE(ctypes.Structure):
    _fields_ = [
        ("usUsagePage", wt.USHORT),
        ("usUsage", wt.USHORT),
        ("dwFlags", wt.DWORD),
        ("hwndTarget", wt.HWND),
    ]


class RAWINPUTHEADER(ctypes.Structure):
    _fields_ = [
        ("dwType", wt.DWORD),
        ("dwSize", wt.DWORD),
        ("hDevice", wt.HANDLE),
        ("wParam", wt.WPARAM),
    ]


class RAWMOUSE(ctypes.Structure):
    _fields_ = [
        ("usFlags", wt.USHORT),
        ("usButtonFlags", wt.USHORT),
        ("usButtonData", wt.USHORT),
        ("ulRawButtons", wt.ULONG),
        ("lLastX", wt.LONG),
        ("lLastY", wt.LONG),
        ("ulExtraInformation", wt.ULONG),
    ]


class RAWINPUT_MOUSE(ctypes.Structure):
    _fields_ = [("header", RAWINPUTHEADER), ("mouse", RAWMOUSE)]


WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)


class RawMouseWatcher:
    """Raw Input + RIDEV_INPUTSINK：游戏独占鼠标时仍能收到物理按键。"""

    CLASS_NAME = "SideButtonRawSink"

    def __init__(self, emit):
        self._emit = emit
        self._wndproc = WNDPROC(self._on_msg)
        self._hwnd = None
        self._ready = threading.Event()
        self.installed_ok = None
        self._wc = None

    def _on_msg(self, hwnd, msg, w_param, l_param):
        if msg == WM_INPUT:
            size = wt.UINT(0)
            user32.GetRawInputData(wt.HANDLE(l_param), RID_INPUT, None,
                                   ctypes.byref(size), ctypes.sizeof(RAWINPUTHEADER))
            if size.value:
                buf = ctypes.create_string_buffer(size.value)
                got = user32.GetRawInputData(wt.HANDLE(l_param), RID_INPUT, buf,
                                             ctypes.byref(size),
                                             ctypes.sizeof(RAWINPUTHEADER))
                if got == size.value:
                    raw = ctypes.cast(buf, ctypes.POINTER(RAWINPUT_MOUSE)).contents
                    if raw.header.dwType == RIM_TYPEMOUSE:
                        f = raw.mouse.usButtonFlags
                        if f & RI_MOUSE_BUTTON_4_DOWN:
                            self._emit("XBUTTON1", True)
                        if f & RI_MOUSE_BUTTON_4_UP:
                            self._emit("XBUTTON1", False)
                        if f & RI_MOUSE_BUTTON_5_DOWN:
                            self._emit("XBUTTON2", True)
                        if f & RI_MOUSE_BUTTON_5_UP:
                            self._emit("XBUTTON2", False)
            return 0
        if msg == WM_CLOSE:
            user32.DestroyWindow(hwnd)
            return 0
        if msg == WM_DESTROY:
            user32.PostQuitMessage(0)
            return 0
        return user32.DefWindowProcW(hwnd, wt.UINT(msg), wt.WPARAM(w_param), wt.LPARAM(l_param))

    def install(self) -> None:
        hinst = kernel32.GetModuleHandleW(None)

        class WNDCLASSEX(ctypes.Structure):
            _fields_ = [
                ("cbSize", wt.UINT), ("style", wt.UINT), ("lpfnWndProc", WNDPROC),
                ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int),
                ("hInstance", wt.HINSTANCE), ("hIcon", wt.HICON),
                ("hCursor", wt.HANDLE), ("hbrBackground", wt.HBRUSH),
                ("lpszMenuName", wt.LPCWSTR), ("lpszClassName", wt.LPCWSTR),
                ("hIconSm", wt.HICON),
            ]

        self._wc = WNDCLASSEX()
        self._wc.cbSize = ctypes.sizeof(WNDCLASSEX)
        self._wc.lpfnWndProc = self._wndproc
        self._wc.hInstance = hinst
        self._wc.lpszClassName = self.CLASS_NAME
        atom = user32.RegisterClassExW(ctypes.byref(self._wc))
        if not atom:
            err = ctypes.get_last_error()
            if err != 1410:  # ERROR_CLASS_ALREADY_EXISTS
                self.installed_ok = False
                self._ready.set()
                sys.exit(f"RegisterClassEx 失败：WinError {err}")

        # 必须是普通窗口：message-only 窗口收不到 RIDEV_INPUTSINK 的 WM_INPUT
        self._hwnd = user32.CreateWindowExW(
            0, self.CLASS_NAME, "raw-sink", 0, 0, 0, 0, 0, None, None, hinst, None
        )
        if not self._hwnd:
            self.installed_ok = False
            self._ready.set()
            sys.exit(f"CreateWindowEx 失败：WinError {ctypes.get_last_error()}")

        rid = RAWINPUTDEVICE(0x01, 0x02, RIDEV_INPUTSINK, self._hwnd)  # Generic Desktop / Mouse
        if not user32.RegisterRawInputDevices(ctypes.byref(rid), 1, ctypes.sizeof(rid)):
            self.installed_ok = False
            self._ready.set()
            sys.exit(f"RegisterRawInputDevices 失败：WinError {ctypes.get_last_error()}")
        self.installed_ok = True
        self._ready.set()

    def run(self, stop: threading.Event) -> None:
        self.install()
        msg = wt.MSG()
        while not stop.is_set():
            if user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
            else:
                stop.wait(0.004)
        if self._hwnd:
            user32.DestroyWindow(self._hwnd)
            self._hwnd = None


# ---------------------------------------------------------------- 轮询通道

class PollWatcher:
    """GetAsyncKeyState 轮询。不装任何钩子，反作弊过滤不到。"""

    def __init__(self, emit, interval_ms: float = 8.0):
        self._emit = emit
        self._interval = interval_ms / 1000.0
        self._ready = threading.Event()
        self.installed_ok = None
        self._prev = (False, False)

    def install(self) -> None:
        self.installed_ok = True
        self._ready.set()

    def run(self, stop: threading.Event) -> None:
        self.install()
        while not stop.is_set():
            now = (
                bool(user32.GetAsyncKeyState(VK_XBUTTON1) & 0x8000),
                bool(user32.GetAsyncKeyState(VK_XBUTTON2) & 0x8000),
            )
            for idx, (cur, was) in enumerate(zip(now, self._prev)):
                if cur != was:
                    self._emit(f"XBUTTON{idx + 1}", cur)
            self._prev = now
            stop.wait(self._interval)


# ---------------------------------------------------------------- adb 发送

class AdbSender:
    """独立线程跑 adb，绝不阻塞监听回调（钩子回调超时会被系统悄悄摘掉）。"""

    def __init__(self, adb: str, serial: str, key: str, timeout: float = 4.0):
        self._adb, self._serial, self._key, self._timeout = adb, serial, key, timeout
        self._q: queue.Queue = queue.Queue()
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self.ok_count = 0
        self.fail_count = 0

    def start(self) -> None:
        self._thread.start()

    def submit(self, t_press: float) -> None:
        self._q.put((t_press, "hotkey"))

    def stop(self) -> None:
        self._q.put(None)

    def send_once(self, label: str = "adb-test") -> None:
        """同步发一次，用于 --adb-test 验证链路。"""
        self._do_send(time.perf_counter(), label, sync=True)

    def _do_send(self, t_press: float, label: str, sync: bool = False) -> None:
        cmd = [self._adb, "-s", self._serial, "shell", "input", "keyevent", self._key]
        t0 = time.perf_counter()
        try:
            p = subprocess.run(cmd, capture_output=True, text=True,
                               timeout=self._timeout, encoding="utf-8", errors="replace",
                               creationflags=CREATE_NO_WINDOW)
            dt = (time.perf_counter() - t0) * 1000
            if p.returncode == 0 and not (p.stderr or "").strip():
                self.ok_count += 1
                lag = (time.perf_counter() - t_press) * 1000
                print(f"           ↳ adb ok  {dt:5.0f}ms"
                      + ("" if sync else f"  (按键→完成 {lag:5.0f}ms)"), flush=True)
            else:
                self.fail_count += 1
                print(f"           ↳ adb 失败 rc={p.returncode} {(p.stderr or '').strip()[:200]}",
                      flush=True)
        except subprocess.TimeoutExpired:
            self.fail_count += 1
            print(f"           ↳ adb 超时 (>{self._timeout}s)", flush=True)
        except OSError as e:
            self.fail_count += 1
            print(f"           ↳ adb 无法启动：{e}", flush=True)

    def _loop(self) -> None:
        while True:
            item = self._q.get()
            if item is None:
                break
            self._do_send(*item)


# ---------------------------------------------------------------- 自检

def run_diagnose(args) -> int:
    print("=" * 68)
    print("环境自检")
    print("=" * 68)
    print(f"Python      : {sys.version.split()[0]}  ({sys.executable})")
    print(f"前台窗口    : {foreground_info()}")
    pos, visible = cursor_state()
    print(f"光标        : {pos}  {'可见' if visible else '隐藏（游戏捕获了鼠标/指针锁定）'}")

    before = last_input_tick()
    time.sleep(1.0)
    after = last_input_tick()
    t = kernel32.GetTickCount()
    idle_ms = (t - after)
    print(f"系统最近输入: {idle_ms} ms 前（若持续增长 = 当前没人动键鼠）")

    if not visible:
        print("  ⚠ 光标隐藏通常是全屏游戏把鼠标锁在屏幕中心。")
        print("    这本身不影响侧键监听，但会影响“用光标移动判断钩子是否活着”的办法。")

    print("\n--- 三条通道实际安装测试 ---")
    results = {}

    # poll
    pw = PollWatcher(lambda n, d: None)
    pw.install()
    results["poll"] = "OK（GetAsyncKeyState 永远可用）"

    # ll —— 必须在子线程里装并泵消息
    stop = threading.Event()
    holder = {}

    def ll_probe():
        ev = []
        watcher = LLMouseWatcher(lambda n, d, inj=False: ev.append((n, d)), verbose=True)
        holder["w"] = watcher
        holder["ev"] = ev
        watcher.run(stop)
    th = threading.Thread(target=ll_probe, daemon=True)
    th.start()
    th_ok = holder.get("w") and holder["w"]._ready.wait(3.0)
    results["ll"] = ("OK（钩子已装）" if holder.get("w") and holder["w"].installed_ok
                     else "失败（无法安装钩子）")

    # raw
    holder2 = {}
    def raw_probe():
        watcher = RawMouseWatcher(lambda n, d: None)
        holder2["w"] = watcher
        watcher.run(stop)
    th2 = threading.Thread(target=raw_probe, daemon=True)
    th2.start()
    if holder2.get("w"):
        holder2["w"]._ready.wait(3.0)
    results["raw"] = ("OK（sink 已注册）" if holder2.get("w") and holder2["w"].installed_ok
                      else "失败")

    for k in ("poll", "ll", "raw"):
        print(f"  {k:5s}: {results[k]}")

    print("\n--- 现在请你操作（10 秒）---")
    print("  1) 先按几下鼠标【左键】—— 若下面出现 LMB 行，说明钩子活着")
    print("  2) 再按鼠标【侧键】（前进/后退键）—— 出现 XBUTTON 行就成功了")
    print("  侧键在游戏里按不动的话，Alt+Tab 切到桌面再按，可以区分是游戏拦还是键本身没反应")
    print("  （10 秒后自动结束）\n")

    seen_lmb = 0
    seen_xbutton = 0
    seen_poll_x = 0

    # 用 poll 也并行监听，交叉验证
    x_prev = (False, False)
    deadline = time.time() + 10.0
    last_report = 0.0
    while time.time() < deadline:
        if time.time() - last_report > 2.0:
            last_report = time.time()
            remain = deadline - time.time()
            print(f"      …剩余 {remain:4.1f}s   LMB={seen_lmb} 侧键(ll)={seen_xbutton} "
                  f"侧键(poll)={seen_poll_x}", flush=True)
        ev = holder.get("ev") or []
        while ev:
            item = ev.pop(0)
            name, down = item[0], item[1]
            if name == "LMB" and down:
                seen_lmb += 1
            if name.startswith("XBUTTON") and down:
                seen_xbutton += 1
        cur = (bool(user32.GetAsyncKeyState(VK_XBUTTON1) & 0x8000),
               bool(user32.GetAsyncKeyState(VK_XBUTTON2) & 0x8000))
        for i, (c, p) in enumerate(zip(cur, x_prev)):
            if c and not p:
                seen_poll_x += 1
        x_prev = cur
        time.sleep(0.008)

    stop.set()
    time.sleep(0.2)

    print("\n" + "=" * 68)
    print("自检结果")
    print("=" * 68)
    print(f"  鼠标左键事件   : {seen_lmb}")
    print(f"  侧键事件(ll钩子): {seen_xbutton}")
    print(f"  侧键事件(轮询)  : {seen_poll_x}")

    if seen_xbutton > 0:
        print("\n✅ ll 钩子能收到你的侧键 → 直接用 --backend ll --send")
    elif seen_poll_x > 0:
        print("\n✅ 侧键信号存在，但 ll 钩子收不到（反作弊过滤）")
        print("   → 用 --backend poll --send")
    elif seen_lmb > 0:
        print("\n⚠ 钩子活着（收到左键），但没收到侧键。可能是：")
        print("   · 你的鼠标侧键没被系统识别（有些驱动把侧键映射成宏/键盘键）")
        print("   · 或者侧键被鼠标厂商软件占用")
        print("   → 先在鼠标驱动软件里确认侧键是“前进/后退”默认功能")
        print("   → 或者试 --backend raw")
    else:
        print("\n⚠ 一条都没收到。可能：")
        print("   · 你没有在 10 秒窗口内按键")
        print("   · 本进程的输入被反作弊/安全软件全局拦截（检查安全软件）")
        print("   · 程序不在与游戏相同的会话/桌面上运行")
    return 0


# ---------------------------------------------------------------- 主流程

def main() -> int:
    ap = argparse.ArgumentParser(
        description="监听鼠标侧键 → 通过 adb 发送平板指令",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    ap.add_argument("--backend", choices=["ll", "poll", "raw"], default="ll",
                    help="监听通道：ll=低级钩子（默认） poll=轮询（反作弊环境下推荐） raw=Raw Input")
    ap.add_argument("--send", action="store_true", help="真的给平板发指令；不加只打印")
    ap.add_argument("--adb-test", action="store_true", help="启动时先发一次按键，验证 adb 链路")
    ap.add_argument("--diagnose", action="store_true", help="环境自检后退出")
    ap.add_argument("--key", default="playpause",
                    help="平板端按键：" + " / ".join(KEY_NAMES) + "，或直接写 keycode 数字")
    ap.add_argument("--button", default="XBUTTON1",
                    choices=["XBUTTON1", "XBUTTON2", "both"], help="响应哪个侧键（默认 XBUTTON1）")
    ap.add_argument("--on", choices=["press", "release"], default="press",
                    help="按下触发还是抬起触发（默认 press）")
    ap.add_argument("--debounce-ms", type=int, default=150, help="去抖窗口，默认 150ms")
    ap.add_argument("--adb", help="adb.exe 路径，默认自动查找")
    ap.add_argument("--serial", help="平板 adb serial，默认自动选唯一设备")
    ap.add_argument("--list-devices", action="store_true", help="列出 adb 设备后退出")
    ap.add_argument("--verbose", action="store_true", help="左右中键也打印，确认钩子活着")
    ap.add_argument("--ignore-injected", action="store_true", help="忽略程序模拟的事件")
    ap.add_argument("--duration", type=float, default=0, help="运行 N 秒后自动退出（0=一直跑）")
    args = ap.parse_args()

    if args.diagnose:
        return run_diagnose(args)

    adb = find_adb(args.adb)

    if args.list_devices:
        devs = adb_devices(adb)
        print(f"adb: {adb}")
        if not devs:
            print("没有可用设备。")
            return 1
        for s, line in devs:
            print(f"  {s}   {line}")
        return 0

    key = str(KEY_NAMES.get(args.key.lower(), args.key))
    if not key.isdigit():
        sys.exit(f"不认识的 --key：{args.key}")

    serial = "-"
    sender = None
    if args.send:
        serial = pick_serial(adb, args.serial)
        sender = AdbSender(adb, serial, key)
        sender.start()
        print(f"平板：{serial}   按键：{args.key}({key})")
        if args.adb_test:
            print("先验证 adb 链路……", flush=True)
            sender.send_once()
            time.sleep(0.3)
            if sender.fail_count:
                print("⚠ adb 链路有问题，先解决再谈侧键。")
            else:
                print("✓ adb 链路正常（平板应该已经响应了一次）\n")

    emit, state = make_emit(args.on, args.debounce_ms, args.button)

    def emit_and_maybe_send(name: str, down: bool, injected: bool = False) -> None:
        t = time.perf_counter()
        if emit(name, down, injected):
            if sender is not None:
                sender.submit(t)
            else:
                print("           ↳ （未加 --send，不发 adb）", flush=True)

    print(f"通道：{args.backend}   触发：{args.button} {args.on}   "
          f"{'只监听，不发 adb。' if not args.send else ''}")

    if args.backend == "ll":
        watcher = LLMouseWatcher(emit_and_maybe_send, verbose=args.verbose,
                                 ignore_injected=args.ignore_injected)
    elif args.backend == "poll":
        watcher = PollWatcher(emit_and_maybe_send)
    else:
        watcher = RawMouseWatcher(emit_and_maybe_send)

    stop = threading.Event()
    loop_thread = threading.Thread(target=watcher.run, args=(stop,), daemon=True)
    loop_thread.start()
    if not watcher._ready.wait(3.0):
        sys.exit("监听器安装超时。")
    print(f"就绪（{now_stamp()}）。按侧键试试，Ctrl+C 退出。\n")

    t_begin = time.perf_counter()
    try:
        while not stop.is_set():
            if args.duration and (time.perf_counter() - t_begin) >= args.duration:
                break
            time.sleep(0.05)
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        loop_thread.join(timeout=2.0)
        if sender:
            sender.stop()
            time.sleep(0.05)

    elapsed = time.perf_counter() - state["t0"]
    total = sum(state["counts"].values())
    print(f"\n结束：{elapsed:.1f}s 内收到 {total} 次侧键按下"
          + (f"（{state['counts']}）" if state["counts"] else "（一条都没收到）"))
    if sender:
        print(f"adb：成功 {sender.ok_count} 次，失败 {sender.fail_count} 次")
    if total == 0:
        print("\n一条都没收到？按顺序排查：")
        print("  1) 跑 --diagnose，先确认钩子活着（按左键有 LMB 输出）")
        print("  2) 换成 --backend poll（绕过反作弊对钩子的过滤）")
        print("  3) 再不行试 --backend raw")
        print("  4) 都收不到就是侧键本身没被系统识别，去鼠标驱动里把侧键设成“后退/前进”")
    return 0


if __name__ == "__main__":
    sys.exit(main())
