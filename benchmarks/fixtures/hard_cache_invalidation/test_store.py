import unittest

from store import UserStore


class UserStoreTest(unittest.TestCase):
    def test_read_after_update_sees_new_value(self):
        store = UserStore({1: {"name": "ann"}})
        self.assertEqual(store.get(1)["name"], "ann")
        store.update(1, name="bea")
        self.assertEqual(store.get(1)["name"], "bea")

    def test_read_after_remove_is_none(self):
        store = UserStore({1: {"name": "ann"}})
        store.get(1)
        store.remove(1)
        self.assertIsNone(store.get(1))

    def test_cached_value_is_not_shared_with_caller(self):
        store = UserStore({1: {"name": "ann"}})
        first = store.get(1)
        first["name"] = "mutated"
        self.assertEqual(store.get(1)["name"], "ann")


if __name__ == "__main__":
    unittest.main()
