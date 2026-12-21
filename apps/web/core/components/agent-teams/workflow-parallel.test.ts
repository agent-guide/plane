import { describe, expect, it } from "vitest";
import {
  branchCards,
  canCreateChildItem,
  enableBranchCards,
  parallelStepIds,
  unownedStatusSteps,
} from "./workflow-parallel";

const edge = (source: string, target: string, mode?: "single" | "multiple") => ({
  source,
  target,
  data: mode ? { dispatch: { mode } } : undefined,
});

describe("parallelStepIds", () => {
  it("steps behind several plain outgoing edges run in parallel", () => {
    const ids = parallelStepIds([
      edge("intake", "freight"),
      edge("intake", "customs"),
      edge("customs", "summary"),
      edge("freight", "summary"),
    ]);
    expect([...ids].toSorted()).toEqual(["customs", "freight"]);
  });

  it("a single chain has no parallel steps", () => {
    expect([...parallelStepIds([edge("a", "b"), edge("b", "c")])]).toEqual([]);
  });

  it("dispatch that may take several branches counts as parallel", () => {
    expect([...parallelStepIds([edge("route", "a", "multiple"), edge("route", "b", "multiple")])].toSorted()).toEqual([
      "a",
      "b",
    ]);
  });

  it("dispatch that takes only one branch is not parallel", () => {
    expect([...parallelStepIds([edge("route", "a", "single"), edge("route", "b", "single")])]).toEqual([]);
  });

  it("merging lines do not make the joining step parallel", () => {
    const ids = parallelStepIds([edge("a", "join"), edge("b", "join")]);
    expect([...ids]).toEqual([]);
  });
});

describe("canCreateChildItem", () => {
  it("only agent and human steps can create a child card", () => {
    expect(canCreateChildItem("agent")).toBe(true);
    expect(canCreateChildItem("human_confirm")).toBe(true);
    expect(canCreateChildItem("tool")).toBe(false);
    expect(canCreateChildItem(undefined)).toBe(false);
  });
});

type DraftNode = { id: string; type?: string; data?: Record<string, unknown> };
const node = (id: string, data: Record<string, unknown> = {}, type = "agent"): DraftNode => ({ id, type, data });
const link = (source: string, target: string) => ({ source, target });

/** entry ─┬ provide → confirm ┬ summary ; a second branch "other" joins the same summary. */
function branchGraph() {
  return {
    nodes: [
      node("entry"),
      node("provide", { childIssue: true }, "human_confirm"),
      node("confirm", {}, "human_confirm"),
      node("other", { childIssue: true }),
      node("summary"),
    ],
    edges: [
      link("entry", "provide"),
      link("entry", "other"),
      link("provide", "confirm"),
      link("confirm", "summary"),
      link("other", "summary"),
    ],
  };
}

describe("branchCards (one child work item per branch)", () => {
  it("a switch marks where a card starts and covers the rest of its branch", () => {
    const { nodes, edges } = branchGraph();
    const cards = branchCards(nodes, edges);
    expect([...cards.starts].toSorted()).toEqual(["other", "provide"]);
    expect(cards.owner.get("confirm")).toBe("provide");
    expect(cards.owner.has("summary")).toBe(false); // the join belongs to the main work item
    expect(cards.owner.has("entry")).toBe(false);
  });

  it("a switch in the middle of a branch starts a second card", () => {
    const { nodes, edges } = branchGraph();
    nodes[2].data = { childIssue: true };
    expect([...branchCards(nodes, edges).starts].toSorted()).toEqual(["confirm", "other", "provide"]);
  });

  it("a switch on a serial step is ignored", () => {
    const { nodes, edges } = branchGraph();
    nodes[4].data = { childIssue: true };
    expect(branchCards(nodes, edges).starts.has("summary")).toBe(false);
  });

  it("steps before the first switch in a branch belong to no card", () => {
    const { nodes, edges } = branchGraph();
    nodes[1].data = {};
    nodes[2].data = {};
    const cards = branchCards(nodes, edges);
    expect(cards.regions.has("provide")).toBe(true);
    expect(cards.owner.has("provide")).toBe(false);
    expect(cards.owner.has("confirm")).toBe(false);
  });

  it("matches the backend: the same rule decides which branch steps lack a card", () => {
    // 任务单流程: statuses on every step of two branches, switches only on the two first steps.
    const g = branchGraph();
    g.nodes[2].data = { issueStateId: "s1" };
    g.nodes[3].data = { issueStateId: "s2", childIssue: true };
    expect(unownedStatusSteps(g.nodes, g.edges)).toEqual([]);
    // The production failure: statuses on the two later steps, no switches at all.
    g.nodes[1].data = {};
    g.nodes[3].data = { issueStateId: "s2" };
    // The first step sets no status of its own, so it is not flagged (same as the backend).
    expect(
      unownedStatusSteps(g.nodes, g.edges)
        .map((n) => n.id)
        .toSorted()
    ).toEqual(["confirm", "other"]);
  });

  it("the one-click fix switches on the first step of each branch", () => {
    const g = branchGraph();
    g.nodes[1].data = {};
    g.nodes[2].data = { issueStateId: "s1" };
    g.nodes[3].data = { issueStateId: "s2" };
    const fixed = enableBranchCards(g.nodes, g.edges, unownedStatusSteps(g.nodes, g.edges));
    expect(
      fixed
        .filter((n) => n.data?.childIssue === true)
        .map((n) => n.id)
        .toSorted()
    ).toEqual(["other", "provide"]);
    expect(unownedStatusSteps(fixed, g.edges)).toEqual([]);
  });
});
