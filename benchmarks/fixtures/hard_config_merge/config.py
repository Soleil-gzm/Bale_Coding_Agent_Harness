import os

DEFAULTS = {
    "server": {"host": "127.0.0.1", "port": 8000},
    "log": {"level": "info", "json": False},
}


def merge(base, override):
    result = dict(base)
    result.update(override)
    return result


def load_config(override=None, environ=None):
    environ = os.environ if environ is None else environ
    config = merge(DEFAULTS, override or {})
    if "APP_PORT" in environ:
        config["server"]["port"] = environ["APP_PORT"]
    return config
