"""Temporary macOS DHCP configuration and unprivileged IDN retries."""

import argparse
import ipaddress
import plistlib
import re
import subprocess
import sys
import time
import tomllib
from pathlib import Path

from .cli import validate
from .instruments import LASER, SMU, probe


def mac(value):
    parts = value.lower().split(":")
    if len(parts) != 6 or not all(re.fullmatch("[0-9a-f]{1,2}", p) for p in parts):
        raise ValueError("无效的 MAC 地址")
    if int(parts[0], 16) & 1 or not any(int(p, 16) for p in parts):
        raise ValueError("需要单播 MAC 地址")
    return ":".join(p.zfill(2) for p in parts)


def plan(lab, settings):
    targets, local = validate(lab, None)
    nic = settings["interface"]
    if not re.fullmatch(r"en[1-9][0-9]*", nic):
        raise ValueError("请选择独立 USB 以太网卡")
    private = ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
    if not local or local.network.prefixlen != 24 or not any(
        local.ip in ipaddress.IPv4Network(net) for net in private
    ):
        raise ValueError("lab.toml 需要指定实验网私有 IPv4/24")
    if local.ip in (local.network.network_address, local.network.broadcast_address):
        raise ValueError("无效的服务器地址")
    laser, smu = targets
    clients = {SMU: mac(settings["smu_mac"])}
    start = ipaddress.IPv4Address(smu[1])
    end = start
    if settings["laser_auto"] is True:
        clients[LASER] = mac(settings["laser_mac"])
        end += 1
        if end in (local.ip, local.network.broadcast_address) or str(end) == laser[1]:
            raise ValueError("源表 IP 后需预留一个空闲地址")
    elif settings["laser_auto"] is not False:
        raise ValueError("laser_auto 必须是布尔值")
    if len({mac(settings["adapter_mac"]), *clients.values()}) != len(clients) + 1:
        raise ValueError("网卡及仪器的 MAC 地址不能相同")
    cfg = {
        "dhcp_enabled": [nic], "bootp_enabled": False, "relay_enabled": False,
        "detect_other_dhcp_server": [nic], "allow": list(clients.values()),
        "dhcp_ignore_client_identifier": True, "use_server_config_for_dhcp_options": False,
        "Subnets": [{
            "name": "MRR", "net_address": str(local.network.network_address),
            "net_mask": str(local.netmask), "net_range": [str(start), str(end)],
            "allocate": True, "lease_min": 1800, "lease_max": 1800,
        }],
    }
    return cfg, targets, local, clients


def guard(settings, local, ifconfig, routes):
    nic = settings["interface"]
    block = next((s for s in re.split(r"(?m)(?=^\w+: flags=)", ifconfig)
                  if s.startswith(nic + ": flags=")), "")
    if ("ether " + mac(settings["adapter_mac"]) not in block or
            "status: active" not in block or "baseT" not in block):
        raise ValueError("USB 网卡硬件地址或物理连接不符")
    if re.search(r"(?m)^default\s+.*\s" + nic + r"\s", routes):
        raise ValueError("不能在默认出口启动 DHCP")
    if any(not ipaddress.IPv4Address(a).is_link_local for a in re.findall(r"inet ([\d.]+)", block)):
        raise ValueError("网卡已有非自分配地址，请先检查是否接入了其他网络")
    for addr, mask in re.findall(r"inet ([\d.]+) netmask (0x[0-9a-f]+)", ifconfig):
        subnet = ipaddress.IPv4Network((addr, int(mask, 16).bit_count()), strict=False)
        if local.network.overlaps(subnet):
            raise ValueError("实验网与现有网络重叠")


def leases(raw, clients, pool):
    assigned = {}
    for block in re.findall(r"\{([^{}]+)\}", raw):
        fields = dict(re.findall(r"(?m)^\s*(\w+)=(\S+)", block))
        address = fields.get("ip_address")
        if address not in pool:
            continue
        try:
            hardware = mac(fields["hw_address"].split(",", 1)[-1])
            if int(fields["lease"], 0) <= time.time():
                continue
        except (ValueError, KeyError):
            continue
        for device, allowed in clients.items():
            if hardware == allowed:
                assigned[device] = address
    return assigned


def retry(cfg, targets, local, clients):
    pool = cfg["Subnets"][0]["net_range"]
    pending = {device: (ip, port) for device, ip, port in targets}
    path = Path("/var/db/dhcpd_leases")
    for attempt in range(40):
        if not pending:
            break
        if len(clients) > 1:
            try:
                dynamic = leases(path.read_text(errors="replace"), clients, pool)
            except OSError:
                dynamic = {}
        else:
            dynamic = {SMU: pool[0]}
        for device, (ip, port) in list(pending.items()):
            if device in clients and device not in dynamic:
                continue
            dest = dynamic.get(device, ip)
            result = probe(device, dest, port, 1.5, local)
            if result["ok"]:
                print(f"[PASS] {dest}:{port}  {result['identity']}", flush=True)
                del pending[device]
            elif attempt in (0, 5, 15, 39):
                print(f"[等待] {device.name} {dest}  {result['error']}", flush=True)
        if pending:
            time.sleep(3)
    if pending:
        print("尚未确认", ", ".join(d.name for d in pending), "。请核对面板 IP 和 LAN 灯。")
        return 1
    print("两台仪器身份检查通过。请保持窗口打开，结束实验后按 Ctrl+C。")
    return 0


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--prepare", type=Path)
    parser.add_argument("--retry", action="store_true")
    args = parser.parse_args()
    lab = tomllib.loads(Path("lab.toml").read_text())
    settings = tomllib.loads(Path("lab-dhcp.toml").read_text())
    cfg, targets, local, clients = plan(lab, settings)
    if args.retry:
        return retry(cfg, targets, local, clients)
    guard(settings, local, subprocess.check_output(["/sbin/ifconfig", "-a"], text=True),
          subprocess.check_output(["/usr/sbin/netstat", "-rn", "-f", "inet"], text=True))
    if args.prepare:
        with args.prepare.open("xb") as stream:
            plistlib.dump(cfg, stream)
    print(settings["interface"], local.ip, local.netmask)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (KeyError, OSError, ValueError, subprocess.CalledProcessError) as exc:
        sys.exit(f"DHCP 检查失败。{exc}")
    except KeyboardInterrupt:
        sys.exit(130)
