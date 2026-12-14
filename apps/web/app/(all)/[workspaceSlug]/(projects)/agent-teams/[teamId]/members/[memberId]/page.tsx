/**
 * Copyright © 2026 agent-guide contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE.txt file in the repository root for details.
 *
 * 成员简介页（12-12 §7.3 菜单化落点；2026-12-14 按 manus-world-spec 重排）：
 * 页头两行语法（与团队概览页同构）——48px 头像 + 名字 + 类型 chip + 操作，
 * 第二行简介与事实行；主栏 = 能力与工具、所属团队（卡片网格）；右栏 =
 * 部署窗口（状态 / 模型 / 运行时 / 发布历史，agwmngr 聚合，不可达时不渲染）。
 * 侧栏成员菜单 / 成员子页均指向此页。
 */
"use client";

import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { useNavigate, useParams } from "react-router";
import { useTranslation } from "@plane/i18n";
import { MessageSquareText, Power, UserMinus } from "lucide-react";
import { calculateTimeAgo } from "@plane/utils";
import { PageHead } from "@/components/core/page-title";
import { Button as PropelButton } from "@makeplane/propel/components/button";
import { ContentWrapper } from "@/core/ui-compat";
import { useAgentTeamsLinks } from "@/components/agent-teams/helper";
import { MemberAvatar } from "@/components/agent-teams/member-avatar";
import { memberKindLabelKey, teamInk } from "@/components/agent-teams/avatar-identity";
import { Section } from "@/components/agent-teams/section";
import {
  orchestrationService,
  type OrchestrationMemberProfile,
  type OrchestrationTeam,
} from "@/core/services/agent-teams/orchestration.service";
import { classifyRuntimeFailure } from "@/services/agent-teams/runtime-errors";
import { EmptyStateDetailed } from "@/plane-compat/empty-state";

export default function MemberProfilePage() {
  const { workspaceSlug, teamId, memberId } = useParams<{ workspaceSlug: string; teamId: string; memberId: string }>();
  const { t } = useTranslation();
  const navigate = useNavigate();
  const { memberChatPath } = useAgentTeamsLinks();
  const [profile, setProfile] = useState<OrchestrationMemberProfile | null>(null);
  const [team, setTeam] = useState<OrchestrationTeam | null>(null);
  const [failure, setFailure] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);

  const [busy, setBusy] = useState(false);
  const runAction = (action: () => Promise<unknown>) => {
    setBusy(true);
    action()
      .then(load)
      .catch(() => undefined)
      .finally(() => setBusy(false));
  };

  const load = useCallback(() => {
    if (!workspaceSlug || !teamId || !memberId) return;
    setLoading(true);
    Promise.all([
      orchestrationService.getMemberProfile(workspaceSlug, teamId, memberId),
      orchestrationService.getTeam(workspaceSlug, teamId),
    ])
      .then(([p, teamInfo]) => {
        setProfile(p);
        setTeam(teamInfo);
        setFailure(null);
        return null;
      })
      .catch((error) => setFailure(classifyRuntimeFailure(error)))
      .finally(() => setLoading(false));
  }, [workspaceSlug, teamId, memberId]);

  useEffect(load, [load]); // eslint-disable-line react-hooks/exhaustive-deps

  // 页头第二行 · 简介：数字员工 = 定义里的描述；人类 = 能力位，都没有时回退职责
  const intro = !profile
    ? ""
    : profile.kind === "agent"
      ? (profile.agent?.description ?? "")
      : profile.capabilities.length > 0
        ? profile.capabilities.join(" · ")
        : (profile.role ?? "");
  // 页头第二行 · 事实行：职责 · 当前团队（简介已回退成职责时不重复职责）
  const metaItems = [profile?.role && intro !== profile.role ? profile.role : null, team?.name ?? null].filter(
    (item): item is string => Boolean(item)
  );
  const capabilities = profile?.capabilities ?? [];
  const tools = profile?.kind === "agent" ? (profile.agent?.tools ?? []) : [];
  const teamStatusLabel = (status: string) =>
    status === "active"
      ? t("agent_teams_status_active")
      : status === "draft"
        ? t("agent_teams_status_draft")
        : status === "archived"
          ? t("agent_teams_status_archived")
          : status;

  return (
    <>
      <PageHead title={profile?.displayName ?? t("agent_teams_members_title")} />
      <div className="flex h-full w-full flex-col overflow-hidden">
        <ContentWrapper>
          <div className="flex w-full flex-col">
            {/* 加载态骨架：与真实布局同构（页头两行 + 两个区块），加载完成不跳动 */}
            {loading ? (
              <div className="flex w-full flex-col" aria-hidden>
                <div className="border-b border-subtle">
                  <div className="flex w-full flex-col gap-3 px-8 pt-8 pb-6">
                    <div className="flex items-center gap-4">
                      <div className="size-12 animate-pulse rounded-[12px] bg-layer-2" />
                      <div className="h-5 w-40 animate-pulse rounded bg-layer-2" />
                      <div className="h-6 w-14 animate-pulse rounded-full bg-layer-2" />
                    </div>
                    <div className="flex flex-col gap-2 pl-16">
                      <div className="h-4 w-3/5 animate-pulse rounded bg-layer-2" />
                      <div className="h-3 w-2/5 animate-pulse rounded bg-layer-3" />
                    </div>
                  </div>
                </div>
                <div className="flex flex-col gap-8 px-8 pt-5 pb-16">
                  <div className="flex flex-col gap-3.5">
                    <div className="h-4 w-24 animate-pulse rounded bg-layer-2" />
                    <div className="flex gap-1.5">
                      <div className="h-7 w-24 animate-pulse rounded-[10px] bg-layer-2" />
                      <div className="h-7 w-28 animate-pulse rounded-[10px] bg-layer-2" />
                      <div className="h-7 w-20 animate-pulse rounded-[10px] bg-layer-2" />
                    </div>
                  </div>
                  <div className="flex flex-col gap-3.5">
                    <div className="h-4 w-20 animate-pulse rounded bg-layer-2" />
                    <div className="grid grid-cols-3 gap-3">
                      <div className="h-[76px] animate-pulse rounded-xl bg-layer-2" />
                      <div className="h-[76px] animate-pulse rounded-xl bg-layer-2" />
                      <div className="h-[76px] animate-pulse rounded-xl bg-layer-2" />
                    </div>
                  </div>
                </div>
              </div>
            ) : failure || !profile ? (
              <EmptyStateDetailed
                assetKey="server-error"
                assetClassName="size-40"
                title={t("agent_teams_load_failed")}
                description={undefined}
                actions={[{ label: t("agent_teams_project_retry"), variant: "secondary", onClick: load }]}
              />
            ) : (
              <>
                {/* 页头（对齐团队概览页两行语法，manus-world-spec §四.1）：
                    第一行 = 48px 头像 + 名字 + 类型 chip + 右端操作，垂直居中；
                    第二行 = 简介副标题 + 事实行，只用一个灰（墨 3），左缘缩进到
                    名字下方（头像 48 + 间距 16 = 64px）。标题→副标题 8px、
                    副标题→事实行 4px（事实行是副标题的附属信息，贴更近）。 */}
                <header className="flex flex-col">
                  <div className="border-b border-subtle">
                    <div className="flex w-full flex-col gap-3 px-8 pt-8 pb-6">
                      <div className="flex w-full items-center gap-4">
                        <MemberAvatar
                          member={{ kind: profile.kind, role: profile.role, displayName: profile.displayName }}
                          size="xl"
                        />
                        <h1 className="m-0 truncate text-[24px] leading-[30px] font-semibold tracking-tight text-primary">
                          {profile.displayName ?? "—"}
                        </h1>
                        {/* 类型 chip 用中性色：数字员工的身份由头像本身表达
                            （DESIGN.md The Agent Face Rule），青绿只留给状态。 */}
                        <span className="inline-flex flex-shrink-0 items-center rounded-full bg-[rgb(0_0_0_/_4%)] px-2.5 py-[5px] text-[11px] leading-none font-medium tracking-[0.04em] text-secondary">
                          {t(memberKindLabelKey(profile.kind))}
                        </span>
                        {/* 停用态用琥珀 chip 显性表达（琥珀 = degraded），不藏在小字里 */}
                        {profile.enabled === false ? (
                          <span className="inline-flex flex-shrink-0 items-center rounded-full bg-[var(--amber-100)] px-2.5 py-[5px] text-[11px] leading-none font-medium tracking-[0.04em] text-[var(--amber-700)]">
                            {t("agent_teams_member_status_inactive")}
                          </span>
                        ) : null}
                        <div className="ml-auto flex flex-shrink-0 items-center gap-2">
                          {/* 发起对话 = 本页唯一主操作。已停用的员工后端拒绝发起
                              （member_not_found）：入口直接收起，不让用户点了才失败。 */}
                          {profile.kind === "agent" && profile.enabled !== false ? (
                            <PropelButton
                              stretch="auto"
                              variant="primary"
                              size="lg"
                              onClick={() => navigate(memberChatPath(teamId ?? "", profile.id))}
                              icon={<MessageSquareText className="size-3.5" aria-hidden />}
                              label={t("agent_teams_chat_new")}
                            />
                          ) : null}
                          {/* 管理动作（仅可管理者）：与团队页同款「图标 + 文字」次按钮——
                              纯图标按钮没有可见文字，用户只能靠悬停猜。 */}
                          {team?.viewerCanManage ? (
                            <>
                              <PropelButton
                                stretch="auto"
                                variant="secondary"
                                size="lg"
                                disabled={busy}
                                onClick={() =>
                                  runAction(() =>
                                    orchestrationService.updateMember(
                                      workspaceSlug as string,
                                      teamId as string,
                                      profile.id,
                                      {
                                        enabled: profile.enabled === false,
                                      }
                                    )
                                  )
                                }
                                icon={<Power className="size-3.5" aria-hidden />}
                                label={
                                  profile.enabled === false
                                    ? t("agent_teams_member_enable")
                                    : t("agent_teams_member_disable")
                                }
                              />
                              <PropelButton
                                stretch="auto"
                                variant="secondary"
                                size="lg"
                                disabled={busy}
                                onClick={() => {
                                  if (
                                    window.confirm(
                                      t("agent_teams_member_remove_confirm", {
                                        name: profile.displayName ?? profile.role,
                                      })
                                    )
                                  ) {
                                    orchestrationService
                                      .removeMember(workspaceSlug as string, teamId as string, profile.id)
                                      .then(() => navigate(`/${workspaceSlug}/agent-teams/${teamId}`))
                                      .catch(() => undefined);
                                  }
                                }}
                                icon={<UserMinus className="size-3.5" aria-hidden />}
                                label={t("agent_teams_member_remove")}
                              />
                            </>
                          ) : null}
                        </div>
                      </div>
                      <div className="flex min-w-0 flex-col pl-16">
                        {/* 简介：数字员工 = 定义里的描述；人类 = 能力位，都没有时回退职责；
                            全空给引导文案（无目标时显示引导文案） */}
                        <p className="m-0 text-[13px] leading-5 text-tertiary">
                          {intro || t("agent_teams_profile_no_intro")}
                        </p>
                        {metaItems.length > 0 ? (
                          <div className="mt-1 text-[12px] leading-4 text-tertiary">
                            {metaItems.map((item, index) => (
                              <span key={item} className="inline-flex items-center">
                                {index > 0 ? (
                                  <span aria-hidden className="mx-1.5">
                                    ·
                                  </span>
                                ) : null}
                                {item}
                              </span>
                            ))}
                          </div>
                        ) : null}
                      </div>
                    </div>
                  </div>
                </header>

                {/* 主栏 + 属性栏（manus-world-spec §四.3）：主栏承载「这位员工会什么、
                    在哪些团队」；右栏放部署档案。窄屏（< xl）右栏自然落到主栏下方。 */}
                <div className="flex w-full flex-col gap-8 px-8 pt-5 pb-16 xl:flex-row xl:items-start xl:gap-10">
                  <div className="flex min-w-0 flex-1 flex-col gap-8">
                    {/* 能力与工具：capabilities + 工具名合并成一节（此前 capabilities
                        为空时整节蒸发——这就是「能力没显示」的根因）。
                        工具名用等宽字体：它是机器标识，与人类可读的能力位区分。 */}
                    <Section
                      label={t("agent_teams_profile_caps_tools")}
                      count={capabilities.length + tools.length > 0 ? capabilities.length + tools.length : undefined}
                    >
                      {capabilities.length + tools.length > 0 ? (
                        <div className="flex flex-wrap gap-1.5">
                          {capabilities.map((cap) => (
                            <span
                              key={`cap-${cap}`}
                              className="font-normal inline-flex items-center rounded-[10px] border border-subtle bg-layer-1 px-3 py-1.5 text-[12px] leading-4 text-secondary"
                            >
                              {cap}
                            </span>
                          ))}
                          {tools.map((tool) => (
                            <span
                              key={`tool-${tool}`}
                              className="font-mono font-normal inline-flex items-center rounded-[10px] border border-subtle bg-layer-1 px-3 py-1.5 text-[12px] leading-4 text-secondary"
                            >
                              {tool}
                            </span>
                          ))}
                        </div>
                      ) : (
                        <p className="m-0 text-[13px] text-tertiary">{t("agent_teams_profile_empty_caps")}</p>
                      )}
                    </Section>

                    {/* 所属团队（同 user / 同 definition 在本工作区的其他团队）：
                        与团队页「项目」同款卡片——标识块 + 名称 + 状态副行。
                        此前是通栏裸文字行，十几个团队时每行拖一条发丝线。 */}
                    <Section
                      label={t("agent_teams_profile_teams")}
                      count={profile.teams.length > 0 ? profile.teams.length : undefined}
                    >
                      {profile.teams.length > 0 ? (
                        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-3">
                          {profile.teams.map((tm) => (
                            <Link
                              key={tm.id}
                              href={`/${workspaceSlug}/agent-teams/${tm.id}`}
                              className="flex items-center gap-3 rounded-xl border border-subtle bg-canvas p-4 transition-all duration-150 hover:-translate-y-0.5 hover:border-[rgb(0_0_0_/_16%)]"
                            >
                              <span
                                className="grid size-9 flex-shrink-0 place-items-center rounded-lg text-[14px] font-semibold text-white"
                                style={{ backgroundColor: teamInk(tm.name) }}
                                aria-hidden
                              >
                                {tm.name.slice(0, 1).toUpperCase()}
                              </span>
                              <div className="min-w-0">
                                <div className="truncate text-body-sm-semibold text-primary">{tm.name}</div>
                                <div className="text-caption-sm-regular text-tertiary">
                                  {teamStatusLabel(tm.status)}
                                </div>
                              </div>
                            </Link>
                          ))}
                        </div>
                      ) : (
                        <p className="m-0 text-[13px] text-tertiary">—</p>
                      )}
                    </Section>
                  </div>

                  {/* 右栏 · 部署窗口（仅数字员工，且 agwmngr 聚合可达时渲染；
                      不可达时整栏不出现，不渲染空壳） */}
                  {profile.kind === "agent" && profile.agent ? (
                    <aside className="flex w-full shrink-0 flex-col xl:w-[340px]">
                      <div className="overflow-hidden rounded-2xl border border-subtle-1 bg-canvas">
                        <div className="flex h-11 items-center gap-2 border-b border-subtle px-4">
                          <span aria-hidden className="size-2 flex-shrink-0 rounded-full bg-[var(--border-strong)]" />
                          <span aria-hidden className="size-2 flex-shrink-0 rounded-full bg-[var(--border-strong)]" />
                          <span aria-hidden className="size-2 flex-shrink-0 rounded-full bg-[var(--border-strong)]" />
                          <span className="ml-1.5 truncate text-[13px] font-medium text-primary">
                            {profile.displayName ?? "—"}
                            {profile.agent.version != null ? ` · v${profile.agent.version}` : ""}
                          </span>
                        </div>
                        <div className="flex flex-col px-4 pt-3.5 pb-4">
                          {/* 部署状态说人话：就绪 / 异常（附处理指引）/ 其余原样显示。
                              此前直接把生命周期枚举（如 partial_failure）渲染给用户。 */}
                          {profile.agent.status === "active" ? (
                            <span className="inline-flex items-center self-start rounded-full bg-[var(--green-100)] px-2.5 py-[5px] text-[11px] leading-none font-medium tracking-[0.04em] text-[var(--green-700)]">
                              {t("agent_teams_profile_deploy_ready")}
                            </span>
                          ) : profile.agent.status === "partial_failure" ? (
                            <div className="flex flex-col gap-1.5">
                              <span className="inline-flex items-center self-start rounded-full bg-[var(--red-100)] px-2.5 py-[5px] text-[11px] leading-none font-medium tracking-[0.04em] text-[var(--red-700)]">
                                {t("agent_teams_profile_deploy_failed")}
                              </span>
                              <p className="m-0 text-[12px] leading-4 text-tertiary">
                                {t("agent_teams_profile_deploy_failed_hint")}
                              </p>
                              {/* 原始状态码留作排障线索：只在异常时出现，弱化显示 */}
                              <span className="font-mono text-[11px] leading-4 text-placeholder">
                                {profile.agent.status}
                              </span>
                            </div>
                          ) : (
                            <span className="inline-flex items-center self-start rounded-full bg-[rgb(0_0_0_/_4%)] px-2.5 py-[5px] text-[11px] leading-none font-medium tracking-[0.04em] text-tertiary">
                              {profile.agent.status ?? "—"}
                            </span>
                          )}
                          <div className="mt-1">
                            <div className="flex items-center justify-between gap-3 py-[7px] text-[13px]">
                              <span className="shrink-0 text-tertiary">{t("agent_teams_profile_model")}</span>
                              <span className="min-w-0 truncate text-right text-secondary">
                                {profile.agent.model ?? "—"}
                              </span>
                            </div>
                            <div className="flex items-center justify-between gap-3 py-[7px] text-[13px]">
                              <span className="shrink-0 text-tertiary">{t("agent_teams_profile_runtime")}</span>
                              <span className="min-w-0 truncate text-right text-secondary">
                                {profile.agent.runtimeType ?? "—"}
                              </span>
                            </div>
                            <div className="flex items-center justify-between gap-3 py-[7px] text-[13px]">
                              <span className="shrink-0 text-tertiary">{t("agent_teams_profile_deploy_updated")}</span>
                              <span className="min-w-0 truncate text-right text-secondary">
                                {profile.agent.deployment?.updatedAt
                                  ? calculateTimeAgo(profile.agent.deployment.updatedAt)
                                  : "—"}
                              </span>
                            </div>
                          </div>
                        </div>
                      </div>
                    </aside>
                  ) : null}
                  {/* 右栏 · 属性窗口（人类成员） */}
                  {profile.kind === "human" && profile.user ? (
                    <aside className="flex w-full shrink-0 flex-col xl:w-[340px]">
                      <div className="overflow-hidden rounded-2xl border border-subtle-1 bg-canvas">
                        <div className="flex h-11 items-center gap-2 border-b border-subtle px-4">
                          <span aria-hidden className="size-2 flex-shrink-0 rounded-full bg-[var(--border-strong)]" />
                          <span aria-hidden className="size-2 flex-shrink-0 rounded-full bg-[var(--border-strong)]" />
                          <span aria-hidden className="size-2 flex-shrink-0 rounded-full bg-[var(--border-strong)]" />
                          <span className="ml-1.5 truncate text-[13px] font-medium text-primary">
                            {t("agent_teams_profile_properties")}
                          </span>
                        </div>
                        <div className="flex flex-col px-4 py-2.5">
                          <div className="flex items-center justify-between gap-3 py-[7px] text-[13px]">
                            <span className="shrink-0 text-tertiary">Email</span>
                            <span className="min-w-0 truncate text-right text-secondary">{profile.user.email}</span>
                          </div>
                          <div className="flex items-center justify-between gap-3 py-[7px] text-[13px]">
                            <span className="shrink-0 text-tertiary">{t("agent_teams_rail_created_at")}</span>
                            <span className="min-w-0 truncate text-right text-secondary">
                              {calculateTimeAgo(profile.user.joinedAt)}
                            </span>
                          </div>
                        </div>
                      </div>
                    </aside>
                  ) : null}
                </div>
              </>
            )}
          </div>
        </ContentWrapper>
      </div>
    </>
  );
}
