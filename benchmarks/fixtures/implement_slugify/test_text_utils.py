import unittest

from text_utils import slugify


class SlugifyTest(unittest.TestCase):
    def test_examples(self):
        self.assertEqual(slugify("Hello, World!  2026"), "hello-world-2026")
        self.assertEqual(slugify("  Already-slugged  "), "already-slugged")
        self.assertEqual(slugify("C++ & Python"), "c-python")


if __name__ == "__main__":
    unittest.main()
