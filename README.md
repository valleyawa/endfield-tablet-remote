# 终末地跟跑 · 平板视频遥控

游戏在电脑上跑，攻略视频在平板上放。用键盘热键 / 鼠标侧键隔空控制平板视频，
手不用离开键鼠。

通过 adb 给平板发送媒体按键，不注入游戏进程、不修改任何游戏文件。

## 功能

| 输入 | 效果 |
|---|---|
| `Alt + Q` | 平板视频后退 5 秒 |
| `Alt + E` | 平板视频前进 5 秒 |
| 鼠标侧键（默认 XButton2） | 平板视频暂停 / 播放 |

## 环境要求

- Windows 10 / 11
- Python 3.8+（零第三方依赖，只用标准库 `ctypes`）
- Android 平板，开启 USB 调试并授权
- adb（MuMu 模拟器自带的也可，程序会自动搜索）

## 快速开始

```powershell
# 1) 确认平板连上
adb devices

# 2) 看当前热键映射
python tablet_hotkeys.py --list

# 3) 验证 adb 链路（会真的让平板暂停/前进/后退各一次）
python tablet_hotkeys.py --test

# 4) 正式运行
python tablet_hotkeys.py --send
```

### 用桌面快捷方式（推荐）

```powershell
powershell -ExecutionPolicy Bypass -File .\install_shortcut.ps1
```

会在桌面生成「终末地平板遥控」快捷方式。双击后自动请求管理员权限（UAC），允许即启动。

## 为什么需要管理员权限

有些游戏以管理员级别运行。Windows 的 UIPI（用户界面特权隔离）规则下，
**低权限进程的键盘钩子收不到发往高权限窗口的按键**，表现为「桌面上能收到、游戏里收不到」。

程序启动时会自检并提示当前权限级别。

## 侧键换一颗

鼠标左侧拇指位通常有前后两颗键：

```powershell
# 先确认你按的是哪一颗（只监听，不发指令）
python tablet_hotkeys.py --detect-side-button

# 换成 XButton1
python tablet_hotkeys.py --send --map "alt+q=21" --map "alt+e=22" --map "xbutton1=85"
```

## 可用参数

```
--send                真的发 adb（不加只打印）
--dry-run             只打印，不执行 adb
--test                依次发送所有动作，验证链路
--list                打印热键映射
--map "alt+q=21"      自定义映射，可多次给
--detect-side-button  侧键检测模式
--no-block            热键也传给游戏（默认拦下）
--debounce-ms 200     同一键去抖窗口
--adb PATH            指定 adb.exe
--serial SERIAL       指定设备（多设备时必填）
```

## 实现说明

### 三条输入监听通道

同时装上、按需互补，同一次按键在 40~50ms 窗口内自动去重：

1. **低级钩子** `WH_KEYBOARD_LL` / `WH_MOUSE_LL` —— 首选，能拿到按下/抬起
2. **Raw Input** `RIDEV_INPUTSINK` —— 钩子被安全软件过滤时的兜底，游戏独占输入也能收到
3. **GetAsyncKeyState 轮询**（见 `mouse_side_button_test.py --backend poll`）—— 完全不装钩子

### 平板按键码的选择

在 B 站客户端上用 `dumpsys media_session` 读播放位置实测：

| keyevent | 效果 |
|---|---|
| `21` DPAD_LEFT | 后退，中段稳定 **−5.00s** |
| `22` DPAD_RIGHT | 前进，稳定 **+5.00s** |
| `85` MEDIA_PLAY_PAUSE | 播放/暂停切换 |

值得注意的是：看着最像「快退/快进」的 `MEDIA_REWIND(89)` / `MEDIA_FAST_FORWARD(90)`
在该播放器上**无响应**；`MEDIA_NEXT(87)` / `MEDIA_PREVIOUS(88)` 是「下一段/上一段」，
会直接跳几百秒。所以实际用的是方向键码。

视频在开头时按后退不会移动，属正常边界行为。

### 中文乱码

控制台默认用系统旧代码页（GBK）解码 Python 的 UTF-8 输出，会乱码。启动器里统一成 UTF-8：

```powershell
chcp 65001
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
$env:PYTHONIOENCODING = 'utf-8'
$env:PYTHONUTF8 = '1'
```

Python 端另有 `sys.stdout.reconfigure(encoding="utf-8")` 兜底。

**注意**：`launch_hotkeys.ps1` 必须保存为 **UTF-8 with BOM**，否则 PowerShell 5.1
会按 ANSI 读取而报语法错误。

## 排错

| 现象 | 处理 |
|---|---|
| 游戏里按热键没反应 | 确认窗口显示 `权限 = 管理员 ✓` |
| 侧键没反应 | 跑 `--detect-side-button`；检测不到就去鼠标驱动把侧键改回「前进/后退」 |
| 平板没反应 | 跑 `--test` 验证 adb 链路 |
| 找不到 adb | `--adb "路径\adb.exe"` |
| 多个设备 | `--serial` 指定 |
| 中文乱码 | 用 Windows Terminal，或确认启动器为 UTF-8 with BOM |

## 文件

| 文件 | 说明 |
|---|---|
| `tablet_hotkeys.py` | 主程序 |
| `launch_hotkeys.ps1` | 启动器（提权 + 编码修正 + 日志） |
| `install_shortcut.ps1` | 生成桌面快捷方式 |
| `overlay_hud.py` | 悬浮窗版（在游戏上层显示按键，可选） |
| `mouse_side_button_test.py` | 无界面监听测试，含 `--diagnose` 环境自检 |
| `test_hotkeys.py` | 热键匹配/去抖/吞键单测 |
| `test_raw_input.py` | Raw Input 解析与去重单测 |
| `test_end_to_end.py` | adb 链路 + 监听→发送全链路测试 |

## 免责声明

仅供个人在本地使用。请自行确认符合你所使用游戏与平台的服务条款。
本项目不包含任何绕过、修改或干扰反作弊机制的功能。

## License

MIT