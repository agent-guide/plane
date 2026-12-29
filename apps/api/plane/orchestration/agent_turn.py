# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
"""数字员工 turn 的单一调用入口。

设计：docs/v2/design/gateway-direct-call-design-v2.md §四/§七。
本模块收敛原先 chat.stream_agent_turn 与 worker.invoke_agent_node 各自维护的
传输、取消、SSE 解析和看门狗：

- 部署解析统一走 direct_call.resolve_deployment（最新 active + applied release）；
- gateway = 数据凭据直调；agwmngr = invocation 代理（回退模式，sunset 前保留）；
- 401 仅强制重领一次；重领失败保留真因，重试 turn 的拒绝按自身状态码归因；
- 未正常收流即取消：直调断连，代理 DELETE invocation turn；
- 消费方只接收规范化事件（delta/reasoning/tool_call/done），不接触 HTTP 细节。

过程留痕、会话进度文案等是两种消费形态的差异，留在调用方，不进本模块。
"""

from __future__ import annotations

import json
import logging
import queue
import socket
import threading
import time
import urllib.error
import urllib.request
from typing import Any, Callable, Iterator

from plane.errors import RUNTIME_ERROR_CODES

from . import direct_call

logger = logging.getLogger("plane.orchestration.agent_turn")

# 内部端点绕过系统代理；与 direct_call/worker 的既有出站口径一致。
_local_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

# 网关 M1 公共信封的 error_type → plane 运行时码。两个消费入口共用同一归一。
_GATEWAY_TURN_CODE_MAP = {
    "backend_timeout": "timeout",
    "backend_unavailable": "gateway_server_error",
    "turn_limit_exceeded": "rate_limit",
    "session_busy": "rate_limit",
    "session_limit_exceeded": "rate_limit",
}


class AgentTurnError(RuntimeError):
    """结构化 agent turn 失败：保留稳定错误码，避免归一化重猜上游文案。"""

    def __init__(self, code: str, message: str, *, detail: Any = None):
        super().__init__(message)
        self.code = code
        self.detail = detail


def _as_turn_error(exc: direct_call.DirectCallError) -> AgentTurnError:
    return AgentTurnError(exc.code, exc.message, detail=exc.detail)


def _fallback_turn_error_code(status: int) -> str:
    if status == 429:
        return "rate_limit"
    if status == 504:
        return "timeout"
    return "agent_error"


class AgentTurnClient:
    """一次 turn 的传输与事件流。实例不可复用、不可跨线程共享。"""

    def __init__(self, *, agent_definition_id: str, workspace_id: str | None,
                 opener=None, log_context: str = ""):
        self._agent_definition_id = agent_definition_id
        self._workspace_id = workspace_id
        self._opener = opener or _local_opener
        self._log_context = log_context
        self._mode = direct_call.call_mode()
        self._conn = None
        self._base = ""
        self._headers: dict[str, str] = {}
        self._deployment_id = ""
        self._runtime_type = ""
        self._info = None
        self._bearer = ""
        self._invocation_id = ""
        self._response = None
        self._prepared = False
        self._cancelled = False
        self._close_lock = threading.Lock()
        self._reading = False          # 读线程正在逐行读响应
        self._close_requested = False  # 读线程还在读时有人要断开：收尾时由它关
        self._finished = False         # 消费方已正常读完，不会再取事件

    def _log_failure(self, stage: str, exc: Exception) -> None:
        """Plane 侧保留部署与线程关联；不记录 bearer、prompt 或附件正文。"""
        logging.getLogger("plane.orchestration.agent_turn").warning(
            "agent turn %s failed agent=%s deployment=%s runtime=%s context=%s code=%s err=%s",
            stage, self._agent_definition_id, self._deployment_id, self._runtime_type,
            self._log_context, getattr(exc, "code", ""), str(exc)[:500])

    # ---------------------------------------------------------------- 准备与打开

    def _prepare(self) -> None:
        if self._prepared:
            return
        if not self._workspace_id:
            raise AgentTurnError("direct_binding_missing",
                                 "调用数字员工需要 workspace_id（凭据按工作区绑定）")
        try:
            self._conn = direct_call.resolve_connection_safe(self._workspace_id)
            self._deployment_id, self._runtime_type = direct_call.resolve_deployment(
                self._conn, self._agent_definition_id, opener=self._opener)
            self._base = (f"{self._conn.base_url}/api/platform/v1/tenants/"
                          f"{self._conn.tenant_id}")
            self._headers = {"Authorization": f"Bearer {self._conn.token}",
                             "Content-Type": "application/json"}
            if self._mode == "gateway":
                # 顺序不能反：先领取，再取要求「凭据已交付」的 connection。
                self._bearer = direct_call.claim_credential(
                    self._conn, str(self._workspace_id), self._deployment_id)
                self._info = direct_call.connection_info(
                    self._conn, self._deployment_id, workspace_key=str(self._workspace_id))
            else:
                payload = self._proxy_request(
                    "POST", f"/deployments/{self._deployment_id}/invocations", {})
                if not isinstance(payload, dict):
                    raise direct_call.DirectCallError(
                        "connection_contract_mismatch", "invocation response is not an object")
                self._invocation_id = str(payload.get("id") or "")
                if not self._invocation_id:
                    raise direct_call.DirectCallError(
                        "connection_contract_mismatch", "invocation response missing id")
        except direct_call.DirectCallError as exc:
            self._log_failure("prepare", exc)
            raise _as_turn_error(exc) from exc
        self._prepared = True

    def _proxy_request(self, method: str, path: str, payload: dict | None,
                       *, timeout: float = 30) -> dict:
        request = urllib.request.Request(
            f"{self._base}{path}", method=method,
            data=json.dumps(payload).encode() if payload is not None else None,
            headers=self._headers)
        try:
            with self._opener.open(request, timeout=timeout) as response:
                body = response.read() or b"{}"
                return json.loads(body) if body.strip().startswith((b"{", b"[")) else {}
        except urllib.error.HTTPError as exc:
            detail = self._read_error_body(exc)
            raise direct_call.DirectCallError(
                "gateway_rejected", f"agwmngr {method} {path} rejected: HTTP {exc.code} {detail}") from exc
        except OSError as exc:
            raise direct_call.DirectCallError(
                "gateway_unreachable", f"agwmngr {method} {path} unreachable: {exc}",
                retryable=True) from exc
        except (json.JSONDecodeError, ValueError) as exc:
            raise direct_call.DirectCallError(
                "connection_contract_mismatch", f"agwmngr {method} {path} returned non-JSON: {exc}") from exc

    def _gateway_request(self, prompt: str, session_hint: str, bearer: str) -> urllib.request.Request:
        payload = direct_call.build_turn_payload(
            prompt=prompt, session_hint=session_hint, runtime_type=self._runtime_type)
        return urllib.request.Request(
            direct_call.build_turn_url(self._info), method="POST",
            data=json.dumps(payload).encode(),
            headers={"Authorization": f"Bearer {bearer}",
                     "Content-Type": "application/json",
                     "Accept": "text/event-stream"})

    def _proxy_turn_request(self, prompt: str, session_hint: str) -> urllib.request.Request:
        session_field = "thread_id" if self._runtime_type == "acp" else "session_id"
        return urllib.request.Request(
            f"{self._base}/invocations/{self._invocation_id}/turn", method="POST",
            data=json.dumps({"input": prompt, session_field: session_hint}).encode(),
            headers=self._headers)

    def open_turn(self, prompt: str, session_hint: str, *, timeout: float = 600):
        """准备并打开 turn。gateway 下 401 仅重领一次，随后重试也仅一次。"""
        self._prepare()
        if self._mode == "gateway":
            self._open_gateway_turn(prompt, session_hint, timeout)
        else:
            self._open_proxy_turn(prompt, session_hint, timeout)
        return self._response

    def _open_gateway_turn(self, prompt: str, session_hint: str, timeout: float) -> None:
        request = self._gateway_request(prompt, session_hint, self._bearer)
        try:
            self._response = self._opener.open(request, timeout=timeout)
            return
        except urllib.error.HTTPError as exc:
            mapped = direct_call.map_gateway_http_error(exc)
            if mapped.code != "gateway_credential_expired":
                self._log_failure("open", mapped)
                raise _as_turn_error(mapped) from exc
        except TimeoutError as exc:
            raise AgentTurnError("timeout", f"gateway turn open timed out: {exc}") from exc
        except OSError as exc:
            raise AgentTurnError("gateway_unreachable", f"gateway turn unreachable: {exc}") from exc

        try:
            self._bearer = direct_call.reclaim_after_401(
                lambda: self._conn, str(self._workspace_id),
                self._deployment_id, self._info.binding_id)
        except direct_call.DirectCallError as exc:
            raise AgentTurnError(exc.code, f"VK 失效且重领失败：{exc.message}",
                                 detail=exc.detail) from exc

        retry = self._gateway_request(prompt, session_hint, self._bearer)
        try:
            self._response = self._opener.open(retry, timeout=timeout)
        except urllib.error.HTTPError as exc:
            mapped = direct_call.map_gateway_http_error(exc)
            raise _as_turn_error(mapped) from exc
        except TimeoutError as exc:
            raise AgentTurnError("timeout", f"gateway turn retry timed out: {exc}") from exc
        except OSError as exc:
            raise AgentTurnError("gateway_unreachable", f"gateway turn retry unreachable: {exc}") from exc

    def _open_proxy_turn(self, prompt: str, session_hint: str, timeout: float) -> None:
        request = self._proxy_turn_request(prompt, session_hint)
        try:
            self._response = self._opener.open(request, timeout=timeout)
        except urllib.error.HTTPError as exc:
            detail = self._read_error_body(exc, limit=500)
            try:
                payload = json.loads(detail) if detail.strip().startswith(("{", "[")) else detail
            except (json.JSONDecodeError, TypeError, ValueError):
                payload = detail
            code = (payload.get("error_type") or _fallback_turn_error_code(exc.code)) \
                if isinstance(payload, dict) else _fallback_turn_error_code(exc.code)
            error = AgentTurnError(code, f"agent turn rejected: HTTP {exc.code} {detail}", detail=payload)
            self._log_failure("open", error)
            raise error from exc
        except TimeoutError as exc:
            raise AgentTurnError("timeout", f"agwmngr turn open timed out: {exc}") from exc
        except OSError as exc:
            raise AgentTurnError("gateway_unreachable", f"agwmngr turn unreachable: {exc}") from exc

    @staticmethod
    def _read_error_body(exc: urllib.error.HTTPError, *, limit: int = 300) -> str:
        try:
            return exc.read().decode(errors="replace")[:limit]
        except OSError:
            return ""

    # ---------------------------------------------------------------- 取消

    def _disconnect(self) -> None:
        """取消/断开直连：先关套接字，再关响应。只执行一次，调用方须持 _close_lock。

        只关响应不够——读线程正阻塞着等下一条事件时，关闭要等对端下一次输出
        才能完成。求助后由系统结束本轮时对端往往正在安静地想（12-28 重放实证：
        对端 3 秒不吐字，断开就晚 3 秒）；取消执行走的是同一个关闭。
        shutdown 让阻塞的读立刻返回。

        关了套接字之后读线程会自己读到流尽，标准库会在那里面关连接；这里再关
        就会和它撞车。所以这种情况只记下请求，由读线程收尾时关。没有套接字可关
        （测试替身）时照旧直接关响应——读线程靠它被叫醒。

        正常读完不走这里：那条路径保持原来的收尾（见 events）。
        """
        response = self._response
        if response is None:
            return
        sock = getattr(getattr(getattr(response, "fp", None), "raw", None), "_sock", None)
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
                sock.close()
            except OSError:
                pass  # 对端已经关了：关响应即可
            if self._reading:
                self._close_requested = True
                return
        self._response = None
        try:
            response.close()
        except Exception as exc:  # noqa: BLE001 —— 取消失败=潜在孤儿
            logger.warning("直调取消断连失败（潜在孤儿 turn，%s）: %s",
                           self._log_context or self._deployment_id, exc)

    def cancel(self) -> None:
        """未正常收流时取消。幂等、best-effort；失败必须留痕（孤儿 turn 红线）。"""
        if self._cancelled:
            return
        self._cancelled = True
        if self._mode == "gateway":
            with self._close_lock:
                self._disconnect()
            return
        if not self._invocation_id:
            return
        request = urllib.request.Request(
            f"{self._base}/invocations/{self._invocation_id}/turn",
            method="DELETE", headers=self._headers)
        try:
            with self._opener.open(request, timeout=10) as response:
                response.read()
        except Exception as exc:  # noqa: BLE001 —— 取消失败=潜在孤儿
            logger.warning("显式取消 turn 失败（潜在孤儿，invocation=%s）: %s",
                           self._invocation_id, exc)

    # ---------------------------------------------------------------- SSE 规范化

    def events(self, prompt: str, session_hint: str, *, idle_timeout: float = 240.0,
               total_timeout: float = 1800.0,
               is_waiting: Callable[[], bool] | None = None) -> Iterator[dict]:
        """打开并逐条产出规范化事件；提前关闭生成器即取消。"""
        # socket 打开/读取上限保持既有 600s：不能直接降到 idle_timeout，
        # 否则长人工审批会被传输层误杀。idle/total 由下方应用层预算负责；
        # 传输层 TimeoutError 统一归为 timeout。
        try:
            self.open_turn(prompt, session_hint)
        except Exception:
            # 代理模式此时 invocation 可能已创建：即使 turn 打开/首包失败，
            # 也必须走同一取消链，不能让服务端在没有消费者的情况下继续执行。
            self.cancel()
            raise
        waiting = is_waiting or (lambda: False)
        finished = False
        response = self._response
        try:
            started = time.monotonic()
            last_event = started
            waiting_since: float | None = None
            waited = 0.0
            event_type = ""
            # A blocking HTTP read cannot enforce application deadlines while the
            # peer is silent. One bounded reader thread supplies wakeable lines;
            # cancel() (shutdown + close) is the teardown path for abandoned streams.
            lines = queue.Queue(maxsize=100)

            def deliver(item):
                while True:
                    try:
                        lines.put(item, timeout=0.5)
                        return
                    except queue.Full:
                        # 队列满：取消或读完后消费方不会再取，别把读线程卡死在这里。
                        if self._cancelled or self._finished:
                            return

            def read_lines():
                try:
                    for item in response:
                        deliver(("line", item))
                except BaseException as exc:  # delivered to the consumer thread
                    deliver(("error", exc))
                finally:
                    # 先登记「读完了」再放行流尽：消费方据此知道此刻关响应不会
                    # 和这里的读撞车。
                    with self._close_lock:
                        self._reading = False
                        if self._cancelled or self._close_requested:
                            # 被断开后读到的流尽：连接在这里收掉。
                            self._disconnect()
                        elif self._finished and self._response is not None:
                            # 消费方先读到 done：沿用原来的收尾，不算取消。
                            self._response.__exit__(None, None, None)
                    deliver(("eof", None))

            with self._close_lock:
                self._reading = True
            threading.Thread(target=read_lines, name="agent-turn-sse-reader", daemon=True).start()
            while True:
                now = time.monotonic()
                waiting_now = waiting()
                if waiting_now:
                    if waiting_since is None:
                        waiting_since = now
                    # 等人工不是空闲/超支：不推进 idle，也豁免 total。
                    last_event = now
                elif waiting_since is not None:
                    # 恢复的第一条事件：扣除整段等待，并重置空闲时钟。
                    # 仅在等待期间跳过判断会把等待时间留到恢复后结算，
                    # 长审批后的第一条事件会立刻 idle/total 超时。
                    waited += now - waiting_since
                    waiting_since = None
                    last_event = now
                if now - last_event > idle_timeout:
                    raise AgentTurnError(
                        "timeout", f"agent turn idle timeout: no SSE event for {idle_timeout:.0f}s")
                if now - started - waited > total_timeout and not waiting_now:
                    raise AgentTurnError(
                        "timeout", f"agent turn total timeout: exceeded {total_timeout:.0f}s budget")
                if waiting_now:
                    wake_after = 1.0
                else:
                    wake_after = max(0.001, min(
                        1.0, idle_timeout - (now - last_event),
                        total_timeout - (now - started - waited)))
                try:
                    item_kind, raw = lines.get(timeout=wake_after)
                except queue.Empty:
                    continue
                if item_kind == "error":
                    raise raw
                if item_kind == "eof":
                    break
                line = raw.decode("utf-8", "replace").strip()
                if not line or line.startswith(":"):
                    continue  # keepalive 不算真实事件，不重置空闲时钟
                last_event = now
                if line.startswith("event: "):
                    event_type = line[len("event: "):].strip()
                    continue
                if not line.startswith("data: "):
                    continue
                data = line[len("data: "):].strip()
                if data == "[DONE]":
                    finished = True
                    yield {"type": "done"}
                    return
                try:
                    envelope = json.loads(data)
                except ValueError:
                    continue
                if event_type == "error":
                    nested = envelope.get("data") if isinstance(envelope.get("data"), dict) else {}
                    gateway_code = str(nested.get("error_type") or "")
                    # data.error_type 有两代形态：已是 Plane 码则透传；
                    # 网关自有码（backend_timeout 等）才走归一映射。
                    if gateway_code in RUNTIME_ERROR_CODES:
                        code = gateway_code
                    elif gateway_code:
                        code = _GATEWAY_TURN_CODE_MAP.get(gateway_code, "agent_error")
                    else:
                        code = str(envelope.get("error_type") or "agent_error")
                    message = str(nested.get("message") or envelope.get("message") or "").strip()
                    raise AgentTurnError(code, f"agent turn error: {message or str(envelope)[:1000]}",
                                         detail=envelope)
                if event_type == "delta" and isinstance(envelope.get("text"), str):
                    yield {"type": "delta", "text": envelope["text"]}
                elif event_type == "reasoning" and isinstance(envelope.get("text"), str):
                    yield {"type": "reasoning", "text": envelope["text"]}
                elif event_type == "tool_call" and isinstance(envelope.get("data"), dict):
                    yield {"type": "tool_call", "data": envelope["data"]}
                elif event_type == "done":
                    stop_reason = ""
                    if isinstance(envelope.get("data"), dict):
                        stop_reason = str(envelope["data"].get("stop_reason") or "")
                    finished = True
                    yield {"type": "done", "stopReason": stop_reason}
                    return
            # 流尽无 done：与旧两条路径一致，按完成收口，不误触发取消。
            finished = True
            yield {"type": "done"}
        except AgentTurnError:
            self.cancel()
            raise
        except TimeoutError as exc:
            self.cancel()
            raise AgentTurnError("timeout", f"agent turn socket read timed out: {exc}") from exc
        except OSError as exc:
            self.cancel()
            raise AgentTurnError("gateway_unreachable", f"agent turn stream failed: {exc}") from exc
        finally:
            try:
                if not finished:
                    self.cancel()
            finally:
                with self._close_lock:
                    self._finished = True
                    if finished and not self._reading and self._response is not None:
                        # 正常读完：与原来 with 语句退出时一致（真实响应在这里关闭），不算取消。
                        self._response.__exit__(None, None, None)
