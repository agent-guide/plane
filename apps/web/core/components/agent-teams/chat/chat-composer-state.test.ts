import { describe, expect, it } from "vitest";
import { chatComposerCanSend } from "./chat-composer-state";

const base = { sending: false, disabled: false } as const;

describe("chatComposerCanSend", () => {
  it("blocks text and Enter-equivalent submits while an attachment uploads", () => {
    expect(chatComposerCanSend({ ...base, draft: "hello", attachments: [{ status: "uploading" }] })).toBe(false);
  });

  it("preserves the attachment-only sending rule during upload", () => {
    expect(chatComposerCanSend({ ...base, draft: "", attachments: [{ status: "uploading" }] })).toBe(false);
  });

  it("allows text and completed attachments after upload settles", () => {
    expect(chatComposerCanSend({ ...base, draft: "hello", attachments: [{ status: "done" }] })).toBe(true);
    expect(chatComposerCanSend({ ...base, draft: "", attachments: [{ status: "done" }] })).toBe(true);
  });

  it("does not silently discard failed attachments", () => {
    expect(chatComposerCanSend({ ...base, draft: "hello", attachments: [{ status: "error" }] })).toBe(false);
  });

  it("blocks empty, sending, and disabled states", () => {
    expect(chatComposerCanSend({ ...base, draft: " ", attachments: [] })).toBe(false);
    expect(chatComposerCanSend({ ...base, sending: true, draft: "hello", attachments: [] })).toBe(false);
    expect(chatComposerCanSend({ ...base, disabled: true, draft: "hello", attachments: [] })).toBe(false);
  });
});
