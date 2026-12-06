/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

export type IntakeStateGroup = "triage";

export type StateGroup = "backlog" | "unstarted" | "started" | "completed" | "cancelled";

export type StateIconSize = "xs" | "sm" | "md" | "lg" | "xl";

export const STATE_GROUP_COLORS: {
  [key in StateGroup]: string;
} = {
  backlog: "#6F6F76",
  unstarted: "#636B9E",
  started: "#A3803A",
  completed: "#4C8A63",
  cancelled: "#AB4F48",
};

export const INTAKE_STATE_GROUP_COLORS: { [key in IntakeStateGroup]: string } = { triage: "#3F3F46" };

export function getStateIconSize(size: StateIconSize): string {
  switch (size) {
    case "xs":
      return "10px";
    case "sm":
      return "12px";
    case "md":
      return "14px";
    case "lg":
      return "16px";
    case "xl":
      return "18px";
  }
}
