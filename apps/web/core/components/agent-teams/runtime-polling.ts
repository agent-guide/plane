/** 工作项运行时轮询的纯规则；独立文件供 Node 单测直接验证。 */
const TERMINAL = new Set(["completed", "cancelled", "failed"]);
export const ACTIVE_RUNTIME_POLL_MS = 2000;
export const BINDING_GRACE_MS = 30 * 1000;

export function runtimeRefreshInterval(
  latest: { businessStatus: string } | null | undefined,
  createdAt?: string | null,
  now = Date.now()
): number {
  if (latest) return TERMINAL.has(latest.businessStatus) ? 0 : ACTIVE_RUNTIME_POLL_MS;
  if (!createdAt) return 0;
  const created = new Date(createdAt).getTime();
  const elapsed = now - created;
  // 新卡绑定/自动启动晚于首次详情请求：只在建卡后的有界窗口轮询 null，普通旧卡不轮询。
  return Number.isFinite(created) && elapsed >= 0 && elapsed < BINDING_GRACE_MS ? ACTIVE_RUNTIME_POLL_MS : 0;
}
