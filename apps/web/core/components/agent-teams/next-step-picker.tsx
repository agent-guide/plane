/**
 * Copyright © 2026 agent-guide contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 *
 * 选下一步：确认人从接下来可以走的几步里选一条或几条。
 * 多选复用属性面板 Checkbox；单选复用完整 RadioGroupFieldOption，不自行拼接外圈与中心点。
 */
import { useEffect, useId, useRef } from "react";
import type { ReactNode } from "react";
import { Field } from "@makeplane/propel/components/field";
import { RadioGroup } from "@makeplane/propel/components/radio";
import { RadioGroupFieldOption } from "@makeplane/propel/components/radio-group-field";
import { Checkbox } from "@/core/ui-compat";

type StepOption = { label: string; value: string };

type Props = {
  options: StepOption[];
  selectionMode: "single" | "multiple";
  value: string[];
  onChange: (value: string[]) => void;
  disabled?: boolean;
  /** 未选就点了批准：显示提示，并把焦点交回第一个选项。 */
  invalid?: boolean;
  requiredMessage: string;
  /** 已选方向的补充内容摘要；不是嵌套在选项标签里的交互控件。 */
  renderContent?: (option: StepOption, checked: boolean) => ReactNode;
  /** 已选方向首行右侧的独立操作入口，与方向标签并列但不嵌套。 */
  renderAction?: (option: StepOption, checked: boolean) => ReactNode;
};

export function NextStepPicker({
  options,
  selectionMode,
  value,
  onChange,
  disabled = false,
  invalid = false,
  requiredMessage,
  renderContent,
  renderAction,
}: Props) {
  const name = useId();
  const firstCheckbox = useRef<HTMLInputElement | null>(null);
  const firstRadio = useRef<HTMLElement | null>(null);
  const multiple = selectionMode === "multiple";

  useEffect(() => {
    if (!invalid) return;
    if (multiple) firstCheckbox.current?.focus();
    else firstRadio.current?.focus();
  }, [invalid, multiple]);

  const error = invalid ? (
    <p className="text-12 text-danger-primary" role="alert">
      {requiredMessage}
    </p>
  ) : null;

  if (!multiple) {
    return (
      <Field>
        <RadioGroup
          density="comfortable"
          aria-label={requiredMessage}
          aria-invalid={invalid || undefined}
          value={value[0] ?? ""}
          onValueChange={(selected) => onChange([selected])}
          disabled={disabled}
        >
          {options.map((option, index) => {
            const checked = value.includes(option.value);
            return (
              <div key={option.value} className="rounded-md border border-subtle bg-layer-1 text-13">
                <div className="flex items-stretch">
                  <div className="min-w-0 flex-1">
                    <RadioGroupFieldOption
                      ref={index === 0 ? firstRadio : undefined}
                      value={option.value}
                      label={option.label}
                      size="md"
                      disabled={disabled}
                    />
                  </div>
                  {renderAction?.(option, checked)}
                </div>
                {renderContent?.(option, checked)}
              </div>
            );
          })}
        </RadioGroup>
        {error}
      </Field>
    );
  }

  return (
    <div className="grid gap-2" role="group">
      {options.map((option, index) => {
        const checked = value.includes(option.value);
        return (
          <div key={option.value} className="rounded-md border border-subtle bg-layer-1 text-13">
            <div className="flex items-stretch">
              <label className="flex min-w-0 flex-1 cursor-pointer items-center gap-2 px-3 py-2">
                <Checkbox
                  ref={index === 0 ? firstCheckbox : undefined}
                  name={name}
                  checked={checked}
                  disabled={disabled}
                  aria-invalid={invalid || undefined}
                  onChange={() =>
                    onChange(checked ? value.filter((item) => item !== option.value) : [...value, option.value])
                  }
                />
                <span className="min-w-0">{option.label}</span>
              </label>
              {renderAction?.(option, checked)}
            </div>
            {renderContent?.(option, checked)}
          </div>
        );
      })}
      {error}
    </div>
  );
}
