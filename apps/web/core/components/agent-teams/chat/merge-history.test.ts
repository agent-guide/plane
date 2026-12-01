/**
 * Copyright © 2026 agent-guide contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 *
 * mergeHistory 对账规则单测——2026-12-01「历史覆盖竞态」的回归保护。
 * 四类 case：空表 / 全已知 / 身份替换 / 旧快照晚到（主 bug 场景）。
 */
import { describe, expect, it } from "vitest";

import { mergeHistory } from "./merge-history";
import type { ChatMessage } from "./types";

const msg = (over: Partial<ChatMessage> & { id: string }): ChatMessage => ({
  role: "user",
  kind: "text",
  content: { text: over.id },
  attachments: [],
  streamingOffset: 0,
  createdAt: "2026-12-01T10:00:00Z",
  ...over,
});

describe("mergeHistory", () => {
  it("本地为空 → 直接采用服务端列表", () => {
    const server = [msg({ id: "s1" }), msg({ id: "s2", role: "agent" })];
    expect(mergeHistory([], server)).toEqual(server);
  });

  it("服务端全已知 → 零改动（引用相等，不触发重渲染语义）", () => {
    const local = [msg({ id: "s1" }), msg({ id: "s2" })];
    expect(mergeHistory(local, [msg({ id: "s1" }), msg({ id: "s2" })])).toBe(local);
  });

  it("身份替换：同 clientMessageId 的服务端条目原位换掉乐观条目（拿到真实 id）", () => {
    const local = [
      msg({ id: "s0", createdAt: "2026-12-01T09:00:00Z" }),
      msg({ id: "local_u1", clientMessageId: "c1", createdAt: "2026-12-01T10:05:00Z" }), // 客户端时钟
    ];
    const server = [
      msg({ id: "s0", createdAt: "2026-12-01T09:00:00Z" }),
      msg({ id: "real_u1", clientMessageId: "c1", createdAt: "2026-12-01T02:05:00Z" }), // 服务端时钟（偏移 8h）
    ];
    const merged = mergeHistory(local, server);
    expect(merged.map((m) => m.id)).toEqual(["s0", "real_u1"]);
    // 本地条目被「替换增强」而非移除——长度不减
    expect(merged).toHaveLength(2);
  });

  it("主 bug 场景：旧快照晚到，不得抹掉本地乐观消息与定稿回复", () => {
    const local = [
      msg({ id: "s1", createdAt: "2026-12-01T09:00:00Z" }),
      msg({ id: "local_u1", clientMessageId: "c1", createdAt: "2026-12-01T10:05:00Z" }),
      msg({ id: "real_a1", role: "agent", createdAt: "2026-12-01T10:06:00Z" }),
    ];
    // 服务端快照在发送前生成：只有 s1
    const staleServer = [msg({ id: "s1", createdAt: "2026-12-01T09:00:00Z" })];
    const merged = mergeHistory(local, staleServer);
    expect(merged.map((m) => m.id)).toEqual(["s1", "local_u1", "real_a1"]);
  });

  it("未知且更旧 → 前插并保持时间升序", () => {
    const local = [msg({ id: "s2", createdAt: "2026-12-01T10:00:00Z" })];
    const server = [
      msg({ id: "s1", createdAt: "2026-12-01T09:00:00Z" }),
      msg({ id: "s0", createdAt: "2026-12-01T08:00:00Z" }),
      msg({ id: "s2", createdAt: "2026-12-01T10:00:00Z" }), // 已知
    ];
    expect(mergeHistory(local, server).map((m) => m.id)).toEqual(["s0", "s1", "s2"]);
  });

  it("未知且更新（done 帧丢失、历史补全）→ 尾部追加", () => {
    const local = [msg({ id: "s1", createdAt: "2026-12-01T09:00:00Z" })];
    const server = [
      msg({ id: "s1", createdAt: "2026-12-01T09:00:00Z" }),
      msg({ id: "a_new", role: "agent", createdAt: "2026-12-01T09:30:00Z" }),
    ];
    expect(mergeHistory(local, server).map((m) => m.id)).toEqual(["s1", "a_new"]);
  });

  it("时钟偏移不误伤：乐观条目存在时，未知服务端条目不因比较被丢弃", () => {
    // 本地最早是乐观条目（客户端时钟 10:05），服务端未知条目 09:00（真实更早）
    const local = [msg({ id: "local_u1", clientMessageId: "c1", createdAt: "2026-12-01T10:05:00Z" })];
    const server = [msg({ id: "s_older", createdAt: "2026-12-01T09:00:00Z" })];
    const merged = mergeHistory(local, server);
    // 乐观条目在场时 earliestLocal = -Infinity → 走追加而非前插（保守：不删不丢）
    expect(merged.map((m) => m.id)).toEqual(["local_u1", "s_older"]);
  });
});
