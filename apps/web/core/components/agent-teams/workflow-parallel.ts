/**
 * Copyright © 2026 agent-guide contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 *
 * 并行分支与子工作项的划分（状态专项设计 §8.2，2026-12-21 定案）。
 *
 * 一个步骤后面同时接出几条线，这几条线就是并行分支：
 * - 普通多条出边：全部同时执行；
 * - 出边分派、可走多条：被选中的分支同时执行；
 * - 出边分派、只走一条：同一时间只有一个分支在跑，不算并行。
 *
 * 子工作项只在并行分支上提供，一条分支一张：
 * - 分支的起点默认开"为此步骤创建子工作项"；
 * - 这张子工作项管这条分支往下的步骤，直到下一个开了开关的步骤或分支汇合；
 * - 同一条分支中间再开一次，从那个步骤起另一张；
 * - 汇合之后的步骤归主工作项；串行步骤没有子工作项。
 *
 * 与后端 child_scopes 同一套规则，改一处要同时改另一处。
 */
/** A canvas step in the shape the saved draft uses. */
export type BranchNode = { id: string; type?: string; data?: Record<string, unknown> | null };
/** A canvas connection in the shape the saved draft uses. */
export type BranchEdge = { source: string; target: string; data?: { dispatch?: { mode?: string } | null } | null };

function setsWorkItemStatus(node: BranchNode): boolean {
  return ["issueStateId", "waitingIssueStateId", "failureIssueStateId"].some((field) =>
    Boolean(String(node.data?.[field] ?? "").trim())
  );
}

export function forkSourceIds(edges: BranchEdge[]): Set<string> {
  const outgoing = new Map<string, BranchEdge[]>();
  for (const edge of edges) {
    const list = outgoing.get(edge.source);
    if (list) list.push(edge);
    else outgoing.set(edge.source, [edge]);
  }
  const ids = new Set<string>();
  for (const [source, list] of outgoing) {
    if (list.length < 2) continue;
    if (list.some((edge) => edge.data?.dispatch && edge.data.dispatch.mode !== "multiple")) continue;
    ids.add(source);
  }
  return ids;
}

/** Steps that start a parallel branch (the first step of each branch). */
export function parallelStepIds(edges: BranchEdge[]): Set<string> {
  const forks = forkSourceIds(edges);
  const ids = new Set<string>();
  for (const edge of edges) if (forks.has(edge.source)) ids.add(edge.target);
  return ids;
}

/** Which node types may start a child work item. Internal steps never do. */
export function canCreateChildItem(nodeType: string | undefined): boolean {
  return nodeType === "agent" || nodeType === "human_confirm";
}

export interface BranchCards {
  /** Steps that run inside a parallel branch (the join itself does not). */
  regions: Set<string>;
  /** Steps that already start a child work item. */
  starts: Set<string>;
  /** Step → the start of the child work item it belongs to. */
  owner: Map<string, string>;
}

function rank(nodes: BranchNode[], edges: BranchEdge[]): Map<string, number> {
  /** Position in execution order (earlier steps first). Falls back to list order on a cycle. */
  const successors = new Map<string, string[]>();
  const indegree = new Map<string, number>();
  for (const node of nodes) {
    successors.set(node.id, []);
    indegree.set(node.id, 0);
  }
  for (const edge of edges) {
    if (!indegree.has(edge.target) || edge.target === edge.source) continue;
    successors.get(edge.source)?.push(edge.target);
    indegree.set(edge.target, (indegree.get(edge.target) ?? 0) + 1);
  }
  const order = new Map<string, number>();
  const ready = nodes.filter((node) => indegree.get(node.id) === 0).map((node) => node.id);
  while (ready.length) {
    const id = ready.shift() as string;
    if (order.has(id)) continue;
    order.set(id, order.size);
    for (const next of successors.get(id) ?? []) {
      indegree.set(next, (indegree.get(next) ?? 1) - 1);
      if (indegree.get(next) === 0) ready.push(next);
    }
  }
  nodes.forEach((node, index) => {
    if (!order.has(node.id)) order.set(node.id, nodes.length + index);
  });
  return order;
}

function reachable(start: string, successors: Map<string, string[]>): Set<string> {
  const seen = new Set<string>();
  const queue = [start];
  while (queue.length) {
    const current = queue.pop() as string;
    for (const target of successors.get(current) ?? []) {
      if (!seen.has(target)) {
        seen.add(target);
        queue.push(target);
      }
    }
  }
  return seen;
}

export function branchCards(nodes: BranchNode[], edges: BranchEdge[]): BranchCards {
  const byId = new Map(nodes.map((node) => [node.id, node]));
  const successors = new Map<string, string[]>();
  for (const node of nodes) successors.set(node.id, []);
  for (const edge of edges) {
    const list = successors.get(edge.source);
    if (list && !list.includes(edge.target)) list.push(edge.target);
  }
  const order = rank(nodes, edges);

  // Each parallel region and its join: the first step every branch of the split can reach.
  const regions: Array<{ steps: Set<string>; join: string | null }> = [];
  for (const source of forkSourceIds(edges)) {
    const heads = successors.get(source) ?? [];
    const reach = heads.map((head) => reachable(head, successors));
    const common = reach[0] ? [...reach[0]].filter((id) => reach.every((set) => set.has(id))) : [];
    const join = common.length ? common.reduce((a, b) => ((order.get(a) ?? 0) < (order.get(b) ?? 0) ? a : b)) : null;
    const steps = new Set<string>();
    const queue = heads.filter((head) => head !== join);
    queue.forEach((head) => steps.add(head));
    while (queue.length) {
      const current = queue.pop() as string;
      for (const target of successors.get(current) ?? []) {
        if (target !== join && !steps.has(target)) {
          steps.add(target);
          queue.push(target);
        }
      }
    }
    regions.push({ steps, join });
  }
  const inRegion = new Set(regions.flatMap((region) => [...region.steps]));
  const innermost = (id: string) =>
    regions
      .filter((region) => region.steps.has(id))
      .reduce(
        (smallest, region) => (!smallest || region.steps.size < smallest.steps.size ? region : smallest),
        undefined as { steps: Set<string>; join: string | null } | undefined
      );

  const starts = nodes
    .filter((node) => node.data?.childIssue === true && canCreateChildItem(node.type) && inRegion.has(node.id))
    .toSorted((a, b) => (order.get(a.id) ?? 0) - (order.get(b.id) ?? 0))
    .map((node) => node.id);
  const owner = new Map<string, string>();
  for (const start of starts) {
    owner.set(start, start);
    const join = innermost(start)?.join ?? null;
    const seen = new Set<string>([start]);
    const queue = [start];
    while (queue.length) {
      const current = queue.shift() as string;
      for (const target of successors.get(current) ?? []) {
        if (target === join || seen.has(target)) continue;
        seen.add(target);
        if (byId.get(target)?.data?.childIssue === true && inRegion.has(target)) {
          // Another card starts here. It only covers its own small branch, so the work
          // after that branch's join belongs to this card again.
          const innerJoin = innermost(target)?.join;
          if (innerJoin && innerJoin !== join && !seen.has(innerJoin)) {
            seen.add(innerJoin);
            queue.push(innerJoin);
          }
          continue;
        }
        if (!owner.has(target)) owner.set(target, start);
        queue.push(target);
      }
    }
  }
  return { regions: inRegion, starts: new Set(starts), owner };
}

/** Steps inside a parallel branch that set the work item status but belong to no child work item. */
export function unownedStatusSteps(nodes: BranchNode[], edges: BranchEdge[]): BranchNode[] {
  const cards = branchCards(nodes, edges);
  return nodes.filter((node) => cards.regions.has(node.id) && !cards.owner.has(node.id) && setsWorkItemStatus(node));
}

/** Turn on the child work item of the branch each unowned step sits on: its first step, or the step itself. */
export function enableBranchCards(nodes: BranchNode[], edges: BranchEdge[], unowned: BranchNode[]): BranchNode[] {
  const heads = parallelStepIds(edges);
  const incoming = new Map<string, BranchEdge>();
  for (const edge of edges) if (!incoming.has(edge.target)) incoming.set(edge.target, edge);
  const tickable = new Map(nodes.map((node) => [node.id, canCreateChildItem(node.type)]));
  // Walk back from the step to the first step of its branch. A branch that starts with an
  // internal step (which cannot have a card) starts its card at the step that needs one.
  const branchStart = (id: string): string => {
    let current = id;
    for (let guard = 0; guard < nodes.length && !heads.has(current); guard += 1) {
      const previous = incoming.get(current)?.source;
      if (!previous || previous === current) break;
      current = previous;
    }
    return tickable.get(current) ? current : id;
  };
  const toStart = new Set(unowned.map((node) => branchStart(node.id)));
  return nodes.map((node) => (toStart.has(node.id) ? { ...node, data: { ...node.data, childIssue: true } } : node));
}
