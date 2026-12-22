import unittest

from ranges import sum_range


class SumRangeTest(unittest.TestCase):
    def test_inclusive(self):
        self.assertEqual(sum_range(1, 3), 6)
        self.assertEqual(sum_range(5, 5), 5)


if __name__ == "__main__":
    unittest.main()
