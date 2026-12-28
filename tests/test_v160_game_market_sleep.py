"""Tests for emotion_memory v1.6.0 life tags (coop_game, paper_market, takeout_wish) & sleep_state."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from core.engine import EmotionEngine
from core.models import LIFE_TAGS, infer_life_tag


class EmotionV160Tests(unittest.TestCase):
    def test_new_life_tags_and_paper_market_restraint(self):
        self.assertIn("coop_game", LIFE_TAGS)
        self.assertIn("paper_market", LIFE_TAGS)
        self.assertIn("takeout_wish", LIFE_TAGS)
        self.assertEqual(infer_life_tag("coop_game", "和室友开黑赢了"), "coop_game")
        self.assertEqual(infer_life_tag("paper_market", "模拟盘卖出止损"), "paper_market")
        self.assertEqual(infer_life_tag("takeout_wish", "心愿达成入手新风衣"), "takeout_wish")

        with tempfile.TemporaryDirectory() as tmp:
            eng = EmotionEngine(Path(tmp) / "emo.json", "hajimi", "哈基米")
            # Paper-market loss MUST clamp tier to low, block hurt/anger, and cap TTL <= 12h
            hurt_before = eng.axes["hurt"]
            anger_before = eng.axes["anger"]
            eng.apply_life_event(
                "paper_market", "模拟盘回撤止损",
                [
                    {"axis": "hurt", "dir": "up", "tier": "high"},
                    {"axis": "anger", "dir": "up", "tier": "high"},
                    {"axis": "calmness", "dir": "down", "tier": "high"},
                ],
                memory_note="模拟盘卖出一半止损，装死喝茶冷静",
                life_tag="paper_market",
                now=1_700_000_000.0,
            )
            self.assertEqual(eng.axes["hurt"], hurt_before, "paper_market must never raise hurt")
            self.assertEqual(eng.axes["anger"], anger_before, "paper_market must never raise anger")
            self.assertEqual(len(eng.memories), 1)
            mem = eng.memories[0]
            self.assertEqual(mem.life_tag, "paper_market")
            self.assertEqual(mem.tier, "low")
            self.assertLessEqual(mem.ttl_hours, 12.0)

            # Coop game & takeout wish store with proper tags
            eng.apply_life_event(
                "coop_game", "和室友开黑《星海峡谷》拿下 MVP",
                [{"axis": "valence", "dir": "up", "tier": "mid"}],
                memory_note="和室友开黑赢下星海峡谷",
                life_tag="coop_game",
                now=1_700_000_100.0,
            )
            eng.apply_life_event(
                "takeout_wish", "外卖点了红烧牛肉面",
                [{"axis": "valence", "dir": "up", "tier": "low"}],
                memory_note="热乎乎吃了一顿外卖",
                life_tag="takeout_wish",
                now=1_700_000_200.0,
            )
            tags = {m.life_tag for m in eng.memories}
            self.assertEqual(tags, {"paper_market", "coop_game", "takeout_wish"})

    def test_nested_sleep_state_recognition(self):
        with tempfile.TemporaryDirectory() as tmp:
            eng = EmotionEngine(Path(tmp) / "emo.json", "hajimi", "哈基米")
            eng.apply_drift(now=1_700_000_000.0, city_context={
                "sleep_state": {"is_sleeping": True, "phase": "nap", "label": "正在午休"},
                "active_block": {"activity": "在卧室午休补觉"},
            })
            summary = eng._city_context_summary()
            self.assertTrue(summary["is_sleeping"])


if __name__ == "__main__":
    unittest.main()
