# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
"""驳回：把工作退回给上游某一步——可选范围、默认意图、理由送达与退回说明。"""
from django.test import Client, SimpleTestCase

from plane.db.models.project import ProjectMember
from plane.db.models.workspace import WorkspaceMember
from plane.orchestration.execution import on_engine_started, on_human_handoff, on_human_redo, on_human_resume
from plane.orchestration.models import BusinessApproval, NodeRuntimeRecord, WorkItemExecution
from plane.orchestration.redo_targets import redo_options, resolve_redo_target
from plane.orchestration.services import TeamDomainError
from plane.orchestration.tests.test_execution_events import ExecutionTestBase
from plane.orchestration.node_runtime import AttemptReason, rounds_json, snapshot_attempt
from plane.orchestration.views import _approval_json, _execution_timeline_events

AGENT = {"prompt": "draft", "expertId": "agent:t1:analyst"}


def _ai(key, order, name, **extra):
    return {"key": key, "type": "ai", "order": order, "name": name, **AGENT, **extra}


def _human(key, order, name, **extra):
    return {"key": key, "type": "human_approval", "order": order, "name": name, **extra}


def _chain(*nodes):
    return [{"source": left["key"], "target": right["key"]} for left, right in zip(nodes, nodes[1:])]


# 起草 → 自检 → 主管复核：问题可能出在更早的「起草」。
DRAFT, CHECK, CONFIRM = _ai("draft_0", 0, "起草"), _ai("check_1", 1, "自检"), _human("confirm_2", 2, "主管复核")
# 负责决定下一步的数字员工 → 金额复核 → 主管复核。
DECIDE = _ai("source_0", 0, "判断处理方向", dispatch={"mode": "single", "expertId": "agent:t1:analyst"})
AMOUNT = _ai("amount_1", 1, "金额复核")
# 人工接单 → 人工关务确认 → 人工主管复核。
ACCEPT, CUSTOMS = _human("accept_0", 0, "接单登记"), _human("customs_1", 1, "关务确认")


def _diamond(middle, tail):
    """DECIDE 分出两条路（AMOUNT / middle），汇合到 tail。"""
    return [*_chain(DECIDE, middle), {"source": DECIDE["key"], "target": AMOUNT["key"]},
            {"source": middle["key"], "target": tail["key"]},
            {"source": AMOUNT["key"], "target": tail["key"]}]


class RedoTargetRuleTests(SimpleTestCase):
    def test_options_run_from_nearest_to_farthest_and_count_what_will_be_redone(self):
        definition = {"nodes": [DRAFT, CHECK, CONFIRM], "edges": _chain(DRAFT, CHECK, CONFIRM)}
        options = redo_options(definition, CONFIRM["key"], started={"draft_0", "check_1", "confirm_2"})
        self.assertEqual([node["key"] for node in options], ["check_1", "draft_0"])
        self.assertEqual([node["distance"] for node in options], [1, 2])
        self.assertEqual([node["rerunCount"] for node in options], [2, 3])
        self.assertFalse(any(node["canRedispatch"] for node in options))

    def test_internal_routing_steps_of_old_snapshots_stay_out_of_the_list(self):
        route = {"key": "route_1", "type": "condition", "order": 1, "name": "选择处理方式"}
        definition = {"nodes": [DRAFT, route, CONFIRM], "edges": _chain(DRAFT, route, CONFIRM)}
        started = {"draft_0", "route_1", "confirm_2"}
        self.assertEqual([node["key"] for node in redo_options(definition, CONFIRM["key"], started=started)],
                         ["draft_0"])

    def test_steps_on_a_branch_that_never_ran_cannot_be_returned_to(self):
        # 判断后只走了一条路：没走到的步骤没有做过工作，不进可选范围，也不影响默认目标。
        other = _ai("other_1", 1, "其他处理")
        review = _human("review_2", 2, "主管复核")
        definition = {"nodes": [DECIDE, AMOUNT, other, review], "edges": _diamond(other, review)}
        ran = redo_options(definition, review["key"], started={"source_0", "amount_1", "review_2"})
        self.assertEqual([node["key"] for node in ran], ["amount_1", "source_0"])
        self.assertEqual(ran[1]["rerunCount"], 3, "没走到的分支不算重做")
        # 不带执行情况（规则层单独使用）时仍列出上游全部步骤，由近到远。
        everything = redo_options(definition, review["key"])
        self.assertEqual([node["distance"] for node in everything], [1, 1, 2])
        self.assertEqual(sorted(node["key"] for node in everything[:2]), ["amount_1", "other_1"])

    def test_a_target_outside_the_upstream_is_refused(self):
        definition = {"nodes": [DRAFT, CHECK, CONFIRM], "edges": _chain(DRAFT, CHECK, CONFIRM)}
        target, _options, reason = resolve_redo_target(
            definition=definition, node_key=CONFIRM["key"], action="redo_content", requested="confirm_2")
        self.assertIsNone(target)
        self.assertEqual(reason, "target_required")


class RedoReturnTests(ExecutionTestBase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.approver = cls.human
        WorkspaceMember.objects.create(workspace=cls.ws, member=cls.human, role=20)
        ProjectMember.objects.create(
            workspace=cls.ws, project=cls.project, member=cls.human, role=20, is_active=True)

    def _waiting_at(self, nodes, edges):
        """流程停在最后一个节点的确认单上；它前面的步骤都已完成。"""
        self.version.definition = {"nodes": nodes, "edges": edges}
        self.version.save(update_fields=["definition"])
        ex = WorkItemExecution.objects.create(issue=self.issue, binding=self.binding)
        on_engine_started(execution_id=ex.id, event_id="start", engine_run_ref="redo-return-run")
        for node in nodes[:-1]:
            NodeRuntimeRecord.objects.create(
                execution=ex, node_key=node["key"], status=NodeRuntimeRecord.Status.SUCCESS, attempt=1,
                result={"output": f"{node['key']} result"})
        last = nodes[-1]["key"]
        NodeRuntimeRecord.objects.create(execution=ex, node_key=last, status=NodeRuntimeRecord.Status.RUNNING, attempt=1)
        ex.business_status = "waiting_human"
        ex.save(update_fields=["business_status"])
        on_human_handoff(execution_id=ex.id, event_id=f"handoff:{last}", member=None, node_ref=last)
        return ex, BusinessApproval.objects.get(execution=ex, node_ref=last, result=BusinessApproval.Result.PENDING)

    def _answer(self, approval, **body):
        client = Client()
        client.force_login(self.approver)
        return client.post(
            f"/api/workspaces/{self.ws.slug}/agent-teams/approvals/{approval.id}/", body,
            content_type="application/json")

    def _finish_rerun(self, ex):
        from unittest.mock import Mock, patch
        from plane.orchestration.reruns import handle_rerun
        operation = ex.reruns.order_by("-created_at").first()
        with patch("plane.orchestration.worker.airflow_client_from_env", return_value=Mock()):
            handle_rerun(operation.id)
        operation.refresh_from_db()
        self.assertEqual(operation.status, "ready", operation.error)

    def _record(self, ex, key):
        return NodeRuntimeRecord.objects.get(execution=ex, node_key=key)

    def test_redo_content_skips_internal_routing_and_targets_the_business_step(self):
        route = {"key": "route_1", "type": "condition", "order": 1, "name": "选择处理方式"}
        ex, _approval = self._waiting_at([DRAFT, route, CONFIRM], _chain(DRAFT, route, CONFIRM))
        _, target = on_human_redo(execution_id=ex.id, node_ref=CONFIRM["key"], feedback="content wrong",
                                  event_id="reject-content", redo_action="redo_content")
        self.assertEqual(target["key"], DRAFT["key"])
        self.assertEqual(set(ex.reruns.get().affected_node_keys), {DRAFT["key"], route["key"], CONFIRM["key"]})

    def test_redispatch_without_a_target_replays_the_nearest_routing_step(self):
        route = {"key": "route_1", "type": "condition", "order": 1, "name": "选择处理方式"}
        ex, _approval = self._waiting_at([DRAFT, route, CONFIRM], _chain(DRAFT, route, CONFIRM))
        _, target = on_human_redo(execution_id=ex.id, node_ref=CONFIRM["key"], feedback="wrong route",
                                  event_id="reject-route", redo_action="redispatch")
        self.assertEqual(target["key"], route["key"])
        self.assertEqual(set(ex.reruns.get().affected_node_keys), {route["key"], CONFIRM["key"]})

    def test_redispatch_source_keeps_its_business_output(self):
        source = _ai("work_0", 0, "主管确认", dispatch={"mode": "single", "byHuman": False})
        confirm = _human("confirm_2", 2, "下一项")
        ex, _approval = self._waiting_at([source, confirm], _chain(source, confirm))
        _, target = on_human_redo(execution_id=ex.id, node_ref=confirm["key"], feedback="wrong route",
                                  event_id="reject-source-route", redo_action="redispatch")
        self.assertEqual(target["key"], source["key"])
        work = self._record(ex, source["key"])
        self.assertEqual(work.result["output"], "work_0 result")
        self.assertEqual(work.result["dispatch"]["status"], "pending")
        self.assertEqual(work.result["dispatch"]["attempt"], 2)
        self.assertEqual(ex.reruns.get().kind, "redispatch")

    def test_redispatch_tool_source_keeps_tool_output(self):
        tool = {"key": "fetch_0", "type": "tool", "order": 0, "name": "取汇率", "toolName": "rate.lookup",
                "dispatch": {"mode": "single", "expertId": "agent:t1:analyst"}}
        confirm = _human("confirm_2", 2, "下一项")
        ex, _approval = self._waiting_at([tool, confirm], _chain(tool, confirm))
        _, target = on_human_redo(execution_id=ex.id, node_ref=confirm["key"], feedback="wrong route",
                                  event_id="reject-tool-route", redo_action="redispatch")
        self.assertEqual(target["key"], tool["key"])
        self.assertEqual(self._record(ex, tool["key"]).result["output"], "fetch_0 result")

    def test_redo_content_without_a_business_upstream_fails_loudly(self):
        route = {"key": "route_1", "type": "condition", "order": 0, "name": "选择处理方式"}
        confirm = _human("confirm_2", 2, "下一项")
        ex, _approval = self._waiting_at([route, confirm], _chain(route, confirm))
        with self.assertRaises(TeamDomainError) as caught:
            on_human_redo(execution_id=ex.id, node_ref=confirm["key"], feedback="content",
                          event_id="reject-no-content", redo_action="redo_content")
        self.assertEqual(caught.exception.code, "redo_no_upstream")

    def test_work_can_be_returned_to_an_earlier_step(self):
        ex, approval = self._waiting_at([DRAFT, CHECK, CONFIRM], _chain(DRAFT, CHECK, CONFIRM))
        response = self._answer(
            approval, decision="rejected", reason="发票金额与合同不一致", targetNodeRef=DRAFT["key"])
        self.assertEqual(response.status_code, 200, response.content)
        operation = ex.reruns.get()
        self.assertEqual(operation.target_node_key, DRAFT["key"])
        self.assertEqual(operation.kind, "redo")
        draft, check = self._record(ex, DRAFT["key"]), self._record(ex, CHECK["key"])
        self.assertEqual(draft.status, NodeRuntimeRecord.Status.PENDING)
        self.assertIn("发票金额与合同不一致", draft.human_answer)
        self.assertEqual(check.status, NodeRuntimeRecord.Status.PENDING)
        self.assertEqual(check.human_answer, "", "中间步骤不带驳回意见，按新产出重跑")
        self.assertEqual(draft.result["handback"]["kind"], "return")
        self.assertEqual(draft.result["handback"]["by"], self.approver.display_name)
        self.assertEqual(draft.result["handback"]["fromName"], CONFIRM["name"])
        # 数字员工步骤的求助确认单不显示退回说明：它不是「被退回后重新打开」的确认。
        ask = BusinessApproval.objects.create(
            execution=ex, node_ref=DRAFT["key"], result=BusinessApproval.Result.PENDING)
        self.assertIsNone(_approval_json(ask)["returnNote"])

    def test_default_intent_returns_to_the_nearest_step_not_the_routing_step(self):
        ex, approval = self._waiting_at([DECIDE, AMOUNT, CONFIRM], _chain(DECIDE, AMOUNT, CONFIRM))
        response = self._answer(approval, decision="rejected", reason="金额核对错了")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(ex.reruns.get().target_node_key, AMOUNT["key"])
        self.assertEqual(ex.reruns.get().kind, "redo")
        self.assertIn("金额核对错了", self._record(ex, AMOUNT["key"]).human_answer)
        decide = self._record(ex, DECIDE["key"])
        self.assertEqual(decide.status, NodeRuntimeRecord.Status.SUCCESS, "工作没有越过紧挨着的同事")
        self.assertEqual(decide.human_answer, "")

    def test_preview_lists_every_upstream_step_from_the_nearest(self):
        other = _human("other_2", 2, "其他处理")
        confirm = _human("confirm_3", 3, "主管复核")
        _ex, approval = self._waiting_at([DECIDE, AMOUNT, other, confirm], _diamond(other, confirm))
        BusinessApproval.objects.create(
            execution=_ex, node_ref=other["key"], result=BusinessApproval.Result.APPROVED,
            answered_by=self.approver)
        response = self._answer(
            approval, decision="rejected", reason="金额错了", previewRedo=True, targetNodeRef=AMOUNT["key"])
        self.assertEqual(response.status_code, 200, response.content)
        body = response.json()
        self.assertEqual(body["target"]["key"], AMOUNT["key"])
        self.assertEqual([item["key"] for item in body["targets"]], [AMOUNT["key"], other["key"], DECIDE["key"]])
        by_key = {item["key"]: item for item in body["targets"]}
        self.assertEqual((by_key[AMOUNT["key"]]["distance"], by_key[AMOUNT["key"]]["rerunCount"],
                          by_key[AMOUNT["key"]]["canRedispatch"]), (1, 2, False))
        self.assertEqual((by_key[DECIDE["key"]]["distance"], by_key[DECIDE["key"]]["rerunCount"],
                          by_key[DECIDE["key"]]["canRedispatch"]), (2, 4, True))
        self.assertEqual(by_key[AMOUNT["key"]]["ownerName"], "analyst", "目录解析不到名字时退回定义名")
        self.assertEqual(by_key[other["key"]]["ownerName"], self.approver.display_name,
                         "未指定审批人的人工步骤显示实际处理的同事")
        self.assertEqual([step["key"] for step in body["affectedSteps"]], [AMOUNT["key"], confirm["key"]])
        self.assertEqual([step["key"] for step in body["preservedSteps"]],
                         [DECIDE["key"], other["key"]])

    def test_preview_only_counts_steps_that_have_started(self):
        review = _human("review_2", 2, "复核")
        unused = _human("unused_3", 3, "备选")
        edges = [*_chain(DRAFT, CHECK), *_chain(CHECK, review), {"source": DRAFT["key"], "target": unused["key"]}]
        _ex, approval = self._waiting_at([DRAFT, CHECK, unused, review], edges)
        response = self._answer(approval, decision="rejected", previewRedo=True)
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual([step["key"] for step in response.json()["affectedSteps"]],
                         [CHECK["key"], review["key"]])

    def _waiting_after_a_branch_was_not_taken(self):
        """判断处理方向后只走了金额复核，备用处理没走到；流程停在接单登记。"""
        spare = _ai("spare_2", 2, "备用处理")
        accept = _human("accept_3", 3, "接单登记")
        ex, approval = self._waiting_at([DECIDE, spare, AMOUNT, accept], _diamond(spare, accept))
        NodeRuntimeRecord.objects.filter(execution=ex, node_key=spare["key"]).update(
            status=NodeRuntimeRecord.Status.SKIPPED)
        return ex, approval

    def test_a_branch_that_never_ran_does_not_force_a_choice_when_redoing(self):
        ex, approval = self._waiting_after_a_branch_was_not_taken()
        response = self._answer(approval, decision="rejected", reason="金额核对错了")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(ex.reruns.get().target_node_key, AMOUNT["key"])

    def test_a_branch_that_never_ran_does_not_force_a_choice_when_redispatching(self):
        ex, approval = self._waiting_after_a_branch_was_not_taken()
        response = self._answer(approval, decision="rejected", reason="重新决定下一步", redoAction="redispatch")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(ex.reruns.get().target_node_key, DECIDE["key"])

    def test_when_two_steps_are_equally_near_the_person_chooses(self):
        other = _human("other_2", 2, "其他处理")
        confirm = _human("confirm_3", 3, "主管复核")
        ex, approval = self._waiting_at([DECIDE, AMOUNT, other, confirm], _diamond(other, confirm))
        response = self._answer(approval, decision="rejected", reason="金额错了")
        self.assertEqual(response.status_code, 409, response.content)
        body = response.json()
        self.assertEqual(body["code"], "redo_target_required")
        self.assertEqual([item["key"] for item in body["candidates"]], [AMOUNT["key"], other["key"]])
        self.assertEqual([item["key"] for item in body["targets"]], [AMOUNT["key"], other["key"], DECIDE["key"]])
        approval.refresh_from_db()
        self.assertEqual(approval.result, BusinessApproval.Result.PENDING)
        self.assertFalse(ex.reruns.exists())

    def test_asking_to_redispatch_with_nobody_deciding_upstream_never_cancels_the_run(self):
        """上游没有负责决定下一步的步骤时要求重派：定不下目标，返回流程步骤无效；执行和确认单都不动。"""
        ex, approval = self._waiting_at([DRAFT, CHECK, CONFIRM], _chain(DRAFT, CHECK, CONFIRM))
        preview = self._answer(approval, decision="rejected", previewRedo=True, redoAction="redispatch")
        self.assertEqual(preview.status_code, 409, preview.content)
        self.assertEqual(preview.json()["code"], "workflow_node_invalid")
        response = self._answer(approval, decision="rejected", reason="重新决定下一步", redoAction="redispatch")
        self.assertEqual(response.status_code, 409, response.content)
        self.assertEqual([item["key"] for item in response.json()["targets"]], [CHECK["key"], DRAFT["key"]])
        approval.refresh_from_db()
        self.assertEqual(approval.result, BusinessApproval.Result.PENDING)
        self.assertEqual(ex.business_status, "waiting_human")
        self.assertFalse(ex.reruns.exists())

    def test_redispatch_to_a_step_that_does_not_decide_the_next_step_is_refused(self):
        ex, approval = self._waiting_at([DECIDE, AMOUNT, CONFIRM], _chain(DECIDE, AMOUNT, CONFIRM))
        response = self._answer(
            approval, decision="rejected", reason="重新决定下一步", redoAction="redispatch",
            targetNodeRef=AMOUNT["key"])
        self.assertEqual(response.status_code, 409, response.content)
        body = response.json()
        self.assertEqual(body["code"], "workflow_node_invalid")
        self.assertEqual([item["key"] for item in body["targets"]], [AMOUNT["key"], DECIDE["key"]])
        self.assertTrue(body["targets"][1]["canRedispatch"])
        approval.refresh_from_db()
        self.assertEqual(approval.result, BusinessApproval.Result.PENDING)
        self.assertFalse(ex.reruns.exists())

    def test_human_source_is_asked_to_decide_the_next_step_again_and_told_why(self):
        source = _human("work_0", 0, "主管确认", dispatch={"mode": "single", "byHuman": True})
        supplement, submit = _human("a_1", 1, "补齐资料"), _human("b_2", 2, "提交复核")
        edges = [{"source": source["key"], "target": supplement["key"], "label": "补齐资料"},
                 {"source": source["key"], "target": submit["key"], "label": "提交复核"},
                 *_chain(supplement, CONFIRM), *_chain(submit, CONFIRM)]
        ex, approval = self._waiting_at([source, supplement, submit, CONFIRM], edges)
        # 两条分支起初都未执行，并已因未选中而跳过；驳回重跑会为 skipped 节点留下历史轮，
        # 但这条历史不代表新分支以前执行过。
        NodeRuntimeRecord.objects.filter(execution=ex, node_key__in=[supplement["key"], submit["key"]]).update(
            status=NodeRuntimeRecord.Status.SKIPPED, result={})
        response = self._answer(approval, decision="rejected", reason="应该走补齐资料", redoAction="redispatch")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(ex.reruns.get().target_node_key, source["key"])
        record = self._record(ex, source["key"])
        self.assertEqual(record.result["output"], "work_0 result", "重派保留工作结果")
        self.assertEqual(record.human_answer, "", "人工同事从确认单上看退回说明，不走指令")
        self.assertEqual(record.result["handback"]["action"], "redispatch")
        # 选下一步的确认单重新打开，带着退回说明；选完之后说明不再留着。
        self._finish_rerun(ex)
        from plane.orchestration.worker import handle_agent_invoke
        handle_agent_invoke(execution_id=ex.id, node_key=source["key"], attempt=1, dispatch_only=True)
        reopened = BusinessApproval.objects.get(
            execution=ex, node_ref=source["key"], kind=BusinessApproval.Kind.BRANCH_SELECTION,
            result=BusinessApproval.Result.PENDING)
        note = _approval_json(reopened)["returnNote"]
        self.assertEqual((note["kind"], note["action"], note["by"], note["reason"]),
                         ("return", "redispatch", self.approver.display_name, "应该走补齐资料"))
        from plane.orchestration.routing_fallback import answer_branch_selection
        answer_branch_selection(approval=reopened, selected=["补齐资料"])
        self.assertNotIn("handback", self._record(ex, source["key"]).result)
        # 换路后，新分支第一次出现的确认单不重复上一次的驳回说明。
        on_human_handoff(execution_id=ex.id, event_id="handoff:supplement:first",
                         member=None, node_ref=supplement["key"])
        first_branch_approval = BusinessApproval.objects.get(
            execution=ex, node_ref=supplement["key"], result=BusinessApproval.Result.PENDING)
        self.assertIsNone(_approval_json(first_branch_approval)["returnNote"])

    def test_the_stream_says_what_was_decided_returned_and_confirmed(self):
        """过程流里每个成员自己那一步只说一次：决定下一步、确认、驳回去向都在本人这条话里。"""
        review = _human("review_2", 2, "主管复核")
        ex, approval = self._waiting_at([DECIDE, AMOUNT, CONFIRM], _chain(DECIDE, AMOUNT, CONFIRM))
        NodeRuntimeRecord.objects.filter(execution=ex, node_key=DECIDE["key"]).update(result={
            "output": "需要复核", "dispatch": {"status": "success", "chosenBranches": ["无需复核"], "attempts": [
                {"attempt": 1, "status": "success", "chosenBranches": ["需要复核金额"]},
                {"attempt": 2, "status": "success", "chosenBranches": ["无需复核"]}]}})
        BusinessApproval.objects.create(
            execution=ex, node_ref=AMOUNT["key"], result=BusinessApproval.Result.APPROVED,
            reason="金额无误", answered_by=self.approver)
        self._answer(approval, decision="rejected", reason="金额核对错了", targetNodeRef=AMOUNT["key"])
        self._finish_rerun(ex)
        from plane.db.models import IssueComment
        self.assertFalse(IssueComment.objects.filter(issue=ex.issue, actor__is_bot=True).exists(), "不再另发回执")
        events = {f"{e['kind']}:{e['nodeKey']}": e for e in _execution_timeline_events(ex, {})}
        # 判断结果跟着每一轮走：历史轮与当前轮都说得出自己选了哪条分支。
        decide_rounds = events[f"node:{DECIDE['key']}"]["rounds"]
        self.assertEqual((decide_rounds[-1]["chosenBranches"], decide_rounds[-1]["redecidedBranches"]),
                         (["需要复核金额"], [["无需复核"]]), "第一次判断与被要求重新判断后的选择都留着")
        record = self._record(ex, DECIDE["key"])
        snapshot_attempt(record, reason=AttemptReason.REDO_REJECT, trigger="x")  # 重置准备新一轮：本轮的选择随快照留下
        self.assertEqual([(r["chosenBranches"], r["redecidedBranches"]) for r in rounds_json(record)],
                         [(["需要复核金额"], [["无需复核"]]), (None, [])])
        decided = events[f"approval:{CONFIRM['key']}"]
        self.assertEqual((decided["status"], decided["nodeName"], decided["output"]), ("rejected", "主管复核", "金额核对错了"))
        self.assertEqual(decided["returnTarget"], {"key": AMOUNT["key"], "name": AMOUNT["name"], "action": "redo"})
        # 之后别的确认单选了下一步、留了方向说明，不会串到之前已驳回的单上。
        later = BusinessApproval.objects.create(
            execution=ex, node_ref=CONFIRM["key"], result=BusinessApproval.Result.APPROVED,
            selected_branches=["直接归档"], branch_supplements=[{"branch": "直接归档", "reason": "补充一句", "attachmentIds": []}],
            answered_by=self.approver)
        events = {f"{e['kind']}:{e['nodeKey']}:{e['status']}": e for e in _execution_timeline_events(ex, {})}
        rejected_events = [e for k, e in events.items() if k.startswith(f"approval:{CONFIRM['key']}:rejected")]
        self.assertTrue(rejected_events)
        for e in rejected_events:
            self.assertIsNone(e["chosenBranches"]); self.assertEqual(e["branchSupplements"], [])
        self.assertEqual(events[f"approval:{CONFIRM['key']}:approved"]["chosenBranches"], ["直接归档"])
        self.assertEqual(later.branch_supplements[0]["reason"], "补充一句")
        confirmed = events[f"approval:{AMOUNT['key']}:approved"]
        self.assertEqual((confirmed["status"], confirmed["nodeName"], confirmed["output"]), ("approved", "金额复核", "金额无误"))

    def test_returned_and_intermediate_confirmations_say_why_they_reopen(self):
        review = _human("review_2", 2, "主管复核")
        ex, approval = self._waiting_at([ACCEPT, CUSTOMS, review], _chain(ACCEPT, CUSTOMS, review))
        response = self._answer(
            approval, decision="rejected", reason="接单信息登记有误", targetNodeRef=ACCEPT["key"])
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(ex.reruns.get().target_node_key, ACCEPT["key"])
        accept, customs = self._record(ex, ACCEPT["key"]), self._record(ex, CUSTOMS["key"])
        self.assertIsNone((accept.result or {}).get("output"), "被退回步骤的旧产出作废")
        self.assertEqual((accept.result["handback"]["kind"], accept.result["handback"]["fromName"]),
                         ("return", review["name"]))
        self.assertEqual(customs.result["handback"]["kind"], "upstream")
        self.assertEqual(customs.result["handback"]["targetName"], ACCEPT["name"])
        self._finish_rerun(ex)
        on_human_handoff(execution_id=ex.id, event_id="handoff:accept:again", member=None, node_ref=ACCEPT["key"])
        reopened = BusinessApproval.objects.get(
            execution=ex, node_ref=ACCEPT["key"], result=BusinessApproval.Result.PENDING)
        note = _approval_json(reopened)["returnNote"]
        self.assertEqual((note["kind"], note["action"], note["reason"]), ("return", "redo", "接单信息登记有误"))
        on_human_resume(execution_id=ex.id, event_id="accept:approved", node_ref=ACCEPT["key"])
        self.assertNotIn("handback", self._record(ex, ACCEPT["key"]).result)
        on_human_handoff(execution_id=ex.id, event_id="handoff:customs:again", member=None, node_ref=CUSTOMS["key"])
        reopened_customs = BusinessApproval.objects.get(
            execution=ex, node_ref=CUSTOMS["key"], result=BusinessApproval.Result.PENDING)
        note = _approval_json(reopened_customs)["returnNote"]
        self.assertEqual((note["kind"], note["targetName"]), ("upstream", ACCEPT["name"]))
