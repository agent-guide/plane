/**
 * Copyright © 2026 agent-guide contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 *
 * 哪些步骤在"和别的步骤同时运行"（状态专项设计 §8.2，2026-12-20 定案）。
 *
 * 一个步骤后面同时接出几条线，这几条线指向的步骤就是并行步骤：
 * - 普通多条出边：全部同时执行；
 * - 出边分派、可走多条：被选中的分支同时执行；
 * - 出边分派、只走一条：同一时间只有一个分支在跑，不算并行。
 */
type ParallelEdge = { source: string; target: string; data?: { dispatch?: { mode?: string } | null } | null };

export function parallelStepIds(edges: ParallelEdge[]): Set<string> {
  const outgoing = new Map<string, ParallelEdge[]>();
  for (const edge of edges) {
    const list = outgoing.get(edge.source);
    if (list) list.push(edge);
    else outgoing.set(edge.source, [edge]);
  }
  const ids = new Set<string>();
  for (const list of outgoing.values()) {
    if (list.length < 2) continue;
    const dispatch = list[0]?.data?.dispatch;
    if (dispatch && dispatch.mode !== "multiple") continue;
    for (const edge of list) ids.add(edge.target);
  }
  return ids;
}

/** Which node types may create their own child card. Internal steps never do. */
export function canCreateChildItem(nodeType: string | undefined): boolean {
  return nodeType === "agent" || nodeType === "human_confirm";
}
