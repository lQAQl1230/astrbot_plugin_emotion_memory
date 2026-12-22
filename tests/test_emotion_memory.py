import asyncio
from copy import deepcopy
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
from shutil import rmtree
from tempfile import gettempdir
from threading import Thread
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit
from urllib.request import Request, urlopen
from uuid import uuid4

from astrbot_plugin_emotion_memory.core.engine import DEFAULTS, EmotionEngine
from astrbot_plugin_emotion_memory.core.judge import (
    JudgeQueue, build_judge_prompt, fetch_city_context, has_heavy_tone,
    parse_judge_json, run_judge,
)
from astrbot_plugin_emotion_memory.core.models import AXES_SPEC, TIER_DELTAS
from astrbot_plugin_emotion_memory.core.server import EmotionHTTPServer


NOW = datetime(2026, 1, 1, 12).timestamp()
SPEAKER = "test-speaker"


def result(*deltas, soothing=False, reason="语气有变化", note=""):
    return {
        "deltas": [dict(axis=axis, dir=direction, tier=tier) for axis, direction, tier in deltas],
        "reason": reason, "memory_note": note, "soothing": soothing,
    }


class TempEngine:
    def setUp(self):
        super().setUp()
        root = Path(gettempdir()).resolve()
        self.directory = root / f"emotion-memory-test-{uuid4().hex}"
        self.directory.mkdir()
        self.addCleanup(rmtree, self.directory)
        self.path = self.directory / "state.json"
        self.engine = EmotionEngine(self.path, now=NOW)

    def apply(self, *deltas, **kwargs):
        self.engine.apply_judge_result(SPEAKER, result(*deltas, **kwargs), NOW)

    def state(self):
        return self.engine.get_state(SPEAKER, NOW)


class EngineTests(TempEngine, unittest.TestCase):
    def test_city_life_events_change_mood_and_are_recalled_without_speaker_relation(self):
        self.engine.apply_life_event(
            "weather", "突遇暴雨", [{"axis": "valence", "dir": "down", "tier": "mid"}],
            "雨中等车时有些狼狈", now=NOW,
        )
        state = self.state()
        self.assertLess(state["axes"]["valence"], 50)
        self.assertEqual(state["trend"][-1]["speaker_id"], "__city_life__")
        self.assertEqual(state["judge_logs"][-1]["speaker_name"], "城市生活")
        self.assertEqual(state["memories"][-1]["speaker_name"], "城市生活")
        self.assertNotIn("__city_life__", {item["speaker_id"] for item in state["speakers"]})
        self.assertIn("暴雨", self.engine.compose_injection("user1", now=NOW + 1))

    def test_memory_overview_counts_active_memories_and_trust_relations(self):
        self.engine.apply_judge_result(
            "trust-only", result(("trust", "up", "low")), NOW, "仅有信任"
        )
        cases = [
            (SPEAKER, "好友", "安心", "low", 48, True, 2),
            (SPEAKER, "好友", "安心", "high", 100, False, 3),
            (SPEAKER, "好友", "开心", "mid", 36, False, 0),
            ("other", "另一位", "安心", "high", 258, False, 1),
            ("other", "另一位", "开心", "mid", 65, False, 0),
            (SPEAKER, "好友", "开心", "low", 0, False, 0),
            ("expired", "已过期", "开心", "low", 24, False, 9),
        ]
        for speaker, name, tag, tier, age, pinned, recalls in cases:
            self.engine.add_memory(
                speaker, "一条测试记忆", emotion_tag=tag, tier=tier, pinned=pinned,
                speaker_name=name, now=NOW - age * 3600,
            )
            self.engine.memories[-1].recall_count = recalls

        before = deepcopy(self.engine.memories)
        overview = self.state()["memory_overview"]
        self.assertEqual(overview, self.engine.build_memory_overview(NOW))
        self.assertEqual(self.engine.memories, before)
        self.assertEqual(overview, {
            "total": 6, "pinned_count": 1, "expiring_soon_count": 3,
            "total_recalls": 6, "speaker_count": 3,
            "strength_buckets": [
                {"label": "80–100%", "count": 2},
                {"label": "60–79%", "count": 1},
                {"label": "40–59%", "count": 1},
                {"label": "20–39%", "count": 1},
                {"label": "0–19%", "count": 1},
            ],
            "emotion_distribution": [{"tag": "安心", "count": 3}, {"tag": "开心", "count": 3}],
            "tier_distribution": [
                {"tier": "pinned", "label": "永久珍藏", "count": 1},
                {"tier": "high", "label": "深刻印记", "count": 2},
                {"tier": "mid", "label": "中期挂念", "count": 2},
                {"tier": "low", "label": "瞬时印象", "count": 1},
            ],
            "speaker_distribution": [
                dict(speaker_id=SPEAKER, speaker_name="好友", count=4, pinned_count=1),
                dict(speaker_id="other", speaker_name="另一位", count=2, pinned_count=0),
                dict(speaker_id="trust-only", speaker_name="仅有信任", count=0, pinned_count=0),
            ],
        })

    def test_clamps_baselines_and_persists_settings(self):
        self.engine.update_settings({"baselines": dict.fromkeys([*AXES_SPEC, "trust"], -99)})
        for axis, spec in AXES_SPEC.items():
            self.assertEqual(self.state()["settings"]["baselines"][axis], spec["min_base"])
        self.assertEqual(self.engine.baselines["trust"], 40)
        self.engine.update_settings({"baselines": dict.fromkeys([*AXES_SPEC, "trust"], 999)})
        self.engine.calm_down(NOW)
        for axis, spec in AXES_SPEC.items():
            self.assertEqual(self.state()["axes"][axis], spec["max_base"])
        loaded = EmotionEngine(self.path, settings={"batch_turns": 3})
        self.assertEqual(loaded.baselines["trust"], 80)
        self.assertEqual(loaded.runtime_settings()["batch_turns"], 3)
        self.assertEqual(loaded.axes, self.engine.axes)

    def test_storage_keeps_previous_file_on_failed_replace(self):
        self.engine.save()
        previous = self.path.read_bytes()
        with patch("astrbot_plugin_emotion_memory.core.storage.os.replace", side_effect=OSError):
            with self.assertRaises(OSError):
                self.engine.storage.save({"replacement": True})
        self.assertEqual(self.path.read_bytes(), previous)
        self.assertEqual(list(self.directory.iterdir()), [self.path])

    def test_hurt_and_anger_are_independent(self):
        self.apply(("hurt", "up", "mid"))
        self.assertEqual(self.state()["axes"]["hurt"], 9)
        self.assertEqual(self.state()["axes"]["anger"], 0)
        self.apply(("anger", "up", "low"))
        self.assertEqual(self.state()["axes"]["anger"], 4)
        self.assertEqual(self.state()["axes"]["hurt"], 9)

    def test_tiers_and_fuse(self):
        self.assertEqual(TIER_DELTAS, {"low": 4., "mid": 9., "high": 16.})
        for tier, change in (("low", 4), ("mid", 9), ("high", 8)):
            for direction, sign in (("up", 1), ("down", -1)):
                with self.subTest(tier=tier, direction=direction):
                    self.engine.calm_down(NOW)
                    self.apply(("valence", direction, tier))
                    state = self.state()
                    self.assertEqual(state["axes"]["valence"], 50 + sign * change)
                    self.assertEqual(state["judge_logs"][-1]["fused"], tier == "high")
        self.engine.update_settings({"single_step_fuse_threshold": 16})
        self.engine.calm_down(NOW)
        self.apply(("valence", "up", "high"))
        self.assertEqual(self.state()["axes"]["valence"], 66)
        self.apply(("valence", "up", "high"))
        self.assertLess(self.state()["axes"]["valence"], 82)

    def test_soothing_metabolizes_hurt_and_anger(self):
        self.apply(("hurt", "up", "mid"), ("anger", "up", "mid"),
                   ("valence", "down", "mid"), ("calmness", "down", "mid"))
        first = self.state()["axes"]
        self.apply(soothing=True)
        second = self.state()["axes"]
        for axis in ("hurt", "anger"):
            self.assertLess(second[axis], first[axis])
        for axis in ("valence", "calmness"):
            self.assertGreater(second[axis], first[axis])

    def test_trust_floor_lock_and_unlock(self):
        self.engine.update_settings({"trust_floor": 55})
        for _ in range(3):
            self.apply(("trust", "down", "high"))
        speakers = {item["speaker_id"]: item for item in self.state()["speakers"]}
        relation = speakers[SPEAKER]
        self.assertGreaterEqual(relation["trust"], 55)
        self.assertEqual(relation["negative_streak"], 3)
        self.assertTrue(relation["drop_locked"])
        self.apply(("trust", "down", "mid"))
        speakers = {item["speaker_id"]: item for item in self.state()["speakers"]}
        self.assertEqual(speakers[SPEAKER], relation)
        self.assertEqual(self.engine.trust_for("another"), 60)
        self.engine.unlock_trust(SPEAKER)
        speakers = {item["speaker_id"]: item for item in self.state()["speakers"]}
        self.assertFalse(speakers[SPEAKER]["drop_locked"])
        self.assertEqual(speakers[SPEAKER]["negative_streak"], 0)
        for _ in range(3):
            self.apply(("trust", "down", "mid"))
        self.apply(("trust", "up", "high"))
        speakers = {item["speaker_id"]: item for item in self.state()["speakers"]}
        self.assertFalse(speakers[SPEAKER]["drop_locked"])
        self.engine.update_settings({"trust_floor": 90})
        self.assertEqual(self.engine.trust_for(SPEAKER), 90)

    def test_memory_ttl_recall_and_manual_controls(self):
        for tier, note in (("low", "夜里看星星"), ("mid", "江边散步"), ("high", "周末逛花园")):
            self.apply(("hurt", "up", tier), note=note)
        memories = self.state()["memories"]
        self.assertEqual([item["ttl_hours"] for item in memories], [24, 72, 336])
        low, mid, high = [item["id"] for item in memories]
        hint = self.engine.compose_injection(SPEAKER, "一起去看星星", NOW + 3600)
        self.assertIn("夜里看星星", hint)
        recalled = {item["id"]: item for item in self.state()["memories"]}
        self.assertEqual(recalled[low]["recall_count"], 1)
        self.assertGreater(recalled[low]["ttl_hours"], 24)
        self.engine.apply_drift(NOW + 24 * 3600)
        self.assertIn(low, [item.id for item in self.engine.memories])
        self.engine.apply_drift(NOW + 30 * 3600)
        self.assertNotIn(low, [item.id for item in self.engine.memories])
        self.engine.forget_memory(mid)
        self.engine.pin_memory(high, True)
        self.engine.apply_drift(NOW + 500 * 3600)
        self.assertEqual([item.id for item in self.engine.memories], [high])
        self.engine.pin_memory(high, False)
        self.engine.apply_drift(NOW + 500 * 3600)
        self.assertEqual(self.engine.memories, [])

    def test_injection_cooldown_and_high_tier_invalidation(self):
        initial = self.engine.compose_injection(SPEAKER, now=NOW)
        self.apply(("hurt", "up", "mid"), note="在河边聊天")
        self.assertIn("在河边聊天", self.engine.compose_injection(SPEAKER, "河边", NOW + 1))
        self.assertEqual(self.engine.compose_injection(SPEAKER, "晚饭吃什么", NOW + 1), initial)
        self.apply(("hurt", "up", "high"), ("valence", "down", "mid"),
                   reason="心里难受" * 6, note="河边的那段小插曲让人委屈" * 20)
        fresh = self.engine.compose_injection(SPEAKER, "河边", NOW + 2)
        self.assertNotEqual(fresh, initial)
        self.assertLessEqual(len(fresh), 150)
        self.assertIn("认不认、怎么表达由你自己决定", fresh)
        self.assertNotIn("河边", self.engine.compose_injection("stranger", "河边", NOW + 2))
        self.engine.update_settings({"max_inject_chars": 30})
        self.assertLessEqual(len(self.engine.compose_injection(SPEAKER, now=NOW + 2)), 30)
        self.engine.update_settings({"enabled": False})
        self.assertEqual(self.engine.compose_injection(SPEAKER, now=NOW + 2), "")

    def test_recall_reinforcement_is_limited_across_reloads(self):
        self.apply(("valence", "up", "mid"), note="一起在河边散步")
        self.engine.compose_injection(SPEAKER, "河边", NOW + 1)
        item = self.engine.memories[0]
        first_ttl = item.ttl_hours
        reloaded = EmotionEngine(self.path, now=NOW + 2)
        self.assertIn("河边散步", reloaded.compose_injection(SPEAKER, "河边", NOW + 2))
        self.assertEqual(reloaded.memories[0].recall_count, 1)
        self.assertEqual(reloaded.memories[0].ttl_hours, first_ttl)
        reloaded.memories[0].ttl_hours = 143
        reloaded.compose_injection(SPEAKER, "河边", NOW + 3601)
        self.assertEqual(reloaded.memories[0].recall_count, 2)
        self.assertEqual(reloaded.memories[0].ttl_hours, 144)

    def test_city_memory_uses_largest_applied_change_and_scale(self):
        self.engine.update_settings({"emotion_impact_scale": 1.2})
        self.engine.apply_life_event("walk", "散步回来", [
            {"axis": "valence", "dir": "up", "tier": "mid"},
            {"axis": "energy", "dir": "down", "tier": "low"},
        ], now=NOW)
        self.assertAlmostEqual(self.engine.axes["valence"], 60.8)
        self.assertEqual(self.engine.memories[0].axis, "valence")
        self.assertEqual(self.engine.memories[0].tier, "mid")
        self.apply(("anger", "up", "low"), ("trust", "up", "mid"))
        self.assertAlmostEqual(self.engine.axes["anger"], 4.8)
        self.assertAlmostEqual(self.engine.trust_for(SPEAKER), 67.2)

    def test_independent_city_scale_uses_original_impact_for_events_and_soothing(self):
        self.engine.update_settings({"emotion_impact_scale": 1.2, "city_emotion_impact_scale": 1.5})
        self.apply(("anger", "up", "low"))
        self.assertAlmostEqual(self.engine.axes["anger"], 4.8)
        self.engine.apply_life_event("walk", "散步回来", [
            {"axis": "valence", "dir": "up", "tier": "mid"},
        ], soothing=True, now=NOW)
        self.assertAlmostEqual(self.engine.axes["valence"], 50 + 13.5 + 3 * (36.5 / 50))
        self.assertAlmostEqual(self.engine.axes["anger"], 3.0)
        self.assertAlmostEqual(self.engine.runtime_settings()["emotion_impact_scale"], 1.2)

    def test_explicit_target_correction_reverses_only_the_recent_scoped_judgement(self):
        self.engine.apply_judge_result(
            SPEAKER, result(("valence", "down", "mid"), ("anger", "up", "low"),
                            ("trust", "down", "mid"), note="以为被当面否定"),
            NOW, trigger_excerpt="没救了你", target_scope="chat-a", single_message=True,
        )
        candidate = self.engine.recent_target_judgement(SPEAKER, "chat-a", NOW + 45)
        self.assertIsNone(self.engine.recent_target_judgement(SPEAKER, "chat-b", NOW + 45))
        self.assertIsNone(self.engine.recent_target_judgement("other", "chat-a", NOW + 45))
        self.assertIsNone(self.engine.recent_target_judgement(SPEAKER, "chat-a", NOW + 181))
        self.engine.apply_life_event("walk", "散步顺利", [
            {"axis": "energy", "dir": "up", "tier": "mid"},
        ], now=NOW + 20)
        correction = result(reason="澄清对象是第三方")
        correction["correct_previous_target"] = True
        self.engine.apply_judge_result(
            SPEAKER, correction, NOW + 45, trigger_excerpt="我说的是别人",
            target_scope="chat-a", single_message=True, correction_for=candidate["log_id"],
        )
        self.assertAlmostEqual(self.engine.axes["valence"], 50)
        self.assertAlmostEqual(self.engine.axes["anger"], 0)
        self.assertGreater(self.engine.axes["energy"], 65)
        self.assertEqual(self.engine.trust_for(SPEAKER), 60)
        self.assertEqual([item.note for item in self.engine.memories], ["散步顺利"])
        self.assertTrue(self.engine.judge_logs[0]["corrected"])
        self.assertIn("已纠正", self.engine.judge_logs[-1]["reason"])
        self.assertIsNone(self.engine.recent_target_judgement(SPEAKER, "chat-a", NOW + 46))
        history = self.engine.recent_judgements(SPEAKER, "chat-a")
        self.assertTrue(history[0]["判分已撤销"])
        self.assertFalse(history[1]["判分已撤销"])

    def test_prompt_history_keeps_two_scoped_judgements_in_order(self):
        for index in range(3):
            judgement = dict(result(reason=f"理由{index}"), target_kind="third_party")
            self.engine.apply_judge_result(
                SPEAKER, judgement, NOW + index, trigger_excerpt=f"同会话原话{index}",
                target_scope="chat-a",
            )
        self.engine.apply_judge_result(SPEAKER, None, NOW + 3, trigger_excerpt="请求失败")
        self.engine.apply_judge_result(
            SPEAKER, result(), NOW + 4, trigger_excerpt="另一个会话", target_scope="chat-b",
        )
        self.engine.apply_judge_result(
            "other", result(), NOW + 5, trigger_excerpt="另一个说话人", target_scope="chat-a",
        )
        reloaded = EmotionEngine(self.path, now=NOW + 6)
        history = reloaded.recent_judgements(SPEAKER, "chat-a")
        self.assertEqual([entry["原话摘录"] for entry in history], ["同会话原话1", "同会话原话2"])
        self.assertEqual([entry["判定对象"] for entry in history], ["第三方", "第三方"])
        prompt = build_judge_prompt("刚才说的是他", 60, history=history)
        payload = json.loads(prompt.split("\n", 1)[1])
        self.assertEqual(payload["最近判分"], history)
        self.assertEqual(payload["当前批次"], ["刚才说的是他"])
        self.assertIsNone(payload["上一轮待核对原话"])
        self.assertIn("历史内容不再计分", prompt)
        self.assertEqual(reloaded.recent_judgements(SPEAKER, ""), [])

    def test_recall_can_be_disabled_without_stopping_recording_or_expiry(self):
        self.apply(("hurt", "up", "mid"), note="夜里看星星觉得踏实")
        self.assertIn("。想起：", self.engine.compose_injection(SPEAKER, "看星星", NOW))
        self.engine.update_settings({"enable_memory_recall": False})
        hint = self.engine.compose_injection(SPEAKER, "看星星", NOW + 1)
        self.assertIn("内在体感参考", hint)
        self.assertIn("起因：语气有变化", hint)
        self.assertNotIn("。想起：", hint)
        self.assertNotIn("。想起：", self.state()["subconscious_preview"])
        self.assertEqual(self.state()["memories"][0]["recall_count"], 1)
        self.apply(("valence", "up", "low"), note="散步后心情明快")
        self.assertEqual(len(self.state()["memories"]), 2)
        self.engine.apply_drift(NOW + 25 * 3600)
        self.assertEqual([item.note for item in self.engine.memories], ["夜里看星星觉得踏实"])

    def test_manual_memory_lifecycle_and_retention(self):
        with self.assertRaises(ValueError):
            self.engine.add_memory(SPEAKER, "  ")
        with self.assertRaises(ValueError):
            self.engine.add_memory(SPEAKER, "感受", tier="invalid")

        item = self.engine.add_memory(SPEAKER, "花园里的暖意" * 30, tier="high", now=NOW)
        self.assertEqual(len(item.note), 120)
        self.assertEqual((item.axis, item.direction), ("calmness", "up"))
        for seconds in (1, 2):
            self.assertIn("。想起：", self.engine.compose_injection(SPEAKER, "花园", NOW + seconds))
        view = self.state()["memories"][0]
        self.assertEqual(view["tier_label"], "深刻印记")
        self.assertEqual(view["initial_ttl_hours"], 336.0)
        self.assertEqual(view["extended_hours"], 6.0)
        self.assertEqual(view["retention_reason"], "深刻印记 · 初始 336h · 话题唤回 1 次（+6.0h）")

        with self.assertRaisesRegex(ValueError, "^memory_not_found$"):
            self.engine.edit_memory("missing", summary="新的感受")
        self.engine.edit_memory(
            item.id, summary="被忽略后觉得低落", reason="被忽略",
            emotion_tag="低落", tier="low", now=NOW + 60,
        )
        loaded = EmotionEngine(self.path)
        edited = loaded.get_state(SPEAKER, now=NOW + 60)["memories"][0]
        self.assertEqual((edited["axis"], edited["direction"]), ("valence", "down"))
        self.assertEqual(edited["summary"], "被忽略后觉得低落")
        self.assertEqual(edited["reason"], "被忽略")
        self.assertEqual(edited["created_at"], NOW + 60)
        self.assertEqual(edited["ttl_hours"], 24.0)
        self.assertEqual(edited["initial_ttl_hours"], 24.0)
        self.assertEqual(edited["extended_hours"], 0.0)
        self.assertEqual(edited["tier_label"], "瞬时印象")

        self.engine.edit_memory(item.id, tier="mid", pinned=True, now=NOW + 120)
        pinned = self.state()["memories"][0]
        self.assertEqual(pinned["created_at"], NOW + 60)
        self.assertEqual(pinned["ttl_hours"], 24.0)
        self.assertEqual(pinned["tier_label"], "永久珍藏")
        self.assertEqual(pinned["retention_reason"], "已锁死永久珍藏")
        other = self.engine.add_memory("other", "觉得愉快", now=NOW)
        self.engine.add_memory(SPEAKER, "心里发堵", now=NOW)
        self.assertEqual(self.engine.clear_memories(SPEAKER), 1)
        self.assertEqual(self.engine.clear_memories(SPEAKER, include_pinned=True), 1)
        self.assertEqual([entry.id for entry in self.engine.memories], [other.id])
        self.assertEqual(self.engine.clear_memories(), 1)
        self.assertEqual(EmotionEngine(self.path).memories, [])

    def test_legacy_memory_uses_tier_as_initial_ttl(self):
        self.apply(("hurt", "up", "mid"), note="在河边聊天")
        saved = self.engine.storage.load()
        legacy = saved["memories"][0]
        del legacy["initial_ttl_hours"]
        legacy["ttl_hours"] = 75.6
        self.engine.storage.save(saved)
        view = EmotionEngine(self.path).get_state(SPEAKER, now=NOW)["memories"][0]
        self.assertEqual(view["initial_ttl_hours"], 72.0)
        self.assertEqual(view["extended_hours"], 3.6)

    def test_half_life_weather_and_sleep(self):
        self.apply(("valence", "up", "mid"))
        city = {"hour": 12, "active_block": {"activity": "午睡", "id": "schedule"},
                "weather": {"condition": "小雨", "has_rain": True}}
        original = deepcopy(city)
        self.engine.apply_drift(NOW + 7200, city)
        self.assertEqual(city, original)
        self.assertAlmostEqual(self.engine.axes["valence"], 53.5)
        self.assertLess(self.engine.axes["energy"], 65)
        self.assertEqual(self.engine.baselines["energy"], 65)
        self.assertEqual(self.engine.baselines["valence"], 50)
        self.engine.calm_down(NOW)
        self.engine.apply_drift(NOW + 14400, {"hour": 23})
        self.assertEqual(self.engine.axes["energy"], 62)

    def test_care_daily_limit_cooldown_and_no_answer(self):
        self.engine.axes["valence"] = 20
        self.assertTrue(self.engine.claim_care("session", 1, 60, NOW))
        self.assertFalse(self.engine.claim_care("session", 1, 60, NOW + 86400))
        self.engine.acknowledge_care("another")
        self.assertFalse(self.engine.claim_care("session", 1, 60, NOW + 86400))
        self.engine.acknowledge_care("session")
        self.assertFalse(self.engine.claim_care("session", 1, 60, NOW + 1800))
        self.assertFalse(self.engine.claim_care("session", 1, 60, NOW + 7200))
        self.assertTrue(self.engine.claim_care("session", 1, 60, NOW + 86400))

    def test_log_and_trend_bounds(self):
        with patch.object(self.engine.storage, "save"):
            for _ in range(125):
                self.apply()
        self.assertEqual(len(self.state()["judge_logs"]), 80)
        self.assertEqual(len(self.state()["trend"]), 120)


class JudgeTests(TempEngine, unittest.IsolatedAsyncioTestCase):
    def test_prompt_limits_memory_note_to_subjective_feelings(self):
        prompt = build_judge_prompt("用户说的话", 60)
        self.assertIn("memory_note 只写事件留下的主观感受", prompt)
        self.assertIn("被催促时心里发堵", prompt)
        self.assertIn("被耐心顺着哄好觉得踏实", prompt)
        self.assertIn("绝不写居住地、喜好、作息等客观档案事实", prompt)

    def test_prompt_and_parser(self):
        prompt = build_judge_prompt(["真实输入"], 67)
        for term in ("烦", "委屈", "生气", "67.0", "真实输入", "打趣"):
            self.assertIn(term, prompt)
        self.assertTrue(has_heavy_tone("你太过分了！！"))
        self.assertFalse(has_heavy_tone("晚饭吃什么？"))
        good = result(("hurt", "up", "mid"))
        self.assertEqual(parse_judge_json(json.dumps(good)), good)
        self.assertEqual(parse_judge_json(json.dumps(dict(good, target_kind="third_party")))
                         ["target_kind"], "third_party")
        self.assertEqual(parse_judge_json(json.dumps(dict(good, target_kind="其他")))
                         ["target_kind"], "unclear")
        fenced = f"```json\n{json.dumps(good)}\n```"
        self.assertEqual(parse_judge_json(fenced), good)
        long_reason = parse_judge_json(json.dumps(result(reason="字" * 28)))
        self.assertIsNotNone(long_reason)
        self.assertEqual(long_reason["reason"], "字" * 25)
        earlier = build_judge_prompt(["说的是别人"], 60, {"trigger_excerpt": "没救了你"})
        self.assertIn("没救了你", earlier)
        self.assertIn("correct_previous_target", earlier)
        for malformed in (
            "不是 JSON", "null", '{"deltas": []}',
            json.dumps(result(("hurt", "up", "mid"), ("hurt", "down", "low"))),
            json.dumps(result(("schedule", "up", "mid"))),
            json.dumps(result(reason=123)),
            json.dumps(dict(good, correct_previous_target="true")),
        ):
            self.assertIsNone(parse_judge_json(malformed))

    async def test_offline_timeout_and_invalid_json_skip_without_memory(self):
        async def offline(_):
            raise OSError("offline")

        async def slow(_):
            await asyncio.sleep(1)
            return "{}"

        async def invalid(_):
            return "不是 JSON"

        before = self.state()
        for provider in (offline, slow, invalid):
            score = await run_judge(provider, "评分", .01)
            self.assertIsNone(score)
            self.engine.apply_judge_result(SPEAKER, score, NOW)
            state = self.state()
            self.assertTrue(state["judge_logs"][-1]["skipped"])
            for key in ("axes", "trend", "memories", "speakers"):
                self.assertEqual(state[key], before[key])

    async def test_queue_batch_idle_and_heavy_priority(self):
        seen = []
        finished = asyncio.Event()

        async def evaluate(session, speaker, messages):
            seen.append((session, speaker, messages))
            finished.set()

        options = dict(DEFAULTS)
        queue = JudgeQueue(evaluate, lambda: options, self.fail)
        self.addAsyncCleanup(queue.close)
        loop = asyncio.get_running_loop()
        queue.submit("ordinary", SPEAKER, "第一轮")
        timer = queue.timers[("ordinary", SPEAKER)]
        self.assertAlmostEqual(timer.when() - loop.time(), 25, delta=.5)
        self.assertEqual(seen, [])
        queue.submit("ordinary", SPEAKER, "第二轮")
        queue.submit("urgent", "other", "这太过分了！！")
        await asyncio.wait_for(queue.ready.join(), 1)
        self.assertEqual(seen, [
            ("urgent", "other", ["这太过分了！！"]),
            ("ordinary", SPEAKER, ["第一轮", "第二轮"]),
        ])
        finished.clear()
        options["idle_flush_seconds"] = .02
        queue.submit("idle", SPEAKER, "剩下的一轮")
        await asyncio.wait_for(finished.wait(), 1)
        self.assertEqual(seen[-1], ("idle", SPEAKER, ["剩下的一轮"]))
        self.assertFalse(queue.pending)

    async def test_city_fetch_only_uses_get(self):
        calls = []
        city = {"ok": True, "hour": 12, "weather": {"condition": "小雨"},
                "active_block": {"activity": "午睡"}, "plan": {"schedule": ["午睡"]}}
        original = deepcopy(city)

        class CityHandler(BaseHTTPRequestHandler):
            def do_GET(self):
                calls.append((self.command, self.path))
                content = json.dumps(city).encode()
                self.send_response(200)
                self.end_headers()
                self.wfile.write(content)

            def log_message(self, *_):
                return

        server = ThreadingHTTPServer(("127.0.0.1", 0), CityHandler)
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            snapshot = await fetch_city_context(f"http://127.0.0.1:{server.server_port}", "角色 & 1")
        finally:
            await asyncio.to_thread(server.shutdown)
            server.server_close()
            thread.join()
        self.assertEqual(len(calls), 1)
        method, path = calls[0]
        self.assertEqual(method, "GET")
        self.assertEqual(urlsplit(path).path, "/state")
        self.assertEqual(parse_qs(urlsplit(path).query), {"character_id": ["角色 & 1"]})
        self.assertNotIn("plan", snapshot)
        self.engine.apply_drift(NOW + 3600, snapshot)
        self.assertLess(self.engine.axes["energy"], 65)
        self.assertEqual(city, original)


class HTTPTests(TempEngine, unittest.TestCase):
    def setUp(self):
        super().setUp()
        panel = self.directory / "panel"
        panel.mkdir()
        (panel / "index.html").write_text("<h1>Panel</h1>", encoding="utf-8")
        (panel / "app.js").write_text("console.log(1)", encoding="utf-8")
        self.server = EmotionHTTPServer(self.engine, 0, panel)
        self.server.start()
        self.addCleanup(self.server.stop)

    def request(self, path, body=None, headers=None):
        data = None if body is None else json.dumps(body).encode()
        request = Request(f"http://127.0.0.1:{self.server.port}{path}", data=data,
                          headers={"Content-Type": "application/json", **(headers or {})})
        with urlopen(request, timeout=2) as response:
            if response.headers.get_content_type() == "application/json":
                return json.load(response)
            return response.read().decode()

    def test_judge_endpoints_and_persisted_provider(self):
        provider_id = "judge-" + "a" * 154
        providers = [{"id": provider_id, "model": "small", "type": "openai"}]
        success = dict(
            ok=True, provider_id=provider_id, latency_ms=21, error="",
            parsed=result(("hurt", "up", "high"), note="试跑记忆"), raw_preview="判分原文",
        )
        failure = dict(
            ok=False, provider_id="missing", latency_ms=9, error="模型调用失败",
            parsed=None, raw_preview="",
        )
        probe = Mock(side_effect=[success, failure])
        unmounted_server = self.server
        self.server = EmotionHTTPServer(
            self.engine, 0, list_providers_fn=lambda: providers, probe_judge_fn=probe
        )
        self.server.start()
        self.addCleanup(self.server.stop)
        state = self.request("/settings", {"patch": {"judge_provider_id": f"  {provider_id}extra  "}})
        self.assertEqual(state["settings"]["judge_provider_id"], provider_id)
        self.assertEqual(EmotionEngine(self.path).runtime_settings()["judge_provider_id"], provider_id)
        for prefix in ("", "/api"):
            self.assertEqual(self.request(prefix + "/providers"), {
                "ok": True, "current_provider_id": provider_id, "providers": providers,
            })
        self.engine.apply_judge_result(
            SPEAKER, result(("anger", "up", "low"), note="真实记忆"),
        )
        before = self.state()
        saved = self.path.read_bytes()
        self.assertEqual(self.request("/actions/test_judge", {"provider_id": provider_id}), success)
        probe.assert_called_with(provider_id, "外面下大雨了，还好记得带热可可回来给你。")
        self.assertEqual(self.request("/api/actions/test_judge", {
            "character_id": "hajimi", "provider_id": "missing", "sample_text": "测试样本",
        }), failure)
        probe.assert_called_with("missing", "测试样本")

        for path, body, headers, code in (
            ("/api/actions/test_judge", {"provider_id": 1}, {}, 400),
            ("/actions/test_judge", {"sample_text": None}, {}, 400),
            ("/actions/test_judge", {"sample_text": "  "}, {}, 400),
            ("/actions/test_judge", {"sample_text": "字" * 501}, {}, 400),
            ("/actions/test_judge", [], {}, 400),
            ("/actions/test_judge", {}, {"Content-Type": "text/plain"}, 415),
            ("/actions/test_judge", {}, {"Host": "other.invalid"}, 403),
            ("/actions/test_judge", {}, {"Origin": "http://other.invalid"}, 403),
            ("/actions/test_judge", {"character_id": "unknown"}, {}, 404),
            ("/actions/test_judge?character_id=unknown", {}, {}, 404),
        ):
            with self.subTest(path=path, body=body, headers=headers):
                with self.assertRaises(HTTPError) as raised:
                    self.request(path, body, headers)
                self.assertEqual(raised.exception.code, code)
        self.assertEqual(probe.call_count, 2)

        self.server = unmounted_server
        self.assertEqual(self.request("/providers"), {
            "ok": True, "current_provider_id": provider_id, "providers": [],
        })
        self.assertEqual(self.request("/actions/test_judge", {}), {
            "ok": False, "provider_id": "", "latency_ms": 0, "parsed": None,
            "raw_preview": "",
            "error": "当前为独立引擎模式，未挂载 AstrBot 模型上下文，请在 AstrBot 运行状态下检测。",
        })
        self.assertEqual(self.state(), before)
        self.assertEqual(self.path.read_bytes(), saved)

    def test_static_paths_and_security(self):
        for path in ("/", "/panel", "/panel/"):
            self.assertIn("Panel", self.request(path))
        self.assertIn("console.log", self.request("/panel/app.js"))
        for path in ("/panel/%2e%2e/state.json", "/state?character_id=unknown"):
            with self.assertRaises(HTTPError) as raised:
                self.request(path)
            self.assertEqual(raised.exception.code, 404)
        with self.assertRaises(HTTPError) as raised:
            self.request("/actions/calm", {}, {"Origin": "http://example.invalid"})
        self.assertEqual(raised.exception.code, 403)
        req_opt = Request(
            f"http://127.0.0.1:{self.server.port}/actions/calm",
            headers={"Origin": "http://localhost:23290"},
            method="OPTIONS",
        )
        with urlopen(req_opt, timeout=2) as resp:
            self.assertEqual(resp.status, 204)
            self.assertEqual(resp.headers.get("Access-Control-Allow-Origin"), "http://localhost:23290")
        post_cors = self.request("/actions/calm", {}, {"Origin": "http://localhost:23290"})
        self.assertTrue(post_cors["ok"])
        req_file_opt = Request(
            f"http://127.0.0.1:{self.server.port}/actions/calm",
            headers={"Origin": "null"},
            method="OPTIONS",
        )
        with urlopen(req_file_opt, timeout=2) as resp:
            self.assertEqual(resp.status, 204)
            self.assertEqual(resp.headers.get("Access-Control-Allow-Origin"), "*")
        post_file = self.request("/actions/calm", {}, {"Origin": "null"})
        self.assertTrue(post_file["ok"])

    def test_every_endpoint_with_both_prefixes(self):
        expected = {"ok", "character_id", "display_name", "enabled", "updated_at", "axes",
                    "axes_meta", "speakers", "city_context", "subconscious_preview",
                    "judge_logs", "memories", "trend", "settings"}
        for prefix in ("", "/api"):
            with self.subTest(prefix=prefix):
                self.assertEqual(self.request(prefix + "/healthz"),
                                 {"ok": True, "service": "emotion_memory_engine"})
                self.engine.update_settings({"trust_drop_lock_streak": 1})
                self.engine.apply_judge_result(
                    SPEAKER, result(("hurt", "up", "mid"), ("trust", "down", "mid")),
                    speaker_name="测试好友", trigger_excerpt="你刚才是不是忽略我了",
                )
                state = self.request(prefix + f"/state?character_id=hajimi&speaker_id={SPEAKER}")
                self.assertTrue(expected <= state.keys())
                speakers = {item["speaker_id"]: item for item in state["speakers"]}
                self.assertTrue(speakers[SPEAKER]["drop_locked"])
                self.assertEqual(speakers[SPEAKER]["speaker_name"], "测试好友")
                self.assertEqual(state["judge_logs"][-1]["trigger_excerpt"], "你刚才是不是忽略我了")
                self.assertTrue(state["judge_logs"][-1]["changes"])
                self.assertIn("valence", state["trend"][-1])
                memory_id = state["memories"][-1]["memory_id"]
                self.assertEqual(memory_id, state["memories"][-1]["id"])
                state = self.request(prefix + "/settings", {"patch": {"baselines": {"valence": 100}, "enable_proactive_care": False}})
                axes_meta = {item["key"]: item for item in state["axes_meta"]}
                self.assertEqual(axes_meta["valence"]["baseline"], 70)
                self.assertFalse(state["settings"]["enable_proactive_care"])
                state = self.request(prefix + "/memory/pin", {"memory_id": memory_id, "pinned": True})
                self.assertTrue(state["memories"][-1]["pinned"])
                state = self.request(prefix + "/memory/forget", {"memory_id": memory_id})
                self.assertEqual(state["memories"], [])
                state = self.request(prefix + "/actions/unlock_trust", {"speaker_id": SPEAKER})
                speakers = {item["speaker_id"]: item for item in state["speakers"]}
                self.assertFalse(speakers[SPEAKER]["drop_locked"])
                state = self.request(prefix + "/actions/calm", {})
                self.assertEqual(state["axes"]["valence"], 70)
                mood = self.request(prefix + "/mood_prompt_hint?character_id=hajimi")
                self.assertTrue(mood["ok"])
                self.assertIn(mood["hint"], mood["mood_tags"])
                self.assertIn("tendency", mood)
                self.engine.axes["valence"] = 66
                self.engine.axes["energy"] = 35
                composite = self.request(prefix + "/mood_prompt_hint?character_id=hajimi")
                self.assertEqual(composite["tendency"], "indoor_rest")
                self.assertIn("lazy gentle smile", composite["comfy_tags"])
                self.engine.calm_down()

    def test_memory_mutations_with_both_prefixes(self):
        for prefix in ("", "/api"):
            with self.subTest(prefix=prefix):
                state = self.request(prefix + "/memory/add", {
                    "character_id": "hajimi", "speaker_id": SPEAKER,
                    "speaker_name": "测试好友", "summary": "说开了觉得踏实",
                })
                memory = state["memories"][0]
                self.assertEqual(memory["speaker_name"], "测试好友")
                self.assertEqual(memory["emotion_tag"], "安心")
                self.assertEqual(memory["tier_label"], "中期挂念")
                state = self.request(prefix + "/memory/edit", {
                    "memory_id": memory["id"], "summary": "说开了很开心",
                    "emotion_tag": "开心", "tier": "high", "pinned": True,
                })
                self.assertEqual(state["memories"][0]["summary"], "说开了很开心")
                self.assertEqual(state["memories"][0]["emotion_tag"], "开心")
                self.assertEqual(state["memories"][0]["retention_reason"], "已锁死永久珍藏")
                state = self.request(prefix + "/memory/clear", {"speaker_id": SPEAKER})
                self.assertEqual(len(state["memories"]), 1)
                state = self.request(prefix + "/memory/clear", {"include_pinned": True})
                self.assertEqual(state["memories"], [])

    def test_memory_mutations_validate_requests_and_origin(self):
        for path, body, status in (
            ("/memory/add", {}, 400),
            ("/memory/add", {"summary": "  "}, 400),
            ("/memory/add", {"summary": "安心", "tier": "invalid"}, 400),
            ("/memory/add", {"summary": "安心", "character_id": "unknown"}, 404),
            ("/memory/edit", {}, 400),
            ("/memory/edit", {"memory_id": "missing"}, 404),
            ("/memory/clear", {"speaker_id": None}, 400),
            ("/memory/clear", {"include_pinned": "false"}, 400),
        ):
            with self.subTest(path=path, body=body):
                with self.assertRaises(HTTPError) as raised:
                    self.request(path, body)
                self.assertEqual(raised.exception.code, status)
        for action in ("add", "edit", "clear"):
            with self.assertRaises(HTTPError) as raised:
                self.request(f"/api/memory/{action}", {}, {"Origin": "http://example.invalid"})
            self.assertEqual(raised.exception.code, 403)

    def test_memory_only_events(self):
        body = {"event_type":"shop", "reason":"熟客店", "deltas":[], "memory_note":"带了一袋曲奇"}
        for kind in ("shop","wardrobe","home_ritual"):
            self.request("/actions/life_event", {**body,"event_type":kind,"memory_note":kind})
        for invalid in ({"event_type":"other"},{"memory_note":"  "},{"memory_note":"长"*121}):
            with self.assertRaises(HTTPError) as raised:
                self.request("/actions/life_event", {**body,**invalid})
            self.assertEqual(raised.exception.code, 400)

    def test_life_event_endpoint_and_validation(self):
        body = {"event_type": "weather", "reason": "遇到暴雨", "deltas": [
            {"axis": "valence", "dir": "down", "tier": "mid"},
        ], "memory_note": "雨天有些闷闷的"}
        state = self.request("/actions/life_event", body)
        self.assertLess(state["axes"]["valence"], 50)
        for invalid in (
            {**body, "deltas": [{"axis": "unknown", "dir": "up", "tier": "low"}]},
            {**body, "deltas": [{"axis": "valence", "dir": "up", "tier": "invalid"}]},
        ):
            with self.assertRaises(HTTPError) as raised:
                self.request("/actions/life_event", invalid)
            self.assertEqual(raised.exception.code, 400)


if __name__ == "__main__":
    unittest.main()
