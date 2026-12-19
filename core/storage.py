import json
import os
from pathlib import Path
import tempfile
from threading import RLock


class JsonStorage:
    """同一进程内串行读写，完成写入后原子替换。"""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.lock = RLock()

    def load(self) -> dict:
        with self.lock:
            try:
                with self.path.open(encoding="utf-8") as source:
                    state = json.load(source)
            except FileNotFoundError:
                return {}
            if not isinstance(state, dict):
                raise ValueError("情绪状态文件必须包含 JSON 对象")
            return state

    def save(self, state: dict) -> None:
        with self.lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temporary = None
            try:
                with tempfile.NamedTemporaryFile(
                    mode="w", encoding="utf-8", dir=self.path.parent, delete=False
                ) as target:
                    temporary = Path(target.name)
                    json.dump(state, target, ensure_ascii=False, allow_nan=False)
                    target.flush()
                    os.fsync(target.fileno())
                os.replace(temporary, self.path)
            finally:
                if temporary is not None:
                    temporary.unlink(missing_ok=True)
