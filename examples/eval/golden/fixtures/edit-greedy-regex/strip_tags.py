"""Helpers for the greedy-regex task."""

import re


def strip_tags(text):
    return re.sub(r"<.*>", "", text)
