import tempfile, unittest, time
from datetime import datetime
from pathlib import Path
from core.engine import EmotionEngine
from core.models import infer_life_tag, MEDIA_EVENTS


class Digital(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)/"a.json"
        self.e = EmotionEngine(self.path)
        self.t = time.time()-2*86400

    def add(self, hours=0, kind="digital_reading", note="片段 A！", direction="up", tier="low"):
        return self.e.apply_life_event(kind,note,[dict(axis="valence",dir=direction,tier=tier)],note,now=self.t+3600*hours)

    def test_classification(self):
        for k,v in MEDIA_EVENTS.items():
            self.assertEqual(infer_life_tag(k),v)
        self.assertEqual(infer_life_tag("video","和伙伴一起看了一小段视频，感到快乐"),"watch_party")
        self.assertEqual(infer_life_tag("","今天听歌，阅读，星邮"),"chat")

    def test_city_57_media_events(self):
        cases = (
            ("digital_focus_companion", "companion", "专注陪伴", "🤝"),
            ("digital_game_companion", "game_companion", "游戏陪伴", "🕹️"),
            ("digital_drawing", "creating", "画室与创作", "🎨"),
            ("digital_creator", "creating", "画室与创作", "🎨"),
            ("digital_open_read", "reading", "自主阅读", "📖"),
        )
        for kind, tag, label, icon in cases:
            with self.subTest(kind=kind):
                self.assertEqual(infer_life_tag(kind), tag)
                path = self.path.with_name(kind + ".json")
                self.e = EmotionEngine(path)
                for hours, tier, ttl in ((0, "low", 36), (24, "mid", 72), (48, "high", 336)):
                    self.add(hours, kind=kind)
                    self.e = EmotionEngine(path)
                    self.assertEqual(len(self.e.memories), 1)
                    item = self.e.memories[0]
                    self.assertEqual((item.life_tag, item.tier, item.ttl_hours), (tag, tier, ttl))
                state = self.e.get_state()
                self.assertEqual(state["available_life_tags"], [
                    dict(tag=tag, label=label, icon=icon, count=1)
                ])
                self.assertEqual(state["memories"][0]["life_tag_icon"], icon)
                self.assertEqual(self.e.get_mood_prompt_hint()["media_preferences"], [label])

    def test_restart_promotion(self):
        self.add()
        self.e=EmotionEngine(self.path)
        self.add(24)
        self.assertEqual(self.e.memories[0].tier,"mid")
        self.e=EmotionEngine(self.path)
        self.add(48)
        item=self.e.memories[0]
        self.assertEqual((item.tier,item.ttl_hours,item.pinned),("high",336,False))
        self.assertEqual(self.e.get_mood_prompt_hint()["media_preferences"],["自主阅读"])
        self.assertNotIn("片段",str(self.e.get_mood_prompt_hint()))
        self.e.settings["enable_memory_recall"]=False
        self.assertEqual(self.e.get_mood_prompt_hint()["media_preferences"],[])
        self.e.settings["enable_memory_recall"]=True
        self.e.forget_memory(item.id)
        self.assertEqual(self.e.get_mood_prompt_hint()["media_preferences"],[])

    def test_burst(self):
        self.add()
        axes=self.e.axes.copy()
        for _ in range(100):
            out=self.add(note="片段A")
        self.assertEqual(out["occurrences"],101)
        self.assertEqual(self.e.axes,axes)
        self.assertEqual(len(self.e.memories),1)
        self.assertEqual(self.e.memories[0].tier,"low")
        self.assertFalse(self.e._media_preference(self.t))

    def test_midnight(self):
        self.t=datetime(2026,12,31,23,59).timestamp()
        self.add()
        self.add(0.1)
        self.assertEqual(self.e.memories[0].tier,"low")

    def test_valence_and_scope(self):
        self.add()
        self.add(direction="down")
        self.add(kind="digital_listening")
        self.assertEqual(len(self.e.memories),3)
        self.add(24,direction="down")
        self.assertFalse(self.e._media_preference(self.t+86400))
        self.assertFalse(EmotionEngine(self.path.with_name("b.json")).memories)

    def test_disabled_expiry(self):
        self.add()
        self.e.apply_drift(self.t+37*3600)
        self.assertFalse(self.e.memories)
        self.e.settings["enabled"]=False
        self.assertTrue(self.add()["skipped"])
        self.assertNotIn("media_preferences",self.e.get_mood_prompt_hint())

    def test_manual_and_strong(self):
        self.add()
        self.e.edit_memory(self.e.memories[0].id,summary="编辑")
        self.add(24,note="编辑")
        self.assertEqual(len(self.e.memories),2)
        self.add(48,note="编辑",tier="mid")
        self.assertEqual(self.e.memories[-1].tier,"high")
