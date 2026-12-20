import { describe, expect, it } from "vitest";
import { canCreateChildItem, parallelStepIds } from "./workflow-parallel";

const edge = (source: string, target: string, mode?: "single" | "multiple") => ({
  source,
  target,
  data: mode ? { dispatch: { mode } } : undefined,
});

describe("parallelStepIds", () => {
  it("steps behind several plain outgoing edges run in parallel", () => {
    const ids = parallelStepIds([edge("intake", "freight"), edge("intake", "customs"), edge("customs", "summary"), edge("freight", "summary")]);
    expect([...ids].sort()).toEqual(["customs", "freight"]);
  });

  it("a single chain has no parallel steps", () => {
    expect([...parallelStepIds([edge("a", "b"), edge("b", "c")])]).toEqual([]);
  });

  it("dispatch that may take several branches counts as parallel", () => {
    expect([...parallelStepIds([edge("route", "a", "multiple"), edge("route", "b", "multiple")])].sort()).toEqual(["a", "b"]);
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
