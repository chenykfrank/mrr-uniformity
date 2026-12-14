import unittest
from unittest.mock import patch

from mrr.bench import guard, leases, plan, retry
from mrr.instruments import LASER, SMU

LAB = dict(local="192.168.50.10/24", laser_ip="192.168.50.100", laser_port=5000,
           smu_ip="192.168.50.101", smu_port=5025, timeout=3)
SETTINGS = dict(interface="en8", adapter_mac="02:00:00:00:00:01", smu_mac="02:00:00:00:00:02",
                laser_mac="02:00:00:00:00:03", laser_auto=False)
LINK = """en8: flags=8863
    ether 02:00:00:00:00:01
    inet 169.254.1.10 netmask 0xffff0000
    media: autoselect (1000baseT <full-duplex>)
    status: active
"""


class DHCPTests(unittest.TestCase):
    def test_one_lease_no_router_or_dns(self):
        cfg, _, local, _clients = plan(LAB, SETTINGS)
        guard(SETTINGS, local, LINK, "default 10.0.0.1 UGScg en0 ")
        self.assertEqual(cfg["dhcp_enabled"], ["en8"])
        self.assertEqual(cfg["allow"], [SETTINGS["smu_mac"]])
        self.assertEqual(cfg["Subnets"][0]["net_range"], [LAB["smu_ip"]] * 2)
        self.assertFalse(cfg["use_server_config_for_dhcp_options"])
        self.assertFalse(cfg["relay_enabled"])

    def test_wrong_link_or_conflicting_subnet(self):
        local = plan(LAB, SETTINGS)[2]
        for bad in [LINK.replace("active", "inactive"), LINK.replace("01", "07"),
                    LINK.replace("169.254", "10.0"),
                    LINK + "en0: flags=1\n inet 192.168.50.2 netmask 0xffffff00\n"]:
            with self.assertRaises(ValueError):
                guard(SETTINGS, local, bad, "")
        with self.assertRaises(ValueError):
            guard(SETTINGS, local, LINK, "default 10.0.0.1 UGScg en8 ")

    def test_two_dynamic_addresses_match_by_mac(self):
        cfg, _, _, clients = plan(LAB, dict(SETTINGS, laser_auto=True))
        pool = cfg["Subnets"][0]["net_range"]
        self.assertEqual(pool, ["192.168.50.101", "192.168.50.102"])
        record = "{\nip_address=192.168.50.101\nhw_address=1,2:0:0:0:0:3\nlease=0xffffffff\n}"
        self.assertEqual(leases(record, clients, pool), {LASER: pool[0]})
        self.assertFalse(leases(record.replace("0xffffffff", "1"), clients, pool))
        self.assertFalse(leases(record.replace(":3", ":4"), clients, pool))

    @patch("mrr.bench.time.sleep")
    @patch("mrr.bench.probe")
    def test_retry_only_failed_instrument(self, probe, sleep):
        ok = {"ok": True, "identity": "test fixture"}
        probe.side_effect = [ok, {"ok": False, "error": "timeout"}, ok]
        with patch("builtins.print"):
            self.assertEqual(retry(*plan(LAB, SETTINGS)), 0)
        self.assertEqual([c.args[0] for c in probe.call_args_list], [LASER, SMU, SMU])
