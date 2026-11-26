"""验证热键匹配逻辑：Alt 组合识别、去抖、按住不重复触发、block 吞键。"""
import sys, ctypes, time, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import tablet_hotkeys as th

VK_MENU, VK_Q, VK_E = 0x12, 0x51, 0x45
VK_S = 0x53
VK_X1, VK_X2 = 0x05, 0x06
sent = []

class FakeSender:
    def submit(self, code, label):
        sent.append((code, label))

class Args:
    block = True
    debounce_ms = 200
    verbose_mouse = False

actions = th.build_actions(th.DEFAULT_MAP)
print("映射:", {th.combo_str(mods, vk): code for (mods, vk), (code, _lbl) in actions.items()})

ctrl = th.HotkeyController(Args(), actions, FakeSender())

# 模拟修饰键状态
state = {"alt": False}
def fake_gaks(vk):
    if vk == th.VK_MENU:
        return 0x8000 if state["alt"] else 0
    return 0
th.u32.GetAsyncKeyState = fake_gaks

def key_event(vk, down, alt=False):
    state["alt"] = alt
    ks = th.KBDLLHOOKSTRUCT(vkCode=vk, scanCode=0, flags=0, time=0, dwExtraInfo=0)
    msg = th.WM_KEYDOWN if down else th.WM_KEYUP
    return ctrl._kbd_cb(0, msg, ctypes.addressof(ks))

print("\n=== 1) Alt+Q 应触发后退(21) 并吞键 ===")
sent.clear()
r = key_event(VK_Q, True, alt=True)
print(f"  返回值={r} (1=吞掉)  sent={sent}")
ok1 = (r == 1 and sent == [(21, "后退 5 秒")])

print("=== 2) 松开 Alt+Q 也应吞掉 ===")
r = key_event(VK_Q, False, alt=True)
print(f"  返回值={r}  sent={sent}")
ok2 = (r == 1 and len(sent) == 1)

print("=== 3) 按住不放（系统重复）不应重复触发 ===")
time.sleep(0.3)   # 等过上一个测试的去抖窗口
key_event(VK_Q, True, alt=True)   # 先正常按下一次
sent.clear()
for _ in range(5):
    key_event(VK_Q, True, alt=True)   # 模拟系统自动重复
print(f"  按住重复5次后 sent={sent} (应只0条，首次已在上一步触发)")
ok3 = (len(sent) == 0)

print("=== 4) 去抖：松开后立刻再按，200ms 内不应触发 ===")
key_event(VK_Q, False, alt=True)
sent.clear()
key_event(VK_Q, True, alt=True)
print(f"  立刻重按 sent={sent} (应为空，被去抖)")
ok4 = (len(sent) == 0)
time.sleep(0.25)
sent.clear()
key_event(VK_Q, True, alt=True)   # 仍在 down 状态，不应触发
print(f"  等待后仍按住 sent={sent} (应为空)")

print("=== 5) 不按 Alt 的 Q 不应触发，也不该被吞 ===")
key_event(VK_Q, False, alt=False)
sent.clear()
r = key_event(VK_Q, True, alt=False)
print(f"  返回值={r} (0=放行)  sent={sent}")
ok5 = (r == 0 and len(sent) == 0)

print("=== 6) Alt+E 前进 + 鼠标侧键 XButton2 暂停 ===")
key_event(VK_Q, False, alt=False)
sent.clear()
key_event(VK_E, True, alt=False); key_event(VK_E, False, alt=False)   # 无 Alt 不触发
key_event(VK_E, True, alt=True);  key_event(VK_E, False, alt=True)    # Alt+E 触发

def mouse_event_xbutton(which, down, alt=False):
    state["alt"] = alt
    ms = th.MSLLHOOKSTRUCT(pt=th.wt.POINT(0, 0), mouseData=which << 16,
                           flags=0, time=0, dwExtraInfo=0)
    msg = 0x020B if down else 0x020C
    return ctrl._mouse_cb(0, msg, ctypes.addressof(ms))

r_down = mouse_event_xbutton(2, True)
r_up = mouse_event_xbutton(2, False)
print(f"  XButton2 按下返回={r_down} (1=吞掉)  松开返回={r_up}  sent={sent}")
ok6 = (sent == [(22, "前进 5 秒"), (85, "暂停/播放")] and r_down == 1)

print("=== 7) Alt+S 现在不应再触发暂停（已改为侧键）===")
time.sleep(0.3)
sent.clear()
key_event(VK_S, True, alt=True); key_event(VK_S, False, alt=True)
print(f"  sent={sent} (应为空)")
ok7 = (len(sent) == 0)

print("\n" + "=" * 50)
for n, ok in (("Alt+Q触发+吞键", ok1), ("松开吞键", ok2), ("按住不重复", ok3),
              ("去抖生效", ok4), ("裸Q不触发", ok5), ("E+侧键映射", ok6),
              ("旧Alt+S已移除", ok7)):
    print(f"  {n:<16s} {'PASS ✅' if ok else 'FAIL ❌'}")
sys.exit(0 if all([ok1, ok2, ok3, ok4, ok5, ok6, ok7]) else 1)
