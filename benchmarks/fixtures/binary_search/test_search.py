import unittest

from search import binary_search


class BinarySearchTest(unittest.TestCase):
    def test_finds_every_element(self):
        nums = [1, 3, 5, 7, 9]
        for index, value in enumerate(nums):
            self.assertEqual(binary_search(nums, value), index)

    def test_missing(self):
        self.assertEqual(binary_search([1, 3, 5], 4), -1)
        self.assertEqual(binary_search([], 1), -1)


if __name__ == "__main__":
    unittest.main()
