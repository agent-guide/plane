/**
 * Copyright © 2026 agent-guide contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 *
 * 流程进度导航（12-07 执行看板消息流 · 阶段 3，方案 §五）：
 * 侧边栏轻量导航——步骤 / 状态 / 耗时 / 轮次，不承载过程细节（过程在消息流）。
 * 点击步骤 → 主内容区消息流滚动定位到对应节点（锚点 exec-node-{nodeKey}）。
 * 未绑定团队不渲染（主内容区回退既有活动区）。
 */
import { observer } from "mobx-react";
// i18n
import { useTranslation } from "@plane/i18n";
// icons
import { Check, Minus, X } from "lucide-react";
// components
import { durationText } from "@/components/agent-teams/agent-turn-stream";
import { useWorkItemRuntime } from "@/components/agent-teams/use-work-item-runtime";

type Props = {
  workspaceSlug: string;
  projectId: string;
  issueId: string;
  createdAt?: string | null;
  disabled?: boolean;
};

/** 步骤状态图标：细线轻量款——✓/✗/− 裸图标（无圆盘底色，不抢步骤名），
    当前步呼吸点，未来步空心圈。颜色只用平台语义 token。 */
function StepIcon({
  status,
  isCurrent,
  isCancelledExecution,
}: {
  status: string;
  isCurrent: boolean;
  isCancelledExecution: boolean;
}) {
  if (status === "success")
    return <Check className="size-4 flex-shrink-0 text-success-primary" strokeWidth={2.5} aria-hidden />;
  if (status === "failed")
    return <X className="size-4 flex-shrink-0 text-danger-primary" strokeWidth={2.5} aria-hidden />;
  if (status === "skipped")
    return <Minus className="size-4 flex-shrink-0 text-placeholder" strokeWidth={2.5} aria-hidden />;
  if (status === "cancelled") {
    // 语义区分：失败执行中的未完成步骤=中止（−）；取消执行=已取消（✗）
    return isCancelledExecution ? (
      <Minus className="size-4 flex-shrink-0 text-placeholder" strokeWidth={2.5} aria-hidden />
    ) : (
      <X className="size-4 flex-shrink-0 text-placeholder" strokeWidth={2.5} aria-hidden />
    );
  }
  if (isCurrent) {
    return (
      <span className="relative grid size-4 flex-shrink-0 place-items-center" aria-hidden>
        <span className="absolute inline-flex size-4 animate-ping rounded-full bg-accent-primary opacity-30" />
        <span className="relative inline-flex size-2 rounded-full bg-accent-primary" />
      </span>
    );
  }
  return (
    <span className="grid size-4 flex-shrink-0 place-items-center" aria-hidden>
      <span className="border-placeholder size-2 rounded-full border-[1.5px]" />
    </span>
  );
}

export const ExecutionProgressNav = observer(function ExecutionProgressNav(props: Props) {
  const { workspaceSlug, projectId, issueId, createdAt, disabled = false } = props;
  const { t } = useTranslation();
  const { summary, steps, currentStepKeys, pendingStart, isActive, nowTick } = useWorkItemRuntime(
    workspaceSlug,
    projectId,
    issueId,
    createdAt
  );
  const currentStepKeySet = new Set(currentStepKeys);

  // 未绑定（无执行也无绑定信号）：不渲染——主内容区已回退既有活动区
  if (!summary && !pendingStart) return null;

  const stepDuration = (firstAt: string, lastAt: string, key: string): string | null => {
    const start = new Date(firstAt).getTime();
    if (Number.isNaN(start)) return null;
    const end = currentStepKeySet.has(key) && isActive ? nowTick : new Date(lastAt).getTime();
    if (Number.isNaN(end) || end <= start) return null;
    return durationText((end - start) / 1000);
  };

  return (
    <div className="flex w-full flex-col gap-2" data-issue-id={issueId}>
      <h5 className="text-body-xs-medium text-secondary">{t("agent_teams_nav_title")}</h5>
      <div className="flex flex-col">
        {pendingStart ? (
          <div className="py-1 text-body-xs-regular text-placeholder">{t("agent_teams_nav_queued")}</div>
        ) : (
          <>
            {steps.map((step) => {
              const isCurrent = currentStepKeySet.has(step.key);
              const duration = stepDuration(step.firstAt, step.lastAt, step.key);
              const statusKey = `agent_teams_status_${step.status}`;
              const statusText = t(statusKey);
              const status =
                statusText !== statusKey
                  ? statusText
                  : step.status === "pending"
                    ? t("agent_teams_nav_queued")
                    : step.status;
              return (
                <button
                  key={step.key}
                  type="button"
                  disabled={disabled}
                  onClick={() =>
                    document
                      .getElementById(`exec-node-${step.key}`)
                      ?.scrollIntoView({ block: "nearest", behavior: "smooth" })
                  }
                  className="-mx-1.5 flex items-center gap-2.5 rounded-md px-2 py-1 text-left transition-colors hover:bg-layer-transparent-hover disabled:cursor-default"
                >
                  <StepIcon
                    status={step.status}
                    isCurrent={isCurrent}
                    isCancelledExecution={summary?.businessStatus === "failed"}
                  />
                  <span className="min-w-0 flex-1 truncate text-body-xs-regular">
                    <span className={isCurrent ? "text-primary" : "text-secondary"}>{step.name}</span>
                    <span className="text-placeholder"> · </span>
                    <span
                      className={
                        isCurrent
                          ? "text-accent-primary"
                          : step.status === "failed"
                            ? "text-danger-primary"
                            : "text-tertiary"
                      }
                    >
                      {status}
                    </span>
                  </span>
                  {/* 右侧：轮次（多轮才标）+ 耗时 */}
                  {step.attempt > 1 && (
                    <span className="flex-shrink-0 text-caption-sm-regular text-placeholder">
                      {t("agent_teams_nav_attempts", { count: step.attempt })}
                    </span>
                  )}
                  {duration && (
                    <span className="flex-shrink-0 text-body-xs-regular text-placeholder tabular-nums">{duration}</span>
                  )}
                </button>
              );
            })}
            {/* 未来步骤「待开始」（剪枝感知） */}
            {(summary?.upcomingSteps ?? []).map((name) => (
              <div key={`upcoming-${name}`} className="-mx-1.5 flex items-center gap-2.5 rounded-md px-2 py-1">
                <span className="grid size-4 flex-shrink-0 place-items-center" aria-hidden>
                  <span className="border-placeholder size-2 rounded-full border-[1.5px]" />
                </span>
                <span className="min-w-0 truncate text-body-xs-regular text-placeholder">
                  {name} · {t("agent_teams_nav_queued")}
                </span>
              </div>
            ))}
          </>
        )}
      </div>
    </div>
  );
});
