import unittest

from loader import load_config


class LoadConfigTest(unittest.TestCase):
    def test_blank_input_is_empty_config(self):
        self.assertEqual(load_config(""), {})
        self.assertEqual(load_config("   \n"), {})

    def test_regular_input(self):
        self.assertEqual(load_config('{"a": 1}'), {"a": 1})


if __name__ == "__main__":
    unittest.main()
