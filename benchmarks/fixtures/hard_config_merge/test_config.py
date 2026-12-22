import unittest

from config import DEFAULTS, load_config


class ConfigTest(unittest.TestCase):
    def test_nested_override_keeps_other_keys(self):
        config = load_config({"server": {"port": 9000}}, environ={})
        self.assertEqual(config["server"], {"host": "127.0.0.1", "port": 9000})

    def test_env_port_is_int(self):
        config = load_config(environ={"APP_PORT": "7000"})
        self.assertEqual(config["server"]["port"], 7000)

    def test_defaults_are_not_mutated(self):
        load_config({"log": {"level": "debug"}}, environ={"APP_PORT": "7000"})
        self.assertEqual(DEFAULTS["server"]["port"], 8000)
        self.assertEqual(DEFAULTS["log"], {"level": "info", "json": False})


if __name__ == "__main__":
    unittest.main()
