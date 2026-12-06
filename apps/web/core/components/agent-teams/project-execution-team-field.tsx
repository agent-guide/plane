/**
 * Copyright © 2026 agent-guide contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE.txt file in the repository root for details.
 *
 * Agent Teams extension — 建项目表单的执行团队选择（2026-11-03 复活，两步绑定
 * 形态：只选团队，流程进项目后再配置）。交互沿 2026-10-13 阶段 4 定案：与
 * 「网络」等原生属性控件同形态（无框 CustomSelect、h-7、bottom-start、
 * noChevron），在 ProjectAttributes 行内并排——不另起带标签的表单块。
 */
import { useEffect, useState } from "react";
import { useTranslation } from "@plane/i18n";
import { Select } from "@plane/blocks/select";
// services
import { orchestrationService, type OrchestrationTeam } from "@/services/agent-teams/orchestration.service";

export function ProjectExecutionTeamField({
  workspaceSlug,
  value,
  onChange,
}: {
  workspaceSlug: string;
  value: string;
  onChange: (teamId: string) => void;
}) {
  const { t } = useTranslation();
  const [teams, setTeams] = useState<OrchestrationTeam[]>([]);
  const [failed, setFailed] = useState(false);

  // 表单挂载即拉团队清单（建项目是低频重操作，一次拉取可接受）
  const loadTeams = () => {
    setFailed(false);
    orchestrationService
      .listTeams(workspaceSlug)
      .then((items: OrchestrationTeam[]) => {
        setTeams(items.filter((tm) => tm.status === "active"));
        return null;
      })
      .catch(() => {
        setFailed(true);
        return null;
      });
  };
  useEffect(loadTeams, [workspaceSlug]);

  const selectedTeam = teams.find((tm) => tm.id === value);

  if (failed) {
    return (
      <div className="flex h-7 flex-shrink-0 items-center gap-2">
        <span className="text-12 text-tertiary">{t("agent_teams_exec_load_failed")}</span>
        <button type="button" className="text-12 text-accent-primary" onClick={loadTeams}>
          {t("agent_teams_exec_retry")}
        </button>
      </div>
    );
  }

  /* 2026-12-01 组件统一：迁移平台标准 Select（同表单「网络」字段款） */
  return (
    <Select<{ id: string; name: string; objective?: string | null }>
      getValues={() => teams}
      value={selectedTeam ?? null}
      /* Select 契约（blocks/select types.ts）：单选 onChange 收到的是**选项的字符串 id**
         （getOptionValue 的返回值），不是选项对象。此前按对象解构 team.id，
         `team` 实为 string → id 为 undefined → 每次点选都写入空值，
         选中态永远不成立（2026-12-01 修复）。 */
      onChange={(teamId) => {
        if (teamId) onChange(teamId);
      }}
      getOptionValue={(team) => team.id}
      getOptionLabel={(team) => team.name}
      placeholder={`${t("agent_teams_exec_pick_team")} *`}
      showSearch={false}
      pinSelected={false}
      estimateItemSize={40}
    >
      <Select.Trigger<{ id: string; name: string; objective?: string | null }>
        // text-body-sm 覆盖 2xl 档默认 body-md(16px)——全站表单文字一档 13（2026-12-06）
        variant="select-2xl"
        className="text-body-sm-regular"
      >
        {(sel) => <span className="truncate">{sel[0] ? sel[0].name : `${t("agent_teams_exec_pick_team")} *`}</span>}
      </Select.Trigger>
    </Select>
  );
}
