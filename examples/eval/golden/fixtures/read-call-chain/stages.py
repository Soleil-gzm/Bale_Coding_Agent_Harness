"""Individual pipeline stages."""

LABEL = "stage"


def run_stage(name: str) -> str:
    return f"{LABEL}::{name}"
