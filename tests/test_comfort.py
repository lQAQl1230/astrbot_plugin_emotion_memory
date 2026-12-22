import unittest,tempfile
from pathlib import Path
from core.engine import EmotionEngine

class Comfort(unittest.TestCase):
    def test_low_and_reload(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/"m.json"
            e=EmotionEngine(p)
            e.axes["hurt"]=60
            e.settings["city_emotion_impact_scale"]=1
            e.apply_life_event("home_ritual","喝热汤",[],memory_note="热汤",soothing=True)
            self.assertIn("热汤",e._comfort_hint())
            e=EmotionEngine(p)
            self.assertIn("热汤",e.comfort)
            e.axes.update(hurt=0,valence=65)
            self.assertFalse(e._comfort_hint())
            e.settings["city_emotion_impact_scale"]=0
            e.axes["hurt"]=60
            e.apply_life_event("home_ritual","听黑胶",[],memory_note="听黑胶",soothing=True)
            self.assertNotIn("黑胶",e.comfort)
