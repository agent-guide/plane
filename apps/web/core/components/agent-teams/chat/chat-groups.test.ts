// Copyright © 2026 agent-guide contributors
// SPDX-License-Identifier: AGPL-3.0-only
/** 三竖栏选中态机测试（§7.2）：按数字员工聚合 + 深链/团队/维持三态推导。
 * 规则层单测约定（node 环境 vitest），与 agent-turn-trace.test.ts 同款。 */
import { describe, expect, it } from "vitest";
import { deriveAgentSelection, groupSessionsByAgent, type AgentChatGroup } from "./types";
import type { ChatSession } from "./types";

function session(overrides: Partial<ChatSession> & { id: string; agentMemberId: string }): ChatSession {
  return {
    id: overrides.id,
    title: overrides.title ?? "会话",
    expertId: overrides.expertId ?? `agent:def:${overrides.agentMemberId}`,
    expertName: overrides.expertName ?? "数字员工",
    agentMemberId: overrides.agentMemberId,
    teamId: overrides.teamId ?? "team-1",
    teamName: overrides.teamName ?? "团队",
    unread: overrides.unread ?? false,
    summaryCompacted: false,
    lastMessagePreview: overrides.lastMessagePreview ?? "",
    lastMessageError: overrides.lastMessageError ?? null,
    lastMessageAt: overrides.lastMessageAt ?? null,
    member: overrides.member,
  };
}

const memberA = { kind: "agent", role: "执行者", displayName: "通关助手", enabled: true };
const memberB = { kind: "agent", role: "执行者", displayName: "执行员工", enabled: true };

describe("groupSessionsByAgent", () => {
  it("按 expertId 聚合（同一定义跨团队/多名册实例归并为一个员工）", () => {
    const groups = groupSessionsByAgent([
      session({ id: "s1", agentMemberId: "m1", teamId: "t1", member: memberA }),
      session({ id: "s2", agentMemberId: "m1b", teamId: "t2", member: memberA, expertId: `agent:def:m1` }),
      session({ id: "s3", agentMemberId: "m2", teamId: "t1", member: memberB }),
    ]);
    expect(groups).toHaveLength(2);
    expect(groups[0].sessions).toHaveLength(2);
    expect(groups[0].name).toBe("通关助手");
  });

  it("agentMemberId 取最近活跃实例（新会话落最近用的团队）", () => {
    const groups = groupSessionsByAgent([
      session({ id: "s1", agentMemberId: "m-old", teamId: "t1", member: memberA, lastMessageAt: "2026-01-01" }),
      session({ id: "s2", agentMemberId: "m-new", teamId: "t2", member: memberA, lastMessageAt: "2026-02-01" }),
    ]);
    expect(groups[0].agentMemberId).toBe("m-new");
  });

  it("未读数聚合到组；组按最近消息降序", () => {
    const groups = groupSessionsByAgent([
      session({ id: "s-old", agentMemberId: "m-old", member: memberA, lastMessageAt: "2026-01-01" }),
      session({ id: "s-new", agentMemberId: "m-new", member: memberB, lastMessageAt: "2026-02-01", unread: true }),
    ]);
    expect(groups[0].agentMemberId).toBe("m-new");
    expect(groups[0].unread).toBe(1);
  });
});

describe("deriveAgentSelection", () => {
  const groups: AgentChatGroup[] = groupSessionsByAgent([
    session({ id: "s-a1", agentMemberId: "m-a", teamId: "t1", member: memberA }),
    session({ id: "s-a2", agentMemberId: "m-a", teamId: "t2", member: memberA }),
    session({ id: "s-b1", agentMemberId: "m-b", teamId: "t1", member: memberB }),
  ]);

  it("深链 member 命中组：选其首个会话", () => {
    const r = deriveAgentSelection(groups, { member: "m-b" }, "");
    expect(r.agentMemberId).toBe("m-b");
    expect(r.sessionId).toBe("s-b1");
  });

  it("深链 member + team 命中组内指定团队会话", () => {
    const r = deriveAgentSelection(groups, { member: "m-a", team: "t2" }, "");
    expect(r.sessionId).toBe("s-a2");
  });

  it("深链 member 无组且带 team → 建会话意图", () => {
    const r = deriveAgentSelection([], { member: "m-x", team: "t1", name: "新员工" }, "");
    expect(r.sessionToCreate).toEqual({ teamId: "t1", agentMemberId: "m-x", title: "新员工" });
  });

  it("深链 team → 选中该团队有会话的 agent 组", () => {
    const r = deriveAgentSelection(groups, { team: "t2" }, "");
    expect(r.agentMemberId).toBe("m-a");
    expect(r.sessionId).toBe("s-a2");
  });

  it("无深链：维持仍存在的选中", () => {
    const r = deriveAgentSelection(groups, {}, "s-b1");
    expect(r.agentMemberId).toBe("m-b");
    expect(r.sessionId).toBe("s-b1");
  });

  it("无深链且选中已失效 → 不选中", () => {
    const r = deriveAgentSelection(groups, {}, "s-gone");
    expect(r.agentMemberId).toBeNull();
    expect(r.sessionId).toBe("");
  });
});
