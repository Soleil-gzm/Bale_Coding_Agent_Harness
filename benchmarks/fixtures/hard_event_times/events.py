from datetime import datetime


def parse_time(text):
    return datetime.fromisoformat(text)


def sort_events(events):
    """events: list of (iso_timestamp, name). Returns names in time order."""
    return [name for _, name in sorted(events, key=lambda item: parse_time(item[0]))]
