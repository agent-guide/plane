/**
 * Copyright © 2026 agent-guide contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE.txt file in the repository root for details.
 *
 * 成员简介页（12-12 §7.3 菜单化落点）：头像 + 名字 + 类型 + 角色职责 +
 * 所属团队列表；数字员工专属块 = 当前状态 + 工具清单摘要（agwmngr 聚合，
 * 不可达时降级显示）。侧栏成员菜单 / 成员子页均指向此页。
 */
"use client";

import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { useNavigate, useParams } from "react-router";
import { useTranslation } from "@plane/i18n";
import { AppHeader } from "@/components/core/app-header";
import { Power, UserMinus } from "lucide-react";
import { calculateTimeAgo } from "@plane/utils";
import { PageHead } from "@/components/core/page-title";
import { Breadcrumbs, ContentWrapper, Header } from "@/core/ui-compat";
import { BreadcrumbLink } from "@/components/common/breadcrumb-link";
import { MemberAvatar } from "@/components/agent-teams/member-avatar";
import { memberKindLabelKey } from "@/components/agent-teams/avatar-identity";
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

  return (
    <>
      <PageHead title={profile?.displayName ?? t("agent_teams_members_title")} />
      <div className="flex h-full w-full flex-col overflow-hidden">
        <AppHeader
          header={
            <Header>
              <Header.LeftItem>
                <Breadcrumbs>
                  <Breadcrumbs.Item
                    component={
                      <BreadcrumbLink label={team?.name ?? teamId} href={`/${workspaceSlug}/agent-teams/${teamId}`} />
                    }
                  />
                  <Breadcrumbs.Item
                    component={
                      <BreadcrumbLink
                        label={t("agent_teams_members_title")}
                        href={`/${workspaceSlug}/agent-teams/${teamId}/members`}
                      />
                    }
                  />
                  <Breadcrumbs.Item
                    component={<BreadcrumbLink label={profile?.displayName ?? memberId} disableTooltip />}
                  />
                </Breadcrumbs>
              </Header.LeftItem>
            </Header>
          }
        />
        <ContentWrapper>
          <div className="flex w-full flex-col gap-8 px-8 pt-5 pb-16">
            {loading ? (
              <div className="rounded-lg border border-subtle px-4 py-10 text-center text-13 text-tertiary">
                {t("agent_teams_inbox_loading")}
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
                {/* 简介卡：头像 + 名字 + 类型 + 角色/职责。无灰块——白纸 + 层级。 */}
                <div className="flex items-center gap-4">
                  <MemberAvatar
                    member={{ kind: profile.kind, role: profile.role, displayName: profile.displayName }}
                    size="lg"
                  />
                  <div className="min-w-0">
                    <h1 className="m-0 text-[20px] leading-7 font-semibold tracking-tight text-primary">
                      {profile.displayName ?? "—"}
                    </h1>
                    <div className="mt-1 flex flex-wrap items-center gap-x-2 gap-y-1 text-[13px] text-tertiary">
                      <span>{t(memberKindLabelKey(profile.kind))}</span>
                      {profile.role ? (
                        <>
                          <span aria-hidden className="opacity-40">
                            ·
                          </span>
                          <span>{profile.role}</span>
                        </>
                      ) : null}
                      {profile.enabled === false ? (
                        <>
                          <span aria-hidden className="opacity-40">
                            ·
                          </span>
                          <span>{t("agent_teams_member_status_inactive")}</span>
                        </>
                      ) : null}
                    </div>
                  </div>
                  {/* 管理与对话动作（自成员子页迁移，12-12 子页删除）：
                      启停/移除仅 canManage；数字员工另有发起对话 */}
                  <div className="ml-auto flex flex-shrink-0 items-center gap-2">
                    {profile.kind === "agent" ? (
                      <button
                        type="button"
                        onClick={() =>
                          navigate(
                            `/${workspaceSlug}/agent-teams/chat?member=${profile.id}&expert=${profile.agentDefinitionId ?? ""}&team=${teamId}&name=${encodeURIComponent(profile.displayName ?? profile.role)}`
                          )
                        }
                        className="rounded-md px-2.5 py-1.5 text-[12px] font-medium text-secondary transition-colors hover:bg-layer-1 hover:text-primary"
                      >
                        {t("agent_teams_chat_new")}
                      </button>
                    ) : null}
                    {team?.viewerCanManage ? (
                      <>
                        <button
                          type="button"
                          disabled={busy}
                          onClick={() =>
                            runAction(() =>
                              orchestrationService.updateMember(workspaceSlug as string, teamId as string, profile.id, {
                                enabled: profile.enabled === false,
                              })
                            )
                          }
                          className="grid size-7 place-items-center rounded-md text-secondary transition-colors hover:bg-layer-1 hover:text-accent-primary disabled:opacity-50"
                          title={
                            profile.enabled === false ? t("agent_teams_member_enable") : t("agent_teams_member_disable")
                          }
                        >
                          <Power className="size-3.5" aria-hidden />
                        </button>
                        <button
                          type="button"
                          disabled={busy}
                          onClick={() => {
                            if (
                              window.confirm(
                                t("agent_teams_member_remove_confirm", { name: profile.displayName ?? profile.role })
                              )
                            ) {
                              orchestrationService
                                .removeMember(workspaceSlug as string, teamId as string, profile.id)
                                .then(() => navigate(`/${workspaceSlug}/agent-teams/${teamId}`))
                                .catch(() => undefined);
                            }
                          }}
                          className="grid size-7 place-items-center rounded-md text-secondary transition-colors hover:bg-layer-1 hover:text-danger-primary disabled:opacity-50"
                          title={t("agent_teams_member_remove")}
                        >
                          <UserMinus className="size-3.5" aria-hidden />
                        </button>
                      </>
                    ) : null}
                  </div>
                </div>

                {/* 简介（像介绍一位员工的开场白）：数字员工用 agwmngr 描述，
                    人类用职责备注；都没有给引导文案，不留空板块 */}
                {(() => {
                  const intro =
                    profile.kind === "agent"
                      ? (profile.agent?.description ?? "")
                      : profile.capabilities.length > 0
                        ? profile.capabilities.join(" · ")
                        : profile.role || "";
                  return (
                    <div className="flex flex-col gap-2">
                      <div className="text-[11px] font-semibold tracking-[0.08em] text-placeholder uppercase">
                        {t("agent_teams_profile_intro")}
                      </div>
                      {intro ? (
                        <p className="m-0 text-[14px] leading-6 text-primary">{intro}</p>
                      ) : (
                        <p className="m-0 text-[13px] leading-6 text-tertiary">{t("agent_teams_profile_no_intro")}</p>
                      )}
                    </div>
                  );
                })()}

                {/* 能力与工具：capabilities + 工具名合并成能力位（此前
                    capabilities 为空时整节蒸发——这就是「能力没显示」的根因） */}
                {(() => {
                  const caps = profile.capabilities;
                  const tools = profile.kind === "agent" ? (profile.agent?.tools ?? []) : [];
                  return (
                    <div className="flex flex-col gap-2">
                      <div className="text-[11px] font-semibold tracking-[0.08em] text-placeholder uppercase">
                        {t("agent_teams_profile_caps_tools")}
                      </div>
                      {caps.length + tools.length > 0 ? (
                        <div className="flex flex-wrap gap-1.5">
                          {caps.map((cap) => (
                            <span
                              key={`cap-${cap}`}
                              className="inline-flex rounded-full bg-[rgb(0_0_0_/_4%)] px-2.5 py-1 text-[12px] font-medium text-primary"
                            >
                              {cap}
                            </span>
                          ))}
                          {tools.map((tool) => (
                            <span
                              key={`tool-${tool}`}
                              className="inline-flex rounded-full border border-[rgb(0_0_0_/_6%)] px-2.5 py-1 text-[12px] font-medium text-secondary"
                            >
                              {tool}
                            </span>
                          ))}
                        </div>
                      ) : (
                        <p className="m-0 text-[13px] text-tertiary">{t("agent_teams_profile_empty_caps")}</p>
                      )}
                    </div>
                  );
                })()}

                {/* 所属团队列表（同 user/同 definition 在本工作区的全部团队） */}
                <div className="flex flex-col gap-2">
                  <div className="text-[11px] font-semibold tracking-[0.08em] text-placeholder uppercase">
                    {t("agent_teams_profile_teams")}
                  </div>
                  {profile.teams.length > 0 ? (
                    <div className="flex flex-col divide-y divide-subtle">
                      {profile.teams.map((tm) => (
                        <Link
                          key={tm.id}
                          href={`/${workspaceSlug}/agent-teams/${tm.id}`}
                          className="-mx-3 flex items-center rounded-lg px-3 py-2.5 text-[13px] text-secondary transition-colors hover:bg-layer-1 hover:text-primary"
                        >
                          <span className="truncate">{tm.name}</span>
                        </Link>
                      ))}
                    </div>
                  ) : (
                    <span className="text-[13px] text-tertiary">—</span>
                  )}
                </div>

                {/* 技术信息（管理端保留，降级到页尾）：当前状态/模型/运行时/
                    版本/部署更新/发布历史——主叙事是员工介绍，这些是档案 */}
                {profile.kind === "agent" && profile.agent ? (
                  <>
                    <div className="flex flex-col gap-2">
                      <div className="text-[11px] font-semibold tracking-[0.08em] text-placeholder uppercase">
                        {t("agent_teams_profile_tech")}
                      </div>
                      <div className="flex flex-wrap items-center gap-x-3 gap-y-2 text-[13px]">
                        <span
                          className={`inline-flex rounded-full px-2 py-[3px] text-[11px] leading-none font-medium ${
                            profile.agent.status === "active"
                              ? "bg-[var(--green-100)] text-[var(--green-700)]"
                              : "bg-[rgb(0_0_0_/_4%)] text-tertiary"
                          }`}
                        >
                          {profile.agent.status ?? "—"}
                        </span>
                        <span className="text-tertiary">{profile.agent.description}</span>
                      </div>
                      <div className="mt-1 grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-[13px]">
                        <span className="text-tertiary">{t("agent_teams_profile_model")}</span>
                        <span className="text-secondary">{profile.agent.model ?? "—"}</span>
                        <span className="text-tertiary">{t("agent_teams_profile_runtime")}</span>
                        <span className="text-secondary">{profile.agent.runtimeType ?? "—"}</span>
                        <span className="text-tertiary">{t("agent_teams_profile_version")}</span>
                        <span className="text-secondary tabular-nums">
                          v{profile.agent.version ?? "—"}
                          {profile.agent.releases.length > 0
                            ? ` · ${t("agent_teams_profile_latest_release", { number: profile.agent.releases[0].number })}`
                            : ""}
                        </span>
                        <span className="text-tertiary">{t("agent_teams_profile_deploy_updated")}</span>
                        <span className="text-secondary">
                          {profile.agent.deployment?.updatedAt
                            ? calculateTimeAgo(profile.agent.deployment.updatedAt)
                            : "—"}
                        </span>
                      </div>
                    </div>
                    {profile.agent.releases.length > 0 ? (
                      <div className="flex flex-col gap-2">
                        <div className="text-[11px] font-semibold tracking-[0.08em] text-placeholder uppercase">
                          {t("agent_teams_profile_releases")}
                        </div>
                        <div className="flex flex-col divide-y divide-subtle">
                          {profile.agent.releases.map((r) => (
                            <div key={r.number} className="flex items-center justify-between py-2 text-[13px]">
                              <span className="text-secondary tabular-nums">
                                {t("agent_teams_profile_release_n", { number: r.number })}
                              </span>
                              <span className="text-tertiary">{calculateTimeAgo(r.createdAt)}</span>
                            </div>
                          ))}
                        </div>
                      </div>
                    ) : null}
                  </>
                ) : null}
                {profile.kind === "human" && profile.user ? (
                  <div className="flex flex-col gap-2">
                    <div className="text-[11px] font-semibold tracking-[0.08em] text-placeholder uppercase">
                      {t("agent_teams_profile_properties")}
                    </div>
                    <div className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-[13px]">
                      <span className="text-tertiary">Email</span>
                      <span className="truncate text-secondary">{profile.user.email}</span>
                      <span className="text-tertiary">{t("agent_teams_rail_created_at")}</span>
                      <span className="text-secondary">{calculateTimeAgo(profile.user.joinedAt)}</span>
                    </div>
                  </div>
                ) : null}
              </>
            )}
          </div>
        </ContentWrapper>
      </div>
    </>
  );
}
