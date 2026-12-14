import unittest
from mrr.iv_sweep import checked, voltage_grid
from mrr.drivers import StopRun

class PositiveIVTests(unittest.TestCase):
    def test_grid_is_positive_bounded_and_finer_above_five(self):
        x = voltage_grid()
        self.assertEqual((x[0], x[-1], len(x)), (0, 7.5, 101))
        self.assertTrue(all(a < b for a,b in zip(x,x[1:])))
        self.assertAlmostEqual(x[-1]-x[-2], .05)

    def test_measured_voltage_and_current_limits(self):
        self.assertEqual(checked("0.009,7.499,136",7.5),(.009,7.499,136))
        for raw,v in [("0.0098,7,136",7), ("-0.0099,1,136",1),
                      ("0.001,0.02,136",0), ("0.001,1,168",1),
                      ("0.001,1,128",1), ("nan,1,136",1), ("0.001",1)]:
            with self.subTest(raw=raw), self.assertRaises((StopRun,ValueError)):
                checked(raw,v)
