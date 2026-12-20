/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

// services
import { API_BASE_URL } from "@plane/constants";
import type { IIntakeState, IState, TStateIssueMigrationResult, TStateReferences } from "@plane/types";
import { APIService } from "@/services/api.service";
// helpers
// types

export class ProjectStateService extends APIService {
  constructor() {
    super(API_BASE_URL);
  }

  async createState(workspaceSlug: string, projectId: string, data: any): Promise<IState> {
    return this.post(`/api/workspaces/${workspaceSlug}/projects/${projectId}/states/`, data)
      .then((response) => response?.data)
      .catch((error) => {
        throw error?.response;
      });
  }

  async markDefault(workspaceSlug: string, projectId: string, stateId: string): Promise<void> {
    return this.post(`/api/workspaces/${workspaceSlug}/projects/${projectId}/states/${stateId}/mark-default/`, {})
      .then((response) => response?.data)
      .catch((error) => {
        throw error?.response;
      });
  }

  async getStates(workspaceSlug: string, projectId: string): Promise<IState[]> {
    return this.get(`/api/workspaces/${workspaceSlug}/projects/${projectId}/states/`)
      .then((response) => response?.data)
      .catch((error) => {
        throw error?.response?.data;
      });
  }

  async getIntakeState(workspaceSlug: string, projectId: string): Promise<IIntakeState> {
    return this.get(`/api/workspaces/${workspaceSlug}/projects/${projectId}/intake-state/`)
      .then((response) => response?.data)
      .catch((error) => {
        throw error?.response?.data;
      });
  }

  async getState(workspaceSlug: string, projectId: string, stateId: string): Promise<any> {
    return this.get(`/api/workspaces/${workspaceSlug}/projects/${projectId}/states/${stateId}/`)
      .then((response) => response?.data)
      .catch((error) => {
        throw error?.response?.data;
      });
  }

  async updateState(workspaceSlug: string, projectId: string, stateId: string, data: IState): Promise<any> {
    return this.put(`/api/workspaces/${workspaceSlug}/projects/${projectId}/states/${stateId}/`, data)
      .then((response) => response?.data)
      .catch((error) => {
        throw error?.response;
      });
  }

  async patchState(workspaceSlug: string, projectId: string, stateId: string, data: Partial<IState>): Promise<any> {
    return this.patch(`/api/workspaces/${workspaceSlug}/projects/${projectId}/states/${stateId}/`, data)
      .then((response) => response?.data)
      .catch((error) => {
        throw error?.response?.data;
      });
  }

  async deleteState(workspaceSlug: string, projectId: string, stateId: string): Promise<any> {
    return this.delete(`/api/workspaces/${workspaceSlug}/projects/${projectId}/states/${stateId}/`)
      .then((response) => response?.data)
      .catch((error) => {
        throw error?.response;
      });
  }

  /** What still depends on a State: cards, published workflow versions, running executions. */
  async getStateReferences(workspaceSlug: string, projectId: string, stateId: string): Promise<TStateReferences> {
    return this.get(`/api/workspaces/${workspaceSlug}/projects/${projectId}/states/${stateId}/references/`)
      .then((response) => response?.data)
      .catch((error) => {
        throw error?.response;
      });
  }

  /** Give a missing execution status role to an ordinary Status (the explicit repair for a lost role). */
  async assignStateRole(workspaceSlug: string, projectId: string, stateId: string, role: string): Promise<IState> {
    return this.post(`/api/workspaces/${workspaceSlug}/projects/${projectId}/states/${stateId}/assign-role/`, { role })
      .then((response) => response?.data)
      .catch((error) => {
        throw error?.response;
      });
  }

  /** Hand the execution status role to another State of the same lifecycle group. Cards stay put. */
  async moveStateRole(
    workspaceSlug: string,
    projectId: string,
    stateId: string,
    replacementStateId: string
  ): Promise<{ source_state: IState; replacement_state: IState }> {
    return this.post(`/api/workspaces/${workspaceSlug}/projects/${projectId}/states/${stateId}/move-role/`, {
      replacement_state_id: replacementStateId,
    })
      .then((response) => response?.data)
      .catch((error) => {
        throw error?.response;
      });
  }

  /** Stop offering a State for new work while its cards and history stay readable. */
  async archiveState(workspaceSlug: string, projectId: string, stateId: string): Promise<IState> {
    return this.post(`/api/workspaces/${workspaceSlug}/projects/${projectId}/states/${stateId}/archive/`, {})
      .then((response) => response?.data)
      .catch((error) => {
        throw error?.response;
      });
  }

  /** Move one explicit batch (at most 100) of cards; every batch can be rolled back. */
  async migrateStateIssues(
    workspaceSlug: string,
    projectId: string,
    stateId: string,
    targetStateId: string,
    issueIds: string[]
  ): Promise<TStateIssueMigrationResult> {
    return this.post(`/api/workspaces/${workspaceSlug}/projects/${projectId}/states/${stateId}/migrate-issues/`, {
      target_state_id: targetStateId,
      issue_ids: issueIds,
    })
      .then((response) => response?.data)
      .catch((error) => {
        throw error?.response;
      });
  }

  /** One page (up to 100) of the cards a State still holds, oldest first. */
  async getStateWorkItems(
    workspaceSlug: string,
    projectId: string,
    stateId: string,
    after?: { sequence_id: number; id: string } | null
  ): Promise<{
    work_items: { id: string; sequence_id: number; name: string }[];
    next_cursor: { sequence_id: number; id: string } | null;
  }> {
    const cursor = after ? `?after=${encodeURIComponent(JSON.stringify(after))}` : "";
    return this.get(`/api/workspaces/${workspaceSlug}/projects/${projectId}/states/${stateId}/work-items/${cursor}`)
      .then((response) => response?.data)
      .catch((error) => {
        throw error?.response;
      });
  }

  async rollbackStateMigration(
    workspaceSlug: string,
    projectId: string,
    migrationId: string
  ): Promise<{ restored_issue_ids: string[]; skipped_issue_ids: string[] }> {
    return this.post(
      `/api/workspaces/${workspaceSlug}/projects/${projectId}/state-migrations/${migrationId}/rollback/`,
      {}
    )
      .then((response) => response?.data)
      .catch((error) => {
        throw error?.response;
      });
  }

  async getWorkspaceStates(workspaceSlug: string): Promise<IState[]> {
    return this.get(`/api/workspaces/${workspaceSlug}/states/`)
      .then((response) => response?.data)
      .catch((error) => {
        throw error?.response?.data;
      });
  }
}
