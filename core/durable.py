import asyncio
import time
from uuid import uuid4
from .judge import has_heavy_tone


class DurableQueue:
    def __init__(self, evaluate, engine, on_error, clock=time.time):
        self.evaluate = evaluate
        self.engine = engine
        self.on_error = on_error
        self.clock = clock
        self.ready = asyncio.PriorityQueue()
        self.groups = {}
        self.timers = {}
        self.seq = 0
        self.closed = False
        self.lock = asyncio.Lock()
        self._restore()
        self.worker = asyncio.create_task(self._run())

    def _settings(self):
        settings = self.engine.runtime_settings()
        return settings.get("batch_turns", 2), settings.get("idle_flush_seconds", 30)

    def _restore(self):
        for record in sorted(self.engine.inbox.values(), key=lambda x: x["at"]):
            self._add(record)
        for key, group in list(self.groups.items()):
            if self.clock() - group[-1]["at"] >= self._settings()[1]:
                self._flush(key)

    def _add(self, record):
        key = (record["session"], record["speaker"])
        turns, idle = self._settings()
        group = self.groups.get(key)
        if group and record["at"] - group[-1]["at"] >= idle:
            self._flush(key)
        group = self.groups.setdefault(key, [])
        group.append(record)
        urgent = has_heavy_tone(record["text"])
        if urgent or len(group) >= turns:
            self._flush(key, urgent)
        else:
            self._schedule_timer(key, record["at"] + idle)

    def _flush(self, key, urgent=False):
        timer = self.timers.pop(key, None)
        if timer:
            timer.cancel()
        records = self.groups.pop(key, None)
        if records:
            self.seq += 1
            self.ready.put_nowait((0 if urgent else 1, self.seq, key, tuple(records)))

    def _schedule_timer(self, key, due):
        old = self.timers.pop(key, None)
        if old:
            old.cancel()
        delay = max(0, due - self.clock())
        self.timers[key] = asyncio.get_running_loop().call_later(delay, self._flush, key)

    async def submit(self, session, speaker, text, name=""):
        record = {
            "id": uuid4().hex,
            "session": session,
            "speaker": speaker,
            "text": text,
            "at": self.clock(),
            "name": name,
        }
        async with self.lock:
            if self.closed:
                return False
            accepted = await asyncio.to_thread(self.engine.enqueue, record)
            if not accepted:
                self.on_error(RuntimeError("queue full"))
                return False
            self._add(record)
        return True

    async def _run(self):
        while True:
            _, _, key, records = await self.ready.get()
            try:
                ids = tuple(r["id"] for r in records)
                expired = self.clock() - records[0]["at"] >= 300
                if expired or not self.engine.runtime_settings()["enabled"]:
                    reason = "expired" if expired else "disabled"
                    await asyncio.to_thread(self.engine.discard_pending, ids, reason)
                    self.on_error(RuntimeError(reason))
                    continue
                await self.evaluate(
                    key[0], key[1], [r["text"] for r in records],
                    inbox_ids=ids, queued_at=records[0]["at"],
                    speaker_name=records[-1].get("name", ""),
                )
            except Exception as exc:
                self.on_error(RuntimeError(type(exc).__name__))
            finally:
                self.ready.task_done()

    async def close(self):
        async with self.lock:
            if self.closed:
                return
            self.closed = True
            for timer in self.timers.values():
                timer.cancel()
            self.timers.clear()
            self.worker.cancel()
        try:
            await self.worker
        except asyncio.CancelledError:
            pass