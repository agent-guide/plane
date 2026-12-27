/**
 * Copyright © 2026 agent-guide contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 *
 * 选下一步：确认人从接下来可以走的几步里选一条或几条。
 * 单选与多选使用 Propel 同一 FieldItem 组件族；操作区与选项共享整行状态。
 */
import { useEffect, useId, useRef } from "react";
import type { ReactNode } from "react";
import { CheckboxGroup } from "@makeplane/propel/components/checkbox-group";
import { CheckboxGroupFieldOption } from "@makeplane/propel/components/checkbox-group-field";
import { Field } from "@makeplane/propel/components/field";
import { RadioGroup } from "@makeplane/propel/components/radio";
import { RadioGroupFieldOption } from "@makeplane/propel/components/radio-group-field";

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

const optionRowClass = (disabled: boolean) =>
  `rounded-md border border-subtle bg-layer-1 text-13 transition-colors ${
    disabled ? "" : "hover:bg-layer-transparent-hover"
  } [&_[data-slot=field-item]:hover]:bg-transparent`;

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
  const firstCheckbox = useRef<HTMLElement | null>(null);
  const firstRadio = useRef<HTMLElement | null>(null);
  const multiple = selectionMode === "multiple";

  useEffect(() => {
    if (!invalid) return;
    if (multiple) firstCheckbox.current?.focus();
    else firstRadio.current?.focus();
  }, [invalid, multiple]);

  const error = invalid ? (
    <p className="text-body-xs-regular text-danger-primary" role="alert">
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
              <div key={option.value} className={optionRowClass(disabled)}>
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
    <Field>
      <CheckboxGroup
        density="comfortable"
        aria-label={requiredMessage}
        aria-invalid={invalid || undefined}
        value={value}
        onValueChange={onChange}
        disabled={disabled}
      >
        {options.map((option, index) => {
          const checked = value.includes(option.value);
          return (
            <div key={option.value} className={optionRowClass(disabled)}>
              <div className="flex items-stretch">
                <div className="min-w-0 flex-1">
                  <CheckboxGroupFieldOption
                    ref={index === 0 ? firstCheckbox : undefined}
                    name={name}
                    value={option.value}
                    label={option.label}
                    size="md"
                    disabled={disabled}
                    aria-invalid={invalid || undefined}
                  />
                </div>
                {renderAction?.(option, checked)}
              </div>
              {renderContent?.(option, checked)}
            </div>
          );
        })}
      </CheckboxGroup>
      {error}
    </Field>
  );
}
