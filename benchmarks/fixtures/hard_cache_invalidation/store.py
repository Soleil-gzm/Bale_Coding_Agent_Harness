from cache import Cache


class UserStore:
    """Reads go through a cache in front of the backing dict."""

    def __init__(self, backend):
        self.backend = backend
        self.cache = Cache()

    def get(self, user_id):
        cached = self.cache.get(user_id)
        if cached is not None:
            return cached
        value = self.backend.get(user_id)
        if value is not None:
            self.cache.set(user_id, value)
        return value

    def update(self, user_id, **fields):
        record = dict(self.backend.get(user_id) or {})
        record.update(fields)
        self.backend[user_id] = record

    def remove(self, user_id):
        self.backend.pop(user_id, None)
