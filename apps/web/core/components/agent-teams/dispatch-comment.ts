/** 结构化分派结果评论：后端存事实，前端按当前语言渲染。 */
export type DispatchResult = {
  outcome: "handoff" | "terminal";
  failureCode: string;
};

export type DispatchResultCopy = {
  titleKey: string;
  reasonKey: string;
  actionKey: string;
  tone: "accent" | "danger";
};

export function parseDispatchResultComment(
  comment?: {
    comment_json?: { type?: string; attrs?: Record<string, unknown> } | null;
  } | null
): DispatchResult | null {
  const payload = comment?.comment_json;
  if (payload?.type !== "dispatch_result") return null;
  const outcome = payload.attrs?.outcome;
  if (outcome !== "handoff" && outcome !== "terminal") return null;
  const failureCode = payload.attrs?.failureCode;
  return {
    outcome,
    failureCode: typeof failureCode === "string" && failureCode ? failureCode : "unknown",
  };
}

export function dispatchResultCopy(result: DispatchResult): DispatchResultCopy {
  const reasonByCode: Record<string, string> = {
    branch_unmatched: "agent_teams_dispatch_reason_branch_unmatched",
    branch_selection_required: "agent_teams_dispatch_reason_branch_unmatched",
    empty_reply: "agent_teams_dispatch_reason_empty_reply",
    timeout: "agent_teams_dispatch_reason_timeout",
  };
  return {
    titleKey:
      result.outcome === "handoff" ? "agent_teams_dispatch_handoff_title" : "agent_teams_dispatch_terminal_title",
    reasonKey: reasonByCode[result.failureCode] ?? "agent_teams_dispatch_reason_generic",
    actionKey:
      result.outcome === "handoff" ? "agent_teams_dispatch_handoff_action" : "agent_teams_dispatch_terminal_action",
    tone: result.outcome === "handoff" ? "accent" : "danger",
  };
}
