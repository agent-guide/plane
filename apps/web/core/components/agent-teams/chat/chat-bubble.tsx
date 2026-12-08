/**
 * Copyright © 2026 agent-guide contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 *
 * 共享消息气泡原语（12-07 收口）：会话侧与执行消息流共用的**同一套气泡规范**
 * ——user（sage 底 + 朝右角）/ agent（layer-2 底 + 边框 + 朝左角）。形态与
 * 既有会话 message-bubble 逐字一致（rounded-2xl + 说话人侧圆角收尾 + 差异化
 * 底色），杜绝执行流再手搓第二套气泡样式。对齐（self-end/self-start）与
 * 最大宽由调用方按上下文施加，本组件只承担「气泡外壳」这一件事。
 */
export function ChatBubble({
  side,
  className,
  children,
}: {
  side: "user" | "agent";
  className?: string;
  children: React.ReactNode;
}) {
  const shell =
    side === "user"
      ? "min-w-0 rounded-2xl rounded-br-md bg-accent-subtle px-4 py-3 text-body-sm-regular leading-[1.65] break-words text-primary"
      : "min-w-0 rounded-2xl rounded-bl-md border border-subtle bg-layer-2 px-5 py-3.5 leading-[1.7] break-words";
  return <div className={`${shell}${className ? ` ${className}` : ""}`}>{children}</div>;
}
