import io
import json
import socket
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import MagicMock, patch

from mrr.cli import main
from mrr.instruments import LASER, SMU, probe

ARGS = ["--laser-ip", "192.168.50.11", "--laser-port", "64000", "--smu-ip", "192.168.50.12"]
TSL = b"SANTEC,TSL-570,12345678,0001.0000.0001\r"
K2450 = b"KEITHLEY INSTRUMENTS INC.,MODEL 2450,1234567,1.7.1\n"


def fake(*chunks):
    sock = MagicMock()
    sock.__enter__.return_value = sock
    sock.recv.side_effect = chunks
    sock.getsockname.return_value = ("192.168.50.10", 30000)
    return sock


class ConnectionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "test.toml"
        self.path.write_text("", encoding="utf8")
        patcher = patch("mrr.instruments.socket.create_connection")
        self.connect = patcher.start()
        self.addCleanup(patcher.stop)

    def run_cli(self, *args):
        out = io.StringIO()
        with redirect_stdout(out):
            status = main(["--config", str(self.path), *args])
        return status, out.getvalue()

    def test_two_devices_and_only_idn_on_wire(self):
        # OS socket pairs work offline, without a listening port or lab access.
        pairs = [socket.socketpair() for _ in range(2)]
        for client, peer in pairs:
            self.addCleanup(client.close)
            self.addCleanup(peer.close)
            peer.settimeout(1)
        pairs[0][1].sendall(TSL)
        pairs[1][1].sendall(K2450)
        # Unix socket pairs have no IPv4 getsockname. Adapt the address only.
        proxies = []
        for client, _ in pairs:
            proxy = MagicMock(wraps=client)
            proxy.__enter__.return_value = proxy
            proxy.__exit__.side_effect = lambda *_, c=client: c.close()
            proxy.getsockname.return_value = ("192.168.50.10", 30000)
            proxies.append(proxy)
        self.connect.side_effect = proxies
        status, output = self.run_cli(*ARGS, "--json")
        self.assertEqual(0, status)
        self.assertEqual([True, True], [r["ok"] for r in json.loads(output)])
        self.assertNotIn("1234567", output)
        for (_, peer), query in zip(pairs, [b"*IDN?\r", b"*IDN?\n"]):
            self.assertEqual(query, peer.recv(100))
            self.assertEqual(b"", peer.recv(100))

    def test_partial_packets_and_crlf(self):
        self.connect.return_value = fake(K2450[:5], K2450[5:-1], b"\r", b"\n")
        status, output = self.run_cli(*ARGS, "--only", "smu")
        self.assertEqual(status, 0)
        self.assertIn("PASS", output)
        self.connect.assert_called_once_with(("192.168.50.12", 5025), 3.0, source_address=None)

    def test_failure_does_not_skip_second_device(self):
        self.connect.side_effect = [ConnectionRefusedError(), fake(K2450)]
        status, output = self.run_cli(*ARGS)
        self.assertEqual(status, 1)
        self.assertIn("[FAIL] Santec", output)
        self.assertIn("[PASS] Keithley", output)

    def test_timeouts_are_distinct(self):
        self.connect.side_effect = [TimeoutError(), fake(TimeoutError())]
        status, output = self.run_cli(*ARGS, "--json")
        self.assertEqual(status, 1)
        self.assertEqual(["TCP", "IDN"], [r["stage"] for r in json.loads(output)])

    def test_reject_bad_responses(self):
        for data in [TSL.replace(b"570", b"5700"), TSL.replace(b"SANTEC", b"OTHER"),
                     b"TSL-570\r", b"\xff\r", b"\r", b"x" * 1024, TSL[:-1], b""]:
            with self.subTest(data=data[:25]):
                self.connect.return_value = fake(data, b"")
                self.assertFalse(probe(LASER, "127.0.0.1", 1000, 1, None)["ok"])

    def test_2450_must_match_exactly(self):
        self.connect.return_value = fake(K2450.replace(b"2450", b"24500"))
        self.assertFalse(probe(SMU, "127.0.0.1", 5025, 1, None)["ok"])

    def test_config_override_and_source(self):
        self.path.write_text('local = "192.168.50.10/24"\nlaser_port = 2000\n')
        self.connect.return_value = fake(TSL)
        status, _ = self.run_cli(*ARGS, "--only", "laser")
        self.assertEqual(status, 0)
        self.connect.assert_called_once_with(("192.168.50.11", 64000), 3.0,
                                             source_address=("192.168.50.10", 0))

    def test_bad_config_never_connects(self):
        for args in [["--laser-port", "0"], ["--smu-port", "65536"], ["--timeout", "nan"],
                     ["--local", "169.254.1.10/16"], ["--smu-ip", "192.168.50.11"],
                     ["--laser-ip", "0.0.0.0"], ["--smu-ip", "invalid"]]:
            with self.subTest(args=args), redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as cm:
                    self.run_cli(*ARGS, *args)
                self.assertEqual(cm.exception.code, 2)
        self.connect.assert_not_called()

    def test_no_laser_port_guess(self):
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            self.run_cli("--only", "laser", "--laser-ip", "192.168.50.11")
        self.connect.assert_not_called()
