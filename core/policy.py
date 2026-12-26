from datetime import datetime
import unicodedata


def canonical(text):
    text = unicodedata.normalize("NFKC", str(text or "")).casefold()
    text = " ".join(text.split())
    text = text.replace("偶遇了同城的", "偶遇").replace("偶遇了", "偶遇")
    return "".join(c for c in text if not unicodedata.category(c).startswith("P") and not c.isspace())


def meet_key(kind, note, stamp, reason=""):
    normalized = canonical(note)
    kind = canonical(kind)
    if not (any(w in kind for w in ("偶遇", "碰面", "meetup")) or "偶遇" in normalized):
        return ""
    if len(normalized) < 4 or normalized in {"同城偶遇", "同城碰面", "偶遇同城"}:
        return ""
    if not any(w in normalized for w in ("偶遇","碰面","碰了面","撞见","见面")):
        return ""
    day = datetime.fromtimestamp(stamp).date().isoformat()
    # City Life sometimes supplies the location only in the cause.
    cause = canonical(reason)
    place = cause[1:-len("和伙伴碰了面")] if cause.startswith("在") and cause.endswith("和伙伴碰了面") else ""
    if place and not normalized.startswith("在" + place):
        normalized = "在" + place + normalized
    return f"{day}:{normalized}"


def memory_tier(tier, result, name, applied):
    if tier != "low" or not str(name or "").strip() or result.get("target_kind") != "character" or not applied:
        return tier
    positive = applied.get("valence", 0) > 0 or applied.get("trust", 0) > 0
    return "mid" if positive or result.get("soothing") else tier


def budget(timeout, waiting, age):
    remaining = min(float(timeout), 300.0 - float(age))
    target = 4 if waiting >= 8 or age >= 90 else 12 if waiting >= 3 or age >= 45 else 30
    return max(0.001, min(target, remaining))


def local_judge(messages):
    import re

    if not messages:
        return None
    positive = {
        "你真好看", "你真棒", "你真厉害", "你太棒了", "你很可爱",
        "你今天真好看", "你做得真棒", "你今天挺好看的", "我喜欢你", "你真可爱",
        "谢谢你", "辛苦了", "抱抱你", "我会陪着你", "别难过",
    }
    negative = {"你没救了", "我讨厌你"}
    apology = {"对不起"}
    whitespace = " \t\n\r\v\f\ufeff"
    kind = None
    for message in messages:
        text = re.sub(r"[。！!，,；;：:、…]+$", "", message.strip().strip(whitespace)).strip().strip(whitespace)
        if not text or any(char in text for char in "\"'“”‘’「」『』《》〈〉【】[]（）()"):
            return None
        if text in positive:
            current = "positive"
        elif text in negative:
            current = "negative"
        elif text in apology:
            current = "apology"
        else:
            return None
        if kind is not None and current != kind:
            return None
        kind = current

    soothing = kind == "apology" or kind == "positive" and any(
        re.fullmatch(r"(我会陪着你|别难过|抱抱你)[。！!，,；;：:、…]*", message.strip(whitespace))
        for message in messages
    )
    return {
        "deltas": [{
            "axis": "valence",
            "dir": "down" if kind == "negative" else "up",
            "tier": "low" if kind in {"negative", "apology"} else "mid",
        }],
        "reason": {
            "negative": "听到直接否定",
            "apology": "收到道歉",
            "positive": "收到直接的肯定或关心",
        }[kind],
        "memory_note": {
            "negative": "被否定后心里有点难受",
            "apology": "听到道歉，紧绷的心情缓了些",
            "positive": "被认真回应，心里暖了一下",
        }[kind],
        "soothing": soothing,
        "target_kind": "character",
    }


def meaningful_chat(tier, note, result, applied):
    """Retain an explicit commitment/preference only if already accepted as a memory."""
    if (tier != "low" or not applied or len(note.strip()) < 6
            or result.get("target_kind") != "character" or result.get("skipped")):
        return tier
    if any(term in note for term in ("约好了", "约定", "答应", "说好下次", "最喜欢", "不喜欢", "约好一起")):
        return "mid"
    return tier


def intake_summary(entries, city_id):
    """Metadata only. A reference may point to an existing memory."""
    counts = {source: dict(total=0, linked=0, skipped=0, no_change=0, unlinked=0)
              for source in ("city", "other")}
    for row in entries:
        part = counts["city" if row.get("speaker_id") == city_id else "other"]
        part["total"] += 1
        bucket = ("linked" if row.get("memory_id") else "skipped" if row.get("skipped") else
                  "unlinked" if row.get("changes") or row.get("deltas") else "no_change")
        part[bucket] += 1
    return counts
