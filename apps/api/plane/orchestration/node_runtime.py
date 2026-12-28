# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
"""DAG 运行时回调端点（worker 切片）——生成 DAG 执行期调用的节点协议。

协议（与旧 /internal/workflow-runs 等价，语义归并到编排域模型）：
- GET  node/{key}        → 观察节点状态（sensor 每次 poke）
- POST node/{key}/start  → 节点启动（AI 节点→outbox agent 调用命令；人工节点→建审批）
- POST node/{key}/finish → 节点成功（含条件跳过 skipped）
- POST node/{key}/fail   → 节点失败上报

节点级状态以 NodeRuntimeRecord 承载（幂等锚 event_id），执行级状态机经
process_event 驱动。agent 实际分发（调 agwmngr 部署）为 outbox 命令，
由 worker 消费执行——本模块不直接触碰网关。
"""

from django.db import models
from django.utils import timezone


class AttemptReason:
    """agent 节点重跑原因（attempt+1 的触发，展示层据此区分轮次形态）。

    只有「人参与」或「失败自动重试」会 attempt+1；人工节点退回（on_human_return）
    是审批轮（BusinessApproval 多条），不记 attempt、不进 attempts 快照。
    """

    ASK_ANSWER = "ask_answer"      # 求助答复后重跑（人参与）
    REDO_REJECT = "redo_reject"    # 驳回后重跑（人参与）
    FAILURE_RETRY = "failure_retry"  # 失败自动重试（机器内部）
    MANUAL_RETRY = "manual_retry"    # 失败后由人主动重试当前节点（当前执行内恢复）


def snapshot_attempt(record, *, reason: str, trigger: str = "") -> int:
    """重跑前快照当前轮，并 reset 主行 trace/result/status 准备新轮。

    返回新 attempt 序号。只改内存，调用方负责 save（save 须带 attempts/trace/
    attempt/status/result 字段，保证快照与 reset 同一次落库）。

    每轮快照：{attempt, status, output, trace, reason, trigger, finished_at}
    - reason = 当前轮结束后触发下一轮的原因（AttemptReason 之一）
    - trigger = 触发下一轮的内容（答复原文 / 驳回意见），截断 2000
    """
    attempts = list(record.attempts or [])
    _now = timezone.now()
    attempts.append({
        "attempt": record.attempt or 1,
        "status": record.status,
        "output": ((record.result or {}).get("output") or "")[:4000],
        "artifacts": list((record.result or {}).get("artifacts") or []),
        # 手动重试也保留失败原因；不能只留 output 而把 error_normalized 丢掉。
        "errorCode": ((record.result or {}).get("error_normalized") or {}).get("code"),
        "errorDetail": ((record.result or {}).get("error_normalized") or {}).get("detail"),
        "trace": list(record.trace or []),
        "reason": reason,
        "trigger": (trigger or "")[:2000],
        # 该轮开始时刻（12-08 因果排序）：主行 round_started_at 即「当前轮」的
        # 开始，快照时取它作为「被快照这轮」的 started_at；首轮若未落库（旧数据）
        # 退 None，回放层再回退 finished_at
        "started_at": record.round_started_at.isoformat() if record.round_started_at else None,
        "finished_at": _now.isoformat(),
        # 负责决定下一步的步骤：这一轮里每次判断选了哪条分支（含被要求重新判断后的），随轮次留档。
        "dispatchChoices": _dispatch_choices(record.result or {}),
    })
    record.attempts = attempts
    new_attempt = (record.attempt or 1) + 1
    record.attempt = new_attempt
    record.status = NodeRuntimeRecord.Status.RUNNING
    record.trace = []
    record.result = {}
    # 新一轮开始：重跑由答复/驳回/失败触发，其开始时刻 ≈ 触发时刻（答复时刻），
    # 保证重跑轮在消息流里排在触发它的答复之后（因果序）
    record.round_started_at = _now
    return new_attempt


def _dispatch_choices(result: dict) -> list[list[str]]:
    """这一轮里分派每次成功判断所选的分支，按先后。没有逐次记录时退回当前选择。"""
    dispatch = result.get("dispatch") or {}
    attempts = [a for a in (dispatch.get("attempts") or []) if isinstance(a, dict)]
    choices = [list(a.get("chosenBranches") or []) for a in attempts
               if a.get("status") == "success" and a.get("chosenBranches")]
    if not choices and dispatch.get("status") == "success" and dispatch.get("chosenBranches"):
        return [list(dispatch["chosenBranches"])]
    return choices


def _snapshot_dispatch_choices(snapshot: dict) -> list[list[str]]:
    """历史轮里的每次分派判断；没有逐次记录的旧快照只有最后一次选择。"""
    choices = snapshot.get("dispatchChoices")
    if choices is None:
        choices = [snapshot["chosenBranches"]] if snapshot.get("chosenBranches") else []
    return choices


def rounds_json(record, member_name: str | None = None) -> list[dict]:
    """把节点记录重建成有序轮次（12-07 执行看板消息流 · 阶段 3）。

    attempts 存「历史轮」快照（snapshot_attempt 追加），主行存「当前轮」。
    重建规则：
    - 第 1..N-1 轮 = attempts[0..N-2]（历史轮，各带独立 trace/output）
    - 第 N 轮（当前轮）= 主行 trace + result
    - 每轮 reason/trigger 表示「这一轮因何开始」：
      · 第 1 轮 reason = initial（首次运行）
      · 第 N(>1) 轮 reason = attempts[N-2].reason（上一轮快照时记录的重跑原因），
        trigger 同理——snapshot_attempt 把「当前轮为何被重跑」写进快照，
        它正是「下一轮为何开始」。
    - 每轮 memberName = 执行者显示名（§11.2 I 名字冻结：历史回放用当时名，
      由调用方传入 agent 目录显示名）
    """
    snaps = list(record.attempts or [])
    rounds = []
    for i, s in enumerate(snaps):
        reason = snaps[i - 1].get("reason") if i > 0 else "initial"
        trigger = (snaps[i - 1].get("trigger") or None) if i > 0 else None
        rounds.append({
            "attempt": s.get("attempt") or (i + 1),
            "reason": reason,
            "trigger": trigger,
            "status": s.get("status"),
            "output": (s.get("output") or "")[:4000],
            "artifacts": list(s.get("artifacts") or []),
            "trace": s.get("trace") or [],
            "errorCode": s.get("errorCode"),
            "errorDetail": s.get("errorDetail"),
            "chosenBranches": (_snapshot_dispatch_choices(s)[:1] or [None])[0],
            "redecidedBranches": _snapshot_dispatch_choices(s)[1:],
            "startedAt": s.get("started_at"),
            "finishedAt": s.get("finished_at"),
            "memberName": member_name,
        })
    # 当前轮（主行）：最后一轮，reason 来自最后一条快照（无快照 = 从未重跑）
    current_reason = snaps[-1].get("reason") if snaps else "initial"
    current_trigger = (snaps[-1].get("trigger") or None) if snaps else None
    raw_result = record.result or {}
    normalized = raw_result.get("error_normalized") or {}
    error_code = normalized.get("code") if isinstance(normalized, dict) else None
    output = raw_result.get("output") or ("" if error_code else raw_result.get("error")) or ""
    rounds.append({
        "attempt": record.attempt or 1,
        "reason": current_reason,
        "trigger": current_trigger,
        "status": record.status,
        "output": output[:4000],
        "artifacts": list(raw_result.get("artifacts") or []),
        "errorCode": error_code,
        "errorDetail": normalized.get("detail") if isinstance(normalized, dict) else None,
        "trace": record.trace or [],
        # 当前轮的分派结果：第一次判断与之后的重新判断都留着。
        "chosenBranches": (_dispatch_choices(raw_result)[:1] or [None])[0],
        "redecidedBranches": _dispatch_choices(raw_result)[1:],
        "startedAt": record.round_started_at.isoformat() if record.round_started_at else None,
        "finishedAt": None,
        "memberName": member_name,
    })
    return rounds


class NodeRuntimeRecord(models.Model):
    """单节点执行记录（run_ref + node_key 唯一；状态含 skipped 条件剪枝）。"""

    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        RUNNING = "running", "Running"
        WAITING_HUMAN = "waiting_human", "Waiting Human"
        SUCCESS = "success", "Success"
        FAILED = "failed", "Failed"
        # 尝试失败但重试额度未尽（11-24）：Airflow up_for_retry 同语义——
        # 引擎侧仍可重试的中间态；FAILED 从此只表终态失败（重试耗尽）
        RETRYING = "retrying", "Retrying"
        CANCELLED = "cancelled", "Cancelled"
        SKIPPED = "skipped", "Skipped"

    execution = models.ForeignKey(
        "orchestration.WorkItemExecution", on_delete=models.CASCADE, related_name="node_records")
    node_key = models.CharField(max_length=200)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.PENDING)
    attempt = models.PositiveIntegerField(default=1)
    # 失败重派专用预算（B1，2026-11-14）：attempt 是总运行序号（幂等键/线程
    # 保鲜用），重试上限只看 failure_retries——「提问→答复」重跑不占失败
    # 预算、无限次；人工答复到达视为新一轮，failure_retries 清零。
    failure_retries = models.PositiveIntegerField(default=0)
    # 最近一次人工答复（含附件解析文本）：失败重派随行携带，防「答复后偶发
    # 空回复→自动重派把用户答复丢了」。
    human_answer = models.TextField(blank=True, default="")
    last_event_id = models.CharField(max_length=250, default="")
    result = models.JSONField(default=dict, blank=True)
    # 工作过程留痕（11-24 定案：执行不黑盒）：agent turn 内工具调用/生成段
    # 的起止与耗时，只追加。worker 边执行边写（节流+上限+写失败不影响执行），
    # 完成后永久保留——用户完整知道做了什么、时间花在哪。
    # 条目：{"t": epoch_ms, "k": "tool"|"gen", "s": "start"|"end", "name": str, "ms": int}
    # 12-07 语义修正：trace 只存「当前轮」（重跑 reset），历史轮进 attempts。
    trace = models.JSONField(default=list, blank=True)
    # 每轮快照（12-07 执行看板消息流）：重跑前由 snapshot_attempt 追加。
    # 条目见 snapshot_attempt 文档。主行字段恒为「当前轮」，attempts 为历史轮。
    attempts = models.JSONField(default=list, blank=True)
    # 当前轮开始时刻（12-08 因果排序）：重跑时由 snapshot_attempt 重置为新轮
    # 开始；首轮由节点 start 落库。轮次在消息流里按它定位，而非靠 trace 首条
    # 推导（trace 缺失的失败重试轮没有可靠开始时刻，曾致轮次错位）。
    round_started_at = models.DateTimeField(null=True, blank=True)
    engine_token = models.CharField(max_length=250, blank=True, default="")
    # 这个步骤属于哪张执行绑定子卡（issue-workflow-status-design §8.2）：一张子卡管一条
    # 分支上的几个步骤，子卡的托管、等待、进度都按它名下的步骤算。由 child_issues
    # 在步骤开始时打上；不属于子卡的步骤为空。
    issue_link = models.ForeignKey(
        "orchestration.ExecutionIssueLink", on_delete=models.SET_NULL,
        null=True, blank=True, related_name="step_records")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["execution", "node_key"], name="uniq_node_record_per_execution"),
        ]

    def view(self) -> dict:
        normalized_error = (self.result or {}).get("error_normalized") or {}
        return {
            # 引擎协议兼容（11-24）：已部署的 DAG 传感器只认 failed——
            # RETRYING 对引擎映射回 failed，重试行为与旧版完全一致，
            # 无需重发布流程；用户面走时间线（RETRYING 显示为执行中）
            "status": "failed" if self.status == self.Status.RETRYING else self.status,
            "error": self.result.get("error"),
            "errorCode": normalized_error.get("code"),
            "errorDetail": normalized_error.get("detail"),
            "nodeKey": self.node_key,
            "trace": self.trace or [],
        }
