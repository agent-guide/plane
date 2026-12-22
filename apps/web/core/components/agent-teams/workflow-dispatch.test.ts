/**
 * Copyright © 2026 agent-guide contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 */
import { describe, expect, it } from "vitest";
import { dispatchForSave, findMissingFallbackPerson } from "./workflow-dispatch";
import type { WorkflowDispatch } from "@/services/agent-teams/workflow.service";

const step = (id: string, type?: string, name = id) => ({ id, type, data: { name } });
const line = (source: string, dispatch?: WorkflowDispatch) => ({ source, data: { dispatch } });
const routed: WorkflowDispatch = { mode: "single" };

describe("findMissingFallbackPerson", () => {
  it("finds a digital-employee step that routes without anyone to choose when the system cannot decide", () => {
    const draft = step("draft", "agent", "Draft");
    expect(findMissingFallbackPerson([draft], [line("draft", routed)])).toBe(draft);
  });

  it("finds a tool step the same way", () => {
    const lookup = step("lookup", "tool");
    expect(findMissingFallbackPerson([lookup], [line("lookup", { mode: "multiple" })])).toBe(lookup);
  });

  it("accepts a step once a person is chosen", () => {
    const draft = step("draft", "agent");
    expect(findMissingFallbackPerson([draft], [line("draft", { ...routed, approverUserIds: ["u1"] })])).toBeUndefined();
  });

  it("lets a human-confirmation step fall back to its approver", () => {
    const confirm = step("confirm", "human_confirm");
    expect(findMissingFallbackPerson([confirm], [line("confirm", routed)])).toBeUndefined();
  });

  it("ignores steps that run every connection", () => {
    expect(findMissingFallbackPerson([step("draft", "agent")], [line("draft")])).toBeUndefined();
    expect(findMissingFallbackPerson([step("draft", "agent")], [])).toBeUndefined();
  });

  it("reports the first offending step when several are missing a person", () => {
    const first = step("first", "agent");
    const second = step("second", "agent");
    expect(findMissingFallbackPerson([first, second], [line("second", routed), line("first", routed)])).toBe(first);
  });
});

describe("dispatchForSave", () => {
  it("lets the approver choose only on a human-confirmation step", () => {
    const chosen: WorkflowDispatch = { mode: "single", byHuman: true, prompt: "why" };
    expect(dispatchForSave(chosen, "human_confirm")).toBe(chosen);
    expect(dispatchForSave(chosen, "agent")).toEqual({ mode: "single", prompt: "why" });
    expect(dispatchForSave(chosen, "tool")).toEqual({ mode: "single", prompt: "why" });
    expect(dispatchForSave(chosen, undefined)).toEqual({ mode: "single", prompt: "why" });
  });

  it("keeps system-judged settings and an unset value untouched", () => {
    const judged: WorkflowDispatch = { mode: "multiple", approverUserIds: ["u1"] };
    expect(dispatchForSave(judged, "agent")).toBe(judged);
    expect(dispatchForSave(undefined, "agent")).toBeUndefined();
  });

  it("does not mutate the value it is given", () => {
    const chosen: WorkflowDispatch = { mode: "single", byHuman: true };
    dispatchForSave(chosen, "agent");
    expect(chosen.byHuman).toBe(true);
  });
});
