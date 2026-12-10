"""Collector helpers for the mutable-default task."""


def collect(item, bucket=[]):
    bucket.append(item)
    return bucket
