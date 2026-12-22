import unittest

import shop
from shop.checkout import checkout
from shop.report import daily_report


class ShopTest(unittest.TestCase):
    def test_public_name(self):
        self.assertEqual(shop.calculate_total([(2.0, 3)]), 6.0)
        self.assertFalse(hasattr(shop, "calc_total"))

    def test_checkout_member_discount(self):
        self.assertEqual(checkout([(10.0, 1)], member=True)["total"], 9.0)

    def test_report(self):
        self.assertEqual(daily_report([[(1.0, 2)], [(3.0, 1)]]), 5.0)


if __name__ == "__main__":
    unittest.main()
