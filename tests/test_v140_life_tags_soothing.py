"""v1.4.0 unit tests: life_tag categorization, differential TTL, gradual warm soothing, and standalone cleanliness."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from core.engine import EmotionEngine
from core.models import LIFE_TAGS, TTL_HOURS, infer_life_tag


class TestV140LifeTagsAndSoothing(unittest.TestCase):
    def test_infer_life_tag_and_standalone_default(self):
        self.assertEqual(infer_life_tag("chat", "聊天", "今天聊得开心"), "chat")
        self.assertEqual(infer_life_tag("trpg_event", "crit_failure", "淋雨"), "trpg_lesson")
        self.assertEqual(infer_life_tag("city", "熟客", "老板记得你常来"), "shop")
        self.assertEqual(infer_life_tag("city", "换装", "穿上防雨冲锋衣"), "wardrobe")
        self.assertEqual(infer_life_tag("city", "小屋", "回家用砂锅煮热汤"), "home_ritual")
        self.assertEqual(infer_life_tag("any", "any", "any", explicit_tag="wardrobe"), "wardrobe")

    def test_differential_ttl_no_permanent_hurt_and_gradual_soothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            eng = EmotionEngine(Path(tmp) / "emotion.json")
            # 1. TRPG crit_failure raises hurt on axes, but stores memory as lesson growth (not permanent hurt)
            eng.apply_life_event(
                "trpg_event",
                "淋雨大失败",
                [{"axis": "hurt", "dir": "up", "tier": "high"}, {"axis": "valence", "dir": "down", "tier": "mid"}],
                memory_note="出门没带伞被淋湿，记住以后看天气带伞",
                life_tag="trpg_lesson",
            )
            hurt_after_fail = eng.axes["hurt"]
            self.assertGreater(hurt_after_fail, 5.0)
            trpg_mem = eng.memories[-1]
            self.assertEqual(trpg_mem.life_tag, "trpg_lesson")
            self.assertNotEqual(trpg_mem.axis, "hurt")
            self.assertGreaterEqual(trpg_mem.ttl_hours, TTL_HOURS[trpg_mem.tier] * LIFE_TAGS["trpg_lesson"]["ttl_scale"] - 0.1)

            # 2. Gradual warm soothing via home_ritual (stew pot) softens ~45% of hurt, never instant 0
            eng.apply_life_event(
                "home_ritual",
                "砂锅热汤",
                [{"axis": "valence", "dir": "up", "tier": "low"}],
                memory_note="淋完雨回家喝到砂锅热汤，心里暖烘烘的",
                soothing=True,
                life_tag="home_ritual",
            )
            hurt_after_soup = eng.axes["hurt"]
            self.assertLess(hurt_after_soup, hurt_after_fail)
            self.assertGreater(hurt_after_soup, 0.0)

            # 3. State exposes available_life_tags ONLY for tags actually present
            st = eng.get_state()
            tags = {t["tag"] for t in st["available_life_tags"]}
            self.assertEqual(tags, {"trpg_lesson", "home_ritual"})
            self.assertNotIn("shop", tags)
            self.assertNotIn("wardrobe", tags)


if __name__ == "__main__":
    unittest.main()
