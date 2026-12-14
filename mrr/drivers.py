"""Persistent, single-request-at-a-time LAN drivers for a TSL-570 and a 2450."""

import math
import socket
import time
from contextlib import contextmanager

from .instruments import identify, read_line


class StopRun(RuntimeError):
    """The bench is not ready or a measurement would be invalid."""


def require(condition, message):
    if not condition:
        raise StopRun(message)


def number(value):
    n = float(value)
    require(math.isfinite(n) and abs(n) < 1e30, f"非有限数或仪器溢出 {value!r}")
    return n


class Session:
    def __init__(self, sock, device, timeout, log):
        self.sock, self.device, self.timeout, self.log = sock, device, timeout, log

    def write(self, command):
        # A failed trace must not prevent an emergency output-off command.
        if command not in (":OUTP OFF", "smu.source.output = smu.OFF"):
            self.log(self.device.name, ">", command)
        self.sock.settimeout(self.timeout)
        self.sock.sendall(command.encode("ascii") + self.device.terminator)
        if command in (":OUTP OFF", "smu.source.output = smu.OFF"):
            self.log(self.device.name, ">", command)

    def ask(self, command):
        self.write(command)
        try:
            raw = read_line(self.sock, self.device.terminator, time.monotonic() + self.timeout)
        except (OSError, ValueError) as exc:
            raise StopRun(f"{self.device.name} {command} 应答失败，{exc}") from exc
        if command == "*IDN?":
            result = identify(self.device, raw)
        else:
            result = raw.decode("ascii").strip()
            require(result.isprintable() and result, f"{command} 应答异常")
        self.log(self.device.name, "<", result)
        return result


@contextmanager
def connect(endpoint, local, timeout, log):
    device, ip, port = endpoint
    source = (str(local.ip), 0) if local else None
    with socket.create_connection((ip, port), timeout, source_address=source) as sock:
        yield Session(sock, device, timeout, log)


class TSL570:
    def __init__(self, io):
        self.io = io
        self.identity = io.ask("*IDN?")
        mode = number(io.ask(":SYST:COMM:COD?"))
        require(mode in (0, 1), "未知激光器命令模式")
        self.scpi = mode == 1
        self.initial_nm = self.wavelength()
        self.unit = number(io.ask(":POW:UNIT?"))
        require(self.unit in (0, 1), "未知激光器功率单位")
        self.power_dbm = self.dbm(io.ask(":POW?"))

    def dbm(self, raw):
        p = number(raw)
        if self.unit == 1:
            require(p > 0, "监测功率非正，请检查激光器和快门")
            return 10 * math.log10(p)
        return p

    def wavelength(self, bound=None):
        command = ":WAV?"
        if bound is not None:
            require(bound in ("MIN", "MAX"), "未知波长边界")
            command = f":WAV? {bound}" if self.scpi else f":WAV:{bound}?"
        nm = number(self.io.ask(command)) * (1e9 if self.scpi else 1)
        require(500 < nm < 3000, f"波长单位异常，读到 {nm} nm")
        return nm

    def ready(self):
        require(number(self.io.ask(":WAV:SWE?")) == 0, "激光器已有扫描或正在等待触发")
        require(number(self.io.ask(":POW:STAT?")) == 1, "激光输出未开启，请先核对光路及面板功率")
        require(number(self.io.ask(":POW:UNIT?")) == self.unit, "面板功率单位发生变化")
        require(abs(self.dbm(self.io.ask(":POW?")) - self.power_dbm) < 0.011,
                "面板功率设定发生变化")

    def tune(self, nm, settle):
        suffix = "nm" if self.scpi else ""
        self.io.write(f":WAV {nm:.4f}{suffix}")
        # Legacy firmware can return 0 immediately while the laser is tuning.
        deadline = time.monotonic() + self.io.timeout
        while True:
            done = number(self.io.ask("*OPC?"))
            if done == 1:
                break
            require(done == 0, f"调谐状态异常 {done}")
            remaining = deadline - time.monotonic()
            require(remaining > 0, f"调谐到 {nm} nm 超时")
            time.sleep(min(0.02, remaining))
        time.sleep(settle)
        readback = self.wavelength()
        require(abs(readback - nm) <= 0.00015, f"设定 {nm} nm，回读 {readback} nm")
        return round(readback, 5)

    def monitor(self):
        return self.dbm(self.io.ask(":POW:ACT?"))


READ_SCPI = ':READ? "defbuffer1", READ, SOUR, SOURSTAT'
READ_TSP = ('local i = smu.measure.read(defbuffer1) '
            'print(string.format("%.9g,%.9g,%d", i, defbuffer1.sourcevalues[defbuffer1.n], '
            'defbuffer1.sourcestatuses[defbuffer1.n]))')
BIAS_TOLERANCE_V = 0.001


def parse_sample(reply, bias, limit):
    """Check the measured voltage and source status of the same current sample."""
    fields = reply.split(",")
    require(len(fields) == 3, "2450 缺少同次电流、源电压回读或源状态")
    value, voltage, flags = map(number, fields)
    # Keithley 2450 source status: output on (128), measured source (8), optional sense (64).
    require(flags in (136, 200), f"2450 源状态异常，检查限流、保护、输出及源回读，状态 {flags}")
    require(abs(value) < 0.5 * limit, f"达到限流值的 50%，停止测量，读数 {value:.6g} A")
    require(abs(voltage - bias) <= BIAS_TOLERANCE_V,
            f"源电压偏差超过 1 mV，设定 {bias:.6g} V，实测 {voltage:.7g} V，电流 {value:.6g} A")
    return value, voltage


class K2450:
    def __init__(self, io):
        self.io = io
        self.identity = io.ask("*IDN?")
        self.lang = io.ask("*LANG?").strip('"').upper()
        require(self.lang in ("SCPI", "TSP"), "2450 请使用原生 SCPI 或 TSP，不支持 2400 仿真")
        self.tsp = self.lang == "TSP"

    def query(self, scpi, tsp):
        return self.io.ask(f"print({tsp})" if self.tsp else scpi).strip('"').upper()

    def flag(self, scpi, tsp):
        value = self.query(scpi, tsp)
        if value in ("ON", "TRUE"):
            return True
        if value in ("OFF", "FALSE"):
            return False
        n = number(value)
        require(n in (0, 1), f"异常状态 {value}")
        return bool(n)

    def on(self):
        return self.flag(":OUTP?", "smu.source.output")

    def voltage(self):
        return number(self.query(":SOUR:VOLT?", "smu.source.level"))

    def limit(self):
        return number(self.query(":SOUR:VOLT:ILIM?", "smu.source.ilimit.level"))

    def error_count(self):
        count = number(self.query(":SYST:ERR:COUN?", "eventlog.getcount(eventlog.SEV_ERROR)"))
        require(count.is_integer() and count >= 0, "2450 错误计数异常")
        return int(count)

    def verify_functions(self):
        if self.tsp:
            valid = self.flag("", "smu.source.func == smu.FUNC_DC_VOLTAGE") and \
                self.flag("", "smu.measure.func == smu.FUNC_DC_CURRENT") and \
                self.flag("", "smu.measure.unit == smu.UNIT_AMP")
        else:
            valid = (self.query(":SOUR:FUNC?", "") in ("VOLT", "VOLTAGE")
                     and self.query(":SENS:FUNC?", "") in ("CURR", "CURR:DC", "CURRENT")
                     and self.query(":SENS:CURR:UNIT?", "") in ("A", "AMP", "AMPERE"))
        require(valid, "2450 必须为源电压、测电流，读数单位为 A")
        count = number(self.query(":SENS:COUN?", "smu.measure.count"))
        require(count == 1, "请将 2450 的 Measure Count 设置为 1")

    def set_bias(self, volts, amps):
        require(not self.on(), "设置前请先关闭 2450 输出")
        require(volts == 0 and 0 < amps <= 10e-6, "必须从零偏开始，限流不超过 10 µA")
        pending = self.error_count()
        require(not pending, f"2450 设置前已有 {pending} 条错误，请先检查事件日志和远程错误队列")
        commands = (
            ["smu.source.func = smu.FUNC_DC_VOLTAGE", "smu.measure.func = smu.FUNC_DC_CURRENT",
             "smu.measure.unit = smu.UNIT_AMP", "smu.measure.count = 1",
             "smu.measure.autorange = smu.ON", f"smu.source.level = {volts:.9g}",
             "smu.source.range = 2", f"smu.source.ilimit.level = {amps:.9g}",
             "smu.source.readback = smu.ON"]
            if self.tsp else
            [":SOUR:FUNC VOLT", ':SENS:FUNC "CURR"', ":SENS:CURR:UNIT AMP", ":SENS:COUN 1",
             ":SENS:CURR:RANG:AUTO ON", f":SOUR:VOLT {volts:.9g}",
             ":SOUR:VOLT:RANG 2", f":SOUR:VOLT:ILIM {amps:.9g}", ":SOUR:VOLT:READ:BACK ON"]
        )
        for command in commands:
            self.io.write(command)
        self.verify_functions()
        require(self.flag(":SOUR:VOLT:READ:BACK?", "smu.source.readback"), "无法确认源电压回读已启用")
        self.verify_bias(volts, amps)
        if self.tsp:
            require(number(self.io.ask("print(eventlog.getcount(eventlog.SEV_ERROR))")) == 0,
                    "2450 有错误事件，请检查面板")
        else:
            error = self.io.ask(":SYST:ERR?")
            require(number(error.split(",")[0]) == 0, f"2450 设置错误 {error}")

    def level(self, volts, limit):
        require(abs(volts) <= 0.5, "超出本次 I–V 的 ±0.5 V 范围")
        self.io.write(f"smu.source.level = {volts:.9g}" if self.tsp else f":SOUR:VOLT {volts:.9g}")
        self.verify_bias(volts, limit)

    def output(self, enabled):
        state = "ON" if enabled else "OFF"
        self.io.write(f"smu.source.output = smu.{state}" if self.tsp else f":OUTP {state}")
        require(self.on() == enabled, f"无法确认源表输出 {state}")

    def verify_bias(self, volts, amps):
        require(abs(self.voltage() - volts) < 1e-5, "源表偏压回读与目标不符")
        require(math.isclose(self.limit(), amps, rel_tol=1e-5, abs_tol=1e-12),
                "源表限流回读与目标不符")

    def sample(self, bias, limit):
        require(self.on(), "源表输出已关闭")
        reply = self.io.ask(READ_TSP if self.tsp else READ_SCPI)
        value, voltage = parse_sample(reply, bias, limit)
        tripped = self.flag(":SOUR:VOLT:ILIM:TRIP?", "smu.source.ilimit.tripped")
        require(not tripped, f"触发限流，读数 {value:.6g} A")
        return value, voltage
