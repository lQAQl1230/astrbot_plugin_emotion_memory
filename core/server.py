import json
try:
    from astrbot.api import logger as _plugin_logger
except ImportError:
    class _NullLogger:
        def __getattr__(self, name):
            return lambda *args, **kwargs: None
    _plugin_logger = _NullLogger()
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import re
from threading import Thread
from urllib.parse import parse_qs, unquote, urlsplit
import mimetypes

from .models import AXES_SPEC, TIER_DELTAS


_LOG = _plugin_logger
_DEFAULT_JUDGE_SAMPLE = "外面下大雨了，还好记得带热可可回来给你。"
_LOOPBACK_ORIGIN = re.compile(r"^https?://(?:127\.0\.0\.1|localhost|\[::1\])(?::\d+)?$")


def _allowed_origin(origin: str | None) -> bool:
    return not origin or origin == "null" or bool(_LOOPBACK_ORIGIN.match(origin))


class EmotionHTTPServer:
    """提供本地控制台和 JSON API。"""

    def __init__(
        self, engine, port: int = 8766, panel_dir: Path | None = None,
        list_providers_fn=None, probe_judge_fn=None,
    ):
        self.engine = engine
        self.list_providers_fn = list_providers_fn
        self.probe_judge_fn = probe_judge_fn
        self.panel_dir = (panel_dir or Path(__file__).parent.parent / "views" / "emotion_panel").resolve()
        self.httpd = ThreadingHTTPServer(("127.0.0.1", port), self._handler())
        self.port = self.httpd.server_port
        self.thread = None

    def start(self) -> None:
        if self.thread is None:
            self.thread = Thread(target=self.httpd.serve_forever, daemon=True)
            self.thread.start()

    def stop(self) -> None:
        if self.thread is not None:
            self.httpd.shutdown()
            self.thread.join()
            self.thread = None
        self.httpd.server_close()

    def _handler(self):
        engine = self.engine
        panel_dir = self.panel_dir
        list_providers = self.list_providers_fn
        probe_judge = self.probe_judge_fn

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                return

            def _cors_headers(self):
                origin = self.headers.get("Origin")
                if origin and _LOOPBACK_ORIGIN.match(origin):
                    self.send_header("Access-Control-Allow-Origin", origin)
                    self.send_header("Vary", "Origin")
                elif origin == "null":
                    self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
                self.send_header("Access-Control-Allow-Headers", "Content-Type")

            def _respond(self, status, content, content_type):
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(content)))
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Cache-Control", "no-store")
                self._cors_headers()
                self.end_headers()
                self.wfile.write(content)

            def _json(self, status, result):
                self._respond(status, json.dumps(result, ensure_ascii=False).encode(),
                              "application/json; charset=utf-8")

            def _drain(self):
                try:
                    size = int(self.headers.get("Content-Length", "0"))
                except ValueError:
                    size = 0
                if 0 < size <= 65536 and not getattr(self, "_body_read", False):
                    self.rfile.read(size)
                    self._body_read = True

            def _error(self, status, message):
                self._drain()
                self._json(status, {"ok": False, "error": message})

            def _dispatch(self, post=False):
                try:
                    url = urlsplit(self.path)
                    path = url.path.rstrip("/") or "/"
                    if path.startswith("/api/"):
                        path = path[4:]
                    query = parse_qs(url.query)
                    character = query.get("character_id", [engine.character_id])[0]
                    speaker = query.get("speaker_id", [""])[0]
                    if character != engine.character_id:
                        self._error(404, "没有找到该角色")
                        return
                    result = self._mutation(path, speaker) if post else self._read(path, speaker)
                    if result is not None:
                        self._json(200, result)
                except (BrokenPipeError, ConnectionResetError):
                    return
                except (ValueError, TypeError, RecursionError):
                    self._error(400, "请求格式不正确")
                except OSError:
                    _LOG.exception("情绪控制台读写失败")
                    self._error(500, "读写失败，请查看运行日志")

            def _read(self, path, speaker):
                if path == "/healthz":
                    return {"ok": True, "service": "emotion_memory_engine"}
                if path == "/state":
                    return engine.get_state(speaker)
                if path == "/providers":
                    return {
                        "ok": True,
                        "current_provider_id": engine.runtime_settings().get("judge_provider_id", ""),
                        "providers": list_providers() if list_providers else [],
                    }
                if path == "/mood_prompt_hint":
                    return engine.get_mood_prompt_hint()
                if path in ("/", "/panel") or path.startswith("/panel/"):
                    if self.path.split("?", 1)[0] == "/panel":
                        self.send_response(302)
                        self.send_header("Location", "/panel/")
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return None
                    name = "index.html" if path in ("/", "/panel") else unquote(path[7:])
                    target = (panel_dir / name).resolve()
                    if target.is_relative_to(panel_dir) and target.is_file():
                        mime = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
                        self._respond(200, target.read_bytes(), mime)
                        return None
                self._error(404, "页面或接口不存在")
                return None

            def _mutation(self, path, speaker):
                if path not in {"/settings", "/memory/forget", "/memory/pin",
                                "/memory/add", "/memory/edit", "/memory/clear",
                                "/actions/calm", "/actions/unlock_trust",
                                "/actions/test_judge", "/actions/life_event"}:
                    self._error(404, "接口不存在")
                    return None
                origin = self.headers.get("Origin")
                if not _allowed_origin(origin):
                    self._error(403, "请从本地情绪控制台操作")
                    return None
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 <= size <= 65536:
                    self._error(413, "请求体超出限制")
                    return None
                if size and self.headers.get_content_type() != "application/json":
                    self._error(415, "请发送 JSON 请求体")
                    return None
                if size:
                    raw_body = self.rfile.read(size)
                    self._body_read = True
                    body = json.loads(raw_body)
                else:
                    body = {}
                if not isinstance(body, dict):
                    raise ValueError("JSON 对象")
                if body.get("character_id", engine.character_id) != engine.character_id:
                    self._error(404, "没有找到该角色")
                    return None
                if path == "/actions/test_judge":
                    provider_id = body.get("provider_id", "")
                    sample_text = body.get("sample_text", _DEFAULT_JUDGE_SAMPLE)
                    if not isinstance(provider_id, str):
                        raise ValueError("provider_id")
                    if (not isinstance(sample_text, str) or not sample_text.strip()
                            or len(sample_text) > 500):
                        raise ValueError("sample_text")
                    if probe_judge is not None:
                        return probe_judge(provider_id, sample_text)
                    return {
                        "ok": False, "provider_id": provider_id, "latency_ms": 0,
                        "parsed": None, "raw_preview": "",
                        "error": "当前为独立引擎模式，未挂载 AstrBot 模型上下文，请在 AstrBot 运行状态下检测。",
                    }
                if path == "/actions/life_event":
                    reason = body.get("reason")
                    deltas = body.get("deltas")
                    if not isinstance(reason, str) or not reason.strip() or len(reason) > 40:
                        raise ValueError("reason")
                    note = body.get("memory_note")
                    memory_only = (body.get("event_type") in ("wardrobe", "home_ritual", "shop")
                                   and isinstance(note, str) and bool(note.strip()) and len(note) <= 120)
                    if not isinstance(deltas, list) or len(deltas) > 4 or (not deltas and not memory_only):
                        raise ValueError("deltas")
                    for entry in deltas:
                        if not isinstance(entry, dict):
                            raise ValueError("delta")
                        axis, direction, tier = entry.get("axis"), entry.get("dir"), entry.get("tier")
                        if axis not in AXES_SPEC or direction not in {"up", "down"} or tier not in TIER_DELTAS:
                            raise ValueError("delta")
                    event_type = body.get("event_type", "")
                    memory_note = body.get("memory_note", "")
                    soothing = body.get("soothing", False)
                    excerpt = body.get("excerpt", "")
                    if not isinstance(event_type, str) or not isinstance(memory_note, str):
                        raise ValueError("event_type or memory_note")
                    if type(soothing) is not bool or not isinstance(excerpt, str):
                        raise ValueError("soothing or excerpt")
                    life_tag = str(body.get("life_tag") or "").strip()
                    engine.apply_life_event(event_type, reason.strip(), deltas,
                                            memory_note, soothing, excerpt, life_tag=life_tag)
                    return engine.get_state(speaker)
                if path == "/settings":
                    patch = body.get("patch")
                    if not isinstance(patch, dict):
                        raise ValueError("patch")
                    engine.update_settings(patch)
                elif path in ("/memory/add", "/memory/edit", "/memory/clear"):
                    speaker = self._change_memories(path, body, speaker)
                    if speaker is None:
                        return None
                elif path in ("/memory/forget", "/memory/pin"):
                    memory_id = body.get("memory_id") or body.get("id")
                    if not isinstance(memory_id, str) or not memory_id:
                        raise ValueError("memory_id")
                    if path == "/memory/pin":
                        pinned = body.get("pinned")
                        if type(pinned) is not bool:
                            raise ValueError("pinned")
                        engine.pin_memory(memory_id, pinned)
                    else:
                        engine.forget_memory(memory_id)
                elif path == "/actions/calm":
                    engine.calm_down()
                else:
                    speaker = body.get("speaker_id", speaker)
                    if not isinstance(speaker, str):
                        raise ValueError("speaker_id")
                    engine.unlock_trust(speaker)
                return engine.get_state(speaker)

            def _change_memories(self, path, body, speaker):
                speaker = body.get("speaker_id", speaker)
                if not isinstance(speaker, str):
                    raise ValueError("speaker_id")
                if path == "/memory/clear":
                    include_pinned = body.get("include_pinned", False)
                    if type(include_pinned) is not bool:
                        raise ValueError("include_pinned")
                    engine.clear_memories(speaker, include_pinned)
                    return speaker

                fields = {"summary": str, "reason": str, "emotion_tag": str,
                          "tier": str, "pinned": bool}
                changes = {key: body[key] for key in fields if key in body}
                if any(type(value) is not fields[key] for key, value in changes.items()):
                    raise ValueError("memory fields")
                if path == "/memory/add":
                    speaker_name = body.get("speaker_name", "")
                    if not isinstance(speaker_name, str) or "summary" not in changes:
                        raise ValueError("speaker_name or summary")
                    engine.add_memory(speaker, speaker_name=speaker_name, **changes)
                else:
                    memory_id = body.get("memory_id")
                    if not isinstance(memory_id, str) or not memory_id:
                        raise ValueError("memory_id")
                    try:
                        engine.edit_memory(memory_id, **changes)
                    except ValueError as exc:
                        if str(exc) != "memory_not_found":
                            raise
                        self._error(404, "没有找到该记忆")
                        return None
                return speaker

            def _valid_host(self):
                host = self.headers.get("Host", "")
                return host in {"127.0.0.1", "localhost",
                                f"127.0.0.1:{self.server.server_port}",
                                f"localhost:{self.server.server_port}"}

            def do_OPTIONS(self):
                origin = self.headers.get("Origin")
                if self._valid_host() and _allowed_origin(origin):
                    self.send_response(204)
                    self.send_header("Content-Length", "0")
                    self._cors_headers()
                    self.end_headers()
                else:
                    self._error(403, "请从本地情绪控制台操作")

            def do_GET(self):
                if self._valid_host():
                    self._dispatch()
                else:
                    self._error(403, "请使用本地回环地址")

            def do_POST(self):
                if self._valid_host():
                    self._dispatch(post=True)
                else:
                    self._error(403, "请使用本地回环地址")

        return Handler
