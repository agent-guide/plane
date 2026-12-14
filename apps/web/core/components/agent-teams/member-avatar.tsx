/**
 * Copyright © 2026 agent-guide contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE.txt file in the repository root for details.
 *
 * Agent Teams extension — 成员头像（2026-12-14 终态：每个数字员工一张脸）。
 * agent = 吉祥物（实色剪影 + 一对白眼睛；形状与颜色按名字固定分配）；
 * human = 淡灰底 + 墨字 monogram。决策逻辑抽为纯函数 memberAvatarSpec
 * （规则层单测约定，与 agent-turn-trace 同款）；组件只做渲染。
 */
import { useTranslation } from "@plane/i18n";
import {
  AGENT_FACE_SHAPES,
  memberAvatarSpec,
  memberKindLabelKey,
  teamInk,
  type AgentFace,
  type AvatarMember,
  type AvatarSize,
} from "./avatar-identity";

export type { AvatarMember, AvatarSize } from "./avatar-identity";

/** 数字员工的吉祥物脸：24×24 viewBox，随容器尺寸缩放（容器给定宽高）。 */
export function AgentFaceGlyph({ face }: { face: AgentFace }) {
  const shape = AGENT_FACE_SHAPES.find((s) => s.id === face.shapeId) ?? AGENT_FACE_SHAPES[0];
  const { cy, w, h, gap } = shape.eye;
  const y = cy - h / 2;
  return (
    // !size-full：脸必须撑满头像容器。主题层有一条毯式规则
    // `#main-sidebar aside svg {15px}`（本意统一导航行首图标）会连头像一起
    // 命中，把 28px 框里的脸压成 15px——优先级高于组件类，只能在此声明。
    <svg className="!size-full" viewBox="0 0 24 24" aria-hidden>
      <path d={shape.d} fill={face.color} stroke={face.color} strokeWidth={shape.stroke} strokeLinejoin="round" />
      <rect x={12 - gap / 2 - w / 2} y={y} width={w} height={h} rx={w / 2} fill="#fff" />
      <rect x={12 + gap / 2 - w / 2} y={y} width={w} height={h} rx={w / 2} fill="#fff" />
    </svg>
  );
}

export function MemberAvatar({ member, size = "md" }: { member: AvatarMember; size?: AvatarSize }) {
  const { t } = useTranslation();
  const spec = memberAvatarSpec(member, size);
  return (
    <span className={spec.className} style={spec.style} title={t(memberKindLabelKey(member.kind))}>
      {spec.variant === "mascot" && spec.face ? (
        <AgentFaceGlyph face={spec.face} />
      ) : (
        <span className={spec.monogramClassName}>{spec.monogram}</span>
      )}
    </span>
  );
}

/** 团队色标（与侧栏团队菜单/团队横幅同源：名字 hash 取墨色 + 白字 + 方形圆角）。 */
export function TeamAvatar({ name }: { name: string }) {
  return (
    <span
      className="grid size-7 flex-shrink-0 place-items-center rounded-full text-caption-sm-medium font-bold text-white"
      style={{ backgroundColor: teamInk(name) }}
      aria-hidden
    >
      {(name || "?").slice(0, 1).toUpperCase()}
    </span>
  );
}
