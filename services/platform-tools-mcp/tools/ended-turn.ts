/**
 * 「执行已结束」的统一识别与停止指令（并行执行设计 §6.5）。
 *
 * 用户取消（或驳回终止）后，正在跑的这一轮会被平台中止；中止到达前，它可能
 * 已经带着仍然有效的票据发出了调用。平台侧接口对已取消/失败/完成的执行一律
 * 回 409 execution_already_terminal——工具必须把它翻译成明确的停止指令，而
 * 不是「失败」：说「失败」模型会重试或换办法（12-28 生产实证：取消后两次求助、
 * 一次补料查询成功）。
 */
export const EXECUTION_ENDED_MESSAGE =
  "本次执行已被取消或已结束，这次调用没有生效。请立即结束本轮回复：" +
  "不要再调用任何工具，不要重试，也不要输出最终结果。";

/** 409 + execution_already_terminal 即执行已结束（会读掉响应体）；其余响应返回 false。 */
export async function executionEnded(res: Response): Promise<boolean> {
  if (res.status !== 409) return false;
  const body = (await res.json().catch(() => null)) as { code?: unknown } | null;
  return body?.code === "execution_already_terminal";
}
