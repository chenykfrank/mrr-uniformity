"""Deterministic in-memory test bench. Exercises the real framing and drivers."""

import math
import random

from .drivers import READ_SCPI, READ_TSP, Session
from .instruments import LASER, SMU


class Socket:
    def __init__(self, term, respond):
        self.term = term
        self.respond = respond
        self.pending = b""

    def settimeout(self, seconds):
        pass

    def sendall(self, data):
        assert data.endswith(self.term) and not self.pending, data
        result = self.respond(data[:-1].decode("ascii"))
        if result is not None:
            self.pending = str(result).encode("ascii") + self.term

    def recv(self, size):
        if not self.pending:
            raise TimeoutError("No simulated response")
        n = min(size, 7)  # force fragmented TCP reads
        chunk, self.pending = self.pending[:n], self.pending[n:]
        return chunk


class Bench:
    def __init__(self, x, *, forward=1, tsp=False, scpi=True):
        self.x, self.forward, self.tsp, self.scpi = x, forward, tsp, scpi
        self.center = (x[0]+x[-1])/2
        self.nm = self.center + (x[-1]-x[0])/5
        self.on = self.trip = False
        self.voltage, self.limit, self.power = 0, 1e-3, -5
        self.rng = random.Random(5702450)
        self.iteration = 0
        self.history = []

    def sessions(self):
        def log(*parts):
            if parts[1] == ">":
                self.history.append(parts[2])
        return (Session(Socket(b"\r", self.laser), LASER, 3, log),
                Session(Socket(b"\n", self.smu), SMU, 3, log))

    def laser(self, cmd):
        if cmd in (":WAV? MIN", ":WAV? MAX", ":WAV:MIN?", ":WAV:MAX?"):
            assert cmd.startswith(":WAV? ") == self.scpi
            return (1260 if "MIN" in cmd else 1360) * (1e-9 if self.scpi else 1)
        if cmd.startswith(":WAV "):
            assert cmd.endswith("nm") == self.scpi
            self.nm = float(cmd.split()[1].removesuffix("nm"))
            if self.nm == self.x[0]:
                self.iteration += 1
            return
        return {"*IDN?": "SANTEC,TSL-570,SYNTHETIC,sim",
                ":SYST:COMM:COD?": int(self.scpi), ":WAV?": self.nm * (1e-9 if self.scpi else 1),
                ":POW:UNIT?": 0, ":POW?": self.power, ":POW:ACT?": self.power,
                ":WAV:SWE?": 0, ":POW:STAT?": 1, "*OPC?": 1}[cmd]

    def reading(self):
        assert self.on
        delta = self.nm - self.center - 0.02*max(self.iteration-1, 0)
        offset = (delta + 3.4) % 6.8 - 3.4
        shape = math.exp(-(delta/27)**2) / (1 + (offset/0.22)**2)
        photo = 40e-9 + 1.1e-6*shape
        diode = 1e-12*math.expm1(self.forward*self.voltage/0.032)
        current = self.forward*(diode-photo) + self.rng.gauss(0, 1e-10)
        self.trip = abs(current) >= self.limit
        return max(-self.limit, min(current, self.limit))

    def smu(self, cmd):
        if cmd == "*IDN?":
            return "KEITHLEY INSTRUMENTS,MODEL 2450,SYNTHETIC,sim"
        if cmd == "*LANG?":
            return "TSP" if self.tsp else "SCPI"
        if cmd == (READ_TSP if self.tsp else READ_SCPI):
            value = self.reading()
            return f"{value},{self.voltage},{168 if self.trip else 136}"
        assert cmd.startswith(("smu.", "print(")) == self.tsp, cmd
        key = cmd.removeprefix("print(").removesuffix(")") if cmd.startswith("print(") else cmd
        if cmd.startswith((":SOUR:VOLT ", "smu.source.level = ")):
            self.voltage = float(cmd.split()[-1])
        elif cmd.startswith((":SOUR:VOLT:ILIM ", "smu.source.ilimit.level = ")):
            self.limit = float(cmd.split()[-1])
        elif cmd.startswith((":OUTP ", "smu.source.output = ")):
            self.on = cmd.endswith("ON")
        elif cmd in {":SOUR:VOLT:READ:BACK ON", "smu.source.readback = smu.ON",
                     ":SOUR:FUNC VOLT", ':SENS:FUNC "CURR"', ":SENS:CURR:UNIT AMP",
                     ":SENS:COUN 1", ":SOUR:VOLT:RANG 2", ":SENS:CURR:RANG:AUTO ON",
                     "smu.source.range = 2", "smu.measure.autorange = smu.ON",
                     "smu.source.func = smu.FUNC_DC_VOLTAGE",
                     "smu.measure.func = smu.FUNC_DC_CURRENT", "smu.measure.unit = smu.UNIT_AMP",
                     "smu.measure.count = 1"}:
            pass
        else:
            return {":SOUR:VOLT:READ:BACK?": 1, "smu.source.readback": 1,
                    ":OUTP?": int(self.on), "smu.source.output": int(self.on),
                    ":SOUR:VOLT?": self.voltage, "smu.source.level": self.voltage,
                    ":SOUR:VOLT:ILIM?": self.limit, "smu.source.ilimit.level": self.limit,
                    ":SOUR:VOLT:ILIM:TRIP?": int(self.trip), "smu.source.ilimit.tripped": self.trip,
                    ":SOUR:FUNC?": "VOLT", ":SENS:FUNC?": '"CURR:DC"',
                    ":SENS:CURR:UNIT?": "AMP", ":SENS:COUN?": 1, "smu.measure.count": 1,
                    "smu.source.func == smu.FUNC_DC_VOLTAGE": True,
                    "smu.measure.func == smu.FUNC_DC_CURRENT": True,
                    "smu.measure.unit == smu.UNIT_AMP": True,
                    ":SYST:ERR:COUN?": 0, ":ROUT:TERM?": "FRON",
                    ":SYST:ERR?": '0,"No error"', "eventlog.getcount(eventlog.SEV_ERROR)": 0}[key]


def simulated_bench(a, x):
    return Bench(x).sessions()
