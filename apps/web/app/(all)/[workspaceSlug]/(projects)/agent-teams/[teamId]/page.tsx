/**
 * Copyright © 2026 agent-guide contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE.txt file in the repository root for details.
 *
 * Agent Teams extension — team detail (design §12.1: Overview, read-only
 * members, projects, work items). Execution records and artifacts stay on
 * the work-item panel (§12.3) and the admin console — the team page keeps
 * only signal-level counts. All data comes from the Agent Team Runtime API;
 * editing stays in the admin console (§12.6.1).
 */
import { useCallback, useEffect, useState } from "react";
import { observer } from "mobx-react";
// plane imports
import { useParams } from "react-router";
import { Archive, Power, Settings } from "lucide-react";
import { TeamStatusIcon } from "@/components/agent-teams/team-status";
import { MemberAvatar } from "@/components/agent-teams/member-avatar";
import { calculateTimeAgo } from "@plane/utils";
import { memberKindLabelKey } from "@/components/agent-teams/avatar-identity";
import { useTranslation } from "@plane/i18n";
import { Button as PropelButton } from "@makeplane/propel/components/button";
import { EmptyStateDetailed } from "@/plane-compat/empty-state";
import { ContentWrapper, ERowVariant, Table } from "@/core/ui-compat";
// icons
// components
import { EmptyRow, Section } from "@/components/agent-teams/section";
import { TeamSettingsModal, AddMemberModal } from "@/components/agent-teams/team-manage-modals";
import { UserPlus } from "lucide-react";
import { PageHead } from "@/components/core/page-title";
import Link from "next/link";
// services
// 数据源切换（阶段 2′）：团队详情改走 Plane 编排域同源 API
import {
  orchestrationService,
  type OrchestrationTeam,
  type OrchestrationTeamMember,
  type OrchestrationTeamMemberWorkload,
  type OrchestrationTeamProject,
} from "@/services/agent-teams/orchestration.service";
import { classifyRuntimeFailure, type RuntimeFailureKind } from "@/services/agent-teams/runtime-errors";
// hooks
import { useWorkspace } from "@/hooks/store/use-workspace";
import type { Route } from "./+types/page";

/* 莫奈清晨色板（与团队列表页同源同值）：起色/雾止色/墨色三元组。
 * 详情页 hero 横幅用起色→雾止色渐变 + 墨色文字层。 */
const TEAM_ACCENTS: Array<[string, string, string]> = [
  ["#a3c6de", "#b7d2e6", "#3a668c"],
  ["#aed8d8", "#bfe4dc", "#3a7a70"],
  ["#b7abe0", "#cac8ec", "#5a4a94"],
  ["#eec3a4", "#f1d4c6", "#96603a"],
  ["#e6cf9c", "#ecdfc4", "#8a7333"],
  ["#aebfd6", "#c4d0e8", "#47598a"],
  ["#e2b1b6", "#ecd2d4", "#964a55"],
  ["#e4bcc9", "#ead8e6", "#8d5a78"],
  ["#b1cf9f", "#c6e0cf", "#4a7a3a"],
  ["#a4d1c5", "#bcdeeb", "#3a6e82"],
  ["#e8c6a2", "#eeded0", "#8a6a42"],
  ["#bcb6d2", "#ced2e8", "#5a5480"],
];
const teamHash = (name: string) => {
  let hash = 0;
  for (let i = 0; i < name.length; i++) hash = (hash * 31 + name.charCodeAt(i)) >>> 0;
  return hash % TEAM_ACCENTS.length;
};
const teamInk = (name: string) => TEAM_ACCENTS[teamHash(name)][2];

/** 加载失败：Plane 空态组件 + 重试（失败不能只留一句灰字，要有出路）。 */

// 详情骨架（2026-10-22 排版整改）：与真实布局同构——全宽横幅占位 +
// px-6 内容列，避免加载完成瞬间的整体跳动。
const detailSkeleton = (
  <div className="flex flex-col" aria-hidden>
    <div className="h-[160px] w-full animate-pulse bg-layer-2" />
    <div className="flex flex-col gap-10 px-8 pt-6 pb-16">
      <div className="h-4 w-56 animate-pulse rounded bg-layer-2" />
      {[0, 1].map((i) => (
        <div key={i} className="flex flex-col gap-4">
          <div className="h-4 w-32 animate-pulse rounded bg-layer-3" />
          <div className="overflow-hidden rounded-lg border border-subtle bg-layer-1">
            {[0, 1].map((j) => (
              <div key={j} className="flex items-center gap-3 px-4 py-3.5">
                <div className="size-5 animate-pulse rounded-full bg-layer-3" />
                <div className="h-3 w-1/4 animate-pulse rounded bg-layer-3" />
                <div className="ml-auto h-3 w-16 animate-pulse rounded bg-layer-2" />
              </div>
            ))}
          </div>
        </div>
      ))}
    </div>
  </div>
);

type TTeamDetailData = {
  team: OrchestrationTeam;
  members: OrchestrationTeamMember[];
  memberWorkload: OrchestrationTeamMemberWorkload[];
};

function WorkspaceAgentTeamDetailPage({ params }: Route.ComponentProps) {
  const { teamId } = params;
  const { t } = useTranslation();
  const { workspaceSlug } = useParams<{ workspaceSlug: string }>();

  const { currentWorkspace } = useWorkspace();
  // derived values
  const pageTitle = currentWorkspace?.name ? `${currentWorkspace?.name} - Agent Team` : undefined;

  const [data, setData] = useState<TTeamDetailData | null>(null);
  const [loading, setLoading] = useState(true);
  // 失败原因分类：工作区没接入时重试永远不会成功，不能再给「重试」按钮。
  const [failure, setFailure] = useState<RuntimeFailureKind | null>(null);

  const [projects, setProjects] = useState<OrchestrationTeamProject[]>([]);
  const [projectTotal, setProjectTotal] = useState(0);

  // 全员自建（设计 2026-10-19）：管理动作——viewerCanManage 由服务端按
  // principal 填充（创建者或管理员），前端只做可见性。
  const canManage = data?.team.viewerCanManage === true;
  const isAdmin = data?.team.viewerIsAdmin === true;
  const enabledMembers = (data?.members ?? []).filter((m) => m.enabled);
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [addMemberOpen, setAddMemberOpen] = useState(false);
  const [actionBusy, setActionBusy] = useState(false);
  // 存 i18n key：t 每渲染新引用，不进状态依赖（既往教训）。
  const [actionErrorKey, setActionErrorKey] = useState("");

  const runManageAction = async (action: () => Promise<unknown>) => {
    setActionBusy(true);
    setActionErrorKey("");
    try {
      await action();
      await loadTeam();
    } catch (error) {
      // orchestration.service 错误形态：message 尾带 [CODE]
      if (/\[AGENT_TEAM_EMPTY\]/.test((error as Error).message ?? "")) {
        setActionErrorKey("agent_teams_activate_needs_member");
      } else {
        setActionErrorKey("agent_teams_action_failed");
      }
    } finally {
      setActionBusy(false);
    }
  };

  // 编排域关联项目全量返回（量级个位数），不再走分页 load-more
  const loadTeam = useCallback(async () => {
    if (!workspaceSlug) return;
    setLoading(true);
    setFailure(null);
    try {
      const [team, projectList, memberWorkload] = await Promise.all([
        orchestrationService.getTeam(workspaceSlug, teamId),
        orchestrationService.listTeamProjects(workspaceSlug, teamId),
        orchestrationService.getTeamMemberWorkload(workspaceSlug, teamId),
      ]);
      setData({ team, members: team.members ?? [], memberWorkload });
      setProjects(projectList);
      setProjectTotal(projectList.length);
    } catch (error) {
      setFailure(classifyRuntimeFailure(error));
    } finally {
      setLoading(false);
    }
  }, [workspaceSlug, teamId]);

  useEffect(() => {
    void loadTeam();
  }, [loadTeam]);

  const statusLabel = (key: string) => t(`agent_teams_status_${key}`);

  // 列表统一走 @plane/ui Table（与成员/流程子页同款：表头分隔线 + 左对齐表头）。

  return (
    <>
      <PageHead title={pageTitle} />
      <div className="flex h-full w-full flex-col overflow-hidden">
        {/* 无页级面包屑栏：标题已由 hero 横幅承载（横幅本身即页面标题），
            与成员/流程子页的面包屑导航不同——详情页是落地页而非子页。 */}
        <ContentWrapper variant={ERowVariant.HUGGING}>
          {/* 横幅全出血（设计 10-21）：容器顶/左右 padding 移除，横幅贴
              边铺满；下方区块统一 px-6 保持阅读边距，底部 pb-12 不变。 */}
          {/* 排版节奏（2026-10-22 整改）：横幅全出血贴边，其下所有内容收进
              一条 px-6 pt-8 的内容列，块间距统一 32px（gap-8）——原 gap-10
              与区块 gap-8 混用，节奏断裂。 */}
          <div className="flex min-h-0 w-full flex-1 flex-col">
            {loading ? (
              detailSkeleton
            ) : failure || !data ? (
              // 未接入的工作区重试永远不成功——只给说明与指引，不给重试按钮。
              failure === "not_connected" ? (
                <EmptyStateDetailed
                  assetKey="invalid-link"
                  assetClassName="size-40"
                  title={t("agent_teams_runtime_not_connected_title")}
                  description={t("agent_teams_runtime_not_connected_hint")}
                />
              ) : (
                <EmptyStateDetailed
                  assetKey="server-error"
                  assetClassName="size-40"
                  title={t(
                    failure === "unavailable" ? "agent_teams_runtime_unavailable_title" : "agent_teams_load_failed"
                  )}
                  description={failure === "unavailable" ? t("agent_teams_runtime_unavailable_hint") : undefined}
                  actions={[
                    { label: t("agent_teams_project_retry"), variant: "secondary", onClick: () => void loadTeam() },
                  ]}
                />
              )
            ) : (
              <>
                {/* Hero（12-12 Notion/Airtable 柔和块面改版）：白底 + 发丝线
                 * 分隔，墨字标题层级，柔和状态 chip——渐变横幅（Macaron 遗产）
                 * 与宪法「无彩冷灰」冲突，废除。 */}
                <header className="flex flex-col">
                  <div className="border-b border-subtle">
                    <div className="flex w-full items-end gap-4 px-8 pt-8 pb-6">
                      <div className="relative flex min-w-0 flex-grow items-center gap-4">
                        <span
                          className="grid size-12 flex-shrink-0 place-items-center rounded-[12px] text-[20px] leading-none font-semibold text-white"
                          style={{ backgroundColor: teamInk(data.team.name) }}
                          aria-hidden
                        >
                          {data.team.name.slice(0, 1).toUpperCase()}
                        </span>
                        <div className="flex min-w-0 flex-col gap-1.5">
                          <div className="flex flex-wrap items-center gap-x-2.5 gap-y-1.5">
                            <h1 className="m-0 truncate text-[24px] leading-[30px] font-semibold tracking-tight text-primary">
                              {data.team.name}
                            </h1>
                            <span className="inline-flex flex-shrink-0 items-center gap-1.5 rounded-full bg-[var(--green-100)] px-2.5 py-[5px]">
                              <TeamStatusIcon
                                status={data.team.status}
                                className="size-3 text-[var(--green-700)]"
                                strokeWidth={2.5}
                              />
                              <span className="text-[11px] leading-none font-medium tracking-[0.04em] text-[var(--green-700)]">
                                {statusLabel(data.team.status)}
                              </span>
                            </span>
                          </div>
                        </div>
                      </div>
                      {/* 管理操作：头部右侧垂直居中；非管理者不渲染。 */}
                      {data.team.status !== "archived" && canManage ? (
                        <div className="relative ml-auto flex flex-shrink-0 items-center gap-2">
                          {data.team.status === "draft" ? (
                            enabledMembers.length === 0 ? (
                              <PropelButton
                                stretch="auto"
                                variant="primary"
                                size="lg"
                                onClick={() => {
                                  setActionErrorKey("");
                                  setAddMemberOpen(true);
                                }}
                                icon={<UserPlus className="size-3.5" aria-hidden />}
                                label={t("agent_teams_activate_needs_member_cta")}
                              />
                            ) : (
                              <PropelButton
                                stretch="auto"
                                variant="primary"
                                size="lg"
                                loading={actionBusy}
                                onClick={() =>
                                  void runManageAction(() => orchestrationService.activateTeam(workspaceSlug!, teamId))
                                }
                                icon={<Power className="size-3.5" aria-hidden />}
                                label={t("agent_teams_activate")}
                              />
                            )
                          ) : null}
                          <PropelButton
                            stretch="auto"
                            variant="secondary"
                            size="lg"
                            onClick={() => {
                              setActionErrorKey("");
                              setSettingsOpen(true);
                            }}
                            icon={<Settings className="size-3.5" aria-hidden />}
                            label={t("agent_teams_settings_title")}
                          />
                          {isAdmin ? (
                            <PropelButton
                              stretch="auto"
                              variant="secondary"
                              size="lg"
                              loading={actionBusy}
                              onClick={() => {
                                if (window.confirm(t("agent_teams_archive_confirm", { name: data.team.name }))) {
                                  void runManageAction(() => orchestrationService.archiveTeam(workspaceSlug!, teamId));
                                }
                              }}
                              icon={<Archive className="size-3.5" aria-hidden />}
                              label={t("agent_teams_archive")}
                            />
                          ) : null}
                        </div>
                      ) : null}
                    </div>
                  </div>
                  {actionErrorKey ? (
                    <p className="border-danger-primary/30 m-0 mx-8 mt-4 rounded-lg border bg-danger-primary/5 px-3 py-2 text-body-xs-regular text-danger-primary">
                      {t(actionErrorKey)}
                    </p>
                  ) : null}
                </header>

                {/* 内容列：与横幅同一条 32px 左边轨（px-8）；块间距 40px
                    （gap-10）拉开区块层级，底部 pb-16 + 末尾 spacer 双保险
                    保证页面下边距。 */}
                {/* 整页构图（12-12 双区规划）：左列 = 动态的事（统计→成员→项目），
                    右栏 = 静态的团队（关于/属性/快捷操作）——宽屏空间被赋予职责，
                    不再是内容铺到底 + 右侧死白；窄屏右栏自然落到下方。 */}
                <div className="flex w-full gap-10 px-8 pt-5 pb-16">
                  <div className="flex min-w-0 flex-1 flex-col gap-10">
                    {/* 统计行（12-12 定稿）：白纸上的精致文字排印——数字半粗墨色、
                      标签三级灰，点分隔，不加盒子（灰块堆叠 = 蠢笨）。成员数
                      可点进成员管理；其余为静态统计。 */}
                    <div className="flex flex-wrap items-center gap-x-3 gap-y-1.5 text-[13px] leading-5">
                      <span className="inline-flex items-baseline gap-1.5">
                        <span className="text-[18px] leading-7 font-semibold text-primary tabular-nums">
                          {data.members.length}
                        </span>
                        <span className="text-tertiary">{t("agent_teams_members_title")}</span>
                      </span>
                      <span aria-hidden className="text-placeholder">
                        ·
                      </span>
                      <span className="inline-flex items-baseline gap-1.5">
                        <span
                          className={`text-[18px] leading-7 font-semibold tabular-nums ${
                            data.memberWorkload.some((m) => m.inProgress > 0) ? "text-primary" : "text-tertiary"
                          }`}
                        >
                          {data.memberWorkload.reduce((sum, m) => sum + m.inProgress, 0)}
                        </span>
                        <span className="text-tertiary">{t("agent_teams_member_workload_in_progress")}</span>
                      </span>
                      <span aria-hidden className="text-placeholder">
                        ·
                      </span>
                      <span className="inline-flex items-baseline gap-1.5">
                        <span
                          className={`text-[18px] leading-7 font-semibold tabular-nums ${
                            data.memberWorkload.some((m) => m.completed > 0) ? "text-primary" : "text-tertiary"
                          }`}
                        >
                          {data.memberWorkload.reduce((sum, m) => sum + m.completed, 0)}
                        </span>
                        <span className="text-tertiary">{t("agent_teams_member_workload_completed")}</span>
                      </span>
                      <span aria-hidden className="text-placeholder">
                        ·
                      </span>
                      <span className="inline-flex items-baseline gap-1.5">
                        <span
                          className={`text-[18px] leading-7 font-semibold tabular-nums ${
                            projectTotal > 0 ? "text-primary" : "text-tertiary"
                          }`}
                        >
                          {projectTotal}
                        </span>
                        <span className="text-tertiary">{t("agent_teams_projects_title")}</span>
                      </span>
                    </div>
                    {/* 成员工作量视图（agent-teams-ui-redesign 12-12 §7.3）：
                      team 管人和 Agent、project 管事——在干的工作归项目概览，
                      团队页呈现成员维度。数据：member-workload 聚合接口。 */}
                    <Section
                      label={t("agent_teams_member_workload_title")}
                      description={t("agent_teams_member_workload_description")}
                    >
                      <Table
                        data={data.memberWorkload}
                        columns={[
                          {
                            key: "member",
                            content: t("agent_teams_members_title"),
                            tdRender: (m) => (
                              <Link
                                href={`/${workspaceSlug}/agent-teams/${teamId}/members/${m.memberId}`}
                                className="group/member flex min-w-0 flex-1 items-center gap-3"
                              >
                                <MemberAvatar member={{ kind: m.kind, role: "", displayName: m.name }} size="lg" />
                                <div className="min-w-0 flex-1">
                                  {/* 后端兜底链保证 agent 有名（id 尾段→role）；剩余空名
                                    （human 无 user 的边角）用中性占位符，绝不让 i18n
                                    未登记键裸奔到界面（12-12 本地栈实证） */}
                                  <div className="truncate text-body-sm-medium text-primary">{m.name ?? "—"}</div>
                                  <div className="text-caption-sm-regular text-tertiary">
                                    {t(memberKindLabelKey(m.kind))}
                                    {/* 最近活跃（API 既有字段，此前漏渲染）——这页的
                                      核心问题「团队最近在干嘛」的时间线索 */}
                                    {m.lastActiveAt ? (
                                      <span aria-hidden className="mx-1 opacity-40">
                                        ·
                                      </span>
                                    ) : null}
                                    {m.lastActiveAt ? calculateTimeAgo(m.lastActiveAt) : null}
                                  </div>
                                </div>
                                {/* 行尾浮现箭头：可点性的呼吸暗示（hover 才现身，
                                  静止行保持安静） */}
                                <span
                                  className="text-placeholder opacity-0 transition-all duration-150 group-hover/member:translate-x-0.5 group-hover/member:opacity-100"
                                  aria-hidden
                                >
                                  →
                                </span>
                              </Link>
                            ),
                          },
                          {
                            // 数字列右对齐（表格规范）：th/td 同侧；进行中>0 带 sage
                            // 状态点（与状态胶囊呼吸圆点同语言），零值降占位灰。
                            key: "inProgress",
                            content: t("agent_teams_member_workload_in_progress"),
                            thRender: () => (
                              <div className="text-right font-medium text-placeholder">
                                {t("agent_teams_member_workload_in_progress")}
                              </div>
                            ),
                            tdRender: (m) => (
                              <div className="text-right text-body-sm-regular tabular-nums">
                                <span className={m.inProgress > 0 ? "font-medium text-primary" : "text-placeholder"}>
                                  {m.inProgress}
                                </span>
                              </div>
                            ),
                          },
                          {
                            key: "completed",
                            content: t("agent_teams_member_workload_completed"),
                            thRender: () => (
                              <div className="text-right font-medium text-placeholder">
                                {t("agent_teams_member_workload_completed")}
                              </div>
                            ),
                            tdRender: (m) => (
                              <div className="text-right text-body-sm-regular tabular-nums">
                                <span className={m.completed > 0 ? "font-medium text-primary" : "text-placeholder"}>
                                  {m.completed}
                                </span>
                              </div>
                            ),
                          },
                        ]}
                        keyExtractor={(m) => m.memberId}
                        tHeadClassName="border-b border-subtle"
                        tHeadTrClassName="divide-x-0"
                        thClassName="text-left font-medium text-placeholder"
                        tBodyTrClassName="divide-x-0 hover:bg-layer-1 transition-colors duration-150"
                        tdClassName="py-3"
                      />
                    </Section>
                    {/* Projects — Plane-native load-more: pages append on scroll
                      (sentinel) or via the fallback row until total is reached. */}
                    <Section label={t("agent_teams_projects_title")}>
                      {projects.length === 0 ? (
                        <EmptyRow
                          assetKey="project"
                          label={t("agent_teams_projects_empty_title")}
                          description={t("agent_teams_projects_empty_hint")}
                        />
                      ) : (
                        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-3">
                          {projects.map((project) => {
                            const href =
                              project.externalProjectId && workspaceSlug
                                ? `/${workspaceSlug}/projects/${project.externalProjectId}/overview`
                                : null;
                            const inner = (
                              <>
                                <div className="flex items-center gap-3">
                                  {/* 项目标识块：名字 hash 取团队墨阶（与团队色块同一
                                    语言），白字 monogram——卡片的第一视觉锚 */}
                                  <span
                                    className="grid size-9 flex-shrink-0 place-items-center rounded-lg text-[14px] font-semibold text-white"
                                    style={{ backgroundColor: teamInk(project.projectName) }}
                                    aria-hidden
                                  >
                                    {project.projectName.slice(0, 1).toUpperCase()}
                                  </span>
                                  <div className="min-w-0">
                                    <div className="truncate text-body-sm-medium text-primary">
                                      {project.projectName}
                                    </div>
                                    {project.workflowName ? (
                                      <div className="text-caption-sm-regular text-tertiary">
                                        {project.workflowName}
                                        {project.workflowVersion != null ? ` v${project.workflowVersion}` : ""}
                                      </div>
                                    ) : (
                                      <div className="text-caption-sm-regular text-placeholder">
                                        {t("agent_teams_project_no_workflow")}
                                      </div>
                                    )}
                                  </div>
                                </div>
                              </>
                            );
                            return href ? (
                              <Link
                                key={project.projectId}
                                href={href}
                                className="rounded-xl border border-subtle bg-canvas p-4 transition-all duration-150 hover:-translate-y-0.5 hover:border-[rgb(0_0_0_/_16%)]"
                              >
                                {inner}
                              </Link>
                            ) : (
                              <div key={project.projectId} className="rounded-xl border border-subtle bg-canvas p-4">
                                {inner}
                              </div>
                            );
                          })}
                        </div>
                      )}
                    </Section>

                    {/* 底部留白锚点：flex 子元素的 padding-bottom 在部分滚动
                        容器里会被裁掉，spacer 保证页面下边距稳定存在。 */}
                    <div className="h-2 shrink-0" aria-hidden />
                  </div>
                  {/* 右栏：静态团队信息。无灰块——小节标题 + 文本 + 文字按钮，
                      与左列的白纸语言一致。 */}
                  <aside className="hidden w-60 flex-shrink-0 flex-col gap-7 lg:flex">
                    <div className="flex flex-col gap-2">
                      <div className="text-[11px] font-semibold tracking-[0.08em] text-placeholder uppercase">
                        {t("agent_teams_rail_about")}
                      </div>
                      <p className="m-0 text-[13px] leading-6 text-secondary">
                        {data.team.objective ?? t("agent_teams_rail_no_objective")}
                      </p>
                    </div>
                    <div className="flex flex-col gap-2">
                      <div className="text-[11px] font-semibold tracking-[0.08em] text-placeholder uppercase">
                        {t("agent_teams_rail_properties")}
                      </div>
                      <div className="flex items-baseline justify-between gap-2 text-[13px]">
                        <span className="text-tertiary">{t("agent_teams_rail_created_by")}</span>
                        <span className="truncate text-secondary">{data.team.createdBy ?? "—"}</span>
                      </div>
                      <div className="flex items-baseline justify-between gap-2 text-[13px]">
                        <span className="text-tertiary">{t("agent_teams_rail_created_at")}</span>
                        <span className="text-secondary">{calculateTimeAgo(data.team.createdAt)}</span>
                      </div>
                    </div>
                    {data.team.status !== "archived" ? (
                      <div className="flex flex-col gap-1">
                        <div className="text-[11px] font-semibold tracking-[0.08em] text-placeholder uppercase">
                          {t("agent_teams_rail_quick_actions")}
                        </div>
                        {canManage ? (
                          <button
                            type="button"
                            onClick={() => {
                              setActionErrorKey("");
                              setAddMemberOpen(true);
                            }}
                            className="flex items-center gap-2 rounded-md px-2 py-1.5 text-[13px] text-secondary transition-colors hover:bg-layer-1 hover:text-primary"
                          >
                            <UserPlus className="size-3.5" aria-hidden />
                            {t("agent_teams_add_member_title")}
                          </button>
                        ) : null}
                      </div>
                    ) : null}
                  </aside>
                </div>
              </>
            )}
          </div>
        </ContentWrapper>
      </div>

      {/* 设置/加成员模态（设计 §4） */}
      {data ? (
        <>
          <AddMemberModal
            isOpen={addMemberOpen}
            handleClose={() => setAddMemberOpen(false)}
            workspaceSlug={workspaceSlug ?? ""}
            teamId={teamId}
            onAdded={() => void loadTeam()}
          />
          <TeamSettingsModal
            isOpen={settingsOpen}
            handleClose={() => setSettingsOpen(false)}
            name={data.team.name}
            objective={data.team.objective ?? ""}
            saving={actionBusy}
            errorKey={actionErrorKey}
            onSave={(patch) => {
              void (async () => {
                setActionBusy(true);
                setActionErrorKey("");
                try {
                  await orchestrationService.updateTeam(workspaceSlug!, teamId, {
                    name: patch.name || undefined,
                    objective: patch.objective || undefined,
                  });
                  setSettingsOpen(false);
                  await loadTeam();
                } catch (error) {
                  if (/\[AGENT_TEAM_NAME_CONFLICT\]/.test((error as Error).message ?? "")) {
                    setActionErrorKey("agent_teams_create_name_conflict");
                  } else {
                    setActionErrorKey("agent_teams_action_failed");
                  }
                } finally {
                  setActionBusy(false);
                }
              })();
            }}
          />
        </>
      ) : null}
    </>
  );
}

export default observer(WorkspaceAgentTeamDetailPage);
