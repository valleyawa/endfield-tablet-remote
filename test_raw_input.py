"""验证 Raw Input 键盘结构体解析 + 双通道去重，不依赖真实硬件。"""
import ctypes, ctypes.wintypes as wt, sys, time, os

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import overlay_hud as oh

class Args:
    pass
a = Args()
a.w = 340; a.h = 260; a.font_size = 15; a.send = False; a.console = False
a.alpha = 200; a.x = a.y = 10; a.topmost = True; a.click_through = True
a.verbose_mouse = False; a.ignore_injected = False; a.duration = 0
a.hotkey = "F8"; a.key = "playpause"; a.adb = None; a.serial = None; a.adb_test = False

hud = oh.HUD(a)
events = []
hud._push = lambda label, down, hot=False: events.append((label, down))

def build_raw(vk, flags):
    """构造一块 RAWINPUT 缓冲，模拟 WM_INPUT 的 lParam 内容。"""
    hdr = oh.RAWINPUTHEADER(dwType=oh.RIM_TYPEKEYBOARD, dwSize=ctypes.sizeof(oh.RAWINPUT_KB),
                            hDevice=None, wParam=0)
    kb = oh.RAWKEYBOARD(MakeCode=0, Flags=flags, Reserved=0, VKey=vk,
                        Message=0, ExtraInformation=0)
    raw = oh.RAWINPUT_KB(header=hdr, keyboard=kb)
    return ctypes.string_at(ctypes.byref(raw), ctypes.sizeof(raw))

# 把 GetRawInputData 打桩，返回我们构造的数据
def fake_get(h, cmd, buf, size_ptr, hdr_size):
    data = CURRENT[0]
    if buf:
        ctypes.memmove(buf, data, len(data))
        return len(data)
    size_ptr._obj.value = len(data)
    return 0

CURRENT = [b""]
oh.u32.GetRawInputData = fake_get

print("=== 解析测试 ===")
tests = [
    ("A 按下", 0x41, 0x00),
    ("A 抬起", 0x41, oh.RI_KEY_BREAK),
    ("F8 按下", 0x77, 0x00),
    ("F8 抬起", 0x77, oh.RI_KEY_BREAK),
    ("XButton1 按下", 0x05, 0x00),
]
for name, vk, flags in tests:
    CURRENT[0] = build_raw(vk, flags)
    hud._handle_raw_input(12345)

print(f"收到 {len(events)} 个事件")
for e in events:
    print("   ", e)

expect = [("A", True), ("A", False), ("F8", True), ("F8", False), ("XButton1", True)]
ok_parse = events == expect
print("解析:", "PASS ✅" if ok_parse else f"FAIL ❌ 期望 {expect}")

print("\n=== 去重测试（钩子已先报过同一个键）===")
events.clear()
hud._ll_seen.clear(); hud._raw_seen.clear()

# 模拟：低级钩子先报 A 按下
hud._ll_seen[0x41] = (time.perf_counter(), True)
hud._emit_key(0x41, True, source="ll")
n_after_ll = len(events)

# 紧接着 Raw Input 报同一个 A 按下 —— 应被丢弃
time.sleep(0.005)
CURRENT[0] = build_raw(0x41, 0x00)
hud._handle_raw_input(12345)
n_after_raw = len(events)

print(f"钩子报一次后 events={n_after_ll}; raw 再报同一键后 events={n_after_raw}")
ok_dedup = (n_after_ll == 1 and n_after_raw == 1)
print("去重:", "PASS ✅" if ok_dedup else "FAIL ❌（重复计数）")

print("\n=== 钩子被过滤时 raw 必须能独立工作 ===")
events.clear()
hud._ll_seen.clear(); hud._raw_seen.clear()
CURRENT[0] = build_raw(0x41, 0x00)
hud._handle_raw_input(12345)   # 钩子完全没报过
ok_indep = len(events) == 1
print(f"raw 单独报 A 按下 -> events={len(events)}")
print("独立工作:", "PASS ✅" if ok_indep else "FAIL ❌")

sys.exit(0 if (ok_parse and ok_dedup and ok_indep) else 1)
