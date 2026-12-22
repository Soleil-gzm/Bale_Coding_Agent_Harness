import io
import tempfile
import unittest
from pathlib import Path

import cli


class CliTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.a = Path(self.tmp.name) / "a.txt"
        self.b = Path(self.tmp.name) / "b.txt"
        self.a.write_text("1\n2\n", encoding="utf-8")
        self.b.write_text("1\n", encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def test_default_prints_only_total(self):
        out = io.StringIO()
        cli.main([str(self.a), str(self.b)], out=out)
        self.assertEqual(out.getvalue(), "total 3\n")

    def test_verbose_prints_each_file_then_total(self):
        out = io.StringIO()
        cli.main(["--verbose", str(self.a), str(self.b)], out=out)
        self.assertEqual(out.getvalue(), f"{self.a} 2\n{self.b} 1\ntotal 3\n")


if __name__ == "__main__":
    unittest.main()
