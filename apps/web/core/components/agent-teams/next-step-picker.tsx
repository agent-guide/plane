/**
 * Copyright © 2026 agent-guide contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 *
 * 选下一步：确认人从接下来可以走的几步里选一条或几条。
 * 人工确认单（勾选了「由审批人选下一步」）与「选择下一步」确认单共用，
 * 收件箱详情与工作卡执行面板同源。原生单选/勾选框，键盘与读屏可直接操作。
 */
import { useId, useRef } from "react";
import type { RefObject } from "react";

type Props = {
  options: Array<{ label: string; value: string }>;
  selectionMode: "single" | "multiple";
  value: string[];
  onChange: (value: string[]) => void;
  disabled?: boolean;
  /** 未选就点了批准：显示提示，并把焦点交回第一个选项。 */
  invalid?: boolean;
  requiredMessage: string;
  /** 指向第一个选项的输入框，供「请选择下一步」把焦点移过去。 */
  firstInputRef?: RefObject<HTMLInputElement | null>;
};

export function NextStepPicker({
  options,
  selectionMode,
  value,
  onChange,
  disabled = false,
  invalid = false,
  requiredMessage,
  firstInputRef,
}: Props) {
  // name 让单选在同一组里互斥；useId 保证同页多张确认单互不影响。
  const name = useId();
  const localFirst = useRef<HTMLInputElement | null>(null);
  const multiple = selectionMode === "multiple";
  return (
    <div className="grid gap-2" role={multiple ? "group" : "radiogroup"}>
      {options.map((option, index) => {
        const checked = value.includes(option.value);
        return (
          <label
            key={option.value}
            className="flex cursor-pointer items-center gap-2 rounded-md border border-subtle bg-layer-1 px-3 py-2 text-13"
          >
            <input
              ref={index === 0 ? (firstInputRef ?? localFirst) : undefined}
              type={multiple ? "checkbox" : "radio"}
              name={name}
              checked={checked}
              disabled={disabled}
              aria-invalid={invalid || undefined}
              onChange={() =>
                onChange(
                  multiple
                    ? checked
                      ? value.filter((item) => item !== option.value)
                      : [...value, option.value]
                    : [option.value]
                )
              }
            />
            <span>{option.label}</span>
          </label>
        );
      })}
      {invalid ? (
        <p className="text-12 text-danger-primary" role="alert">
          {requiredMessage}
        </p>
      ) : null}
    </div>
  );
}
