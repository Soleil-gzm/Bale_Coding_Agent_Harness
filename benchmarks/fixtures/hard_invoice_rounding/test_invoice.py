import unittest

from invoice import invoice_total, line_total


class InvoiceTest(unittest.TestCase):
    # Prices arrive as strings from the CSV export; each line is rounded
    # half-up to the cent before lines are summed.
    def test_line_rounds_half_up(self):
        self.assertEqual(line_total("0.10", 3, "0.05"), 32)  # 0.315 -> 0.32

    def test_float_artifacts_do_not_lose_a_cent(self):
        self.assertEqual(line_total("19.99", 1, "0"), 1999)

    def test_total_sums_rounded_lines(self):
        lines = [("0.10", 3, "0.05"), ("19.99", 1, "0"), ("2.50", 2, "0.08")]
        self.assertEqual(invoice_total(lines), "25.71")


if __name__ == "__main__":
    unittest.main()
