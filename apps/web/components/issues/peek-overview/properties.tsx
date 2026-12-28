/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { observer } from "mobx-react";
// local imports
import type { TIssueOperations } from "../issue-detail";
import { IssueDetailSidebarSections } from "../issue-detail/sidebar-sections";

interface IPeekOverviewProperties {
  workspaceSlug: string;
  projectId: string;
  issueId: string;
  disabled: boolean;
  issueOperations: TIssueOperations;
  /** 单列速览：步骤导航由横幅箭头承担，这里不再放流程进度列表。 */
  hideExecutionProgress?: boolean;
}

export const PeekOverviewProperties = observer(function PeekOverviewProperties(props: IPeekOverviewProperties) {
  const { workspaceSlug, projectId, issueId, issueOperations, disabled, hideExecutionProgress = false } = props;

  return (
    <div className="flex w-full flex-col gap-4 py-6">
      <IssueDetailSidebarSections
        workspaceSlug={workspaceSlug}
        projectId={projectId}
        issueId={issueId}
        issueOperations={issueOperations}
        disabled={disabled}
        hideExecutionProgress={hideExecutionProgress}
      />
    </div>
  );
});
