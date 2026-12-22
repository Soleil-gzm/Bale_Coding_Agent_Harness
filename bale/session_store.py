"""Session JSON persistence."""

import json
from pathlib import Path

from .atomic_io import write_text_atomic


class SessionLoadError(RuntimeError):
    """session 文件不存在、不是合法 JSON，或者结构不对。"""

    def __init__(self, session_id, reason):
        super().__init__(f"cannot resume session '{session_id}': {reason}")
        self.session_id = session_id
        self.reason = reason


class SessionStore:
    def __init__(self, root):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    def path(self, session_id):
        return self.root / f"{session_id}.json"

    def save(self, session):
        path = self.path(session["id"])
        # 每追加一条历史都会整份重写 session，所以必须原子写：
        # 中途崩溃时宁可保留上一版，也不能留下半截文件。
        write_text_atomic(path, json.dumps(session, indent=2))
        return path

    def load(self, session_id):
        path = self.path(session_id)
        try:
            session = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            raise SessionLoadError(session_id, f"file not found: {path}") from None
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise SessionLoadError(session_id, f"file is corrupted ({exc})") from None
        if not isinstance(session, dict) or "id" not in session:
            raise SessionLoadError(session_id, "file does not contain a session object")
        return session

    def latest(self):
        files = sorted(self.root.glob("*.json"), key=lambda path: path.stat().st_mtime)
        return files[-1].stem if files else None
