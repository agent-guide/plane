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
  disabled,
}: {
  value: string;
  placeholder: string;
  options: Array<{ id: string; name: string }>;
  onChange: (value: string) => void;
  disabled?: boolean;
}) {
  return (
    // 触发器默认 `w-fit`（随内容撑），长选项名（如「名字 (分类)」）会把父面板撑开；
    // 这里强制 `!w-full` 填满容器 + 内层 `min-w-0 truncate` 截断——所有调用点
    // （工作流画布/团队绑定/会话）统一为「填满 + 省略号」，不随内容变宽（2026-12-06）。
    <div className="w-full min-w-0">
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
        disabled={disabled}
      >
        {/* select-2xl（40px）= 输入件档，与画布 ui-compat Input sm(h-10=40px) 同高；
            2xl 档默认 body-md（16px 标题档文字）用 text-body-sm-regular 覆盖回 13px——
            高度走两档制、字号走 12-04 全站一档 13（2026-12-06） */}
        <Select.Trigger<{ id: string; name: string }> variant="select-2xl" className="!w-full text-body-sm-regular">
          {(selected) => <span className="min-w-0 truncate">{selected[0] ? selected[0].name : placeholder}</span>}
        </Select.Trigger>
      </Select>
    </div>
  );
}
