import unittest
from datetime import timezone

from events import parse_time, sort_events


class EventTimesTest(unittest.TestCase):
    # Upstream sends a mix of "Z", explicit offsets and naive timestamps.
    # Naive timestamps are UTC. Everything is compared in UTC.
    def test_parse_returns_aware_utc(self):
        for text in ("2026-03-01T10:00:00Z", "2026-03-01T18:00:00+08:00", "2026-03-01T10:00:00"):
            value = parse_time(text)
            self.assertEqual(value.tzinfo, timezone.utc, text)
            self.assertEqual(value.hour, 10, text)

    def test_sort_mixed_formats(self):
        events = [
            ("2026-03-01T10:30:00", "c"),
            ("2026-03-01T18:10:00+08:00", "b"),
            ("2026-03-01T10:05:00Z", "a"),
        ]
        self.assertEqual(sort_events(events), ["a", "b", "c"])


if __name__ == "__main__":
    unittest.main()
