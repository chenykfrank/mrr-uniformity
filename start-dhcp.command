#!/bin/bash
# Dedicated, isolated bench LAN. Run as the logged-in user, not as root.
set -eu
cd "$(dirname "$0")"
umask 077
if [ "$(id -u)" = 0 ]; then echo "请以普通用户身份启动。"; exit 1; fi
python="$(command -v python3)"
if ! "$python" -c 'import tomllib' 2>/dev/null; then
    echo "需要 Python 3.11 或更新版本。"
    exit 1
fi
tmp="$(/usr/bin/mktemp -d /private/tmp/mrr-dhcp.XXXXXXXX)"
changed=no
checker=""
cleanup() {
    trap - EXIT
    trap '' INT TERM HUP
    if [ -n "$checker" ]; then
        kill "$checker" 2>/dev/null || true
        wait "$checker" 2>/dev/null || true
    fi
    if [ "$changed" = yes ] && /sbin/ifconfig "$nic" | /usr/bin/grep -Fq "inet $addr "; then
        echo "恢复 $nic 的 DHCP 客户端设置。"
        /usr/bin/sudo /usr/sbin/ipconfig set "$nic" DHCP || echo "请在系统设置中将该 USB 网卡恢复为使用 DHCP。"
    fi
    /bin/rm -f "$tmp/server.plist"
    /bin/rmdir "$tmp"
}
trap cleanup EXIT
trap 'exit 130' INT TERM HUP
params="$("$python" -m mrr.bench --prepare "$tmp/server.plist")"
read -r nic addr mask <<< "$params"
/usr/bin/plutil -lint "$tmp/server.plist"
echo "仅在 $nic 临时提供仪器 DHCP。服务器 $addr，掩码 $mask。"
if [ "${1:-}" = "--check" ]; then echo "预检通过，未更改网络。"; exit 0; fi
if [ -e /etc/bootptab ] || /usr/bin/pgrep -x bootpd >/dev/null; then
    echo "系统已有地址绑定或 DHCP 服务，已停止，未更改网络。"
    exit 1
fi
echo "仅限独立交换机，网线只接 Mac、2450 和 TSL-570。不得接入实验室上联或路由器。"
read -r -p "确认接线并启动请按回车，取消按 Ctrl+C。" answer
[ -z "$answer" ] || exit 1
/usr/bin/sudo -v
"$python" -m mrr.bench >/dev/null
changed=yes
/usr/bin/sudo /usr/sbin/ipconfig set "$nic" MANUAL "$addr" "$mask"
for i in {1..10}; do
    if /sbin/ifconfig "$nic" | /usr/bin/grep -Fq "inet $addr "; then break; fi
    sleep 1
done
if ! /sbin/ifconfig "$nic" | /usr/bin/grep -Fq "inet $addr "; then
    echo "未能设置服务器地址，已停止。"
    exit 1
fi
echo "请让源表选择 Auto 并按 Apply Settings。保持窗口打开，按 Ctrl+C 停止。"
"$python" -u -m mrr.bench --retry &
checker=$!
/usr/bin/sudo /usr/libexec/bootpd -d -i "$nic" -f "$tmp/server.plist"
