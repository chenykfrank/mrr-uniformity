"""Step a single ring, preserve raw samples and compare repeat sweeps."""

import argparse
import csv
import json
import os
import re
import signal
import sys
import time
import tomllib
from contextlib import ExitStack
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from statistics import mean, stdev

from .analysis import analyze
from .iv import LIMIT_A, characterize
from .cli import validate
from .drivers import BIAS_TOLERANCE_V, K2450, TSL570, StopRun, connect, require


def grid(start, stop, step):
    a, b, d = (Decimal(str(v)) for v in (start, stop, step))
    require(all(v.is_finite() for v in (a, b, d)), "波长必须为有限数")
    require(1260 <= a < b <= 1360 and Decimal("0.001") <= d <= 1, "请使用 O 波段和有效步长")
    require(all(v * 10000 == int(v * 10000) for v in (a, b, d)), "最多支持四位小数 nm")
    require((b-a) % d == 0, "步长必须整除扫描区间")
    count = int((b-a) / d) + 1
    require(7 <= count <= 20001, "每轮点数需在 7–20001 之间")
    return [float(a + i*d) for i in range(count)]


def arguments(argv):
    p = argparse.ArgumentParser(description="单环重复扫谱。默认模拟，实机需显式 --live。")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--live", action="store_true", help="实机逐点测量")
    mode.add_argument("--inspect", action="store_true", help="仅读面板，不扫谱或开关输出")
    p.add_argument("--config", default="lab.toml")
    p.add_argument("--ring", default="ring01", help="样品记录标签，不切换硬件通道")
    p.add_argument("--start", type=float, default=1260)
    p.add_argument("--stop", type=float, default=1360)
    p.add_argument("--step", type=float, default=0.1)
    p.add_argument("--repeats", type=int, default=2)
    p.add_argument("--samples", type=int, default=1, help="每点独立读数次数")
    p.add_argument("--settle-ms", type=int, default=100)
    p.add_argument("--match-nm", type=float, default=0.25)
    bias = p.add_mutually_exclusive_group()
    bias.add_argument("--iv-only", action="store_true", help="仅执行小信号光照 I–V，不扫波长")
    bias.add_argument("--zero-bias", action="store_true", help="跳过 I–V，源表保持 0 V 输出扫谱")
    p.add_argument("--out", type=Path, default=Path("data"))
    a = p.parse_args(argv)
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,48}", a.ring):
        p.error("环编号只允许字母、数字、下划线及短横线")
    if not (2 <= a.repeats <= 10 and 1 <= a.samples <= 20 and 10 <= a.settle_ms <= 10000
            and 0 < a.match_nm <= 1):
        p.error("检查轮数 2–10、每点读数 1–20、等待 10–10000 ms 及追踪窗口 0–1 nm")
    if a.inspect and (a.iv_only or a.zero_bias):
        p.error("--inspect 不能指定测量模式")
    return a


def timestamp():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def snapshot(laser, smu):
    return dict(laser=laser.identity, smu=smu.identity, smu_language=smu.lang,
                laser_language="SCPI" if laser.scpi else "Legacy",
                initial_nm=laser.initial_nm, power_set_dbm=laser.power_dbm,
                laser_output=laser.io.ask(":POW:STAT?"), smu_output=smu.on(),
                min_nm=round(laser.wavelength("MIN"), 4), max_nm=round(laser.wavelength("MAX"), 4),
                sweep_state=laser.io.ask(":WAV:SWE?"), smu_error_count=smu.error_count(),
                smu_terminal=None if smu.tsp else smu.query(":ROUT:TERM?", ""))


def measure(a, x, laser, smu, folder, meta, simulated):
    settle = 0 if simulated else a.settle_ms / 1000
    state = meta.get("instruments") or snapshot(laser, smu)
    if not a.iv_only:
        require(state["min_nm"] <= x[0] and x[-1] <= state["max_nm"],
                f"扫描区间超出激光器范围 {state['min_nm']}–{state['max_nm']} nm")
    require(not state["smu_error_count"], "2450 已有未读错误，请先检查事件日志和远程错误队列")
    laser.ready()
    require(abs(laser.power_dbm + 5) <= 0.08, "请先手动设定激光器为 −5 dBm")
    require(abs(laser.monitor() + 5) <= 1, "当前激光器监测功率超出 −5 ± 1 dBm")
    require(not smu.on(), "请先关闭 2450 输出，程序将从零偏开始")
    limit = LIMIT_A
    meta.update(limit_A=limit, bias_owner="program", bias_tolerance_V=BIAS_TOLERANCE_V)
    if not a.iv_only:
        print(f"{x[0]}–{x[-1]} nm · {len(x)} 点 × {a.repeats} 轮 × {a.samples} 读数", flush=True)
    if a.zero_bias:
        print("跳过 I–V。源表将接通输出并保持 0 V。")
    else:
        print("光照 I–V 从 0 至 ±0.5 V，步进 0.05 V。")
        if not a.iv_only:
            print("推断出极性后取反偏 0.2 V，否则用 0 V。")
    print("激光器保持 −5 dBm，源表限流 10 µA，电流绝对值达到 5 µA 或源电压偏差超过 1 mV 即中止。")
    if not simulated:
        print("请核对接线、光路与器件额定值。实验过程中请勿操作面板。")
        require(input("确认开始请输入 RUN，其他输入取消 > ").strip() == "RUN", "取消测量")
        laser.ready()
        require(abs(laser.monitor() + 5) <= 1, "请检查光功率")
        require(abs(laser.wavelength()-laser.initial_nm) < 0.00015, "等待期间波长已变化")
    curves = []
    armed = moved = False
    meta["cleanup"] = {}
    with (folder / "raw.csv").open("x", newline="", encoding="utf-8", buffering=1) as f:
        writer = csv.writer(f)
        writer.writerow(["utc", "scan", "point", "set_nm", "readback_nm", "laser_monitor_dbm",
                         "bias_set_V", "limit_A", "current_A", "within_point_sd_A"] +
                        [f"sample_{i+1}_A" for i in range(a.samples)] +
                        [f"sample_{i+1}_ms" for i in range(a.samples)] +
                        [f"sample_{i+1}_V" for i in range(a.samples)])
        try:
            smu.set_bias(0, limit)
            armed = True
            smu.output(True)
            if a.zero_bias:
                meta["iv"] = dict(decision="skipped_zero_bias", selected_V=0.0, forward_sign=None)
            else:
                meta["iv"] = characterize(smu, folder, settle)
                print("I–V", json.dumps(meta["iv"], ensure_ascii=False), flush=True)
            volts = meta["bias_v"] = meta["iv"]["selected_V"]
            if a.iv_only:
                return []
            smu.level(volts, limit)
            time.sleep(settle)
            meta["initial_current_A"], meta["initial_readback_V"] = smu.sample(volts, limit)
            for run in range(1, a.repeats+1):
                curve = []
                laser.ready()
                smu.verify_functions()
                for j, nm in enumerate(x, 1):
                    smu.verify_bias(volts, limit)
                    moved = True
                    actual = laser.tune(nm, settle)
                    p_dbm = laser.monitor()
                    require(abs(p_dbm + 5) <= 1.0, "激光器监测功率与设定相差超过 1 dB")
                    values, durations, measured = [], [], []
                    for _ in range(a.samples):
                        started = time.monotonic()
                        value, voltage = smu.sample(volts, limit)
                        values.append(value)
                        measured.append(voltage)
                        durations.append(round((time.monotonic() - started) * 1000, 3))
                    current = mean(values)
                    writer.writerow([timestamp(), run, j, nm, actual, p_dbm, volts, limit,
                                     current, stdev(values) if len(values) > 1 else "",
                                     *values, *durations, *measured])
                    curve.append(current)
                    if j == 1 or j % max(1, len(x)//10) == 0 or j == len(x):
                        print(f"轮次 {run}/{a.repeats}  {j}/{len(x)}  {actual:.4f} nm  "
                              f"{current*1e6:.5g} µA", flush=True)
                curves.append(curve)
                f.flush()
                os.fsync(f.fileno())
        except BaseException as exc:
            # If cleanup also fails, preserve the original measurement failure.
            meta["measurement_error"] = f"{type(exc).__name__}: {exc}"
            raise
        finally:
            failures = []
            if armed:
                try:
                    smu.output(False)
                    smu.level(0, limit)
                    meta["cleanup"]["smu"] = "off_confirmed"
                except BaseException as exc:
                    failures.append(f"源表关断未确认，请立刻检查面板！{exc}")
            if moved:
                try:
                    laser.tune(laser.initial_nm, settle)
                    meta["cleanup"]["laser"] = "initial_wavelength_restored"
                except BaseException as exc:
                    failures.append(f"波长未确认恢复，请检查激光器。{exc}")
            if failures:
                meta["cleanup"]["errors"] = failures
                message = " / ".join(failures)
                if "measurement_error" in meta:
                    message += f"（测量中止原因 {meta['measurement_error']}）"
                raise StopRun(message)
    return curves


def execute(a):
    x = grid(a.start, a.stop, a.step)
    mode = "live" if a.live else "inspect" if a.inspect else "simulation"
    folder = a.out / (datetime.now().strftime("%Y%m%d-%H%M%S-%f") + f"_{a.ring}_{mode}")
    folder.mkdir(exist_ok=False, parents=True)
    print("保存位置", folder.resolve(), flush=True)
    meta = dict(mode=mode, started=timestamp(), settings=vars(a), status="running")
    manifest = folder / "run.json"

    def save():
        tmp = manifest.with_suffix(".tmp")
        tmp.write_text(json.dumps(meta, ensure_ascii=False, allow_nan=False, indent=2, default=str),
                       encoding="utf-8")
        tmp.replace(manifest)

    save()
    try:
        with ExitStack() as stack:
            if mode == "simulation":
                print("SIMULATION · 模拟数据，不连接实物")
                from .simulation import simulated_bench
                laser_io, smu_io = simulated_bench(a, x)
            else:
                config = {"timeout": 3.0, **tomllib.loads(Path(a.config).read_text())}
                targets, local = validate(config, None)
                trace = stack.enter_context((folder / "commands.log").open("x", encoding="utf-8", buffering=1))

                def log(*parts):
                    print(timestamp(), *parts, file=trace)

                laser_io, smu_io = [stack.enter_context(connect(t, local, config["timeout"], log))
                                    for t in targets]
            laser, smu = TSL570(laser_io), K2450(smu_io)
            meta["instruments"] = snapshot(laser, smu)
            print(json.dumps(meta["instruments"], ensure_ascii=False))
            save()
            if a.inspect:
                if smu.on():
                    smu.verify_functions()
                    meta.update(bias_v=smu.voltage(), limit_A=smu.limit())
                    print("偏压 V", meta["bias_v"], "限流 A", meta["limit_A"])
            else:
                curves = measure(a, x, laser, smu, folder, meta, mode == "simulation")
        if not a.inspect and not a.iv_only:
            meta["repeatability"] = analyze(folder, x, curves, mode == "simulation", a.match_nm)
            print(json.dumps(meta["repeatability"], indent=2))
            if meta["repeatability"]["valid_peaks"] != a.repeats:
                print("峰位未全部匹配，请检查 overlay.svg 和 scans.csv，不能据此判定重复性。")
        meta["status"] = "complete"
    except BaseException as exc:
        meta.update(status="aborted", error=f"{type(exc).__name__}: {exc}")
        raise
    finally:
        meta["ended"] = timestamp()
        save()
    return folder


def main(argv=None):
    a = arguments(argv)
    try:
        execute(a)
        return 0
    except (ValueError, OSError, StopRun, EOFError, KeyboardInterrupt) as exc:
        print(f"已停止，{type(exc).__name__} {exc}。请检查源表输出及激光状态。", file=sys.stderr)
        return 1


if __name__ == "__main__":
    def interrupt(*_):
        raise KeyboardInterrupt
    for sig in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, interrupt)
    sys.exit(main())
