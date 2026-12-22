import unittest

from app.billing import apply_discount


class DiscountTest(unittest.TestCase):
    def test_clamps_percent(self):
        self.assertEqual(apply_discount(200, 150), 0)
        self.assertEqual(apply_discount(200, -10), 200)
        self.assertEqual(apply_discount(200, 25), 150)


if __name__ == "__main__":
    unittest.main()
