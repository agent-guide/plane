/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { observer } from "mobx-react";

import { useTranslation } from "@plane/i18n";
import { AddOutline } from "@makeplane/propel/icons";
import { Row } from "@plane/blocks/layout";
import type { TQuickAddIssueButton } from "../root";

export const ListQuickAddIssueButton = observer(function ListQuickAddIssueButton(props: TQuickAddIssueButton) {
  const { onClick, isEpic = false } = props;
  const { t } = useTranslation();
  return (
    <Row
      /* 快捷新建行 = 幽灵行（12-04）：静默态 tertiary 退后（图标+文字同灰阶），
         hover 才提墨 + 水洗——与行 hover 同语言，不再常驻 primary 抢注意力；
         py-2.5 对齐 44px 行节奏（原 py-3 偏松） */
      className="flex w-full cursor-pointer items-center gap-2 bg-layer-transparent py-2.5 text-tertiary transition-colors hover:bg-layer-transparent-hover hover:text-primary"
      onClick={onClick}
    >
      <AddOutline className="h-3.5 w-3.5" />
      {/* 12px（12-04 拍板）：行标题 13、动作入口行降一档——比正文小、比 caption 11 大，
          与列头 12/600 同档；三档制无此档，属分组头/快捷行一族的辅助档 */}
      <span className="text-[12px] font-medium">{isEpic ? t("epic.new") : t("issue.new")}</span>
    </Row>
  );
});
