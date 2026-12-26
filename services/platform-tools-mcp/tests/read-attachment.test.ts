import test from "node:test";
import assert from "node:assert/strict";

import { readAttachment } from "../tools/read-attachment.ts";

test("read_attachment schema requires file_id only", () => {
  assert.deepEqual(readAttachment.inputSchema.required, ["file_id"]);
  assert.deepEqual(Object.keys(readAttachment.inputSchema.properties), ["file_id", "offset"]);
  assert.equal("ticket" in readAttachment.inputSchema.properties, false);
});

test("read_attachment posts JSON without ticket or query parameters", async () => {
  const originalFetch = globalThis.fetch;
  let request: { url: URL; init?: RequestInit } | undefined;
  globalThis.fetch = async (input, init) => {
    request = { url: new URL(String(input)), init };
    return new Response(
      JSON.stringify({
        file_id: "file-1",
        filename: "说明.txt",
        mime: "text/plain",
        size: 6,
        total_chars: 3,
        offset: 50,
        text: "后半段",
        truncated: false,
        next_offset: null,
      }),
      { status: 200, headers: { "Content-Type": "application/json" } }
    );
  };

  try {
    const result = await readAttachment.run({ file_id: " file-1 ", offset: 50 });
    assert.ok(request);
    assert.equal(request.url.pathname, "/api/internal/platform-tools/attachments/read/");
    assert.equal(request.url.search, "");
    const init = request.init;
    assert.ok(init);
    assert.equal(init.method, "POST");
    assert.deepEqual(JSON.parse(String(init.body)), { file_id: "file-1", offset: 50 });
    assert.equal((init.headers as Record<string, string>)["Content-Type"], "application/json");
    assert.equal("ticket" in JSON.parse(String(init.body)), false);
    const content = (result as { content: Array<{ text: string }> }).content;
    assert.match(content[0].text, /续读，自第 50 字符/);
    assert.match(content[0].text, /后半段/);
    assert.match(content[0].text, /文本已完整/);
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test("read_attachment exposes unavailable and internal-auth errors without ticket wording", async () => {
  const originalFetch = globalThis.fetch;
  try {
    globalThis.fetch = async () => new Response("{}", { status: 404 });
    await assert.rejects(readAttachment.run({ file_id: "missing" }), /文件编号不存在或文件不可用/);

    globalThis.fetch = async () => new Response("{}", { status: 401 });
    await assert.rejects(readAttachment.run({ file_id: "missing" }), (error: Error) => {
      assert.match(error.message, /工具服务内部认证失败/);
      assert.doesNotMatch(error.message, /票据/);
      return true;
    });
  } finally {
    globalThis.fetch = originalFetch;
  }
});
