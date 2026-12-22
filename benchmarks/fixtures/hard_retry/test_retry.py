import unittest

from retry import retry


class Flaky:
    def __init__(self, failures, exc=ConnectionError):
        self.failures = failures
        self.exc = exc
        self.calls = 0

    def __call__(self):
        self.calls += 1
        if self.calls <= self.failures:
            raise self.exc("boom")
        return "ok"


class RetryTest(unittest.TestCase):
    def test_succeeds_after_failures_with_backoff(self):
        delays = []
        fn = Flaky(2)
        self.assertEqual(retry(fn, attempts=3, base_delay=0.5, sleep=delays.append), "ok")
        self.assertEqual(delays, [0.5, 1.0])
        self.assertEqual(fn.calls, 3)

    def test_gives_up_and_raises_last_error(self):
        delays = []
        fn = Flaky(5)
        with self.assertRaises(ConnectionError):
            retry(fn, attempts=3, base_delay=1, sleep=delays.append)
        self.assertEqual(fn.calls, 3)
        self.assertEqual(delays, [1, 2])

    def test_non_retryable_propagates_immediately(self):
        delays = []
        fn = Flaky(1, exc=ValueError)
        with self.assertRaises(ValueError):
            retry(fn, retry_on=(ConnectionError,), sleep=delays.append)
        self.assertEqual(fn.calls, 1)
        self.assertEqual(delays, [])


if __name__ == "__main__":
    unittest.main()
