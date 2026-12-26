"""AstrBot 4.x 情绪与记忆插件。"""

import asyncio
from concurrent.futures import CancelledError
import hashlib
from pathlib import Path
from time import perf_counter

from astrbot.api import AstrBotConfig, logger
from astrbot.api.event import AstrMessageEvent, MessageChain, filter
from astrbot.api.event.filter import PermissionType
from astrbot.api.provider import LLMResponse, ProviderRequest
from astrbot.api.star import Context, Star, StarTools, register

from .core.engine import EmotionEngine
from .core.durable import DurableQueue
from .core.policy import budget
from .core.judge import (
    build_judge_prompt, fetch_city_context, parse_judge_json, judge_with_retry, JudgeFailure,
)
from .core.server import EmotionHTTPServer


_NAME = "astrbot_plugin_emotion_memory"
_COLLECTED = f"{_NAME}.collected"


@register(_NAME, "QAQ", "AI 伙伴情绪与长短记忆中枢（v1.6.1 适配城市生活 5.2 迷你酒馆/跑团桌反馈、开黑/模拟投资/外卖心愿与睡眠联动）", "1.6.1", "")
class EmotionMemoryPlugin(Star):
    def __init__(self, context: Context, config: AstrBotConfig | None = None) -> None:
        super().__init__(context, config)
        self.config = config or {}
        self.engine: EmotionEngine | None = None
        self.queue: DurableQueue | None = None
        self.panel_server: EmotionHTTPServer | None = None
        self.background: asyncio.Task | None = None
        self._speaker_names: dict[str, str] = {}

    async def initialize(self) -> None:
        self._loop = asyncio.get_running_loop()
        character = str(self.config.get("character_id") or "hajimi")
        name = str(self.config.get("display_name") or "哈基米")
        try:
            directory = Path(await asyncio.to_thread(StarTools.get_data_dir, _NAME))
            identity = hashlib.sha256(character.encode()).hexdigest()
            self.engine = await asyncio.to_thread(
                EmotionEngine, directory / f"{identity}.json", character, name, self.config,
            )
            configured_provider = self.config.get("judge_provider_id")
            if not self.engine.runtime_settings().get("judge_provider_id") and configured_provider:
                await asyncio.to_thread(
                    self.engine.update_settings, {"judge_provider_id": configured_provider},
                )
        except (OSError, ValueError, TypeError) as exc:
            logger.error("无法读取情绪插件状态：%s", exc)
            return
        self.queue = DurableQueue(
            self._evaluate, self.engine,
            lambda exc: logger.error("情绪判分后台任务失败：%s", exc),
        )
        self.background = asyncio.create_task(self._background_loop())
        if self.config.get("enable_panel_server", True):
            try:
                self.panel_server = await asyncio.to_thread(
                    EmotionHTTPServer, self.engine, int(self.config.get("panel_port", 8766)),
                    list_providers_fn=self._list_providers,
                    probe_judge_fn=self._probe_judge_sync,
                )
                self.panel_server.start()
            except (OSError, ValueError, OverflowError) as exc:
                logger.error("情绪面板启动失败：%s", exc)

    async def _resolve_provider_id(self, session: str | None = None, override: str = "") -> str:
        """优先使用面板/配置指定的参谋模型，否则回退当前聊天模型。"""
        config = self.engine.runtime_settings() if self.engine is not None else {}
        target = (
            override.strip()
            or str(config.get("judge_provider_id") or "").strip()
            or str(self.config.get("judge_provider_id") or "").strip()
        )
        if target:
            return target
        getter = getattr(self.context, "get_current_chat_provider_id", None)
        if getter is not None:
            return str(await getter(umo=session) or "").strip()
        using_async = getattr(self.context, "get_using_provider_async", None)
        prov_obj = (
            await using_async(umo=session)
            if using_async is not None
            else await asyncio.to_thread(self.context.get_using_provider, umo=session)
        )
        return str(prov_obj.meta().id).strip() if prov_obj is not None else ""

    async def _evaluate(self, session: str, speaker_id: str, messages: list[str], *,
                        inbox_ids=(), queued_at=None, speaker_name="") -> None:
        engine = self.engine
        if engine is None:
            return
        config = engine.runtime_settings()
        if not config["enabled"]:
            return

        fallback = config.get("judge_fallback_id", "")
        models = []
        async def generate(prompt: str) -> str:
            if models and fallback and fallback != models[0]:
                provider = fallback
            else:
                provider = await self._resolve_provider_id(session=session)
            models.append(provider)
            if not provider:
                raise JudgeFailure("provider" if fallback else "missing_provider")
            response = await self.context.llm_generate(chat_provider_id=provider, prompt=prompt)
            if response.role == "err":
                raise JudgeFailure("provider")
            return response.completion_text

        trust = await asyncio.to_thread(engine.trust_for, speaker_id)
        scope = hashlib.sha256(session.encode()).hexdigest()
        history = await asyncio.to_thread(engine.recent_judgements, speaker_id, scope)
        earlier = await asyncio.to_thread(engine.recent_target_judgement, speaker_id, scope)
        prompt = build_judge_prompt(messages, trust, earlier, history=history)
        queue = self.queue
        def age():
            return max(0, queue.clock() - queued_at) if queued_at is not None and queue else 0
        def backlog():
            return queue.ready.qsize() if queue else 2
        limit = budget(config["judge_timeout_seconds"], backlog(), age())
        result, diagnostic = await judge_with_retry(
            generate, prompt, limit,
            lambda: 2 if age() >= 90 or age() + limit + 0.3 >= 300 else backlog(),
        )
        diagnostic.update(
            primary_model=models[0] if models else "",
            judge_model=models[-1] if models else "",
            fallback_used=bool(len(models)>1 and fallback and models[-1]==fallback and models[0]!=fallback),
        )
        if self.queue is not queue or getattr(queue, "closed", False) or self.engine is not engine:
            return
        diagnostic["local_rescue"] = False
        if (
            result is None
            and age() < 300
            and queue is not None
            and self.queue is queue
            and self.engine is engine
            and engine.runtime_settings()["enabled"]
        ):
            from .core.policy import local_judge

            result = local_judge(messages)
            diagnostic["local_rescue"] = result is not None
        excerpt = " / ".join(msg.strip()[:60] for msg in messages[-2:] if msg.strip())[:160]
        speaker_name = speaker_name or self._speaker_names.get(speaker_id, "")
        await self._engine_call(
            engine.commit_batch, inbox_ids, speaker_id, result, None, speaker_name, excerpt,
            target_scope=scope, single_message=len(messages) == 1, diagnostic=diagnostic,
            correction_for=earlier["log_id"] if earlier else "",
        )

    def _list_providers(self) -> list[dict]:
        """读取聊天模型的公开元数据。"""
        providers = []
        for provider in tuple(self.context.get_all_providers()):
            try:
                meta = provider.meta()
                providers.append({
                    "id": str(meta.id),
                    "model": str(getattr(meta, "model", "") or ""),
                    "type": str(getattr(meta, "type", "") or ""),
                })
            except Exception as exc:
                logger.error("读取聊天模型元数据失败：%s", type(exc).__name__)
        return providers

    def _probe_judge_sync(self, provider_id: str, sample_text: str) -> dict:
        """将 HTTP 线程中的检测请求交给 AstrBot 事件循环。"""
        start = perf_counter()
        timeout = self.engine.runtime_settings()["judge_timeout_seconds"]
        coroutine = self._probe_judge(provider_id, sample_text)
        try:
            future = asyncio.run_coroutine_threadsafe(coroutine, self._loop)
        except RuntimeError:
            coroutine.close()
            error = "AstrBot 事件循环不可用，请重载插件后重试。"
        else:
            try:
                return future.result(timeout=timeout + 1)
            except TimeoutError:
                future.cancel()
                error = "模型检测超时，请稍后重试。"
            except CancelledError:
                error = "模型检测已取消，请稍后重试。"
        logger.error("情绪模型检测失败：%s", error)
        return {
            "ok": False, "provider_id": provider_id,
            "latency_ms": round((perf_counter() - start) * 1000),
            "parsed": None, "raw_preview": "", "error": error,
        }

    async def _probe_judge(self, provider_id: str, sample_text: str) -> dict:
        """试跑判分提示词并返回解析诊断。"""
        start = perf_counter()
        config = self.engine.runtime_settings()
        target = await self._resolve_provider_id(override=provider_id)
        parsed, raw, error = None, "", ""
        if not target:
            error = "请先选择一个判分模型。"
        else:
            try:
                response = await asyncio.wait_for(
                    self.context.llm_generate(
                        chat_provider_id=target, prompt=build_judge_prompt([sample_text], 60.0)
                    ),
                    timeout=config["judge_timeout_seconds"],
                )
                if response.role == "err":
                    error = "模型调用失败，请检查 AstrBot 中的模型配置。"
                else:
                    raw = response.completion_text or ""
                    parsed = parse_judge_json(raw)
                    if parsed is None:
                        error = "模型返回内容不符合判分 JSON 格式。"
            except TimeoutError:
                error = "模型检测超时，请稍后重试。"
            except Exception as exc:
                logger.error("情绪模型调用异常：%s", type(exc).__name__)
                error = "模型调用失败，请检查 AstrBot 中的模型配置。"
        return {
            "ok": parsed is not None, "provider_id": target,
            "latency_ms": round((perf_counter() - start) * 1000),
            "parsed": parsed, "raw_preview": raw[:280], "error": error,
        }

    async def _background_loop(self) -> None:
        engine = self.engine
        while True:
            city = await fetch_city_context(
                str(self.config.get("city_life_url", "http://127.0.0.1:8765") or ""),
                engine.character_id,
            )
            await self._engine_call(engine.apply_drift, None, city)
            try:
                await self._maybe_send_care()
            except (OSError, RuntimeError, TypeError, ValueError) as exc:
                logger.error("情绪主动关怀处理失败：%s", exc)
            await asyncio.sleep(60)

    async def _maybe_send_care(self) -> None:
        if self.engine is None or not self.engine.runtime_settings().get("enable_proactive_care", False):
            return
        target = str(self.config.get("proactive_target_session") or "").strip()
        daily = max(0, int(self.config.get("proactive_daily_max", 1)))
        cooldown = max(0., float(self.config.get("proactive_cooldown_minutes", 360)))
        if not await asyncio.to_thread(self.engine.claim_care, target, daily, cooldown):
            return
        if not target:
            logger.info("已记录一次情绪关怀，目标会话为空")
            return
        try:
            sent = await self.context.send_message(
                target, MessageChain().message("你现在想聊一会儿吗？方便的时候回我就好。")
            )
            if sent is False:
                raise RuntimeError("目标会话发送失败")
        except Exception as exc:
            logger.error("情绪关怀发送失败：%s", exc)
            await self._engine_call(self.engine.acknowledge_care, target)

    @filter.on_llm_request()
    async def inject_emotion(self, event: AstrMessageEvent, request: ProviderRequest) -> None:
        if self.engine is None:
            return
        speaker = str(event.get_sender_id() or "")
        if not speaker:
            return
        name = str(event.get_sender_name() or "").strip()
        if name:
            self._speaker_names[speaker] = name
        injection = await self._engine_call(
            self.engine.compose_injection, speaker, event.get_message_str() or ""
        )
        if injection:
            from astrbot.core.agent.message import TextPart
            part = TextPart(text=injection)
            mark = getattr(part, "mark_as_temp", None) or getattr(part, "make_as_temp", None)
            if mark and hasattr(request, "extra_user_content_parts"):
                request.extra_user_content_parts.append(mark())

    @filter.on_llm_response()
    async def collect_emotion(self, event: AstrMessageEvent, response: LLMResponse) -> None:
        if self.queue is None or response.role == "err" or event.get_extra(_COLLECTED):
            return
        sender = str(event.get_sender_id() or "")
        text = (event.get_message_str() or "").strip()
        if not sender or sender == str(event.get_self_id()) or not text:
            return
        if not self.engine.runtime_settings()["enabled"]:
            return
        name = str(event.get_sender_name() or "").strip()
        if name:
            self._speaker_names[sender] = name
        event.set_extra(_COLLECTED, True)
        await self.queue.submit(event.unified_msg_origin, sender, text, name)

    @filter.event_message_type(filter.EventMessageType.ALL)
    async def acknowledge_care(self, event: AstrMessageEvent) -> None:
        if self.engine is None or not self.engine.runtime_settings().get("enable_proactive_care", False):
            return
        sender = str(event.get_sender_id() or "")
        target = self.config.get("proactive_target_session")
        if sender and sender != str(event.get_self_id()) and target == event.unified_msg_origin:
            await self._engine_call(self.engine.acknowledge_care, target)

    @staticmethod
    async def _engine_call(operation, *args, **kwargs):
        try:
            return await asyncio.to_thread(operation, *args, **kwargs)
        except (OSError, ValueError, TypeError) as exc:
            logger.error("情绪状态处理失败：%s", exc)
            return None

    @filter.command_group("emotion")
    @filter.permission_type(PermissionType.ADMIN)
    def emotion(self):
        """情绪中枢管理。"""

    @emotion.command("status")
    async def status(self, event: AstrMessageEvent):
        if not event.is_admin():
            return
        state = None
        if self.engine is not None:
            state = await self._engine_call(self.engine.get_state, str(event.get_sender_id()))
        if state is None:
            yield event.plain_result("情绪中枢暂不可用，请查看运行日志。")
            return
        values = "，".join(
            f"{item['label']} {item['value']:.0f}" for item in state["axes_meta"]
        )
        enabled = "已开启" if state["enabled"] else "已关闭"
        yield event.plain_result(f"{enabled}。{values}。记忆 {len(state['memories'])} 条。")

    async def _admin_result(self, event, operation, message, *args):
        if self.engine is None:
            return event.plain_result("情绪中枢暂不可用，请查看运行日志。")

        def change():
            getattr(self.engine, operation)(*args)
            return True

        success = await self._engine_call(change)
        return event.plain_result(message if success else "情绪状态保存失败，请查看运行日志。")

    @emotion.command("on")
    async def enable(self, event: AstrMessageEvent):
        if event.is_admin():
            yield await self._admin_result(event, "update_settings", "情绪中枢已开启。", {"enabled": True})

    @emotion.command("off")
    async def disable(self, event: AstrMessageEvent):
        if event.is_admin():
            yield await self._admin_result(event, "update_settings", "情绪中枢已关闭。", {"enabled": False})

    @emotion.command("calm")
    async def calm(self, event: AstrMessageEvent):
        if event.is_admin():
            yield await self._admin_result(event, "calm_down", "六轴情绪已恢复到基准值。")

    @emotion.command("unlock_trust")
    async def unlock_trust(self, event: AstrMessageEvent, speaker_id: str = ""):
        if event.is_admin():
            yield await self._admin_result(
                event, "unlock_trust", "信任停跌锁已解除。", speaker_id or str(event.get_sender_id())
            )

    @emotion.command("panel")
    async def panel(self, event: AstrMessageEvent):
        if not event.is_admin():
            return
        if self.panel_server is None:
            yield event.plain_result("独立情绪面板暂未启动。")
        else:
            yield event.plain_result(f"http://127.0.0.1:{self.panel_server.port}/panel/")

    async def terminate(self) -> None:
        queue, self.queue = self.queue, None
        if queue is not None:
            await queue.close()
        if self.background is not None:
            self.background.cancel()
            await asyncio.gather(self.background, return_exceptions=True)
            self.background = None
        if self.panel_server is not None:
            await self._engine_call(self.panel_server.stop)
            self.panel_server = None
        if self.engine is not None:
            await self._engine_call(self.engine.save)
