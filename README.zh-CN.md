# browser-rd

**浏览器即客户端的自托管远程桌面。** 被控机运行一个 Python agent，控制端用手机/平板/电脑打开浏览器即可远程看屏、触控、打字、双向剪贴板。走局域网、Tailscale 或自己的 HTTPS 反代，无账号、无第三方中继、无遥测。

- 控制端：桌面 + 手机触控（手势、双指缩放、悬浮滚轮条、软键盘）
- 被控端：Linux X11（Xlib/XTEST）、Linux Wayland（xdg-desktop-portal ScreenCast + PipeWire，dotool/ydotool）、Windows 10（ctypes SendInput）
- 传输：基于 HTTP(S) 的 WebSocket；自带 token、可选 6 位确认码、自适应 JPEG/PNG 差分编码
- 手机竖屏/横屏自适应，全屏模式可用
- 多显示器：Linux X11（RandR）/ Windows 枚举显示器，工具栏切换，按显示器抓屏与输入/光标坐标映射
- Wayland（自动识别）：portal ScreenCast + PipeWire 抓屏，dotool/ydotool/wtype/wl-clipboard 输入与剪贴板（可回退 XWayland）
- 访问与运维：每设备独立 token（`--device-token LABEL=TOKEN`）、可选可轮转 JSONL 审计日志（`--audit`、`--audit-max-mb`、`--audit-keep`）、IPv6（`--ipv6`）、原生 TLS（`--tls-cert`/`--tls-key`，一键 `--tls-selfsigned`）、Caddy/Docker/pip 打包、`--version`
- 声音：Linux 用 `parec` 抓 PulseAudio/PipeWire monitor；Windows 用 ctypes 调 WASAPI loopback（无需额外依赖）

English: [README.md](README.md)

## 快速开始（被控端）

依赖：Python 3.10+、Pillow、numpy；Linux 还需要 `python-xlib`、`xclip`、`xdotool`、`ffmpeg`（可选 `opencv-python-headless` 加速编码）。

```bash
git clone https://github.com/<you>/browser-rd.git
cd browser-rd
cp config/devices.example.json config/devices.json   # 可选：/devices 设备列表
./deploy/install.sh                                   # Linux X11：安装 systemd --user 服务
# 或直接前台运行：
python3 agent.py            # 默认只监听 127.0.0.1:8797
python3 agent.py --lan      # 同时监听 0.0.0.0（仅可信局域网/Tailscale）
python3 agent.py --print-url  # 打印含 token 的访问链接（不写日志）
```

首次启动会自动生成 `~/.config/rd-agent/token`（权限 0600）。在控制端打开 `http://<地址>:8797/`，输入 token 后写入会话 cookie。Windows 10/11 用 `deploy\windows\install.ps1`。

部署模板与 TLS 配置见 [docs/SELF_HOSTING.md](docs/SELF_HOSTING.md)。

### 文件传输（需显式开启）

文件传输**默认关闭**，需要显式开启并限定白名单目录：

```bash
python3 agent.py --files --files-dir ~/rd-files            # 单个目录（默认 ~/rd-files）
python3 agent.py --files --files-dir ~/Downloads --files-dir ~/Documents --files-max-mb 512
# 或环境变量：RD_FILES=1 RD_FILES_DIRS="$HOME/Downloads:$HOME/Documents" RD_FILES_MAX_MB=512 python3 agent.py
```

开启后控制端工具栏会出现「文件」按钮：可浏览白名单目录、下载文件、上传文件（带进度条与覆盖确认）。默认单文件上传上限 256 MiB；文件名会清洗，拒绝目录穿越与符号链接逃逸，上传先写临时文件再原子替换。

## 安全默认值

- 默认只绑 `127.0.0.1:8797`；`--lan`（`RD_LAN=1`）开放 0.0.0.0，HTTP 明文仅限可信局域网/Tailscale
- 连接确认码默认开（`RD_CONFIRM=1`）；`--no-confirm` 可关（不推荐）
- 文件传输默认关（`--files` 开启），仅限 `--files-dir` 白名单目录，并有单文件大小上限
- 剪贴板联动可按方向关闭：`--no-clipboard`（全禁）、`--no-clipboard-read`（禁止读被控机剪贴板）、`--no-clipboard-write`（禁止控制端改写被控机剪贴板）
- 配置优先级 **CLI > 环境变量 > `~/.config/rd-agent/config.json`**，详见 [docs/CONFIG.md](docs/CONFIG.md)、[docs/PACKAGING.md](docs/PACKAGING.md) 与 `config/config.example.json`
- token 常量时间比较、失败限速、WS 消息上限 1 MiB
- WS 握手校验同源 Origin（或 `RD_ALLOWED_ORIGINS`）；`?token=` 只用于首次页面访问，WS 只用 HttpOnly 派生会话 cookie 或 `Authorization: Bearer`
- Cookie 不保存原始 token，HTTPS 反代下自动加 `Secure`
- `/api/ping` 只返回 `{"ok":true,"ver":"..."}`；启动日志不打印 token

## 剪贴板联动与 HTTPS

双向自动剪贴板联动使用 `navigator.clipboard`，浏览器只在 HTTPS 或 localhost 安全上下文中提供。纯 `http://<ip>:8797` 下可用工具栏「剪贴板」/按键面板「粘贴到远端」弹出粘贴框（粘贴即同步到被控机）；配置 HTTPS（Tailscale Serve 或自己的反代）后即可全自动联动。

## 限制（v0.5）

- Wayland 通过 xdg-desktop-portal ScreenCast + PipeWire 支持（需 PyGObject、GStreamer pipewiresrc；输入需 dotool/ydotool；光标已内嵌在画面中，不支持独立的全局光标位置/形状同步；无输入工具时回退 XWayland 仅能控制 X11 应用）
- Windows 以 Win10 实测为准；UAC 提权窗口/锁屏可能无法抓取；声音为系统输出回环（WASAPI loopback），采集的是默认播放设备上正在播放的声音
- 无内置公网中继/账号云/自动更新；公网暴露必须套 TLS（`--tls-selfsigned`、`--tls-cert`/`--tls-key` 或反向代理）

## 文档

- [docs/PROTOCOL.md](docs/PROTOCOL.md)、[docs/SELF_HOSTING.md](docs/SELF_HOSTING.md)、[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)、[docs/ROADMAP.md](docs/ROADMAP.md)、[docs/CONFIG.md](docs/CONFIG.md)
- [SECURITY.md](SECURITY.md)、[CONTRIBUTING.md](CONTRIBUTING.md)、[CHANGELOG.md](CHANGELOG.md)

## 测试

```bash
python3 -m py_compile agent.py
python3 tests/test_security.py
python3 tests/test_files.py
python3 tests/test_display.py
python3 tests/test_config.py
python3 tests/test_wayland.py
python3 tests/test_access.py
python3 tests/test_ops.py
python3 tests/test_audio.py
python3 tests/test_repo.py
python3 tests/ws_test.py http://127.0.0.1:8797
```

## 许可证

AGPL-3.0-or-later，见 [LICENSE](LICENSE)。
