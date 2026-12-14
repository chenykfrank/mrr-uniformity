import csv
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch
from xml.etree import ElementTree

from mrr import scan
from mrr.analysis import analyze, peak
from mrr.drivers import READ_SCPI, K2450, StopRun, TSL570, number, parse_sample
from mrr.iv import infer
from mrr.simulation import Bench


class ScanTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)
        self.x = scan.grid(1309, 1311, 0.1)
        self.a = scan.arguments(["--out", tmp.name, "--start", "1309", "--stop", "1311"])
        self.meta = {}

    def measure(self, bench, simulated=True):
        laser, smu = bench.sessions()
        with redirect_stdout(io.StringIO()):
            return scan.measure(self.a, self.x, TSL570(laser), K2450(smu),
                                self.path, self.meta, simulated)

    def test_whole_o_band(self):
        a = scan.arguments(["--out", str(self.path)])
        with redirect_stdout(io.StringIO()):
            folder = scan.execute(a)
        meta = json.loads((folder / "run.json").read_text())
        self.assertEqual(meta["status"], "complete")
        self.assertEqual(meta["mode"], "simulation")
        self.assertEqual(meta["cleanup"]["smu"], "off_confirmed")
        self.assertEqual(meta["cleanup"]["laser"], "initial_wavelength_restored")
        with (folder / "raw.csv").open() as f:
            rows = list(csv.DictReader(f))
        self.assertEqual(len(rows), 2002)
        for r in (1, 2):
            curve = [p for p in rows if int(p["scan"]) == r]
            self.assertEqual([float(p["readback_nm"]) for p in curve],
                             [(12600+j)/10 for j in range(1001)])
        self.assertEqual(meta["repeatability"]["valid_peaks"], 2)
        self.assertAlmostEqual(meta["repeatability"]["peak_span_pm"], 20, delta=4)
        self.assertGreater(meta["repeatability"]["last_vs_first_pearson"], .98)
        ElementTree.parse(folder / "overlay.svg")
        self.assertIn("SIMULATION", (folder / "overlay.svg").read_text())

    def test_legacy_busy_before_tune_and_restore(self):
        b = Bench(self.x, scpi=False)
        respond = b.laser
        states = iter([0, 0, 1, 0, 1])
        b.laser = lambda cmd: next(states) if cmd == "*OPC?" else respond(cmd)
        laser = TSL570(b.sessions()[0])
        self.assertEqual(laser.tune(1309, 0), 1309)
        self.assertEqual(laser.tune(laser.initial_nm, 0), 1310.4)
        self.assertEqual(b.history.count("*OPC?"), 5)
        self.assertEqual(sum(c.startswith(":WAV ") for c in b.history), 2)

    def test_busy_timeout_and_invalid_status(self):
        for status, message in [(0, "超时"), (2, "状态异常")]:
            b = Bench(self.x)
            respond = b.laser
            b.laser = lambda cmd: status if cmd == "*OPC?" else respond(cmd)
            laser = TSL570(b.sessions()[0])
            with patch("mrr.drivers.time.monotonic", side_effect=[0, 4, 4, 4]):
                with self.assertRaisesRegex(StopRun, message):
                    laser.tune(1309, 0)

    def test_tune_and_restore_failures_both_reported(self):
        b = Bench(self.x, scpi=False)
        respond = b.laser
        b.laser = lambda cmd: 2 if cmd == "*OPC?" else respond(cmd)
        with self.assertRaisesRegex(StopRun, "波长未确认恢复.*测量中止原因"):
            self.measure(b)
        self.assertIn("调谐状态异常", self.meta["measurement_error"])
        self.assertFalse(b.on)
        self.assertEqual(b.voltage, 0)
        self.assertEqual(self.meta["cleanup"]["smu"], "off_confirmed")

    def test_reverse_wiring_tsp_legacy(self):
        b = Bench(self.x, forward=-1, tsp=True, scpi=False)
        self.a.samples = 3
        self.measure(b)
        self.assertEqual(self.meta["iv"]["forward_sign"], -1)
        self.assertEqual(self.meta["bias_v"], .2)
        self.assertFalse(b.on)
        self.assertEqual(b.voltage, 0)
        self.assertAlmostEqual(b.nm, 1310.4)
        self.assertFalse(any(cmd.startswith(":POW ") for cmd in b.history))

    def test_explicit_zero_bias_records_timing_and_no_iv(self):
        b = Bench(self.x)
        self.a.zero_bias = True
        self.a.samples = 3
        self.measure(b)
        self.assertEqual(self.meta["iv"]["decision"], "skipped_zero_bias")
        self.assertEqual(self.meta["bias_v"], 0)
        self.assertFalse((self.path / "iv.csv").exists())
        self.assertIn(":OUTP ON", b.history)
        self.assertFalse(b.on)
        self.assertTrue(all(float(cmd.split()[1]) == 0 for cmd in b.history
                            if cmd.startswith(":SOUR:VOLT ")))
        with (self.path / "raw.csv").open() as f:
            rows = list(csv.DictReader(f))
        self.assertEqual(len(rows), 2 * len(self.x))
        for row in rows:
            self.assertEqual(float(row["bias_set_V"]), 0)
            for i in range(1, 4):
                self.assertGreaterEqual(float(row[f"sample_{i}_ms"]), 0)
                self.assertEqual(float(row[f"sample_{i}_V"]), 0)

    def test_explicit_zero_bias_still_aborts_and_restores(self):
        self.a.zero_bias = True
        self.a.samples = 3
        b = Bench(self.x)
        b.reading = lambda: 5e-6 if b.iteration else 0
        with self.assertRaisesRegex(StopRun, "50%"):
            self.measure(b)
        self.assertEqual(b.history.count(READ_SCPI), 2)
        self.assertFalse(b.on)
        self.assertAlmostEqual(b.nm, 1310.4)

    def test_ambiguous_zero_bias(self):
        b = Bench(self.x)
        b.reading = lambda: b.voltage*1e-6 - 2e-7
        self.a.iv_only = True
        self.measure(b)
        self.assertEqual(self.meta["bias_v"], 0)
        self.assertFalse(any(cmd.startswith(":WAV ") for cmd in b.history))
        self.assertFalse(b.on)
        self.assertEqual(infer([(0, 1e-7), (1e-6, 0), (0, 1e-6)], 1e-11), 0)

    def test_high_zero_bias_current(self):
        b = Bench(self.x)
        b.reading = lambda: 6e-6
        self.a.iv_only = True
        with self.assertRaisesRegex(StopRun, "50%"):
            self.measure(b)
        self.assertEqual(b.history.count(READ_SCPI), 1)
        self.assertFalse(b.on)

    def test_preexisting_bias_untouched(self):
        b = Bench(self.x)
        b.on = True
        with self.assertRaises(StopRun):
            self.measure(b)
        self.assertTrue(b.on)
        self.assertFalse(any(cmd.startswith(":OUTP ") for cmd in b.history))

    def test_bad_power_aborts_before_output(self):
        b = Bench(self.x)
        b.power = -2
        with self.assertRaises(StopRun):
            self.measure(b)
        self.assertNotIn(":OUTP ON", b.history)

    def test_cancellation_before_any_writes(self):
        b = Bench(self.x)
        with patch("builtins.input", return_value="cancel"), self.assertRaises(StopRun):
            self.measure(b, simulated=False)
        self.assertTrue(all(cmd.endswith("?") or cmd in (":WAV? MIN", ":WAV? MAX")
                            for cmd in b.history))

    def test_existing_errors_do_not_get_consumed_or_reconfigure_smu(self):
        b = Bench(self.x, scpi=False)
        respond = b.smu
        b.smu = lambda cmd: 10 if cmd == ":SYST:ERR:COUN?" else respond(cmd)
        with self.assertRaisesRegex(StopRun, "未读错误"):
            self.measure(b)
        self.assertNotIn(":SYST:ERR?", b.history)
        self.assertTrue(all(cmd.endswith("?") for cmd in b.history))

    def test_error_arriving_during_confirmation_blocks_setup(self):
        b = Bench(self.x)
        respond = b.smu
        counts = iter([0, 1])
        b.smu = lambda cmd: next(counts) if cmd == ":SYST:ERR:COUN?" else respond(cmd)
        with patch("builtins.input", return_value="RUN"), self.assertRaisesRegex(StopRun, "设置前"):
            self.measure(b, simulated=False)
        self.assertNotIn(":SOUR:FUNC VOLT", b.history)

    def test_incompatible_laser_range_blocks_before_bias(self):
        b = Bench(self.x, scpi=False)
        respond = b.laser
        b.laser = lambda cmd: "1310.0000" if cmd == ":WAV:MIN?" else respond(cmd)
        with self.assertRaisesRegex(StopRun, "超出激光器范围"):
            self.measure(b)
        self.assertNotIn(":OUTP ON", b.history)

    def test_high_negative_sweep_current_aborts_before_recording(self):
        b = Bench(self.x)
        b.reading = lambda: -5.1e-6 if b.iteration else 0
        with self.assertRaisesRegex(StopRun, "50%"):
            self.measure(b)
        self.assertFalse(b.on)
        self.assertAlmostEqual(b.nm, 1310.4)
        self.assertEqual(len((self.path / "raw.csv").read_text().splitlines()), 1)

    def test_half_limit_returns_to_zero_without_opposite_probe(self):
        b = Bench(self.x)
        b.reading = lambda: 5e-6 if b.voltage > 0 else 0
        self.a.iv_only = True
        with self.assertRaisesRegex(StopRun, "50%"):
            self.measure(b)
        self.assertEqual(b.history.count(READ_SCPI), 4)
        self.assertNotIn(":SOUR:VOLT -0.05", b.history)
        self.assertFalse(b.on)
        self.assertEqual(b.voltage, 0)

    def test_sample_requires_measured_source_and_clean_status(self):
        for flags in (136, 200):
            self.assertEqual(parse_sample(f"2.8E-09,-3.5E-05,{flags}", 0, 1e-5),
                             (2.8e-9, -3.5e-5))
        for reply in ["1e-9", "1e-9,0,128", "1e-9,0,168", "1e-9,0,8", "1e-9,0,140",
                      "1e-9,0,152", "1e-9,0,136.5", "1e-9,nan,136", "1e-9,-0.002,136"]:
            with self.assertRaises(StopRun):
                parse_sample(reply, 0, 1e-5)

    def test_bad_source_voltage_aborts_on_first_bad_iv_sample(self):
        b = Bench(self.x)
        respond = b.smu
        b.smu = lambda cmd: "2e-10,0.02,136" if cmd == READ_SCPI else respond(cmd)
        with self.assertRaisesRegex(StopRun, "源电压偏差"):
            self.measure(b)
        self.assertEqual(b.history.count(READ_SCPI), 1)
        self.assertFalse(b.on)
        self.assertEqual(b.voltage, 0)

    def test_bias_setpoint_alone_does_not_validate_sweep(self):
        b = Bench(self.x)
        self.a.zero_bias = True
        respond = b.smu
        b.smu = lambda cmd: ("2e-10,0.03,136" if cmd == READ_SCPI and b.iteration
                             else respond(cmd))
        with self.assertRaisesRegex(StopRun, "源电压偏差"):
            self.measure(b)
        self.assertFalse(b.on)
        self.assertAlmostEqual(b.nm, 1310.4)
        self.assertEqual(len((self.path / "raw.csv").read_text().splitlines()), 1)

    def test_trip_bit_even_with_low_current(self):
        b = Bench(self.x)
        b.trip = True
        b.reading = lambda: 1e-9
        with self.assertRaisesRegex(StopRun, "限流"):
            self.measure(b)
        self.assertFalse(b.on)

    def test_readback_disabled_prevents_output(self):
        b = Bench(self.x)
        respond = b.smu
        b.smu = lambda cmd: 0 if cmd == ":SOUR:VOLT:READ:BACK?" else respond(cmd)
        with self.assertRaisesRegex(StopRun, "回读已启用"):
            self.measure(b)
        self.assertNotIn(":OUTP ON", b.history)

    def test_trip_switches_off(self):
        b = Bench(self.x)
        b.reading = lambda: 9.85e-6
        with self.assertRaisesRegex(StopRun, "限流"):
            self.measure(b)
        self.assertFalse(b.on)
        self.assertEqual(b.voltage, 0)

    def test_timeout_during_measurement(self):
        b = Bench(self.x)
        def reading():
            if b.iteration:
                raise TimeoutError("lost connection")
            return 0
        b.reading = reading
        with self.assertRaises(TimeoutError):
            self.measure(b)
        self.assertFalse(b.on)
        self.assertAlmostEqual(b.nm, 1310.4)

    def test_ctrl_c_retains_partial_data(self):
        b = Bench(self.x)
        read = b.reading
        def interrupted():
            if b.nm == self.x[3]:
                raise KeyboardInterrupt
            return read()
        b.reading = interrupted
        with self.assertRaises(KeyboardInterrupt):
            self.measure(b)
        self.assertFalse(b.on)
        self.assertAlmostEqual(b.nm, 1310.4)
        self.assertEqual(len((self.path / "raw.csv").read_text().splitlines()), 4)

    def test_unconfirmed_off_still_restores_laser_and_alerts(self):
        b = Bench(self.x)
        respond = b.smu
        def refuse(command):
            if command == ":OUTP OFF":
                raise OSError("disconnected")
            return respond(command)
        b.smu = refuse
        with self.assertRaisesRegex(StopRun, "关断未确认"):
            self.measure(b)
        self.assertAlmostEqual(b.nm, 1310.4)
        self.assertIn("errors", self.meta["cleanup"])

    def test_invalid_numbers(self):
        for v in ("nan", "+inf", "9.91e37"):
            with self.assertRaises(StopRun):
                number(v)
        for g in [(1260, 1360, .3), (1259, 1261, .1), (1300, 1301, 0)]:
            with self.assertRaises(StopRun):
                scan.grid(*g)

    def test_coarse_peak_retains_grid_value_only(self):
        curve = [0.0]*len(self.x)
        curve[9:12] = [-.5e-6, -1e-6, -.5e-6]
        result = analyze(self.path, self.x, [curve, [0]+curve[:-1]], True, .25)
        self.assertEqual(result["valid_peaks"], 0)
        self.assertIsNone(result["peak_span_pm"])
        self.assertEqual(result["last_grid_shift_pm"], 100)

    def test_no_spurious_reference(self):
        for curve in [[0]*len(self.x), list(range(len(self.x)))]:
            self.assertIsNone(peak(self.x, curve)["center_nm"])
        result = analyze(self.path, self.x, [[1]*len(self.x)]*2, True, .25)
        self.assertIsNone(result["last_vs_first_pearson"])
        self.assertIsNone(result["last_vs_first_nrmse"])
