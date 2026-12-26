import { describe, expect, it } from "vitest";
import { ACTIVE_RUNTIME_POLL_MS, BINDING_GRACE_MS, runtimeRefreshInterval } from "./runtime-polling";

const NOW = new Date("2026-12-26T12:00:30.000Z").getTime();
const CREATED = "2026-12-26T12:00:00.000Z";
const runtime = (businessStatus: string) => ({ businessStatus });

describe("runtimeRefreshInterval", () => {
  it("polls a new card through the bounded null binding window", () => {
    expect(runtimeRefreshInterval(null, CREATED, NOW - BINDING_GRACE_MS + 1000)).toBe(ACTIVE_RUNTIME_POLL_MS);
  });

  it("stops null polling for old, missing, invalid, or future-dated cards", () => {
    expect(runtimeRefreshInterval(null, CREATED, NOW)).toBe(0);
    expect(runtimeRefreshInterval(undefined, null, NOW)).toBe(0);
    expect(runtimeRefreshInterval(null, "invalid", NOW)).toBe(0);
    expect(runtimeRefreshInterval(null, CREATED, NOW - BINDING_GRACE_MS - 1000)).toBe(0);
  });

  it("keeps polling active, waiting, and pending-start runtimes", () => {
    for (const status of ["queued", "running", "waiting_human", "blocked"]) {
      expect(runtimeRefreshInterval(runtime(status), CREATED, NOW)).toBe(ACTIVE_RUNTIME_POLL_MS);
    }
  });

  it("stops for every terminal runtime even within the binding window", () => {
    for (const status of ["completed", "cancelled", "failed"]) {
      expect(runtimeRefreshInterval(runtime(status), CREATED, NOW - 1000)).toBe(0);
    }
  });

  it("covers the production sequence: null then a pending human approval keeps polling", () => {
    expect(runtimeRefreshInterval(null, CREATED, NOW - 1000)).toBe(ACTIVE_RUNTIME_POLL_MS);
    expect(runtimeRefreshInterval(runtime("waiting_human"), CREATED, NOW)).toBe(ACTIVE_RUNTIME_POLL_MS);
  });
});
