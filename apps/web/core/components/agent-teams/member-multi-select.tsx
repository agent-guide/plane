/**
 * Copyright © 2026 agent-guide contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 *
 * 可复用成员多选：人工节点候选人与待确认单调整共用同一组件。
 */
import { useMemo, useState } from "react";
import { Icon } from "@makeplane/propel/components/icon";
import { Input, InputGroup } from "@makeplane/propel/components/input";
import { SearchOutline } from "@makeplane/propel/icons";
import { Checkbox } from "@/core/ui-compat";

export type MemberMultiSelectProps = {
  users: Array<{ id: string; name: string }>;
  value: string[];
  onChange: (ids: string[]) => void;
  searchPlaceholder: string;
  emptyLabel: string;
};

export function MemberMultiSelect(props: MemberMultiSelectProps) {
  const { users, value, onChange, searchPlaceholder, emptyLabel } = props;
  const [query, setQuery] = useState("");
  const filtered = useMemo(() => {
    const needle = query.trim().toLocaleLowerCase();
    return needle ? users.filter((u) => u.name.toLocaleLowerCase().includes(needle)) : users;
  }, [query, users]);
  const toggle = (id: string) => onChange(value.includes(id) ? value.filter((item) => item !== id) : [...value, id]);
  return (
    <div className="grid gap-2">
      <div className="[&_input]:text-body-sm-regular">
        <InputGroup size="2xl">
          <Icon icon={SearchOutline} tint="tertiary" size="sm" />
          <Input
            size="2xl"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder={searchPlaceholder}
            aria-label={searchPlaceholder}
          />
        </InputGroup>
      </div>
      <div className="max-h-40 overflow-y-auto rounded-md border border-subtle p-1">
        {filtered.length ? (
          filtered.map((user) => (
            <label
              key={user.id}
              className="flex cursor-pointer items-center gap-2 rounded px-1.5 py-1.5 text-12 hover:bg-layer-1"
            >
              <Checkbox checked={value.includes(user.id)} onChange={() => toggle(user.id)} />
              <span className="truncate">{user.name}</span>
            </label>
          ))
        ) : (
          <p className="px-1.5 py-2 text-12 text-tertiary">{emptyLabel}</p>
        )}
      </div>
    </div>
  );
}
