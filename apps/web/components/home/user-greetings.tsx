/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

// plane types
import { useTranslation } from "@plane/i18n";
import type { IUser } from "@plane/types";
// plane ui
// hooks
import { useLocalClock } from "@/hooks/use-local-clock";

export interface IUserGreetingsView {
  user: IUser;
}

export function UserGreetingsView(props: IUserGreetingsView) {
  const { user } = props;
  const { t } = useTranslation();
  const { greeting, dateTimeLine } = useLocalClock();

  return (
    <div className="my-6 flex flex-col items-center">
      <h2 className="text-center text-h4-semibold">
        {t(`greeting_${greeting}`)}, {user?.first_name} {user?.last_name}
      </h2>
      <h5 className="flex items-center gap-2 font-medium text-placeholder">
        <div>{greeting === "morning" ? "🌤️" : greeting === "afternoon" ? "🌥️" : "🌙️"}</div>
        <div>{dateTimeLine}</div>
      </h5>
    </div>
  );
}
