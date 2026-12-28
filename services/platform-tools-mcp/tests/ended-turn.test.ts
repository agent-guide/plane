/**
 * 「执行已结束」的识别与停止指令（并行执行设计 §6.5）。
 *
 * 取消后迟到的工具调用，平台回 409 execution_already_terminal；工具必须把它
 * 翻译成明确的停止指令（12-28 生产实证：取消后两次求助抛成「求助登记失败（500）」，
 * 模型据此又重试了一次）。
 */
import test from "node:test";
import assert from "node:assert/strict";

import { EXECUTION_ENDED_MESSAGE, executionEnded } from "../tools/ended-turn.ts";
import { ask } from "../tools/ask.ts";
import { supplements } from "../tools/supplements.ts";
import { uploadFile } from "../tools/upload-file.ts";

const endedResponse = () =>
  new Response(JSON.stringify({ code: "execution_already_terminal", error: "Execution already terminal" }), {
    status: 409,
  });

function withFetch(response, fn) {
  const original = globalThis.fetch;
  globalThis.fetch = async () => (typeof response === "function" ? response() : response);
  return fn().finally(() => {
    globalThis.fetch = original;
  });
}

test("executionEnded: 409 + execution_already_terminal → true；其余 → false", async () => {
  assert.equal(await executionEnded(endedResponse()), true);
  assert.equal(await executionEnded(new Response("{}", { status: 409 })), false); // 409 但不是这个码
  assert.equal(await executionEnded(new Response("{}", { status: 500 })), false);
  assert.equal(await executionEnded(new Response("not json", { status: 409 })), false); // 非 JSON 不抛
});

test("request_human_input：执行已结束 → 给出停止指令，不是「求助登记失败」", async () => {
  await withFetch(endedResponse, async () => {
    await assert.rejects(ask.run({ ticket: "t", question: "q" }), (error: Error) => {
      assert.equal(error.message, EXECUTION_ENDED_MESSAGE);
      assert.match(error.message, /已被取消或已结束/);
      assert.doesNotMatch(error.message, /失败/);
      return true;
    });
  });
});

test("read_supplements：执行已结束 → 停止指令，不是「补料查询失败」", async () => {
  await withFetch(endedResponse, async () => {
    await assert.rejects(supplements.run({ ticket: "t" }), (error: Error) => {
      assert.equal(error.message, EXECUTION_ENDED_MESSAGE);
      assert.doesNotMatch(error.message, /失败/);
      return true;
    });
  });
});

test("upload_file：执行已结束 → 停止指令，不再引导「把内容写成文本」", async () => {
  await withFetch(endedResponse, async () => {
    await assert.rejects(
      uploadFile.run({ ticket: "t", filename: "a.csv", content_base64: "YSxiCg==" }),
      (error: Error) => {
        assert.equal(error.message, EXECUTION_ENDED_MESSAGE);
        assert.doesNotMatch(error.message, /文本形式/);
        return true;
      }
    );
  });
});

test("普通错误不受影响：500 仍按原样报失败", async () => {
  await withFetch(new Response("{}", { status: 500 }), async () => {
    await assert.rejects(ask.run({ ticket: "t", question: "q" }), /求助登记失败（500）/);
  });
});
