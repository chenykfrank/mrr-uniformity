"""CLI and private bench configuration."""

import argparse
import json
import math
import sys
import tomllib
from ipaddress import IPv4Address, IPv4Interface
from pathlib import Path

from .instruments import LASER, SMU, probe

KEYS = {"laser_ip", "laser_port", "smu_ip", "smu_port", "local", "timeout"}


def parse_args(argv):
    parser = argparse.ArgumentParser(prog="mrr-check", description="只发送 *IDN?，检查微环测试台的仪器身份")
    parser.add_argument("--config", type=Path, help="TOML 文件，默认读取当前目录的 lab.toml")
    parser.add_argument("--laser-ip", help="TSL-570 IPv4")
    parser.add_argument("--laser-port", type=int, help="TSL-570 面板 Port Number")
    parser.add_argument("--smu-ip", help="2450 IPv4")
    parser.add_argument("--smu-port", type=int, help="2450 Raw Socket，默认 5025")
    parser.add_argument("--local", help="有线网卡 IPv4/前缀，例如 192.168.50.10/24")
    parser.add_argument("--timeout", type=float, help="每阶段超时秒数，默认 3")
    parser.add_argument("--only", choices=["laser", "smu"], help="仅测试一台仪器")
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    args = parser.parse_args(argv)
    path = args.config or Path("lab.toml")
    config = {"smu_port": 5025, "timeout": 3.0}
    try:
        if args.config or path.exists():
            with path.open("rb") as stream:
                config.update(tomllib.load(stream))
        unknown = config.keys() - KEYS
        if unknown:
            raise ValueError(f"未知配置项 {sorted(unknown)}")
        config.update({k: v for k, v in vars(args).items() if k in KEYS and v is not None})
        if not args.config and not path.exists() and sys.stdin.isatty():
            if args.only != "smu":
                if "laser_ip" not in config:
                    config["laser_ip"] = ask("TSL-570 IP")
                if "laser_port" not in config:
                    config["laser_port"] = int(ask("TSL-570 Port Number"))
            if args.only != "laser" and "smu_ip" not in config:
                config["smu_ip"] = ask("Keithley 2450 IP")
        endpoints, local = validate(config, args.only)
    except (OSError, ValueError, EOFError) as exc:
        parser.error(f"请检查仪器配置。{exc}")
    return endpoints, config["timeout"], local, args.json


def ask(label):
    print(f"{label} > ", file=sys.stderr, end="", flush=True)
    return input().strip()


def validate(config, only):
    timeout = config["timeout"]
    if type(timeout) not in (float, int) or not 0 < timeout <= 60 or not math.isfinite(timeout):
        raise ValueError("timeout 必须大于 0 且不超过 60 秒")
    local = None
    if "local" in config:
        if not isinstance(config["local"], str) or "/" not in config["local"]:
            raise ValueError("local 应为有线网卡的 IPv4/前缀")
        local = IPv4Interface(config["local"])
    endpoints = []
    for key, device in (("laser", LASER), ("smu", SMU)):
        if only and only != key:
            continue
        ip, port = config.get(f"{key}_ip"), config.get(f"{key}_port")
        if not isinstance(ip, str) or not ip:
            raise ValueError(f"缺少 {key}_ip，请填写仪器面板地址")
        addr = IPv4Address(ip)
        if addr.is_unspecified or addr.is_multicast or addr.is_reserved:
            raise ValueError(f"{addr} 不是有效的仪器地址")
        if local and (addr not in local.network or addr in {
            local.ip, local.network.network_address, local.network.broadcast_address
        }):
            raise ValueError(f"{addr} 不是 {local} 网段中的另一台有效主机")
        if type(port) is not int or not 1 <= port <= 65535:
            raise ValueError(f"{key}_port 必须是 1–65535 的整数，请核对面板")
        endpoints.append((device, ip, port))
    if len(endpoints) == 2 and endpoints[0][1] == endpoints[1][1]:
        raise ValueError("两台独立仪器的 IP 不能相同")
    return endpoints, local


def main(argv=None):
    endpoints, timeout, local, as_json = parse_args(argv)
    results = [probe(*endpoint, timeout, local) for endpoint in endpoints]
    if as_json:
        print(json.dumps(results, ensure_ascii=False, indent=2))
    else:
        for item in results:
            label = "PASS" if item["ok"] else "FAIL"
            detail = item.get("identity") or item["error"]
            source = f"本机 {item['source']} → " if "source" in item else ""
            print(f"[{label}] {item['device']}  {source}{item['ip']}:{item['port']}  "
                  f"{item['stage']}  {detail}  ({item['elapsed_ms']} ms)")
    return int(not all(item["ok"] for item in results))
