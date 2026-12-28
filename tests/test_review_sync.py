from pathlib import Path
import tempfile,unittest,hashlib
from core.engine import EmotionEngine

class Review(unittest.TestCase):
    def test_replay(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"m.json"
            e=EmotionEngine(path)
            def add(part="",note="好看"):
                return e.apply_life_event("video","感想",[dict(axis="valence",dir="up",tier="low")],note,excerpt="review:"+hashlib.sha256((part or "?p=1").encode()).hexdigest())
            add()
            e=EmotionEngine(path)
            self.assertEqual(add("?p=1")["occurrences"],2)
            add("?p=2")
            add("?p=2","有点想家")
            self.assertEqual(len(e.memories),3)
            e.memories[-1].pinned=True
            add("?p=2","有点想家")
            self.assertEqual(len(e.memories),4)
