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

    def test_negative_grid_resolves_low_voltage_rise(self):
        x = voltage_grid('negative')
        self.assertEqual((x[0], x[-1], len(x)), (0, -7.5, 191))
        self.assertTrue(all(a > b for a,b in zip(x,x[1:])))
        self.assertEqual(x[10:13],[-.5,-.51,-.52])
        self.assertTrue(all(abs(a-b) <= .010001 for a,b in zip(x[10:60],x[11:61])))
        with self.assertRaises(StopRun):
            voltage_grid('unknown')

    def test_negative_current_and_voltage_abort(self):
        self.assertEqual(checked('-0.009,-0.999,136',-1),(-.009,-.999,136))
        for r in ['-0.0098,-1,136', '-0.01,-0.92,168', '-0.001,-0.8,136']:
            with self.assertRaises(StopRun):
                checked(r,-1)
