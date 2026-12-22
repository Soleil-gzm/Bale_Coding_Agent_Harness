import unittest

from build import plan


class BuildTest(unittest.TestCase):
    def test_plan(self):
        self.assertEqual(
            plan(["app.js", "bundle.tar.gz", "LICENSE", ".env.example"]),
            {
                "app.js": "app-min.js",
                "bundle.tar.gz": "bundle-min.tar.gz",
                "LICENSE": "LICENSE-min",
                ".env.example": ".env-min.example",
            },
        )


if __name__ == "__main__":
    unittest.main()
