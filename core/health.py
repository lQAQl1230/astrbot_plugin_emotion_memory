from collections import Counter


WINDOWS = {"1h": 60, "24h": 1440, "7d": 10080}


def record(buckets, row, city, now):
    minute = int(now // 60)
    bucket = buckets.setdefault(str(minute), {
        "total": 0, "ok": 0, "latency_sum": 0, "max_ms": 0,
        "fallback": 0, "rescued": 0, "local_rescue": 0, "chat_memory": 0,
        "city_memory": 0, "errors": {},
    })
    cutoff = minute - WINDOWS["7d"]
    for key in list(buckets):
        if int(key) <= cutoff:
            del buckets[key]
    if city:
        bucket["city_memory"] += int(bool(row.get("memory_id")))
        return
    skipped = bool(row.get("skipped", False))
    errors = row.get("judge_errors") or []
    bucket["total"] += 1
    bucket["ok"] += int(not skipped)
    latency = int(row.get("judge_latency_ms") or 0)
    bucket["latency_sum"] += latency
    bucket["max_ms"] = max(bucket["max_ms"], latency)
    bucket["fallback"] += int(bool(row.get("fallback_used", False)))
    local_rescue = bool(row.get("local_rescue", False))
    bucket["rescued"] += int(bool(row.get("fallback_used", False)) and not skipped and not local_rescue)
    bucket["local_rescue"] = bucket.get("local_rescue", 0) + int(local_rescue and not skipped)
    bucket["chat_memory"] += int(bool(row.get("memory_id")) and not city)
    bucket["city_memory"] += int(bool(row.get("memory_id")) and city)
    counts = Counter(bucket["errors"])
    counts.update(str(error) for error in errors)
    bucket["errors"] = dict(counts)


def summary(buckets, now):
    current = int(now // 60)
    result = {}
    for name, window in WINDOWS.items():
        rows = [
            bucket for key, bucket in buckets.items()
            if current - window + 1 <= int(key) <= current
        ]
        total = sum(row.get("total", 0) for row in rows)
        latency_sum = sum(row.get("latency_sum", 0) for row in rows)
        errors = Counter()
        for row in rows:
            errors.update(row.get("errors", {}))
        result[name] = {
            "total": total,
            "ok": sum(row.get("ok", 0) for row in rows),
            "avg_ms": round(latency_sum / total) if total else 0,
            "max_ms": max((row.get("max_ms", 0) for row in rows), default=0),
            "fallback": sum(row.get("fallback", 0) for row in rows),
            "rescued": sum(row.get("rescued", 0) for row in rows),
            "local_rescue": sum(row.get("local_rescue", 0) for row in rows),
            "chat_memory": sum(row.get("chat_memory", 0) for row in rows),
            "city_memory": sum(row.get("city_memory", 0) for row in rows),
            "errors": dict(errors),
        }
    return result
