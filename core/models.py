from dataclasses import dataclass, field
import math
from typing import Any


def _axis(label, kind, low_label, high_label, default, min_base, max_base, half_life_hours):
    return dict(label=label, kind=kind, low_label=low_label, high_label=high_label,
                default=default, min_base=min_base, max_base=max_base,
                half_life_hours=half_life_hours)


AXES_SPEC = {
    "valence": _axis("低落 ↔ 愉悦", "bipolar", "低落", "愉悦", 50., 35., 70., 2.),
    "calmness": _axis("烦躁 ↔ 松弛", "bipolar", "烦躁", "松弛", 55., 35., 75., 2.),
    "hurt": _axis("委屈（被压着）", "unipolar", "平静", "委屈", 0., 0., 20., 3.),
    "anger": _axis("生气（往外顶）", "unipolar", "平和", "生气", 0., 0., 20., 1.5),
    "energy": _axis("精力", "unipolar", "疲惫", "充沛", 65., 40., 80., 4.),
    "social_drive": _axis("倾诉欲", "unipolar", "安静", "话多", 50., 25., 75., 3.),
}
TRUST_SPEC = dict(default=60., min_base=40., max_base=80.)
TIER_DELTAS = {"low": 4., "mid": 9., "high": 16.}
TTL_HOURS = {"low": 24, "mid": 72, "high": 336}
MEDIA_TAGS = {
    "music": dict(label="音乐同听", icon="🎧", ttl_scale=1.0, stable=False),
    "reading": dict(label="自主阅读", icon="📖", ttl_scale=1.0, stable=False),
    "video": dict(label="单人观影", icon="🎬", ttl_scale=1.0, stable=False),
    "watch_party": dict(label="共同观影", icon="🍿", ttl_scale=1.0, stable=False),
    "virtual_qq": dict(label="虚拟QQ", icon="💬", ttl_scale=1.0, stable=False),
    "starpost": dict(label="星邮", icon="💌", ttl_scale=1.0, stable=False),
    "writing": dict(label="专栏创作", icon="✍️", ttl_scale=1.0, stable=False),
    "companion": dict(label="专注陪伴", icon="🤝", ttl_scale=1.0, stable=False),
    "game_companion": dict(label="游戏陪伴", icon="🕹️", ttl_scale=1.0, stable=False),
    "creating": dict(label="画室与创作", icon="🎨", ttl_scale=1.0, stable=False),
}

MEDIA_EVENTS = {
    "digital_listening": "music",
    "digital_reading": "reading",
    "video": "video",
    "video_review": "video",
    "digital_video": "video",
    "digital_watch_party": "watch_party",
    "watch_party": "watch_party",
    "digital_circle": "virtual_qq",
    "digital_qq": "virtual_qq",
    "virtual_qq": "virtual_qq",
    "starpost": "starpost",
    "digital_starpost": "starpost",
    "digital_revision": "writing",
    "digital_review": "writing",
    "digital_focus_companion": "companion",
    "digital_game_companion": "game_companion",
    "digital_drawing": "creating",
    "digital_creator": "creating",
    "digital_open_read": "reading",
}
LIFE_TAGS = {
    **MEDIA_TAGS,
    "chat": {"label": "日常对话", "icon": "💬", "ttl_scale": 1.0, "stable": False},
    "shop": {"label": "熟客小店", "icon": "⭐", "ttl_scale": 3.0, "stable": True},
    "wardrobe": {"label": "穿搭偏好", "icon": "👗", "ttl_scale": 3.0, "stable": True},
    "home_ritual": {"label": "小屋夜话", "icon": "🛋️", "ttl_scale": 2.0, "stable": True},
    "trpg_lesson": {"label": "跑团教训", "icon": "🎲", "ttl_scale": 4.0, "stable": True},
    "coop_game": {"label": "开黑与游戏", "icon": "🎮", "ttl_scale": 1.5, "stable": False},
    "paper_market": {"label": "模拟投资", "icon": "📈", "ttl_scale": 0.5, "stable": False},
    "takeout_wish": {"label": "外卖与心愿", "icon": "🛍️", "ttl_scale": 1.5, "stable": False},
}


def infer_life_tag(event_type: str = "", reason: str = "", note: str = "", explicit_tag: str = "") -> str:
    """Resolve optional life_tag; standalone chat memories stay 'chat'."""
    et = str(event_type or "").strip().lower()
    # Paper-market events are ALWAYS classified as paper_market regardless of explicit_tag.
    if et in ("paper_market", "paper_trade", "stock_buy", "stock_sell"):
        return "paper_market"
    tag = str(explicit_tag or "").strip().lower()
    if tag in LIFE_TAGS:
        return tag
    if et in MEDIA_EVENTS:
        if et == "video" and reason.startswith("和伙伴一起看了一小段视频"):
            return "watch_party"
        return MEDIA_EVENTS[et]
    if et.startswith("trpg"):
        return "trpg_lesson"
    if et in ("coop_game", "game_store", "game_lobby", "family_share", "game"):
        return "coop_game"
    if et in ("takeout_wish", "takeout", "market_purchase"):
        return "takeout_wish"
    blob = f"{et} {reason} {note}"
    if any(k in blob for k in ("熟客", "常驻小店", "老板记得", "shop")):
        return "shop"
    if any(k in blob for k in ("穿搭", "衣柜", "雨衣", "换装", "wardrobe")):
        return "wardrobe"
    if any(k in blob for k in ("砂锅", "热汤", "黑胶", "电影夜", "投影仪", "晾衣架", "合租小屋", "home_ritual")):
        return "home_ritual"
    if any(k in blob for k in ("大成功", "大失败", "教训", "跑团")):
        return "trpg_lesson"
    if any(k in blob for k in ("模拟证券", "模拟炒股", "模拟盘", "止盈", "止损", "ETF", "paper_market")):
        return "paper_market"
    if any(k in blob for k in ("开黑", "家庭共享", "借玩", "单机商城", "星汽", "星云联机", "MVP", "coop_game")):
        return "coop_game"
    if any(k in blob for k in ("外卖", "种草", "心愿达成", "市集", "takeout_wish")):
        return "takeout_wish"
    return "chat"
JUDGEMENT_TARGETS = {
    "character": "当前角色",
    "third_party": "第三方",
    "unclear": "对象不明",
    "none": "无明确评价对象",
}

_TAG_LABELS = {
    "valence": ("低落", "愉悦"),
    "calmness": ("烦躁", "松弛"),
    "hurt": ("释怀", "委屈"),
    "anger": ("消气", "生气"),
    "energy": ("疲惫", "元气"),
    "social_drive": ("安静", "倾诉"),
    "trust": ("疏远", "信任"),
}
_TAG_AXES = {
    tag: (axis, direction)
    for axis, tags in _TAG_LABELS.items()
    for tag, direction in zip(tags, ("down", "up"))
}
_TAG_AXES.update({
    "开心": ("valence", "up"),
    "安心": ("calmness", "up"),
    "充沛": ("energy", "up"),
    "话多": ("social_drive", "up"),
})


def axis_direction_for_tag(emotion_tag: str) -> tuple[str, str]:
    """将情绪标签映射到情绪轴与方向，未知标签按愉悦方向处理。"""
    return _TAG_AXES.get(emotion_tag.strip(), ("valence", "up"))


def emotion_tag_for(axis: str, direction: str = "") -> str:
    """将情绪轴与变化方向映射为可读情绪标签。"""
    low_tag, high_tag = _TAG_LABELS.get(axis, ("波动", "波动"))
    return low_tag if direction == "down" else high_tag


def clamp(value: Any, low: float, high: float, default: float) -> float:
    """将数值限制在安全范围内。"""
    try:
        value = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    return max(low, min(high, value)) if math.isfinite(value) else default


@dataclass
class SpeakerRelation:
    trust: float = 60.
    trust_floor: float = 25.
    drop_locked: bool = False
    negative_streak: int = 0
    speaker_name: str = ""


@dataclass
class EmotionMemoryItem:
    id: str
    speaker_id: str
    axis: str
    tier: str
    note: str
    created_at: float
    ttl_hours: float
    pinned: bool = False
    recall_count: int = 0
    direction: str = ""
    speaker_name: str = ""
    reason: str = ""
    initial_ttl_hours: float = 0.0
    emotion_tag: str = ""
    last_recall_at: float = 0.0
    life_tag: str = "chat"
    review_source: str = ""

    def __post_init__(self) -> None:
        if self.initial_ttl_hours == 0.0:
            self.initial_ttl_hours = float(TTL_HOURS[self.tier])
        if not isinstance(self.life_tag, str) or self.life_tag not in LIFE_TAGS:
            self.life_tag = "chat"


@dataclass
class JudgeLogEntry:
    timestamp: float
    speaker_id: str
    reason: str
    deltas: dict[str, float]
    soothing: bool = False
    fused: bool = False
    skipped: bool = False
    log_id: str = ""
    speaker_name: str = ""
    trigger_excerpt: str = ""
    changes: list[dict[str, Any]] = field(default_factory=list)
    fused_any: bool = False
    target_scope: str = ""
    target_single: bool = False
    target_kind: str = ""
    memory_id: str = ""
    trust_before: list = field(default_factory=list)
    trust_after: list = field(default_factory=list)
    corrected: bool = False


@dataclass
class TrendPoint:
    timestamp: float
    axes: dict[str, float]
    speaker_id: str
    trust: float
