#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
终末地跟跑：键盘热键 → adb → 平板视频控制

默认热键（都在 Alt 组合下，避免和游戏自带按键冲突）：
    Alt + Q  → 平板视频后退 5 秒   (keyevent 21, DPAD_LEFT)
    Alt + S  → 平板视频暂停/播放   (keyevent 85, MEDIA_PLAY_PAUSE)
    Alt + E  → 平板视频前进 5 秒   (keyevent 22, DPAD_RIGHT)

实测依据：在 B 站客户端上 DPAD_LEFT/RIGHT 每次精确移动 ±5.00 秒，且可重复。
（MEDIA_REWIND / MEDIA_FAST_FORWARD / MEDIA_SKIP_* 在这些播放器上无响应，所以不用。）

★ 关于反作弊 ★
本程序不注入游戏进程、不读写游戏内存、不 patch 任何反作弊模块、不修改游戏文件。
它只做两件公开系统行为的事：
  1. SetWindowsHookEx 安装只读的键盘监听（和键盘宏软件、录屏软件同类）
  2. 调用 adb 命令给平板发媒体按键
和 global speed 那类输入监听工具是同一形态，不涉及任何绕过手段。

用法：
  python tablet_hotkeys.py --send            # 正式使用
  python tablet_hotkeys.py --test            # 不按热键，直接给平板发全部三条，验证链路
  python tablet_hotkeys.py --send --dry-run  # 只在屏幕打印，不发 adb
  python tablet_hotkeys.py --list            # 查看当前热键映射
  python tablet_hotkeys.py --send --no-block # 热键也传给游戏（默认会拦下，避免游戏误响应）

热键可改：
  python tablet_hotkeys.py --send --map "alt+q=21" --map "alt+s=85" --map "alt+e=22"

零第三方依赖，只要 Python 3.8+ 和 adb。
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

if sys.platform != "win32":
    sys.exit("only supports Windows")

# 保证输出是 UTF-8，否则中文在 GBK 控制台会乱码
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

u32 = ctypes.WinDLL("user32", use_last_error=True)
k32 = ctypes.WinDLL("kernel32", use_last_error=True)

CREATE_NO_WINDOW = 0x08000000

WM_KEYDOWN, WM_KEYUP = 0x0100, 0x0101
WM_SYSKEYDOWN, WM_SYSKEYUP = 0x0104, 0x0105
WH_KEYBOARD_LL = 13
WH_MOUSE_LL = 14

WM_INPUT = 0x00FF
RIDEV_INPUTSINK = 0x00000100
RID_INPUT = 0x10000003
RIM_TYPEKEYBOARD = 1
RI_KEY_BREAK = 0x01

VK_MENU = 0x12
VK_CONTROL = 0x11
VK_SHIFT = 0x10
VK_LWIN, VK_RWIN = 0x5B, 0x5C

# ---------------------------------------------------------------- 平板按键码
KEYCODES = {
    "seek_back": 21,      # DPAD_LEFT  实测 -5.00s
    "seek_fwd": 22,       # DPAD_RIGHT 实测 +5.00s
    "playpause": 85,      # 实测播放/暂停切换
    "pause": 127,
    "play": 126,
    "mute": 164,
    "next": 87,           # 实测跳到下一段（不是 +5s）
    "prev": 88,           # 实测跳到上一段
    "ok": 23,
    "back": 4,
}

# ---------------------------------------------------------------- 按键名
VK_NAMES = {
    0x08: "Backspace", 0x09: "Tab", 0x0D: "Enter", 0x10: "Shift", 0x11: "Ctrl",
    0x12: "Alt", 0x13: "Pause", 0x14: "CapsLock", 0x1B: "Esc", 0x20: "Space",
    0x21: "PgUp", 0x22: "PgDn", 0x23: "End", 0x24: "Home",
    0x25: "Left", 0x26: "Up", 0x27: "Right", 0x28: "Down",
    0x2C: "PrtSc", 0x2D: "Insert", 0x2E: "Delete",
    0x5B: "LWin", 0x5C: "RWin", 0x5D: "Menu",
    0x60: "Num0", 0x61: "Num1", 0x62: "Num2", 0x63: "Num3", 0x64: "Num4",
    0x65: "Num5", 0x66: "Num6", 0x67: "Num7", 0x68: "Num8", 0x69: "Num9",
    0x90: "NumLock", 0x91: "ScrollLock",
    0xA0: "LShift", 0xA1: "RShift", 0xA2: "LCtrl", 0xA3: "RCtrl",
    0xA4: "LAlt", 0xA5: "RAlt",
    0xBA: ";", 0xBB: "=", 0xBC: ",", 0xBD: "-", 0xBE: ".", 0xBF: "/",
    0xC0: "`", 0xDB: "[", 0xDC: "\\", 0xDD: "]", 0xDE: "'",
    0x05: "XButton1", 0x06: "XButton2",
}
for _i in range(0x70, 0x88):
    VK_NAMES[_i] = f"F{_i - 0x6F}"
for _i in range(0x30, 0x3A):
    VK_NAMES[_i] = chr(_i)
for _i in range(0x41, 0x5B):
    VK_NAMES[_i] = chr(_i)


def vk_name(vk: int) -> str:
    return VK_NAMES.get(vk, f"VK_{vk:02X}")


def parse_key(name: str) -> int:
    """'q'/'Q'/'F8'/'space'/'XButton1'/'0x51'/'81' → vk code"""
    t = name.strip()
    up = t.upper()
    for vk, n in VK_NAMES.items():
        if n.upper() == up:
            return vk
    if up.startswith("0X"):
        return int(up, 16)
    if up.isdigit():
        return int(up)
    if len(t) == 1:
        o = ord(t.upper())
        if 0x30 <= o <= 0x5A:
            return o
    raise SystemExit(f"无法识别的按键：{name}")


def parse_combo(spec: str) -> tuple[frozenset[str], int]:
    """'alt+q' → ({'alt'}, 0x51)"""
    parts = [p.strip().lower() for p in spec.split("+") if p.strip()]
    if not parts:
        raise SystemExit(f"空的热键：{spec!r}")
    key_part = parts[-1]
    mods = set()
    for m in parts[:-1]:
        if m in ("alt", "ctrl", "control", "shift", "win"):
            mods.add({"control": "ctrl"}.get(m, m))
        else:
            raise SystemExit(f"不认识的修饰键：{m}（支持 alt/ctrl/shift/win）")
    return frozenset(mods), parse_key(key_part)


def combo_str(mods: frozenset[str], vk: int) -> str:
    order = ["ctrl", "alt", "shift", "win"]
    names = {"ctrl": "Ctrl", "alt": "Alt", "shift": "Shift", "win": "Win"}
    seq = [names[m] for m in order if m in mods]
    seq.append(vk_name(vk))
    return "+".join(seq)


# ---------------------------------------------------------------- 结构
LRESULT = ctypes.c_ssize_t
HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, wt.WPARAM, wt.LPARAM)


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
    _fields_ = [("MakeCode", wt.USHORT), ("Flags", wt.USHORT), ("Reserved", wt.USHORT),
                ("VKey", wt.USHORT), ("Message", wt.UINT), ("ExtraInformation", wt.ULONG)]


class RAWINPUT_KB(ctypes.Structure):
    _fields_ = [("header", RAWINPUTHEADER), ("keyboard", RAWKEYBOARD)]


u32.CallNextHookEx.argtypes = [wt.HANDLE, ctypes.c_int, wt.WPARAM, wt.LPARAM]
u32.CallNextHookEx.restype = LRESULT
u32.SetWindowsHookExW.restype = wt.HANDLE
u32.SetWindowsHookExW.argtypes = [ctypes.c_int, ctypes.c_void_p, wt.HINSTANCE, wt.DWORD]
u32.UnhookWindowsHookEx.argtypes = [wt.HANDLE]
u32.UnhookWindowsHookEx.restype = wt.BOOL
u32.GetAsyncKeyState.argtypes = [ctypes.c_int]
u32.GetAsyncKeyState.restype = ctypes.c_short
u32.GetRawInputData.restype = wt.UINT
u32.GetRawInputData.argtypes = [wt.HANDLE, wt.UINT, ctypes.c_void_p,
                                ctypes.POINTER(wt.UINT), wt.UINT]
u32.RegisterRawInputDevices.restype = wt.BOOL
u32.RegisterRawInputDevices.argtypes = [ctypes.c_void_p, wt.UINT, wt.UINT]
u32.CreateWindowExW.restype = wt.HWND
u32.CreateWindowExW.argtypes = [wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD,
                                ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                wt.HWND, wt.HMENU, wt.HINSTANCE, ctypes.c_void_p]
u32.DefWindowProcW.restype = LRESULT
u32.DefWindowProcW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
u32.RegisterClassExW.restype = wt.WORD
u32.RegisterClassExW.argtypes = [ctypes.c_void_p]
u32.DestroyWindow.argtypes = [wt.HWND]
k32.GetModuleHandleW.restype = wt.HMODULE
k32.GetModuleHandleW.argtypes = [wt.LPCWSTR]
k32.GetCurrentProcess.restype = wt.HANDLE
k32.GetCurrentProcess.argtypes = []
k32.CloseHandle.argtypes = [wt.HANDLE]


WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)


class WNDCLASSEXW(ctypes.Structure):
    _fields_ = [("cbSize", wt.UINT), ("style", wt.UINT), ("lpfnWndProc", WNDPROC),
                ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int),
                ("hInstance", wt.HINSTANCE), ("hIcon", wt.HICON), ("hCursor", wt.HANDLE),
                ("hbrBackground", wt.HBRUSH), ("lpszMenuName", wt.LPCWSTR),
                ("lpszClassName", wt.LPCWSTR), ("hIconSm", wt.HICON)]


def is_elevated() -> bool:
    try:
        adv = ctypes.WinDLL("advapi32", use_last_error=True)
        adv.OpenProcessToken.argtypes = [wt.HANDLE, wt.DWORD, ctypes.POINTER(wt.HANDLE)]
        adv.OpenProcessToken.restype = wt.BOOL
        adv.GetTokenInformation.argtypes = [wt.HANDLE, ctypes.c_int, ctypes.c_void_p,
                                            wt.DWORD, ctypes.POINTER(wt.DWORD)]
        adv.GetTokenInformation.restype = wt.BOOL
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


# ---------------------------------------------------------------- adb
def find_adb(explicit: str | None) -> str:
    if explicit:
        if os.path.isfile(explicit):
            return explicit
        raise SystemExit(f"--adb 路径不存在：{explicit}")
    env = os.environ.get("ADB_PATH")
    if env and os.path.isfile(env):
        return env
    cands: list[str] = []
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


def pick_serial(adb: str, explicit: str | None) -> str:
    if explicit:
        return explicit
    p = subprocess.run([adb, "devices"], capture_output=True, text=True, timeout=15,
                       encoding="utf-8", errors="replace", creationflags=CREATE_NO_WINDOW)
    devs = [l.split()[0] for l in p.stdout.splitlines()[1:]
            if len(l.split()) >= 2 and l.split()[1] == "device"]
    if not devs:
        raise SystemExit("没有在线的 adb 设备。请确认平板已连接并授权 USB 调试。")
    if len(devs) > 1:
        raise SystemExit(f"检测到多个设备，请用 --serial 指定其一：{devs}")
    return devs[0]


class AdbSender:
    """独立线程顺序执行 adb，避免阻塞钩子回调（钩子超时会被系统摘掉）。"""

    def __init__(self, adb: str, serial: str, dry_run: bool = False):
        self.adb, self.serial, self.dry_run = adb, serial, dry_run
        self.q: queue.Queue = queue.Queue()
        self.ok = 0
        self.fail = 0
        self.latencies: list[float] = []
        self._thread = threading.Thread(target=self._loop, daemon=True)

    def start(self) -> None:
        self._thread.start()

    def submit(self, code: int, label: str) -> None:
        self.q.put((code, label, time.perf_counter()))

    def stop(self) -> None:
        self.q.put(None)

    def send_sync(self, code: int, label: str = "test") -> bool:
        return self._do(code, label, time.perf_counter())

    def _do(self, code: int, label: str, t0: float) -> bool:
        if self.dry_run:
            print(f"           ↳ [dry-run] keyevent {code}  ({label})", flush=True)
            return True
        try:
            p = subprocess.run([self.adb, "-s", self.serial, "shell", "input",
                                "keyevent", str(code)],
                               capture_output=True, text=True, timeout=5,
                               encoding="utf-8", errors="replace",
                               creationflags=CREATE_NO_WINDOW)
            dt = (time.perf_counter() - t0) * 1000
            if p.returncode == 0 and not (p.stderr or "").strip():
                self.ok += 1
                self.latencies.append(dt)
                print(f"           ↳ adb ok  {dt:5.0f}ms   keyevent {code}  ({label})", flush=True)
                return True
            self.fail += 1
            print(f"           ↳ adb 失败 rc={p.returncode} {(p.stderr or '').strip()[:160]}",
                  flush=True)
            return False
        except subprocess.TimeoutExpired:
            self.fail += 1
            print("           ↳ adb 超时（>5s），平板可能无响应", flush=True)
            return False
        except OSError as e:
            self.fail += 1
            print(f"           ↳ adb 无法启动：{e}", flush=True)
            return False

    def _loop(self) -> None:
        while True:
            item = self.q.get()
            if item is None:
                return
            self._do(*item)


# ---------------------------------------------------------------- 控制器
class HotkeyController:
    CLASS_NAME = "TabletHotkeySink"

    def __init__(self, args, actions: dict[tuple[frozenset[str], int], tuple[int, str]],
                 sender: AdbSender | None):
        self.args = args
        self.actions = actions
        self.sender = sender
        self.fired = 0
        self._last_fire: dict[int, float] = {}
        self._down_keys: set[int] = set()
        self._kbd_proc = HOOKPROC(self._kbd_cb)
        self._mouse_proc = HOOKPROC(self._mouse_cb)
        self._wndproc = WNDPROC(self._on_msg)
        self._h_kbd = None
        self._h_mouse = None
        self.hwnd = None
        self._wc = None
        self._ll_seen: dict[int, tuple[float, bool]] = {}
        self._raw_seen: dict[int, tuple[float, bool]] = {}
        self.raw_ok = None
        self.detected: dict[int, int] = {}   # 检测模式用：vk -> 按下次数
        self._detect = getattr(args, "detect_mode", False)

    # ---------- 修饰键状态
    @staticmethod
    def _mods() -> frozenset[str]:
        mods = set()
        if u32.GetAsyncKeyState(VK_MENU) & 0x8000:
            mods.add("alt")
        if u32.GetAsyncKeyState(VK_CONTROL) & 0x8000:
            mods.add("ctrl")
        if u32.GetAsyncKeyState(VK_SHIFT) & 0x8000:
            mods.add("shift")
        if (u32.GetAsyncKeyState(VK_LWIN) & 0x8000) or (u32.GetAsyncKeyState(VK_RWIN) & 0x8000):
            mods.add("win")
        return frozenset(mods)

    def _match(self, vk: int) -> tuple[int, str] | None:
        combo = (self._mods(), vk)
        return self.actions.get(combo)

    def _fire(self, vk: int, code: int, label: str) -> bool:
        """返回 True 表示应当吞掉这个按键（不传给游戏）。"""
        now = time.perf_counter()
        last = self._last_fire.get(vk)
        if last is not None and (now - last) * 1000 < self.args.debounce_ms:
            return self.args.block
        self._last_fire[vk] = now
        self.fired += 1
        print(f"[{time.strftime('%H:%M:%S')}] {combo_str(self._mods(), vk):<12s} → {label}"
              f"  (keyevent {code})", flush=True)
        if self.sender is not None:
            self.sender.submit(code, label)
        return self.args.block

    # ---------- 钩子
    def _kbd_cb(self, n_code, w_param, l_param):
        swallow = False
        if n_code == 0:
            try:
                ks = ctypes.cast(l_param, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
                vk = int(ks.vkCode)
                msg = int(w_param)
                down = msg in (WM_KEYDOWN, WM_SYSKEYDOWN)
                self._ll_seen[vk] = (time.perf_counter(), down)
                if down:
                    hit = self._match(vk)
                    if hit:
                        # 只在首次按下时触发，忽略按住产生的系统重复
                        if vk not in self._down_keys:
                            self._down_keys.add(vk)
                            swallow = self._fire(vk, hit[0], hit[1])
                        elif self.args.block:
                            swallow = True
                else:
                    if vk in self._down_keys:
                        self._down_keys.discard(vk)
                    if self.args.block and self._match(vk):
                        swallow = True
            except Exception as e:
                print(f"[hook err] {e}", file=sys.stderr, flush=True)
        if swallow:
            return 1
        return u32.CallNextHookEx(None, n_code, wt.WPARAM(w_param), wt.LPARAM(l_param))

    def _mouse_cb(self, n_code, w_param, l_param):
        swallow = False
        if n_code == 0:
            try:
                msg = int(w_param)
                if msg in (0x020B, 0x020C):
                    ms = ctypes.cast(l_param, ctypes.POINTER(MSLLHOOKSTRUCT)).contents
                    which = (ms.mouseData >> 16) & 0xFFFF
                    vk = {1: 0x05, 2: 0x06}.get(which, 0)
                    down = msg == 0x020B
                    if vk and down:
                        self.detected[vk] = self.detected.get(vk, 0) + 1
                        if self._detect:
                            print(f"    检测到 {vk_name(vk)}"
                                  f"  ({'前进键' if vk == 0x06 else '后退键'})", flush=True)
                    if vk:
                        hit = self._match(vk)
                        if down and hit and vk not in self._down_keys:
                            self._down_keys.add(vk)
                            swallow = self._fire(vk, hit[0], hit[1])
                        elif not down:
                            self._down_keys.discard(vk)
                            if self.args.block and hit:
                                swallow = True
                        elif down and hit and self.args.block:
                            swallow = True
            except Exception as e:
                print(f"[mouse hook err] {e}", file=sys.stderr, flush=True)
        if swallow:
            return 1
        return u32.CallNextHookEx(None, n_code, wt.WPARAM(w_param), wt.LPARAM(l_param))

    # ---------- Raw Input 兜底
    def _on_msg(self, hwnd, msg, w_param, l_param):
        if msg == WM_INPUT:
            self._handle_raw(l_param)
            return 0
        return u32.DefWindowProcW(hwnd, wt.UINT(msg), wt.WPARAM(w_param), wt.LPARAM(l_param))

    def _handle_raw(self, l_param) -> None:
        """低级钩子被安全软件过滤时，Raw Input 仍能收到物理按键。"""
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
            if vk in (0, 0xFF):
                return
            down = not (int(kb.Flags) & RI_KEY_BREAK)
            now = time.perf_counter()
            # 钩子已报过同一个键就不重复触发
            prev = self._ll_seen.get(vk)
            if prev and (now - prev[0]) < 0.05 and prev[1] == down:
                return
            self._raw_seen[vk] = (now, down)
            if down:
                hit = self._match(vk)
                if hit and vk not in self._down_keys:
                    self._down_keys.add(vk)
                    self._fire(vk, hit[0], hit[1])
            else:
                self._down_keys.discard(vk)
        except Exception as e:
            print(f"[raw input err] {e}", file=sys.stderr, flush=True)

    # ---------- 生命周期
    def create_hidden_window(self) -> None:
        hinst = k32.GetModuleHandleW(None)
        wc = WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
        wc.lpfnWndProc = self._wndproc
        wc.hInstance = hinst
        wc.lpszClassName = self.CLASS_NAME
        self._wc = wc
        if not u32.RegisterClassExW(ctypes.byref(wc)):
            if ctypes.get_last_error() != 1410:
                raise SystemExit(f"RegisterClassExW 失败 WinError={ctypes.get_last_error()}")
        self.hwnd = u32.CreateWindowExW(0x00000080, self.CLASS_NAME, "sink", 0x80000000,
                                        0, 0, 1, 1, None, None, hinst, None)
        if not self.hwnd:
            raise SystemExit(f"隐藏窗口创建失败 WinError={ctypes.get_last_error()}")
        rid = RAWINPUTDEVICE(0x01, 0x06, RIDEV_INPUTSINK, self.hwnd)
        self.raw_ok = bool(u32.RegisterRawInputDevices(ctypes.byref(rid), 1,
                                                       ctypes.sizeof(rid)))

    def install(self) -> None:
        m = wt.MSG()
        u32.PeekMessageW(ctypes.byref(m), None, 0, 0, 0)  # 必须先建消息队列
        self._h_kbd = u32.SetWindowsHookExW(WH_KEYBOARD_LL, self._kbd_proc, None, 0)
        if not self._h_kbd:
            raise SystemExit(f"键盘钩子安装失败 WinError={ctypes.get_last_error()}")
        self._h_mouse = u32.SetWindowsHookExW(WH_MOUSE_LL, self._mouse_proc, None, 0)

    def run(self, duration: float = 0.0) -> int:
        self.create_hidden_window()
        self.install()

        print(f"键盘钩子 = OK    鼠标钩子 = {'OK' if self._h_mouse else 'FAIL'}    "
              f"Raw Input = {'OK' if self.raw_ok else 'FAIL'}")
        print(f"权限 = {'管理员 ✓' if is_elevated() else '普通用户 ⚠'}")
        if not is_elevated():
            print("  ⚠ 终末地通常以管理员级别运行。普通权限下钩子收不到游戏内的按键（UIPI 限制），")
            print("    请用桌面快捷方式启动（会自动请求管理员权限）。")
        print()
        for (mods, vk), (code, label) in sorted(self.actions.items(),
                                               key=lambda kv: combo_str(*kv[0])):
            print(f"  {combo_str(mods, vk):<12s} → {label}  (keyevent {code})")
        if self.args.block:
            print("\n  这些组合键会被拦下，不会传给游戏（--no-block 可关闭）。")
        print("\n就绪。Ctrl+C 退出。\n", flush=True)

        t_end = time.time() + duration if duration else None
        m = wt.MSG()
        try:
            while True:
                if t_end and time.time() >= t_end:
                    break
                if u32.PeekMessageW(ctypes.byref(m), None, 0, 0, 1):
                    if m.message == 0x0012:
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

        print(f"\n结束：触发 {self.fired} 次。")
        if self.sender:
            lat = self.sender.latencies
            avg = (sum(lat) / len(lat)) if lat else 0
            print(f"adb：成功 {self.sender.ok}，失败 {self.sender.fail}，平均延迟 {avg:.0f}ms")
        return 0


# ---------------------------------------------------------------- main
DEFAULT_MAP = ["alt+q=21", "alt+e=22", "xbutton2=85"]
LABELS = {21: "后退 5 秒", 22: "前进 5 秒", 85: "暂停/播放",
          127: "暂停", 126: "播放", 164: "静音", 87: "下一段", 88: "上一段",
          23: "确定", 4: "返回"}


def build_actions(maps: list[str]) -> dict[tuple[frozenset[str], int], tuple[int, str]]:
    actions = {}
    for item in maps:
        if "=" not in item:
            raise SystemExit(f"--map 格式应为 'alt+q=21'，收到 {item!r}")
        lhs, rhs = item.split("=", 1)
        mods, vk = parse_combo(lhs)
        rhs = rhs.strip()
        if rhs.lower() in KEYCODES:
            code = KEYCODES[rhs.lower()]
        elif rhs.isdigit():
            code = int(rhs)
        else:
            raise SystemExit(f"未知的平板按键：{rhs}")
        actions[(mods, vk)] = (code, LABELS.get(code, f"keyevent {code}"))
    return actions


def detect_side_button(seconds: float = 12.0) -> int:
    """侧键检测模式：打印你按下的侧键，确认是哪一颗。只监听，不发 adb。"""
    class Args:
        block = False
        debounce_ms = 0
        verbose_mouse = False
        detect_mode = True

    ctrl = HotkeyController(Args(), {}, None)
    ctrl.create_hidden_window()
    ctrl.install()   # 侧键靠鼠标低级钩子 + Raw Input，两条都装上更保险

    print("=" * 58)
    print("  鼠标侧键检测")
    print("=" * 58)
    print(f"  请在 {seconds:.0f} 秒内按一下想用作「暂停」的侧键。")
    print("  （鼠标左侧拇指位置，通常前后各一颗）")
    print("  只监听，不给平板发任何指令。")
    print()

    m = wt.MSG()
    end = time.time() + seconds
    try:
        while time.time() < end:
            if u32.PeekMessageW(ctypes.byref(m), None, 0, 0, 1):
                if m.message == WM_INPUT:
                    ctrl._handle_raw(m.lParam)
                    continue
                u32.TranslateMessage(ctypes.byref(m))
                u32.DispatchMessageW(ctypes.byref(m))
            else:
                time.sleep(0.008)
    except KeyboardInterrupt:
        pass
    finally:
        if ctrl._h_kbd:
            u32.UnhookWindowsHookEx(ctrl._h_kbd)
        if ctrl._h_mouse:
            u32.UnhookWindowsHookEx(ctrl._h_mouse)
        if ctrl.hwnd:
            u32.DestroyWindow(ctrl.hwnd)

    print()
    seen = ctrl.detected
    if not seen:
        print("  没有检测到任何侧键。可能：")
        print("   · 时间太短没按到 → 再跑一次")
        print("   · 侧键在鼠标驱动里被映射成了宏/键盘键，没走 XBUTTON 通道")
        print("     → 去鼠标驱动软件里把侧键改回「前进/后退」默认功能")
        return 1
    print("  检测到的侧键：")
    for vk in sorted(seen):
        print(f"    {vk_name(vk)}   按了 {seen[vk]} 次")
    print()
    if 0x06 in seen:
        print("  建议：用 XButton2（多数鼠标上靠「前」的那颗）作暂停，")
        print("        默认配置已经就是它，直接双击快捷方式即可。")
    if 0x05 in seen and 0x06 not in seen:
        print("  建议：把暂停改到 XButton1，用这条命令：")
        print('        python tablet_hotkeys.py --send --map "alt+q=21" --map "alt+e=22" '
              '--map "xbutton1=85"')
        print("        或改 DEFAULT_MAP / 快捷方式参数。")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="终末地跟跑：键盘热键 → 平板视频控制")
    ap.add_argument("--send", action="store_true", help="真的发 adb（不加只打印）")
    ap.add_argument("--dry-run", action="store_true", help="只打印，不执行 adb")
    ap.add_argument("--test", action="store_true", help="依次给平板发送所有动作，验证链路后退出")
    ap.add_argument("--detect-side-button", action="store_true",
                    help="检测模式：打印你按的侧键是哪一颗，不发 adb")
    ap.add_argument("--detect-seconds", type=float, default=12.0,
                    help="检测模式持续时间，默认 12 秒")
    ap.add_argument("--list", action="store_true", help="打印热键映射后退出")
    ap.add_argument("--map", action="append", default=None,
                    help=f"热键映射，可多次给。默认 {DEFAULT_MAP}")
    ap.add_argument("--no-block", dest="block", action="store_false",
                    help="热键也传给游戏（默认拦下）")
    ap.add_argument("--debounce-ms", type=int, default=200, help="同一键去抖，默认 200ms")
    ap.add_argument("--adb", default=None)
    ap.add_argument("--serial", default=None)
    ap.add_argument("--duration", type=float, default=0, help="运行 N 秒后退出（调试用）")
    args = ap.parse_args()

    if args.detect_side_button:
        return detect_side_button(args.detect_seconds)

    maps = args.map or DEFAULT_MAP
    actions = build_actions(maps)

    if args.list:
        print("当前热键映射：")
        for (mods, vk), (code, label) in sorted(actions.items(), key=lambda kv: combo_str(*kv[0])):
            print(f"  {combo_str(mods, vk):<12s} → {label}  (keyevent {code})")
        return 0

    adb = find_adb(args.adb)
    serial = pick_serial(adb, args.serial)
    print(f"adb   : {adb}")
    print(f"平板  : {serial}\n")

    sender: AdbSender | None = None
    if args.send and not args.dry_run:
        sender = AdbSender(adb, serial, dry_run=False)
        sender.start()
    elif args.send and args.dry_run:
        sender = AdbSender(adb, serial, dry_run=True)

    if args.test:
        print("验证链路：依次发送每个动作（每个间隔 1.2 秒）")
        # --test 的用途就是验证真实链路，所以默认真的发出去；
        # 只有显式 --dry-run 才只打印。
        test_sender = sender or AdbSender(adb, serial, dry_run=args.dry_run)
        order = sorted(actions.items(), key=lambda kv: kv[1][0])
        for (mods, vk), (code, label) in order:
            print(f"  → {combo_str(mods, vk)}  keyevent {code}  ({label})")
            test_sender.send_sync(code, label)
            time.sleep(1.2)
        print("\n完成。视频若确实后退/暂停/前进了，说明链路通。")
        return 0

    ctrl = HotkeyController(args, actions, sender)
    try:
        return ctrl.run(args.duration)
    finally:
        if sender:
            sender.stop()


if __name__ == "__main__":
    sys.exit(main())
