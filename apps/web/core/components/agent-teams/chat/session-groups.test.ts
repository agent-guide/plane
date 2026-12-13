// Copyright © 2026 agent-guide contributors
// SPDX-License-Identifier: AGPL-3.0-only
/** 三竖栏列表规则层单测（§7.2）：按员工聚合与排序、副行文案、发起对话落点。
 * 规则层单测约定（node 环境 vitest），与 merge-history.test.ts 同款。 */
import { describe, expect, it } from "vitest";
import {
  conversationPreview,
  conversationTitle,
  findConversationForMember,
  groupConversationsByAgent,
} from "./session-groups";
import type { AgentConversation } from "@/services/agent-teams/agent-chat.service";

type Overrides = Partial<AgentConversation> & { id: string; agentMemberId?: string };

const MEMBER: AgentConversation["member"] = { kind: "agent", role: "录入员", displayName: "通关助手", enabled: true };

function conversation(overrides: Overrides): AgentConversation {
  return {
    teamId: "team-1",
    teamName: "一队",
    agentMemberId: "m-1",
    agentDefinitionId: "agent:def:1",
    agentName: "通关助手",
    agentRole: "录入员",
    title: "通关助手",
    createdAt: "2026-01-01T00:00:00+00:00",
    summaryCompacted: false,
    lastMessageAt: null,
    lastMessagePreview: "",
    lastMessageError: null,
    unread: false,
    member: MEMBER,
    ...overrides,
  };
}

describe("groupConversationsByAgent", () => {
  it("按 agent 定义归并：同一员工跨团队的名册实例并为一行", () => {
    const groups = groupConversationsByAgent([
      conversation({ id: "c1", agentMemberId: "m-1", teamId: "team-1" }),
      conversation({ id: "c2", agentMemberId: "m-2", teamId: "team-2" }),
      conversation({ id: "c3", agentMemberId: "m-3", agentDefinitionId: "agent:def:2" }),
    ]);
    expect(groups.map((g) => g.agentDefinitionId)).toEqual(["agent:def:1", "agent:def:2"]);
    expect(groups[0].conversations.map((c) => c.id)).toEqual(["c1", "c2"]);
  });

  it("组按最近活跃降序，组内会话同样最近在前", () => {
    const groups = groupConversationsByAgent([
      conversation({ id: "a-old", lastMessageAt: "2026-01-01T00:00:00+00:00" }),
      conversation({ id: "a-new", lastMessageAt: "2026-03-01T00:00:00+00:00" }),
      conversation({ id: "b-mid", agentDefinitionId: "agent:def:2", lastMessageAt: "2026-02-01T00:00:00+00:00" }),
    ]);
    expect(groups.map((g) => g.agentDefinitionId)).toEqual(["agent:def:1", "agent:def:2"]);
    expect(groups[0].conversations.map((c) => c.id)).toEqual(["a-new", "a-old"]);
  });

  it("刚新建的空会话按创建时间排最前（不因 lastMessageAt 为空沉底）", () => {
    const groups = groupConversationsByAgent([
      conversation({ id: "busy", agentDefinitionId: "agent:def:busy", lastMessageAt: "2026-05-01T00:00:00+00:00" }),
      conversation({ id: "fresh", agentDefinitionId: "agent:def:fresh", createdAt: "2026-06-01T00:00:00+00:00" }),
    ]);
    expect(groups[0].agentDefinitionId).toBe("agent:def:fresh");
  });

  it("未读数 = 有未读消息的会话数；展示名取名册 displayName", () => {
    const groups = groupConversationsByAgent([
      conversation({ id: "c1", unread: true }),
      conversation({ id: "c2", unread: true }),
      conversation({ id: "c3" }),
    ]);
    expect(groups[0].unread).toBe(2);
    expect(groups[0].name).toBe("通关助手");
  });

  it("空列表 → 空通讯录", () => {
    expect(groupConversationsByAgent([])).toEqual([]);
  });
});

describe("conversationPreview", () => {
  const options = {
    errorText: (code: string) => `错误:${code}`,
    emptyTitleText: "新会话",
    emptyPreviewText: "发第一条消息",
  };

  it("失败轮次 → 与气泡同源的错误文案，不拿正文预览或团队名顶替", () => {
    const failed = conversation({
      id: "c",
      lastMessagePreview: "",
      lastMessageError: { code: "timeout", detail: "x" },
    });
    expect(conversationPreview(failed, options)).toBe("错误:timeout");
  });

  it("有正文 → 预览；新会话 → 占位文案", () => {
    const withText = conversation({ id: "c", lastMessagePreview: "以 480 为准" });
    expect(conversationPreview(withText, options)).toBe("以 480 为准");
    expect(conversationPreview(conversation({ id: "c" }), options)).toBe("发第一条消息");
  });

  it("conversationTitle：无标题显示「新会话」，有标题显示标题（首条消息，不是员工名）", () => {
    const empty = conversation({ id: "new", title: "" });
    const titled = conversation({ id: "c", title: "帮我汇总毛重", lastMessageAt: "2026-02-01T00:00:00+00:00" });
    expect(conversationTitle(empty, options)).toBe("新会话");
    expect(conversationTitle(titled, options)).toBe("帮我汇总毛重");
  });
});

describe("findConversationForMember", () => {
  const list = [
    conversation({ id: "same-old", lastMessageAt: "2026-01-01T00:00:00+00:00" }),
    conversation({ id: "same-new", lastMessageAt: "2026-02-01T00:00:00+00:00" }),
    conversation({
      id: "other-team",
      teamId: "team-2",
      agentMemberId: "m-2",
      lastMessageAt: "2026-03-01T00:00:00+00:00",
    }),
  ];

  it("命中（团队, 名册成员）→ 返回其中最近的一个", () => {
    const hit = findConversationForMember(list, { teamId: "team-1", memberId: "m-1" });
    expect(hit?.id).toBe("same-new");
  });

  it("同员工在其他团队的会话不算命中（发起对话是团队内的动作）", () => {
    const hit = findConversationForMember(list, { teamId: "team-1", memberId: "m-2" });
    expect(hit).toBeUndefined();
  });

  it("没有任何会话 → undefined（调用方新建）", () => {
    expect(findConversationForMember([], { teamId: "team-1", memberId: "m-1" })).toBeUndefined();
  });
});
