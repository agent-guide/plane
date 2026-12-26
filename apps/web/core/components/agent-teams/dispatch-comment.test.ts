import { describe, expect, it } from "vitest";

import { dispatchResultCopy, parseDispatchResultComment } from "./dispatch-comment";

describe("structured dispatch result comments", () => {
  it("parses the backend fact without depending on a stored language", () => {
    const result = parseDispatchResultComment({
      comment_json: {
        type: "dispatch_result",
        attrs: { outcome: "handoff", failureCode: "branch_unmatched" },
      },
    });
    expect(result).toEqual({ outcome: "handoff", failureCode: "branch_unmatched" });
    expect(dispatchResultCopy(result!)).toEqual({
      titleKey: "agent_teams_dispatch_handoff_title",
      reasonKey: "agent_teams_dispatch_reason_branch_unmatched",
      actionKey: "agent_teams_dispatch_handoff_action",
      tone: "accent",
    });
  });

  it("uses terminal copy and generic reason for an unknown failure code", () => {
    const copy = dispatchResultCopy({ outcome: "terminal", failureCode: "unknown" });
    expect(copy.titleKey).toBe("agent_teams_dispatch_terminal_title");
    expect(copy.reasonKey).toBe("agent_teams_dispatch_reason_generic");
    expect(copy.actionKey).toBe("agent_teams_dispatch_terminal_action");
    expect(copy.tone).toBe("danger");
  });

  it("rejects legacy and malformed comments so their existing renderer stays intact", () => {
    expect(parseDispatchResultComment({ comment_json: {} })).toBeNull();
    expect(
      parseDispatchResultComment({
        comment_json: { type: "dispatch_result", attrs: { outcome: "other" } },
      })
    ).toBeNull();
    expect(parseDispatchResultComment(null)).toBeNull();
  });
});
