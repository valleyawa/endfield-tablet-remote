"""端到端验证（不依赖物理按键）：
用假 GetAsyncKeyState 驱动 PollWatcher，确认 边缘检测 → 去抖 → adb 发送 全链路通。
再单独验证 adb keyevent 85 是否真的让平板媒体状态变化。
"""
import subprocess, time, sys, threading, ctypes, os

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import mouse_side_button_test as m

ADB = m.find_adb(None)
# 设备序列号从 adb 自动读取，不硬编码
_devs = m.adb_devices(ADB)
if not _devs:
    raise SystemExit("没有在线的 adb 设备，请先连接平板。")
SERIAL = _devs[0][0]
print(f"使用设备：{SERIAL}")

print("=" * 60)
print("A. adb 链路：keyevent 85 前后媒体会话状态")
print("=" * 60)

def media_state():
    p = subprocess.run([ADB, "-s", SERIAL, "shell", "dumpsys", "media_session"],
                       capture_output=True, text=True, timeout=20,
                       encoding="utf-8", errors="replace",
                       creationflags=m.CREATE_NO_WINDOW)
    lines = [l.strip() for l in p.stdout.splitlines()
             if "state=PlaybackState" in l or "package=" in l or "active=" in l]
    return lines[:6]

print("发送前：")
for l in media_state():
    print("  ", l)
subprocess.run([ADB, "-s", SERIAL, "shell", "input", "keyevent", "85"],
               capture_output=True, text=True, timeout=15, creationflags=m.CREATE_NO_WINDOW)
time.sleep(1.0)
print("发送后：")
for l in media_state():
    print("  ", l)

print("\n" + "=" * 60)
print("B. 监听逻辑：假按键驱动 PollWatcher")
print("=" * 60)

# 用假的 GetAsyncKeyState 替换，模拟：左键不动，侧键1 按两次、侧键2 按一次
real_gaks = m.user32.GetAsyncKeyState
schedule = []      # (start_time_offset, vk, pressed)
origin = time.perf_counter()

def fake_gaks(vk):
    t = time.perf_counter() - origin
    for start, svk, pressed, dur in schedule:
        if svk == vk and start <= t < start + dur:
            return 0x8000 if pressed else 0
    return 0

def plan(vk, at, dur=0.09):
    schedule.append((at, vk, True, dur))

plan(m.VK_XBUTTON1, 0.35)
plan(m.VK_XBUTTON2, 0.75)
plan(m.VK_XBUTTON1, 1.10)

m.user32.GetAsyncKeyState = fake_gaks

emit, state = m.make_emit("press", 150, "both")
sender = m.AdbSender(ADB, SERIAL, "85")
sender.start()

def callback(name, down):
    fired = emit(name, down)
    if fired:
        sender.submit(time.perf_counter())

watcher = m.PollWatcher(callback)
stop = threading.Event()
th = threading.Thread(target=watcher.run, args=(stop,), daemon=True)
th.start()
time.sleep(1.6)
stop.set()
th.join(timeout=1)
time.sleep(0.6)
sender.stop()
time.sleep(0.2)

m.user32.GetAsyncKeyState = real_gaks

print(f"\n统计：{state['counts']}   adb 成功 {sender.ok_count} 失败 {sender.fail_count}")
ok = (state["counts"].get("XBUTTON1") == 2 and state["counts"].get("XBUTTON2") == 1
      and sender.ok_count == 3 and sender.fail_count == 0)
print("端到端逻辑:", "PASS ✅" if ok else "FAIL ❌")
sys.exit(0 if ok else 1)
