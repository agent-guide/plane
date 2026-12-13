/**
 * Copyright © 2026 agent-guide contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE.txt file in the repository root for details.
 *
 * Agent Teams extension — 团队管理模态组（设计 2026-10-19 §2/§4）：
 * 设置（编辑名称/目标）与添加成员（数字员工/人类成员双页签）。仅
 * viewerCanManage 渲染入口；权限判定在服务端，前端只做可见性。
 */
import { useEffect, useState } from "react";
import { useTranslation } from "@plane/i18n";
import { Banner } from "@makeplane/propel/components/banner";
import { Button as PropelButton } from "@makeplane/propel/components/button";
import { EModalPosition, EModalWidth, ModalCore, TextArea } from "@/core/ui-compat";
// 控件统一：表单文本框迁 propel Input（2xl=输入件 40px + 13px 覆盖，2026-12-06）
import { Input as PropelInput, InputGroup } from "@makeplane/propel/components/input";
import { ComboboxField } from "@makeplane/propel/components/combobox-field";
// services
// 数据源切换（阶段 2′）：加成员候选改走编排域（agent=agwmngr 目录代理、
// human=Plane 工作区成员），不再依赖 experts-backend 专家/租户目录
import { orchestrationService } from "@/services/agent-teams/orchestration.service";
import { memberKindLabelKey } from "@/components/agent-teams/avatar-identity";
import { WorkspaceService } from "@/services/workspace.service";

const workspaceService = new WorkspaceService();

export function TeamSettingsModal({
  isOpen,
  handleClose,
  name,
  objective,
  onSave,
  saving,
  errorKey,
}: {
  isOpen: boolean;
  handleClose: () => void;
  name: string;
  objective: string;
  onSave: (patch: { name: string; objective: string }) => void;
  saving: boolean;
  errorKey: string;
}) {
  const { t } = useTranslation();
  const [form, setForm] = useState({ name, objective });
  useEffect(() => {
    if (isOpen) setForm({ name, objective });
  }, [isOpen, name, objective]);
  return (
    <ModalCore isOpen={isOpen} handleClose={handleClose} position={EModalPosition.TOP} width={EModalWidth.SM}>
      <div className="flex flex-col gap-4 p-5">
        <h3 className="text-body-lg-medium m-0 text-primary">{t("agent_teams_settings_title")}</h3>
        {errorKey ? <Banner placement="inline" variant="danger" role="alert" description={t(errorKey)} /> : null}
        <label className="flex flex-col gap-1.5">
          <span className="text-caption-sm-medium text-secondary">{t("agent_teams_create_name_label")}</span>
          <div className="[&_input]:text-body-sm-regular">
            <InputGroup size="2xl">
              <PropelInput
                size="2xl"
                value={form.name}
                onChange={(event) => setForm((prev) => ({ ...prev, name: event.target.value }))}
              />
            </InputGroup>
          </div>
        </label>
        <label className="flex flex-col gap-1.5">
          <span className="text-caption-sm-medium text-secondary">{t("agent_teams_create_objective_label")}</span>
          <TextArea
            mode="primary"
            textAreaSize="sm"
            className="min-h-20 w-full resize-y"
            value={form.objective}
            onChange={(event) => setForm((prev) => ({ ...prev, objective: event.target.value }))}
          />
        </label>
        <div className="flex items-center justify-end gap-2 border-t border-subtle pt-4">
          <PropelButton stretch="auto" variant="secondary" size="lg" onClick={handleClose} label={t("cancel")} />
          <PropelButton
            stretch="auto"
            variant="primary"
            size="lg"
            loading={saving}
            onClick={() => onSave({ name: form.name.trim(), objective: form.objective.trim() })}
            label={t("save")}
          />
        </div>
      </div>
    </ModalCore>
  );
}

type Candidate = { id: string; name: string; hint?: string };

export function AddMemberModal({
  isOpen,
  handleClose,
  workspaceSlug,
  teamId,
  onAdded,
}: {
  isOpen: boolean;
  handleClose: () => void;
  workspaceSlug: string;
  teamId: string;
  onAdded: () => void;
}) {
  const { t } = useTranslation();
  const [kind, setKind] = useState<"agent" | "human">("agent");
  const [role, setRole] = useState("");
  const [candidates, setCandidates] = useState<Candidate[]>([]);
  const [selected, setSelected] = useState("");
  const [loading, setLoading] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  // 存 i18n key：t 每渲染新引用，进 effect 依赖会死循环（既往三次同款教训）。
  const [errorKey, setErrorKey] = useState("");

  useEffect(() => {
    if (!isOpen) return;
    let ignore = false;
    setSelected("");
    // 切页签/重开即清空候选：加载失败（如 agwmngr 503）时残留上一页签的
    // 数据会把人类成员漏进「数字员工」下拉（2026-12-03 修复）
    setCandidates([]);
    // 后端 role 必填：按类型预填常规默认值，可改（描述性字段，暂无派发
    // 语义耦合——admin 表单同款自由文本）。
    setRole(kind === "agent" ? "worker" : "approver");
    setErrorKey("");
    setLoading(true);
    (async () => {
      try {
        let list: Candidate[] = [];
        if (kind === "agent") {
          const catalog = await orchestrationService.listAgentCatalog(workspaceSlug);
          list = catalog.map((entry) => ({ id: entry.id, name: entry.name, hint: entry.description || undefined }));
        } else {
          const members = await workspaceService.fetchWorkspaceMembers(workspaceSlug);
          list = members
            .filter((m) => !m.member.is_bot) // 人类候选排除 agent bot 账号
            .map((m) => ({
              id: m.member.id,
              name: m.member.display_name || m.member.first_name || m.member.email || m.member.id,
              hint: m.member.email,
            }));
        }
        if (!ignore) setCandidates(list);
      } catch {
        if (!ignore) setErrorKey("agent_teams_member_candidates_failed");
      } finally {
        if (!ignore) setLoading(false);
      }
    })();
    return () => {
      ignore = true;
    };
  }, [isOpen, kind, workspaceSlug]);

  const submit = async () => {
    if (!selected) return;
    setSubmitting(true);
    setErrorKey("");
    try {
      if (kind === "agent") {
        await orchestrationService.addMember(workspaceSlug, teamId, {
          kind,
          agentDefinitionId: selected,
          role: role.trim() || "worker",
        });
      } else {
        await orchestrationService.addMember(workspaceSlug, teamId, {
          kind,
          userId: selected,
          role: role.trim() || "approver",
        });
      }
      onAdded();
      handleClose();
    } catch (error) {
      // 错误面契约：code 为结构化属性（不再从 message 文本正则解析）
      const code = (error as { code?: string }).code;
      if (code === "agent_team_member_conflict") {
        setErrorKey("agent_teams_member_conflict");
      } else if ((error as { status?: number }).status === 404) {
        setErrorKey("agent_teams_member_source_missing");
      } else {
        setErrorKey("agent_teams_member_add_failed");
      }
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <ModalCore isOpen={isOpen} handleClose={handleClose} position={EModalPosition.TOP} width={EModalWidth.SM}>
      <div className="flex flex-col gap-4 p-5">
        <h3 className="text-body-lg-medium m-0 text-primary">{t("agent_teams_add_member_title")}</h3>
        {/* 双页签（设计 §2）：数字员工=已发布专家目录；人类成员=租户成员目录 */}
        <div className="grid grid-cols-2 gap-2 rounded-md bg-layer-2 p-1 text-body-sm-regular">
          <button
            type="button"
            onClick={() => setKind("agent")}
            className={`rounded px-3 py-1.5 ${kind === "agent" ? "shadow-sm bg-layer-1 font-medium text-primary" : "text-tertiary"}`}
          >
            {t(memberKindLabelKey("agent"))}
          </button>
          <button
            type="button"
            onClick={() => setKind("human")}
            className={`rounded px-3 py-1.5 ${kind === "human" ? "shadow-sm bg-layer-1 font-medium text-primary" : "text-tertiary"}`}
          >
            {t(memberKindLabelKey("human"))}
          </button>
        </div>
        {errorKey ? <Banner placement="inline" variant="danger" role="alert" description={t(errorKey)} /> : null}
        <span className="flex flex-col gap-1.5">
          {/* 12-03 迁 propel ComboboxField（标准组件库）：弹层宽度默认跟随
              触发器（anchor），超长姓名/邮箱由组件内截断承担，替换 ui-compat
              手搓 CustomSelect 的局部补丁方案 */}
          {loading ? (
            <p className="m-0 py-3 text-center text-body-sm-regular text-tertiary">{t("agent_teams_inbox_loading")}</p>
          ) : (
            <div className="w-full">
              <ComboboxField
                label={t("agent_teams_member_pick_label")}
                placeholder={t("agent_teams_member_pick_placeholder")}
                variant="secondary"
                size="md"
                items={candidates}
                value={selected || null}
                onValueChange={(value) => setSelected(value ?? "")}
                getItemValue={(candidate) => candidate.id}
                getItemLabel={(candidate) => candidate.name}
                getItemProps={(candidate) =>
                  candidate.hint
                    ? {
                        /* 描述进 trailing 槽位须显式限宽+截断：Base UI 的 trailing
                           span 是 shrink-0 且无 truncate，超长描述会横向顶爆行
                           （h-8 单行锁死）→ 名称 truncate 失效、整行错乱 */
                        trailing: (
                          <span className="max-w-40 truncate text-caption-sm-regular text-tertiary">
                            {candidate.hint}
                          </span>
                        ),
                      }
                    : {}
                }
                empty={kind === "agent" ? t("agent_teams_member_no_experts") : t("agent_teams_member_no_humans")}
              />
              {/* 空态成因就地说明（反馈状态规范）：列表内短文案=空态本身，
                  成因/操作紧随其下；不用 toast——toast 会消失，而用户正对着
                  空列表需要它。加载失败另走上方 danger 条，与此互不替代。 */}
              {kind === "agent" && !loading && !errorKey && candidates.length === 0 && (
                <p className="m-0 mt-1.5 text-caption-sm-regular text-tertiary">
                  {t("agent_teams_member_no_experts_hint")}
                </p>
              )}
            </div>
          )}
        </span>
        <label className="flex flex-col gap-1.5">
          <span className="text-caption-sm-medium text-secondary">{t("agent_teams_member_role_label")}</span>
          <div className="[&_input]:text-body-sm-regular">
            <InputGroup size="2xl">
              <PropelInput
                size="2xl"
                value={role}
                onChange={(event) => setRole(event.target.value)}
                placeholder={kind === "agent" ? "worker" : "approver"}
              />
            </InputGroup>
          </div>
        </label>
        <p className="m-0 text-caption-sm-regular text-tertiary">
          {kind === "agent" ? t("agent_teams_member_agent_hint") : t("agent_teams_member_human_hint")}
        </p>
        <div className="flex items-center justify-end gap-2 border-t border-subtle pt-4">
          <PropelButton stretch="auto" variant="secondary" size="lg" onClick={handleClose} label={t("cancel")} />
          <PropelButton
            stretch="auto"
            variant="primary"
            size="lg"
            loading={submitting}
            disabled={!selected}
            onClick={() => void submit()}
            label={t("agent_teams_add_member_title")}
          />
        </div>
      </div>
    </ModalCore>
  );
}
