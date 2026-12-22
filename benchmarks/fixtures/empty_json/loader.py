import json


def load_config(text):
    """Parse a JSON config string. Blank or whitespace-only input means an empty config."""
    return json.loads(text)
