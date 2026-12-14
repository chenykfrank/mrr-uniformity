"""Bounded, read-only identification over raw TCP sockets."""

import re
import socket
import time
from dataclasses import dataclass
from ipaddress import IPv4Interface


@dataclass(frozen=True)
class Device:
    name: str
    vendor: str
    model: str
    terminator: bytes


LASER = Device("Santec TSL-570", r"SANTEC", r"TSL-?570", b"\r")
SMU = Device("Keithley 2450", r"KEITHLEY(?: INSTRUMENTS(?: INC\.?)?)?", r"(?:MODEL )?2450", b"\n")


def identify(device: Device, line: bytes) -> str:
    """Validate the four IDN fields. Keep serial numbers out of reports."""
    try:
        text = line.decode("ascii")
    except UnicodeDecodeError:
        raise ValueError("应答含非 ASCII 字节，请核对端口") from None
    fields = [part.strip() for part in text.split(",", 3)]
    if len(fields) != 4 or not all(fields) or not text.isprintable():
        raise ValueError("身份应答格式异常，预期厂商、型号、序列号、固件版本")
    vendor, model, _, firmware = fields
    if not (re.fullmatch(device.vendor, vendor, re.I) and re.fullmatch(device.model, model, re.I)):
        raise ValueError(f"身份不匹配，收到 {vendor[:60]} / {model[:40]}，请核对 IP 和型号")
    return f"{vendor} / {model} / FW {firmware}"


def read_line(sock: socket.socket, terminator: bytes, deadline: float) -> bytes:
    data = bytearray()
    while len(data) < 1024:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError
        sock.settimeout(remaining)
        chunk = sock.recv(1024 - len(data))
        if not chunk:
            raise ValueError("对端在完整应答前关闭连接，请核对端口和命令模式")
        data.extend(chunk)
        line, sep, _ = data.partition(terminator)
        if sep:
            return bytes(line).removesuffix(b"\r")
    raise ValueError("身份应答过长或缺少结束符")


def probe(device: Device, ip: str, port: int, timeout: float, local: IPv4Interface | None) -> dict:
    result = {"device": device.name, "ip": ip, "port": port, "ok": False, "stage": "TCP"}
    start = time.monotonic()
    source = (str(local.ip), 0) if local else None
    try:
        with socket.create_connection((ip, port), timeout, source_address=source) as sock:
            result["source"] = sock.getsockname()[0]
            result["stage"] = "IDN"
            sock.sendall(b"*IDN?" + device.terminator)
            line = read_line(sock, device.terminator, time.monotonic() + timeout)
            result["identity"] = identify(device, line)
            result["ok"] = True
    except TimeoutError:
        if result["stage"] == "TCP":
            result["error"] = "连接超时，请检查有线网卡、IP、掩码和路由"
        else:
            result["error"] = "已建立 TCP，身份查询超时，请检查端口、命令模式和其他控制软件"
    except ConnectionRefusedError:
        result["error"] = "连接被拒绝，请核对端口和 LAN 服务"
    except PermissionError:
        result["error"] = "系统不允许网络访问，请检查终端的本地网络权限或运行环境限制"
    except (ValueError, OSError) as exc:
        result["error"] = str(exc)
    result["elapsed_ms"] = round((time.monotonic() - start) * 1000, 1)
    return result
