#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# 一键安装被控端（Linux X11，systemd --user）
#   ./deploy/install.sh [设备ID] [设备名] [--lan|--no-lan] [--confirm|--no-confirm] [--dry-run]
#   默认安全：只监听 127.0.0.1（RD_LAN=0）、连接需确认码（RD_CONFIRM=1）
#   --lan 开放局域网 0.0.0.0；--no-confirm 关闭确认码（仅 token，不推荐）
set -euo pipefail

usage() {
  cat <<'USAGE'
用法: deploy/install.sh [设备ID] [设备名] [选项]
  --lan          监听 0.0.0.0 开放局域网（默认关闭，只绑 127.0.0.1）
  --no-lan       只监听 127.0.0.1（默认）
  --confirm      连接需屏上 6 位确认码（默认开启）
  --no-confirm   关闭确认码（仅 token 鉴权，不推荐）
  --files        开启文件传输（白名单目录默认 ~/rd-files）
  --files-dir D  指定文件传输白名单目录（可重复，隐含 --files）
  --audit        开启本地 JSONL 审计日志（~/.cache/rd-agent/audit.log）
  --backend M    抓屏/输入后端：auto|x11|wayland（默认 auto）
  --ipv6         监听 IPv6（::）
  --device-token LABEL=TOKEN  配置每设备独立 token（可重复）
  --dry-run      只打印将生成的 systemd unit，不写文件、不安装
  -h, --help     显示帮助
USAGE
}

HERE="$(cd "$(dirname "$0")/.." && pwd)"
ID=""
NAME=""
LAN=0
CONFIRM=1
DRY=0
FILES=0
FILES_DIRS=""
AUDIT=0
BACKEND=""
IPV6=0
DEVICE_TOKENS=""
while [ $# -gt 0 ]; do
  case "$1" in
    --lan) LAN=1 ;;
    --no-lan) LAN=0 ;;
    --confirm) CONFIRM=1 ;;
    --no-confirm) CONFIRM=0 ;;
    --files) FILES=1 ;;
    --files-dir)
      [ $# -ge 2 ] || { echo "--files-dir 需要目录参数" >&2; exit 2; }
      FILES=1
      if [ -z "$FILES_DIRS" ]; then FILES_DIRS="$2"; else FILES_DIRS="$FILES_DIRS:$2"; fi
      shift ;;
    --audit) AUDIT=1 ;;
    --backend)
      [ $# -ge 2 ] || { echo "--backend 需要参数（auto|x11|wayland）" >&2; exit 2; }
      BACKEND="$2"; shift ;;
    --ipv6) IPV6=1 ;;
    --device-token)
      [ $# -ge 2 ] || { echo "--device-token 需要 LABEL=TOKEN 参数" >&2; exit 2; }
      if [ -z "$DEVICE_TOKENS" ]; then DEVICE_TOKENS="$2"; else DEVICE_TOKENS="$DEVICE_TOKENS,$2"; fi
      shift ;;
    --dry-run) DRY=1 ;;
    -h|--help) usage; exit 0 ;;
    --*) echo "未知选项: $1" >&2; usage >&2; exit 2 ;;
    *)
      if [ -z "$ID" ]; then ID="$1"
      elif [ -z "$NAME" ]; then NAME="$1"
      else echo "多余的位置参数: $1" >&2; exit 2
      fi ;;
  esac
  shift
done
ID="${ID:-$(hostname)}"
NAME="${NAME:-$(hostname)}"

unit() {
  EXTRA=""
  if [ "$FILES" = "1" ]; then EXTRA="${EXTRA}Environment=RD_FILES=1
"; fi
  if [ -n "$FILES_DIRS" ]; then EXTRA="${EXTRA}Environment=RD_FILES_DIRS=$FILES_DIRS
"; fi
  if [ "$AUDIT" = "1" ]; then EXTRA="${EXTRA}Environment=RD_AUDIT=1
"; fi
  if [ -n "$BACKEND" ]; then EXTRA="${EXTRA}Environment=RD_BACKEND=$BACKEND
"; fi
  if [ "$IPV6" = "1" ]; then EXTRA="${EXTRA}Environment=RD_IPV6=1
"; fi
  if [ -n "$DEVICE_TOKENS" ]; then EXTRA="${EXTRA}Environment=RD_DEVICE_TOKENS=$DEVICE_TOKENS
"; fi
  cat <<UNIT
[Unit]
Description=browser-rd agent（8797 · $NAME）
After=graphical-session.target network-online.target
Wants=graphical-session.target

[Service]
Type=simple
Environment=DISPLAY=:0
Environment=XAUTHORITY=%h/.Xauthority
Environment=RD_CONFIRM=$CONFIRM
Environment=RD_LAN=$LAN
Environment=RD_ID=$ID
Environment=RD_NAME=$NAME
${EXTRA}WorkingDirectory=$HERE
# 开机时本服务可能早于 Xorg/GNOME 就绪：先等 :0 套接字出现（最多 90s，agent 本身也有自动重连兜底）
ExecStartPre=/bin/sh -c 'for i in \$(seq 1 90); do [ -e /tmp/.X11-unix/X0 ] && [ -f "\$HOME/.Xauthority" ] && exit 0; sleep 1; done; exit 0'
ExecStart=/usr/bin/python3 $HERE/agent.py
Restart=always
RestartSec=3

[Install]
WantedBy=default.target
UNIT
}

if [ "$DRY" = "1" ]; then
  unit
  exit 0
fi

echo "== 安装依赖（python-xlib / pillow / numpy）"
python3 -m pip install --quiet --user python-xlib pillow numpy opencv-python-headless 2>/dev/null || true
command -v ffmpeg xclip xdotool >/dev/null || echo "!! 缺 ffmpeg/xclip/xdotool 之一，请 apt install ffmpeg xclip xdotool"

mkdir -p ~/.config/rd-agent
if [ ! -f ~/.config/rd-agent/token ]; then
  python3 -c "import secrets; print(secrets.token_urlsafe(24))" > ~/.config/rd-agent/token
  chmod 600 ~/.config/rd-agent/token
fi
echo "token 文件: ~/.config/rd-agent/token（不在日志中显示；用 agent.py --print-url 生成含 token 链接）"

mkdir -p ~/.config/systemd/user
unit > ~/.config/systemd/user/rd-agent.service

systemctl --user daemon-reload
systemctl --user enable --now rd-agent
sleep 2
systemctl --user --no-pager status rd-agent | head -12
