/**
 * Copyright © 2026 agent-guide contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE.txt file in the repository root for details.
 *
 * Agent Teams extension — shared form select.
 * 2026-12-01 组件统一：迁移到平台标准 Select（@plane/blocks/select，
 * 与项目设置网络/时区字段同款），替换 ui-compat 老 CustomSelect——
 * 老组件 11px/28px 透明底形态与全站标准 chrome 不一致。
 * 对外 API（value/placeholder/options/onChange）不变，调用点零改动。
 */
import { Select } from "@plane/blocks/select";

export function FormSelect({
  value,
  placeholder,
  options,
  onChange,
}: {
  value: string;
  placeholder: string;
  options: Array<{ id: string; name: string }>;
  onChange: (value: string) => void;
}) {
  return (
    <Select<{ id: string; name: string }>
      getValues={() => options}
      value={options.find((o) => o.id === value) ?? null}
      /* Select 单选 onChange 回调的是选项 id 字符串（getOptionValue 返回值），
         不是选项对象——此前写 option?.id 恒为 undefined，所有调用点
         （工作流节点/团队绑定/会话模型选择）选完都不生效（2026-12-01 修复）。 */
      onChange={(optionId) => onChange(optionId ?? "")}
      getOptionValue={(option) => option.id}
      getOptionLabel={(option) => option.name}
      placeholder={placeholder}
      showSearch={false}
      pinSelected={false}
      estimateItemSize={40}
    >
      <Select.Trigger<{ id: string; name: string }> variant="select-2xl">
        {(selected) => <span className="truncate">{selected[0] ? selected[0].name : placeholder}</span>}
      </Select.Trigger>
    </Select>
  );
}
