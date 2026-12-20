/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

export type TStateGroups = "backlog" | "unstarted" | "started" | "completed" | "cancelled";

export interface IState {
  readonly id: string;
  /** Agent Teams extension：执行状态落点标签（waiting_human 等）——编排域
   * 按此寻址打标；带标签态禁删（UI 提示与后端 409 守卫）。 */
  external_id?: string | null;
  /** Archived statuses cannot be chosen for new work; existing cards and their
   *  column stay visible until the cards are moved. */
  archived_at?: string | null;
  is_archived?: boolean;
  /** Execution status this State carries for team workflows (running, waiting_human, …), if any. */
  workflow_role?: string | null;
  /** 设置页用：多少工作项、多少流程的多少步骤在用这个状态。 */
  usage?: { issue_count: number; workflow_count: number; step_count: number };
  color: string;
  default: boolean;
  description: string;
  group: TStateGroups;
  name: string;
  project_id: string;
  sequence: number;
  workspace_id: string;
  order: number;
}

export interface IStateLite {
  color: string;
  group: TStateGroups;
  id: string;
  name: string;
}

export interface IStateResponse {
  [key: string]: IState[];
}

export type TStateOperationsCallbacks = {
  createState: (data: Partial<IState>) => Promise<IState>;
  updateState: (stateId: string, data: Partial<IState>) => Promise<IState | undefined>;
  deleteState: (stateId: string) => Promise<void>;
  moveStatePosition: (stateId: string, data: Partial<IState>) => Promise<void>;
  markStateAsDefault: (stateId: string) => Promise<void>;
};

/** Everything the lifecycle dialogs need to explain a State before changing it. */
export type TStateReferences = {
  issue_count: number;
  archived_issue_count: number;
  published_workflows: {
    workflow_id: string;
    workflow_name: string;
    version_id: string;
    version: number;
    status: string;
  }[];
  active_executions: { execution_id: string; issue_id: string }[];
  migration_count: number;
  runtime_role: string | null;
  is_default: boolean;
  can_archive: boolean;
  can_delete: boolean;
};

export type TStateIssueMigrationResult = {
  id: string;
  source_state_id: string;
  target_state_id: string;
  issue_ids: string[];
};
