from collections import Counter
from copy import deepcopy
from dataclasses import asdict, replace
from datetime import datetime
from itertools import islice
import re
from time import time
from typing import Any
from uuid import uuid4

from .models import (
    AXES_SPEC, JUDGEMENT_TARGETS, LIFE_TAGS, MEDIA_TAGS, TIER_DELTAS, TRUST_SPEC, TTL_HOURS,
    EmotionMemoryItem, JudgeLogEntry, SpeakerRelation, TrendPoint,
    axis_direction_for_tag, clamp, emotion_tag_for, infer_life_tag,
)
from .storage import JsonStorage
from . import health
from .policy import canonical, meet_key, memory_tier, meaningful_chat, intake_summary


DEFAULTS = {
    "enabled": True,
    "batch_turns": 2,
    "idle_flush_seconds": 25,
    "inject_cooldown_seconds": 90,
    "max_inject_chars": 150,
    "emotion_impact_scale": 1.0,
    "city_emotion_impact_scale": 0.0,
    "single_step_fuse_threshold": 14,
    "trust_floor": 25,
    "trust_drop_lock_streak": 3,
    "judge_timeout_seconds": 30,
    "judge_provider_id": "",
    "judge_fallback_id": "",
    "enable_proactive_care": False,
    "enable_memory_recall": True,
}
_LIMITS = {
    "batch_turns": (2, 3),
    "idle_flush_seconds": (0.01, 3600),
    "inject_cooldown_seconds": (0, 3600),
    "max_inject_chars": (1, 150),
    "emotion_impact_scale": (0.5, 1.5),
    "city_emotion_impact_scale": (0.0, 1.5),
    "single_step_fuse_threshold": (0, 100),
    "trust_floor": (0, 100),
    "trust_drop_lock_streak": (1, 100),
    "judge_timeout_seconds": (0.01, 120),
}
_INTEGER_SETTINGS = {"batch_turns", "max_inject_chars", "trust_drop_lock_streak"}
_TIER_LABELS = {"low": "瞬时印象", "mid": "中期挂念", "high": "深刻印记"}
CITY_LIFE_SPEAKER_ID = "__city_life__"
CITY_LIFE_SPEAKER_NAME = "城市生活"
TARGET_CORRECTION_SECONDS = 180
RECALL_COOLDOWN_SECONDS = 3600
JUDGEMENT_HISTORY_LIMIT = 2


def _stamp(now: float | datetime | None) -> float:
    if isinstance(now, datetime):
        return now.timestamp()
    return time() if now is None else float(now)


def _keywords(value: str) -> set[str]:
    tokens = set(re.findall(r"[a-z0-9]+", value.lower()))
    tokens.update(
        value[index:index + 2] for index in range(len(value) - 1)
        if re.fullmatch(r"[\u4e00-\u9fff]{2}", value[index:index + 2])
    )
    return tokens


def _failure_reason(info):
    if not info or not info.get("judge_errors"):
        return "参谋请求失败或输出无效"
    labels = {"timeout": "超时", "network": "网络异常", "empty": "空回复",
              "invalid_json": "判分格式无效", "provider": "模型调用失败",
              "missing_provider": "未配置模型"}
    why = labels.get(info["judge_errors"][-1], "请求失败")
    extra = "，排队暂停重试" if info["judge_retry_blocked"] else ""
    return f"参谋{why}（{info['judge_attempts']}次，{info['judge_latency_ms']}ms{extra}）"


class EmotionEngine:
    """统一管理角色的短期情绪和每位说话人的长期关系。"""

    def __init__(self, path, character_id="hajimi", display_name="哈基米",
                 settings=None, now=None):
        self.storage = JsonStorage(path)
        self.lock = self.storage.lock
        self.character_id = character_id
        self.display_name = display_name
        saved = self.storage.load()
        self.settings = dict(DEFAULTS)
        self.baselines = {axis: spec["default"] for axis, spec in AXES_SPEC.items()}
        self.baselines["trust"] = TRUST_SPEC["default"]
        self.axes = {
            axis: clamp(saved.get("axes", {}).get(axis), 0, 100, spec["default"])
            for axis, spec in AXES_SPEC.items()
        }
        self.speakers = {
            key: SpeakerRelation(**value) for key, value in saved.get("speakers", {}).items()
        }
        self.memories = [EmotionMemoryItem(**item) for item in saved.get("memories", [])]
        self.health_buckets = saved.get("health_buckets", {})
        self.comfort = saved.get("comfort", {})
        if not isinstance(self.comfort, dict):
            self.comfort = {}
        self.inbox = saved.get("judge_inbox", {})
        self.queue_stats = saved.get("queue_stats", {})
        self.experiences = saved.get("experiences", {})
        self.occurrences = saved.get("occurrences", {})
        self.judge_logs = saved.get("judge_logs", [])[-80:]
        self.trend = saved.get("trend", [])[-120:]
        self.city_context = {}
        self.proactive = saved.get("proactive", {})
        self.updated_at = saved.get("updated_at", _stamp(now))
        self._cache = {}
        self._revision = 0
        self._overrides = saved.get("settings", {})
        self._apply_settings(settings or {})
        self._apply_settings(self._overrides)
        if not saved:
            self.axes = {axis: self.baselines[axis] for axis in AXES_SPEC}

    def _apply_settings(self, patch: dict) -> None:
        enabled = patch.get("enabled", patch.get("enable_emotion_hub"))
        if type(enabled) is bool:
            self.settings["enabled"] = enabled
        for name in ("enable_proactive_care", "enable_memory_recall"):
            if type(patch.get(name)) is bool:
                self.settings[name] = patch[name]
        if isinstance(patch.get("judge_fallback_id"), str):
            self.settings["judge_fallback_id"] = patch["judge_fallback_id"].strip()[:160]
        provider_id = patch.get("judge_provider_id")
        if isinstance(provider_id, str):
            self.settings["judge_provider_id"] = provider_id.strip()[:160]
        for name, (low, high) in _LIMITS.items():
            if name in patch:
                value = clamp(patch[name], low, high, self.settings[name])
                self.settings[name] = int(value) if name in _INTEGER_SETTINGS else value
        baselines = patch.get("baselines")
        if isinstance(baselines, dict):
            for axis, spec in {**AXES_SPEC, "trust": TRUST_SPEC}.items():
                if axis in baselines:
                    self.baselines[axis] = clamp(
                        baselines[axis], spec["min_base"], spec["max_base"], self.baselines[axis]
                    )
        for relation in self.speakers.values():
            relation.trust_floor = self.settings["trust_floor"]
            relation.trust = clamp(relation.trust, relation.trust_floor, 100,
                                   max(self.baselines["trust"], relation.trust_floor))
        self._runtime_settings = dict(self.settings)

    def _relation(self, speaker_id: str, speaker_name: str = "") -> SpeakerRelation:
        floor = self.settings["trust_floor"]
        relation = self.speakers.setdefault(
            speaker_id,
            SpeakerRelation(
                trust=max(self.baselines["trust"], floor),
                trust_floor=floor,
                speaker_name=speaker_name,
            ),
        )
        if speaker_name:
            relation.speaker_name = speaker_name
        return relation

    def trust_for(self, speaker_id: str) -> float:
        with self.lock:
            relation = self.speakers.get(speaker_id)
            if relation:
                return relation.trust
            return max(self.baselines["trust"], self.settings["trust_floor"])

    def runtime_settings(self) -> dict:
        # 发布整份快照，消息钩子读取配置时不会等待磁盘保存。
        return dict(self._runtime_settings)

    def save(self) -> None:
        with self.lock:
            self.storage.save({
                "axes": self.axes, "speakers": {key: asdict(rel) for key, rel in self.speakers.items()},
                "updated_at": self.updated_at, "settings": self._overrides,
                "memories": [asdict(item) for item in self.memories], "judge_logs": self.judge_logs,
                "trend": self.trend, "proactive": self.proactive,
                "health_buckets": self.health_buckets, "judge_inbox": self.inbox, "queue_stats": self.queue_stats,
                "comfort": self.comfort,
                "experiences": {m.id: self.experiences[m.id] for m in self.memories if m.id in self.experiences},
                "occurrences": {m.id: self.occurrences[m.id] for m in self.memories if m.id in self.occurrences},
            })

    def enqueue(self, record):
        with self.lock:
            if len(self.inbox) >= 256 or not self.settings["enabled"]:
                self.queue_stats["rejected"] = self.queue_stats.get("rejected", 0) + 1
                self.save()
                return False
            self.inbox[record["id"]] = record
            try:
                self.save()
            except Exception:
                self.inbox.pop(record["id"], None)
                raise
            return True

    def discard_pending(self, ids, reason):
        with self.lock:
            n = sum(self.inbox.pop(key, None) is not None for key in ids)
            if n:
                self.queue_stats[reason] = self.queue_stats.get(reason, 0) + n
                self.save()

    def commit_batch(self, ids, *args, **kwargs):
        with self.lock:
            if not ids:
                return self.apply_judge_result(*args, **kwargs)
            if any(key not in self.inbox for key in ids):
                return
            if not self.settings["enabled"]:
                return self.discard_pending(ids, "disabled")
            if _stamp(None) - min(self.inbox[key]["at"] for key in ids) >= 300:
                return self.discard_pending(ids, "expired")
            # apply_judge_result saves both the score and the updated inbox in one replace.
            snapshot = deepcopy({k: getattr(self,k) for k in (
                "axes","speakers","memories","trend","judge_logs","updated_at","_revision","inbox","occurrences","health_buckets")})
            for key in ids:
                self.inbox.pop(key)
            try:
                return self.apply_judge_result(*args, **kwargs)
            except Exception:
                self.__dict__.update(snapshot)
                raise

    def _city_signals(self, city: dict | None = None) -> tuple[bool, bool, str, str]:
        data = self.city_context if city is None else city
        if not data:
            return False, False, "", ""
        block = data.get("active_block") or data.get("current_block")
        block_label = " ".join(
            str(block.get(key, "")) for key in ("type", "activity", "title", "label", "name")
        ) if isinstance(block, dict) else str(block or "")
        place = (
            str(block.get("place") or block.get("activity") or block.get("title") or "").strip()
            if isinstance(block, dict) else ""
        ) or str(data.get("place") or "").strip()
        sleep_obj = data.get("sleep_state")
        sleeping = (
            data.get("is_sleeping") is True
            or data.get("sleeping") is True
            or (isinstance(sleep_obj, dict) and sleep_obj.get("is_sleeping") is True)
        )
        sleeping = sleeping or "睡" in block_label or "午休" in block_label or "sleep" in block_label.lower()
        weather = data.get("weather")
        wet = isinstance(weather, dict) and weather.get("has_rain") is True
        weather_text = str(weather.get("condition") or "").strip() if isinstance(weather, dict) else str(weather or "").strip()
        summary = str(data.get("weather_summary") or weather_text or "").lower()
        rainy = wet or data.get("is_raining") is True or "雨" in summary or "rain" in summary
        return sleeping, rainy, place, weather_text

    def _city_context_summary(self) -> dict:
        sleeping, rainy, place, weather_text = self._city_signals()
        return {
            "connected": bool(self.city_context),
            "place": place,
            "weather": weather_text,
            "is_sleeping": sleeping,
            "rain": rainy,
        }

    def _drift(self, now: float, city_context: dict | None = None) -> None:
        if city_context is not None:
            self.city_context = deepcopy(city_context)
        elapsed = max(0., now - self.updated_at) / 3600
        hour = datetime.fromtimestamp(now).hour
        city_hour = self.city_context.get("hour", hour)
        if isinstance(city_hour, (int, float)) and 0 <= city_hour < 24:
            hour = city_hour
        sleeping, rainy, _, _ = self._city_signals()
        for axis, spec in AXES_SPEC.items():
            target = self.baselines[axis]
            if axis == "energy" and (sleeping or hour >= 23 or hour < 7):
                target -= 6
            if rainy and axis in ("valence", "energy"):
                target -= 2
            fraction = 0.5 ** (elapsed / spec["half_life_hours"])
            self.axes[axis] = target + (self.axes[axis] - target) * fraction
        self.updated_at = max(now, self.updated_at)
        active = [item for item in self.memories if self._active(item, now)]
        if len(active) != len(self.memories):
            self.memories = active
            self.experiences = {m.id: self.experiences[m.id] for m in active if m.id in self.experiences}
            self.occurrences = {m.id: self.occurrences[m.id] for m in active if m.id in self.occurrences}
            self._revision += 1

    @staticmethod
    def _active(item: EmotionMemoryItem, now: float) -> bool:
        return item.pinned or now < item.created_at + item.ttl_hours * 3600

    def apply_drift(self, now=None, city_context=None) -> None:
        with self.lock:
            self._drift(_stamp(now), city_context)
            self.save()

    @staticmethod
    def _move(current: float, delta: float, floor=0.) -> float:
        # 越靠近目标方向的边界，剩余空间越少，变化越缓。
        room = 100 - current if delta > 0 else current - floor
        effect = delta * min(1., max(0., room) / 50)
        return clamp(current + effect, floor, 100, current)

    def _change_trust(self, relation: SpeakerRelation, delta: float, tier: str) -> None:
        if delta < 0:
            if relation.drop_locked:
                return
            relation.negative_streak += 1
            relation.drop_locked = (
                relation.negative_streak >= self.settings["trust_drop_lock_streak"]
            )
        else:
            relation.negative_streak = 0
            if tier == "high":
                relation.drop_locked = False
        relation.trust = self._move(relation.trust, delta, relation.trust_floor)

    def _scoped_judgements(self, speaker_id: str, scope: str):
        return (entry for entry in reversed(self.judge_logs)
                if entry.get("target_scope") == scope and entry["speaker_id"] == speaker_id
                and not entry["skipped"])

    def recent_judgements(self, speaker_id: str, scope: str) -> list[dict]:
        """Return chronological, prompt-safe context from this speaker's conversation."""
        if not scope:
            return []
        with self.lock:
            entries = islice(self._scoped_judgements(speaker_id, scope), JUDGEMENT_HISTORY_LIMIT)
            history = []
            for entry in entries:
                corrected = bool(entry.get("corrected"))
                history.append({
                    "原话摘录": entry.get("trigger_excerpt", ""),
                    "判定对象": JUDGEMENT_TARGETS.get(entry.get("target_kind"), "旧记录未标注"),
                    "判分理由": entry.get("reason", ""),
                    "判分已撤销": corrected,
                })
            return history[::-1]

    def recent_target_judgement(self, speaker_id: str, scope: str, now=None) -> dict | None:
        """Find the latest single-message negative judgement in this conversation."""
        if not scope:
            return None
        with self.lock:
            candidate = next(self._scoped_judgements(speaker_id, scope), None)
            if (not candidate or not candidate.get("target_single") or candidate.get("corrected")
                    or not candidate.get("trigger_excerpt")
                    or not 0 <= _stamp(now) - candidate["timestamp"] <= TARGET_CORRECTION_SECONDS):
                return None
            deltas = candidate["deltas"]
            negative = (any(deltas.get(axis, 0) < 0 for axis in ("valence", "calmness", "trust"))
                        or any(deltas.get(axis, 0) > 0 for axis in ("hurt", "anger")))
            if negative:
                return {key: candidate[key] for key in ("log_id", "trigger_excerpt", "reason")}
            return None

    def _undo_target_judgement(self, log_id: str, relation: SpeakerRelation, stamp: float) -> None:
        entry = next(entry for entry in reversed(self.judge_logs) if entry.get("log_id") == log_id)
        elapsed_hours = (stamp - entry["timestamp"]) / 3600
        for axis, delta in entry["deltas"].items():
            if axis in AXES_SPEC:
                remaining = delta * 0.5 ** (elapsed_hours / AXES_SPEC[axis]["half_life_hours"])
                value = self.axes[axis]
                self.axes[axis] = clamp(value - remaining, 0, 100, value)
        if [relation.trust, relation.negative_streak, relation.drop_locked] == entry.get("trust_after"):
            trust, relation.negative_streak, relation.drop_locked = entry["trust_before"]
            relation.trust = clamp(trust, relation.trust_floor, 100, relation.trust)
        self.memories = [item for item in self.memories
                         if item.id != entry.get("memory_id") or item.pinned]
        entry["corrected"] = True
        self._revision += 1

    def apply_judge_result(self, speaker_id: str, result: dict | None, now=None,
                           speaker_name: str = "", trigger_excerpt: str = "", *,
                           target_scope: str = "", single_message: bool = False,
                           correction_for: str = "", diagnostic: dict | None = None) -> None:
        stamp = _stamp(now)
        with self.lock:
            if not self.settings["enabled"]:
                return
            known = self.speakers.get(speaker_id)
            resolved_name = speaker_name.strip() or (known.speaker_name if known else "") or speaker_id
            excerpt = str(trigger_excerpt or "").strip()[:160]
            if result is None:
                self._log(JudgeLogEntry(
                    stamp, speaker_id, _failure_reason(diagnostic), {}, skipped=True,
                    log_id=uuid4().hex, speaker_name=resolved_name,
                    trigger_excerpt=excerpt, changes=[], fused_any=False,
                ), diagnostic)
                self.save()
                return
            self._drift(stamp)
            before = dict(self.axes)
            relation = self._relation(speaker_id, speaker_name.strip())
            resolved_name = relation.speaker_name or speaker_id
            applied = {}
            changes = []
            memory_id = ""
            trust_before = [relation.trust, relation.negative_streak, relation.drop_locked]
            correction = None
            if correction_for and result.get("correct_previous_target"):
                correction = self.recent_target_judgement(speaker_id, target_scope, stamp)
                if correction and correction["log_id"] == correction_for:
                    self._undo_target_judgement(correction_for, relation, stamp)
                    for axis, value in self.axes.items():
                        if round(value - before[axis], 2):
                            changes.append({"axis": axis, "label": AXES_SPEC[axis]["label"],
                                            "tier": "correction", "delta": round(value - before[axis], 2)})
                    if round(relation.trust - trust_before[0], 2):
                        changes.append({"axis": "trust", "label": "信任", "tier": "correction",
                                        "delta": round(relation.trust - trust_before[0], 2)})
                else:
                    correction = None
            correction_trust = relation.trust - trust_before[0]
            if correction_trust:
                applied["trust"] = round(correction_trust, 3)
            fused = False
            for entry in result["deltas"]:
                axis, direction, tier = entry["axis"], entry["dir"], entry["tier"]
                magnitude = TIER_DELTAS[tier]
                step_fused = magnitude > self.settings["single_step_fuse_threshold"]
                if step_fused:
                    magnitude /= 2
                    fused = True
                delta = magnitude if direction == "up" else -magnitude
                if axis == "trust":
                    prev = relation.trust
                    self._change_trust(relation, delta, tier)
                    actual = round(relation.trust - prev, 2)
                    applied[axis] = round(applied.get(axis, 0.0) + actual, 3)
                else:
                    prev = self.axes[axis]
                    self.axes[axis] = self._move(
                        self.axes[axis], delta * self.settings["emotion_impact_scale"],
                    )
                    actual = round(self.axes[axis] - prev, 2)
                changes.append({
                    "axis": axis,
                    "label": "信任" if axis == "trust" else AXES_SPEC[axis]["label"],
                    "tier": tier,
                    "delta": actual,
                    "fused": step_fused,
                })
            if result["soothing"]:
                self.axes["hurt"] *= .65
                self.axes["anger"] *= .60
                self.axes["valence"] = self._move(self.axes["valence"], 4.)
                self.axes["calmness"] = self._move(self.axes["calmness"], 4.)
                self._learn_comfort(before, "安慰")
            applied.update(
                (axis, round(value - before[axis], 3)) for axis, value in self.axes.items()
                if value != before[axis]
            )
            event = max(result["deltas"], key=lambda entry: (
                TIER_DELTAS[entry["tier"]], entry["axis"] != "trust"
            ), default={"axis": "valence", "tier": "low", "dir": ""})
            tier = event["tier"]
            note = result["memory_note"].strip()
            tier = memory_tier(tier, result, relation.speaker_name, applied)
            if not correction and speaker_id != CITY_LIFE_SPEAKER_ID and note:
                tier = meaningful_chat(tier, note, result, applied)
            if tier != "low" or note:
                memory_id = uuid4().hex
                self.memories.append(EmotionMemoryItem(
                    memory_id, speaker_id, event["axis"], tier,
                    (note or result["reason"] or "情绪有所波动")[:120],
                    stamp, TTL_HOURS[tier], direction=event["dir"],
                    speaker_name=resolved_name, reason=result["reason"],
                    initial_ttl_hours=float(TTL_HOURS[tier]),
                ))
            if tier == "high" or max((abs(value) for value in applied.values()), default=0) >= 12:
                self._revision += 1
            self._log(JudgeLogEntry(
                stamp, speaker_id,
                f"已纠正上一轮指代误判：{result['reason']}" if correction else result["reason"], applied,
                result["soothing"], fused,
                log_id=uuid4().hex, speaker_name=resolved_name,
                trigger_excerpt=excerpt, changes=changes, fused_any=fused,
                target_scope=target_scope,
                target_single=single_message and not correction,
                target_kind=result.get("target_kind", ""),
                memory_id=memory_id,
                trust_before=trust_before,
                trust_after=[relation.trust, relation.negative_streak, relation.drop_locked],
            ), diagnostic)
            self.trend.append(asdict(TrendPoint(stamp, dict(self.axes), speaker_id, relation.trust)))
            del self.trend[:-120]
            self.save()

    def apply_life_event(self, event_type: str, reason: str,
                         deltas: list[dict[str, str]], memory_note: str = "",
                         soothing: bool = False, excerpt: str = "", now=None,
                         life_tag: str = "") -> dict[str, Any]:
        stamp = _stamp(now)
        with self.lock:
            if not self.settings["enabled"]:
                return {"applied": {}, "skipped": True}
            self._drift(stamp)
            before = dict(self.axes)
            review = excerpt if (event_type in ("video", "video_review") and isinstance(excerpt,str)
                                 and re.fullmatch(r"review:[0-9a-f]{64}", excerpt)) else ""
            resolved_tag = infer_life_tag(event_type, reason, str(memory_note or "").strip() or excerpt, life_tag)
            media = resolved_tag in MEDIA_TAGS
            if media:
                note = canonical((memory_note.strip() or reason or event_type)[:120])
                signal = sorted((d.get("axis"), d.get("dir")) for d in deltas if d.get("axis") in AXES_SPEC and d.get("dir") in ("up","down"))
                key = [event_type, [list(x) for x in signal]]
                for item in reversed(self.memories):
                    stats = self.experiences.get(item.id)
                    if (item.speaker_id != CITY_LIFE_SPEAKER_ID or item.pinned or not note or
                            item.review_source != review or canonical(item.note) != note):
                        continue
                    if not stats:
                        # Preserve same-day replay protection for pre-1.7 video reviews.
                        if not (review and item.life_tag == "chat" and
                                datetime.fromtimestamp(item.created_at).date() == datetime.fromtimestamp(stamp).date()):
                            continue
                    elif item.life_tag != resolved_tag or stats["key"] != key:
                        continue
                    self.occurrences[item.id] = self.occurrences.get(item.id, 1) + 1
                    if stats and stamp - stats["last"] >= 6*3600 and (
                            datetime.fromtimestamp(stamp).date() > datetime.fromtimestamp(stats["last"]).date()):
                        stats["last"] = stamp
                        stats["days"] = min(3, stats["days"] + 1)
                        target = "high" if stats["days"] >= 3 or any(d.get("tier") in ("mid","high") for d in deltas) else "mid"
                        if TTL_HOURS[target] > TTL_HOURS[item.tier]:
                            item.tier = target
                            item.ttl_hours = max(item.ttl_hours, TTL_HOURS[target])
                    self._revision += 1
                    self.save()
                    return {"applied": {}, "changes": [], "merged": True, "occurrences": self.occurrences[item.id]}
            note_key = "" if media else meet_key(event_type, (memory_note or reason or "").strip()[:120], stamp, reason)
            if note_key:
                for item in reversed(self.memories):
                    if item.life_tag in MEDIA_TAGS or item.speaker_id != CITY_LIFE_SPEAKER_ID:
                        continue
                    if meet_key(event_type, item.note, item.created_at, item.reason) == note_key:
                        self.occurrences[item.id] = self.occurrences.get(item.id, 1) + 1
                        self.save()
                        return {"applied": {}, "changes": [], "merged": True,
                                "occurrences": self.occurrences[item.id]}
            city_scale = self.settings["city_emotion_impact_scale"]
            delta_scale = city_scale or self.settings["emotion_impact_scale"]
            applied = {}
            changes = []
            for entry in deltas:
                axis, direction, tier = entry["axis"], entry["dir"], entry["tier"]
                if axis not in AXES_SPEC or direction not in {"up", "down"} or tier not in TIER_DELTAS:
                    continue
                # Paper-market guardrail: restrained low-tier swings only, NEVER hurt or anger trauma.
                if resolved_tag == "paper_market":
                    if axis in ("hurt", "anger"):
                        continue
                    tier = "low"
                magnitude = TIER_DELTAS[tier]
                fused = magnitude > self.settings["single_step_fuse_threshold"]
                if fused:
                    magnitude /= 2
                delta = magnitude if direction == "up" else -magnitude
                previous = self.axes[axis]
                self.axes[axis] = self._move(previous, delta * delta_scale)
                actual = round(self.axes[axis] - previous, 2)
                applied[axis] = round(applied.get(axis, 0.0) + actual, 3)
                changes.append({
                    "axis": axis, "label": AXES_SPEC[axis]["label"], "tier": tier,
                    "delta": actual, "fused": fused,
                })
                changes[-1]["direction"] = direction
            if soothing:
                soothing_scale = city_scale or 1.0
                if resolved_tag == "home_ritual":
                    raw_scale = self.settings.get("city_emotion_impact_scale")
                    if raw_scale is None or float(raw_scale) > 0:
                        warm = min(1.0, max(0.0, float(soothing_scale)))
                        self.axes["hurt"] *= 1.0 - 0.45 * warm
                        self.axes["anger"] *= 1.0 - 0.40 * warm
                        self.axes["valence"] = self._move(self.axes["valence"], 2.5 * warm)
                        self.axes["calmness"] = self._move(self.axes["calmness"], 2.5 * warm)
                        text = f"{event_type} {reason} {memory_note} {excerpt}"
                        for key, terms in (("热汤", ("热汤", "砂锅")), ("黑胶", ("黑胶", "唱片")),
                                           ("电影夜", ("电影", "投影仪")), ("安慰", ("安慰", "安抚"))):
                            if any(word in text for word in terms):
                                self._learn_comfort(before, key)
                                break
                else:
                    self.axes["hurt"] *= 1.0 - 0.25 * soothing_scale
                    self.axes["anger"] *= 1.0 - 0.25 * soothing_scale
                    self.axes["valence"] = self._move(self.axes["valence"], 2.0 * soothing_scale)
                    self.axes["calmness"] = self._move(self.axes["calmness"], 2.0 * soothing_scale)
            applied.update(
                (axis, round(value - before[axis], 3)) for axis, value in self.axes.items()
                if value != before[axis]
            )
            event = max((change for change in changes if change["delta"]),
                        key=lambda change: abs(change["delta"]), default=None)
            tier = event["tier"] if event else "low"
            note = str(memory_note or "").strip()
            tag_meta = LIFE_TAGS.get(resolved_tag, LIFE_TAGS["chat"])
            scaled_ttl = float(TTL_HOURS[tier]) * float(tag_meta["ttl_scale"])
            if media and tier == "low":
                scaled_ttl = 36.0
            if resolved_tag == "paper_market":
                tier = "low"
                scaled_ttl = min(12.0, scaled_ttl)
            added_memory = bool(note or tier != "low" or (applied and reason))
            if added_memory:
                mem_axis = event["axis"] if event else (max(applied, key=lambda key: abs(applied[key])) if applied else "valence")
                mem_dir = event["direction"] if event else ""
                # Never pin permanent hurt for TRPG lessons or paper-market swings
                if resolved_tag == "trpg_lesson" and mem_axis == "hurt":
                    mem_axis, mem_dir = "valence", "up"
                if resolved_tag == "paper_market" and mem_axis in ("hurt", "anger"):
                    mem_axis, mem_dir = "calmness", "down"
                self.memories.append(EmotionMemoryItem(
                    uuid4().hex, CITY_LIFE_SPEAKER_ID,
                    mem_axis, tier, (note or reason or event_type or "城市生活事件")[:120],
                    stamp, scaled_ttl, direction=mem_dir,
                    speaker_name=CITY_LIFE_SPEAKER_NAME, reason=reason,
                    initial_ttl_hours=scaled_ttl,
                    life_tag=resolved_tag,review_source=review,
                ))
                if media:
                    self.experiences[self.memories[-1].id] = {"key":key, "last":stamp, "days":1}
            self._log(JudgeLogEntry(
                stamp, CITY_LIFE_SPEAKER_ID, (reason or event_type)[:40], applied,
                soothing, any(change["fused"] for change in changes),
                log_id=uuid4().hex, speaker_name=CITY_LIFE_SPEAKER_NAME,
                trigger_excerpt=str(excerpt or "").strip()[:160],
                memory_id=self.memories[-1].id if added_memory else "",
                changes=changes, fused_any=any(change["fused"] for change in changes),
            ))
            self.trend.append(asdict(TrendPoint(
                stamp, dict(self.axes), CITY_LIFE_SPEAKER_ID, self.baselines["trust"]
            )))
            del self.trend[:-120]
            if applied or added_memory:
                self._revision += 1
            self.save()
            return {"applied": applied, "changes": changes}

    def _log(self, entry: JudgeLogEntry, diagnostic=None) -> None:
        row = asdict(entry)
        if diagnostic:
            for key in ("judge_attempts", "judge_latency_ms", "judge_errors", "judge_retry_blocked"):
                row[key] = diagnostic[key]
            for key in ("judge_model", "fallback_used", "primary_model", "local_rescue"):
                if key in diagnostic:
                    row[key] = diagnostic[key]
        city = entry.speaker_id == CITY_LIFE_SPEAKER_ID
        if city or diagnostic:
            health.record(self.health_buckets, row, city, entry.timestamp)
        self.judge_logs.append(row)
        del self.judge_logs[:-80]

    def _mood(self) -> tuple[str, str, str]:
        deviations = {axis: value - self.baselines[axis] for axis, value in self.axes.items()}
        axis = max(deviations, key=lambda key: abs(deviations[key]))
        distance = deviations[axis]
        if abs(distance) < 5:
            return "", "", "心里还算平稳"
        labels = {
            "valence": ("心情略低落", "心情有些明快"),
            "calmness": ("心里有点烦躁", "心里比较松弛"),
            "hurt": ("心里轻松了些", "心口有点委屈"),
            "anger": ("气消了些", "心里还有点气"),
            "energy": ("有一点疲惫", "精神还不错"),
            "social_drive": ("想安静一会儿", "有点想聊聊"),
        }
        return axis, "up" if distance > 0 else "down", labels[axis][distance > 0]

    def _injection(self, speaker_id: str, user_text: str, now: float,
                   mood_state=None) -> tuple[str, list]:
        axis, direction, mood = self._mood() if mood_state is None else mood_state
        matches = []
        if speaker_id and self.settings["enable_memory_recall"]:
            words = _keywords(user_text)
            for item in self.memories:
                if item.speaker_id not in {speaker_id, CITY_LIFE_SPEAKER_ID} or not self._active(item, now):
                    continue
                overlap = len(words & _keywords(item.note))
                mood_match = item.axis == axis and item.direction in ("", direction)
                if overlap or (not user_text.strip() and mood_match):
                    matches.append((3 * overlap + 2 * mood_match, item.created_at, item))
        matches.sort(key=lambda row: (row[2].speaker_id == speaker_id, *row[:2]), reverse=True)
        reason = next((entry["reason"] for entry in reversed(self.judge_logs)
                       if axis and entry["speaker_id"] in {speaker_id, CITY_LIFE_SPEAKER_ID} and axis in entry["deltas"]
                       and entry["reason"] and not entry["skipped"] and not entry.get("corrected")), "")
        limit = self.settings["max_inject_chars"]
        agency = "认不认、怎么表达由你自己决定"
        if limit <= len(agency):
            return agency[:limit], []
        suffix = f"。{agency}"
        body = f"内在体感参考：{mood}{self._comfort_hint()}"[:limit - len(suffix)]
        if reason:
            body += f"，起因：{reason}"[:limit - len(body) - len(suffix)]
        recalled = []
        for _, _, item in matches:
            if recalled:
                break
            if canonical(item.note) == canonical(reason) or (
                reason and item.speaker_id == CITY_LIFE_SPEAKER_ID
                and canonical(item.reason) == canonical(reason)
                and meet_key("meetup", item.note, item.created_at)
            ):
                continue
            prefix = "。想起：" if not recalled else "；"
            remaining = limit - len(body) - len(suffix) - len(prefix)
            if remaining < 2:
                break
            body += prefix + item.note[:min(remaining, 32)]
            recalled.append(item)
        return body + suffix, recalled

    def compose_injection(self, speaker_id: str, user_text="", now=None) -> str:
        stamp = _stamp(now)
        with self.lock:
            if not self.settings["enabled"]:
                return ""
            self._drift(stamp)
            cached = self._cache.get(speaker_id)
            if cached and cached[1] == self._revision and (
                0 <= stamp - cached[0] < self.settings["inject_cooldown_seconds"]
            ):
                mood = cached[2]
            else:
                mood = self._mood()
                self._cache[speaker_id] = (stamp, self._revision, mood)
            injection, recalled = self._injection(speaker_id, user_text, stamp, mood)
            reinforced = False
            for item in recalled:
                if not user_text.strip() or stamp - item.last_recall_at < RECALL_COOLDOWN_SECONDS:
                    continue
                item.last_recall_at = stamp
                item.recall_count += 1
                ceiling = item.initial_ttl_hours * 2
                if not item.pinned and item.ttl_hours < ceiling:
                    item.ttl_hours = min(ceiling, item.ttl_hours + min(6., TTL_HOURS[item.tier] * .05))
                reinforced = True
            if reinforced:
                self.save()
            return injection

    def _memory_view(self, item: EmotionMemoryItem, now: float) -> dict:
        data = asdict(item)
        data["occurrences"] = self.occurrences.get(item.id, 1)
        total_seconds = max(1.0, item.ttl_hours * 3600)
        rem_seconds = max(0.0, item.created_at + item.ttl_hours * 3600 - now)
        speaker_rel = self.speakers.get(item.speaker_id)
        speaker_name = item.speaker_name or (speaker_rel.speaker_name if speaker_rel else "") or item.speaker_id
        tier_label = "永久珍藏" if item.pinned else _TIER_LABELS[item.tier]
        extended = round(max(0.0, item.ttl_hours - item.initial_ttl_hours), 1)
        if item.pinned:
            retention_reason = "已锁死永久珍藏"
        else:
            retention_reason = f"{tier_label} · 初始 {item.initial_ttl_hours:g}h"
            if data["occurrences"] > 1:
                retention_reason += f" · 发生 {data['occurrences']} 次"
            if item.recall_count:
                extended = round(max(0., item.ttl_hours - max(item.initial_ttl_hours, TTL_HOURS[item.tier] if item.id in self.experiences else 0)),1)
                retention_reason += f" · 话题唤回 {item.recall_count} 次（+{extended:.1f}h）"
        stats = self.experiences.get(item.id)
        if stats and not item.pinned and stats["days"] > 1:
            retention_reason += f" · 跨 {stats['days']} 天 · 保留 {item.ttl_hours:g}h"
        tag_key = item.life_tag if isinstance(item.life_tag, str) and item.life_tag in LIFE_TAGS else "chat"
        tag_meta = LIFE_TAGS[tag_key]
        data.update({
            "memory_id": item.id,
            "speaker_name": speaker_name,
            "emotion_tag": item.emotion_tag or emotion_tag_for(item.axis, item.direction),
            "life_tag": tag_key,
            "life_tag_label": tag_meta["label"],
            "life_tag_icon": tag_meta["icon"],
            "summary": item.note,
            "reason": item.reason or item.note,
            "tier_label": tier_label,
            "extended_hours": extended,
            "retention_reason": retention_reason,
            "remaining_hours": 0.0 if item.pinned else round(rem_seconds / 3600, 1),
            "strength": 100.0 if item.pinned else round(clamp(rem_seconds / total_seconds * 100, 0, 100, 0), 1),
        })
        return data

    def _log_view(self, entry: dict) -> dict:
        speaker_id = str(entry.get("speaker_id") or "")
        speaker_rel = self.speakers.get(speaker_id)
        speaker_name = entry.get("speaker_name") or (speaker_rel.speaker_name if speaker_rel else "") or speaker_id
        changes = entry.get("changes")
        if changes is None:
            deltas = entry.get("deltas") or {}
            changes = [
                {
                    "axis": axis,
                    "label": "信任" if axis == "trust" else AXES_SPEC.get(axis, {}).get("label", axis),
                    "tier": "mid",
                    "delta": round(float(val), 2),
                    "fused": bool(entry.get("fused", False)),
                }
                for axis, val in deltas.items()
            ]
        fused = bool(entry.get("fused", False))
        return {
            **{key: value for key, value in entry.items()
               if key not in {"target_scope", "target_single", "memory_id", "trust_before", "trust_after"}},
            "log_id": entry.get("log_id") or f"log-{entry.get('timestamp', 0)}",
            "at": entry.get("at") or entry.get("timestamp", 0),
            "speaker_name": speaker_name,
            "trigger_excerpt": entry.get("trigger_excerpt", ""),
            "changes": changes,
            "fused_any": bool(entry.get("fused_any", fused)),
        }

    def build_memory_overview(self, now: float | None = None) -> dict:
        """汇总有效记忆与已记录的说话人关系。"""
        stamp = _stamp(now)
        with self.lock:
            speakers = {
                key: dict(speaker_id=key, speaker_name=relation.speaker_name or key,
                          count=0, pinned_count=0)
                for key, relation in self.speakers.items()
            }
            tiers = {"pinned": "永久珍藏", **{
                tier: _TIER_LABELS[tier] for tier in ("high", "mid", "low")
            }}
            tier_counts = Counter()
            emotions = Counter()
            buckets = [0] * 5
            expiring_soon = total_recalls = 0
            for item in self.memories:
                if not self._active(item, stamp):
                    continue
                view = self._memory_view(item, stamp)
                strength = view["strength"]
                buckets[4 - min(4, int(strength // 20))] += 1
                tier_counts["pinned" if item.pinned else item.tier] += 1
                emotions[view["emotion_tag"]] += 1
                total_recalls += item.recall_count
                expiring_soon += not item.pinned and (
                    view["remaining_hours"] <= 24 or strength < 25
                )
                key = item.speaker_id
                speaker = speakers.setdefault(
                    key, dict(speaker_id=key, speaker_name=view["speaker_name"],
                              count=0, pinned_count=0),
                )
                if speaker["speaker_name"] == key:
                    speaker["speaker_name"] = view["speaker_name"]
                speaker["count"] += 1
                speaker["pinned_count"] += item.pinned

            return {
                "total": sum(buckets),
                "pinned_count": tier_counts["pinned"],
                "expiring_soon_count": expiring_soon,
                "total_recalls": total_recalls,
                "speaker_count": len(speakers),
                "strength_buckets": [
                    {"label": label, "count": count}
                    for label, count in zip(
                        ("80–100%", "60–79%", "40–59%", "20–39%", "0–19%"), buckets
                    )
                ],
                "emotion_distribution": [
                    {"tag": tag, "count": count} for tag, count in emotions.most_common()
                ],
                "tier_distribution": [
                    {"tier": tier, "label": label, "count": tier_counts[tier]}
                    for tier, label in tiers.items()
                ],
                "speaker_distribution": sorted(
                    speakers.values(), key=lambda speaker: speaker["count"], reverse=True
                ),
            }

    def get_state(self, speaker_id="", now=None) -> dict:
        with self.lock:
            stamp = _stamp(now)
            preview = self._injection(speaker_id, "", stamp)[0] if self.settings["enabled"] else ""
            return deepcopy({
                "ok": True,
                "character_id": self.character_id,
                "display_name": self.display_name,
                "enabled": self.settings["enabled"],
                "updated_at": self.updated_at,
                "axes": self.axes,
                "axes_meta": [
                    {
                        "key": key,
                        **spec,
                        "value": round(self.axes[key], 2),
                        "baseline": self.baselines[key],
                        "min_value": 0.0,
                        "max_value": 100.0,
                    }
                    for key, spec in AXES_SPEC.items()
                ],
                "speakers": [
                    {
                        "speaker_id": key,
                        "speaker_name": rel.speaker_name or key,
                        "trust": round(rel.trust, 2),
                        "baseline": self.baselines["trust"],
                        "min_base": TRUST_SPEC["min_base"],
                        "max_base": TRUST_SPEC["max_base"],
                        "trust_floor": rel.trust_floor,
                        "drop_locked": rel.drop_locked,
                        "negative_streak": rel.negative_streak,
                    }
                    for key, rel in self.speakers.items()
                ],
                "city_context": self._city_context_summary(),
                "subconscious_preview": preview,
                "judge_logs": [self._log_view(item) for item in self.judge_logs],
                "memory_intake": intake_summary(self.judge_logs, CITY_LIFE_SPEAKER_ID),
                "judge_health": health.summary(self.health_buckets, stamp),
                "queue_status": {"pending_messages": len(self.inbox), "discarded": dict(self.queue_stats)},
                "memories": (active_views := [self._memory_view(item, stamp) for item in self.memories
                             if self._active(item, stamp)]),
                "available_life_tags": [
                    {
                        "tag": key,
                        "label": LIFE_TAGS[key]["label"],
                        "icon": LIFE_TAGS[key]["icon"],
                        "count": sum(1 for m in active_views if m.get("life_tag") == key),
                    }
                    for key in LIFE_TAGS
                    if any(m.get("life_tag") == key for m in active_views)
                ],
                "memory_overview": self.build_memory_overview(stamp),
                "trend": [
                    {**(point.get("axes") or {}), **point, "at": point.get("at") or point.get("timestamp", 0)}
                    for point in self.trend
                ],
                "settings": {**self.settings, "baselines": self.baselines},
            })

    def update_settings(self, patch: dict) -> None:
        with self.lock:
            self._apply_settings(patch)
            for name in self.settings.keys() & patch.keys():
                self._overrides[name] = self.settings[name]
            if "enable_emotion_hub" in patch:
                self._overrides["enabled"] = self.settings["enabled"]
            if isinstance(patch.get("baselines"), dict):
                overrides = self._overrides.setdefault("baselines", {})
                for axis in self.baselines.keys() & patch["baselines"].keys():
                    overrides[axis] = self.baselines[axis]
            self._revision += 1
            self.save()

    @staticmethod
    def _memory_summary(summary: str) -> str:
        if not isinstance(summary, str) or not summary.strip():
            raise ValueError("summary")
        return summary.strip()[:120]

    def _save_memories(self, memories: list[EmotionMemoryItem]) -> None:
        """在持锁期间保存记忆，写盘失败时恢复原列表。"""
        previous = self.memories
        self.memories = memories
        try:
            self.save()
        except (OSError, ValueError):
            self.memories = previous
            raise
        self._revision += 1

    def add_memory(
        self, speaker_id: str, summary: str, reason: str = "",
        emotion_tag: str = "安心", tier: str = "mid", pinned: bool = False,
        speaker_name: str = "", now: float | datetime | None = None,
    ) -> EmotionMemoryItem:
        """手动添加一条情绪记忆。"""
        with self.lock:
            note = self._memory_summary(summary)
            if tier not in TTL_HOURS:
                raise ValueError("tier")
            axis, direction = axis_direction_for_tag(emotion_tag)
            ttl = float(TTL_HOURS[tier])
            item = EmotionMemoryItem(
                uuid4().hex, speaker_id, axis, tier, note, _stamp(now), ttl,
                pinned=pinned, direction=direction, speaker_name=speaker_name,
                reason=reason, initial_ttl_hours=ttl, emotion_tag=emotion_tag.strip(),
            )
            self._save_memories([*self.memories, item])
            return replace(item)

    def edit_memory(
        self, memory_id: str, summary: str | None = None, reason: str | None = None,
        emotion_tag: str | None = None, tier: str | None = None, pinned: bool | None = None,
        now: float | datetime | None = None,
    ) -> None:
        """更新指定记忆，未锁定的记忆改档时重新计时。"""
        with self.lock:
            for index, item in enumerate(self.memories):
                if item.id == memory_id:
                    break
            else:
                raise ValueError("memory_not_found")
            if tier is not None and tier not in TTL_HOURS:
                raise ValueError("tier")
            updated = replace(item,review_source="")
            if summary is not None:
                updated.note = self._memory_summary(summary)
            if reason is not None:
                updated.reason = reason
            if emotion_tag is not None:
                updated.axis, updated.direction = axis_direction_for_tag(emotion_tag)
                updated.emotion_tag = emotion_tag.strip()
            if pinned is not None:
                updated.pinned = pinned
            if tier is not None and tier != item.tier:
                updated.tier = tier
                if not updated.pinned:
                    updated.created_at = _stamp(now)
                    updated.ttl_hours = updated.initial_ttl_hours = float(TTL_HOURS[tier])
            memories = self.memories.copy()
            memories[index] = updated
            stats = self.experiences.pop(memory_id, None)
            try:
                self._save_memories(memories)
            except Exception:
                if stats:
                    self.experiences[memory_id] = stats
                raise

    def clear_memories(self, speaker_id: str = "", include_pinned: bool = False) -> int:
        """按说话人清空记忆，默认保留永久珍藏。"""
        with self.lock:
            remaining = [
                item for item in self.memories
                if (speaker_id and item.speaker_id != speaker_id)
                or (item.pinned and not include_pinned)
            ]
            deleted = len(self.memories) - len(remaining)
            self._save_memories(remaining)
            return deleted

    def forget_memory(self, memory_id: str) -> None:
        with self.lock:
            self.memories = [item for item in self.memories if item.id != memory_id]
            self._revision += 1
            self.save()

    def pin_memory(self, memory_id: str, pinned: bool) -> None:
        with self.lock:
            for item in self.memories:
                if item.id == memory_id:
                    item.pinned = pinned
                    break
            self._revision += 1
            self.save()

    def calm_down(self, now=None) -> None:
        with self.lock:
            self.updated_at = _stamp(now)
            self.axes = {axis: self.baselines[axis] for axis in AXES_SPEC}
            for entry in self.judge_logs:
                if entry.get("target_single"):
                    entry["target_single"] = False
            self._revision += 1
            self.trend.append(asdict(TrendPoint(self.updated_at, dict(self.axes), "", self.baselines["trust"])))
            del self.trend[:-120]
            self.save()

    def unlock_trust(self, speaker_id="") -> None:
        with self.lock:
            for key, relation in self.speakers.items():
                if not speaker_id or speaker_id == key:
                    relation.drop_locked = False
                    relation.negative_streak = 0
            self.save()

    _rituals = {"热汤": "喝碗热汤", "黑胶": "听一会儿唱片", "电影夜": "看一场电影", "安慰": "找人聊聊天"}

    def _learn_comfort(self, before, ritual):
        if ritual not in self._rituals or (before["hurt"] < 25 and before["valence"] >= 40):
            return
        gain = before["hurt"] - self.axes["hurt"] + self.axes["valence"] - before["valence"]
        samples = self.comfort.get(ritual, [])
        self.comfort[ritual] = (samples + [round(gain, 2)])[-20:]

    def _comfort_hint(self):
        if self.axes["hurt"] < 25 and self.axes["valence"] >= 40:
            return ""
        scores = {k: sum(self.comfort[k]) / (len(self.comfort[k]) + 1)
                  for k in self._rituals if self.comfort.get(k)}
        if not scores or max(scores.values()) <= 0:
            return ""
        return "，有点想" + self._rituals[max(scores, key=scores.get)]

    def _media_preference(self, now):
        scores = Counter()
        for item in self.memories:
            if item.life_tag not in (
                "music", "reading", "video", "watch_party", "writing",
                "companion", "game_companion", "creating",
            ) or not self._active(item, now):
                continue
            if item.speaker_id != CITY_LIFE_SPEAKER_ID or item.axis not in ("valence","calmness") or not item.direction:
                continue
            stats = self.experiences.get(item.id)
            if not stats or not 0 <= now-stats["last"] <= 14*86400:
                continue
            scores[item.life_tag] += stats["days"] * (1 if item.direction=="up" else -1)
        return [MEDIA_TAGS[k]["label"] for k,n in scores.most_common(2) if n>=2]

    def get_mood_prompt_hint(self) -> dict:
        with self.lock:
            resolved_cid = self.character_id
            if not self.settings["enabled"]:
                return {
                    "ok": True,
                    "character_id": resolved_cid,
                    "enabled": False,
                    "version": "1.7.0",
                    "hint": "",
                    "mood_tags": [],
                    "tendency": "balanced",
                    "tendency_note": "",
                    "comfy_tags": "",
                }
            _, _, mood = self._mood()
            tags = [mood]
            for cond, tag in (
                (self.axes["hurt"] >= 25, "委屈"),
                (self.axes["anger"] >= 25, "生气"),
                (self.axes["energy"] <= 38, "疲惫"),
                (self.axes["valence"] >= 60, "明快"),
            ):
                if cond and tag not in tags:
                    tags.append(tag)
            valence = self.axes["valence"]
            energy = self.axes["energy"]
            hurt = self.axes["hurt"]
            anger = self.axes["anger"]
            if energy < 38 or hurt >= 35 or anger >= 35 or valence < 38:
                tendency = "indoor_rest"
                tendency_note = "精力偏低或心里有点委屈/闷气，明天更倾向宅家或去温暖安静的室内小店吃顿好的"
            elif valence >= 60 and energy >= 60:
                tendency = "explore"
                tendency_note = "心情明快且精力充沛，明天适合多去新鲜户外地点或街区探店走走"
            else:
                tendency = "balanced"
                tendency_note = "情绪总体平稳，明天按平时节奏安排即可"

            if energy <= 40 and valence >= 58:
                comfy_tags = "warm golden indoor glow, resting chin on hand, lazy gentle smile"
            elif hurt >= 30 and valence < 52:
                comfy_tags = "soft indoor lighting, slightly misty eyes, shy gentle expression, seeking warmth"
            elif anger >= 30:
                comfy_tags = "pouting slightly, puffed cheeks, playful stubborn expression"
            elif valence >= 62:
                comfy_tags = "warm sunlight, bright gentle smile, cheerful cozy atmosphere"
            elif energy <= 35:
                comfy_tags = "cozy soft light, sleepy relaxed expression, slow afternoon atmosphere"
            else:
                comfy_tags = ""

            favorites = self._media_preference(time()) if self.settings["enable_memory_recall"] else []
            preference = ("。近期偏好" + "、".join(favorites)) if favorites else ""
            return {
                "ok": True,
                "character_id": resolved_cid,
                "enabled": True,
                "hint": mood + self._comfort_hint() + preference,
                "version": "1.7.0",
                "media_preferences": favorites,
                "mood_tags": tags,
                "tendency": tendency,
                "tendency_note": tendency_note + preference,
                "comfy_tags": comfy_tags,
                "axes": {k: round(v, 1) for k, v in self.axes.items()},
            }

    def acknowledge_care(self, session: str) -> None:
        with self.lock:
            if self.proactive.get("awaiting_session") == session:
                self.proactive.pop("awaiting_session")
                self.save()

    def claim_care(self, session: str, daily_max: int, cooldown_minutes: float, now=None) -> bool:
        """预留一次关怀。等待回应期间跨天也维持停发。"""
        stamp = _stamp(now)
        day = datetime.fromtimestamp(stamp).date().isoformat()
        with self.lock:
            if not self.settings["enabled"] or self.axes["valence"] >= 35:
                return False
            if self.proactive.get("awaiting_session"):
                return False
            last_sent = self.proactive.get("last_sent", 0)
            if last_sent and stamp - last_sent < cooldown_minutes * 60:
                return False
            count = self.proactive.get("count", 0) if self.proactive.get("day") == day else 0
            if count >= daily_max:
                return False
            self.proactive.update(day=day, count=count + 1, last_sent=stamp)
            if session:
                self.proactive["awaiting_session"] = session
            self.save()
            return True
