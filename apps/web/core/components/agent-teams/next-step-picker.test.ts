/** 单选/多选共享同一选项行尺寸，避免方向补充操作出现时视觉分叉。 */
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";

import { NextStepPicker } from "./next-step-picker";

const options = [
  { label: "普通处理", value: "normal" },
  { label: "加急处理", value: "urgent" },
];

function render(selectionMode: "single" | "multiple") {
  return renderToStaticMarkup(
    createElement(NextStepPicker, {
      options,
      selectionMode,
      value: ["normal"],
      onChange: () => {},
      requiredMessage: "请选择下一步",
      renderAction: (_option, checked) =>
        checked ? createElement("button", { type: "button" }, "补充说明或附件") : null,
    })
  );
}

describe("NextStepPicker option row alignment", () => {
  it("uses the same padding and 20px first-line control slot for single and multiple choices", () => {
    const single = render("single");
    const multiple = render("multiple");

    expect(single).toContain("px-2 py-1");
    expect(multiple).toContain("px-2 py-1");
    expect(single).toContain("flex h-5 shrink-0 items-center");
    expect(multiple).toContain("flex h-5 shrink-0 items-center");
    expect(multiple).toContain("text-body-xs-medium");
    expect(multiple).toContain('role="checkbox"');
    expect(multiple).not.toContain("px-3 py-2");
    expect(multiple).toContain("hover:bg-layer-transparent-hover");
    expect(multiple).toContain("[data-slot=field-item]:hover]:bg-transparent");
  });

  it("keeps the selected branch supplement action in both modes", () => {
    expect(render("single").match(/补充说明或附件/g)).toHaveLength(1);
    expect(render("multiple").match(/补充说明或附件/g)).toHaveLength(1);
  });
});
