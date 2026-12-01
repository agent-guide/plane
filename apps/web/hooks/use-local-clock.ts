/**
 * Copyright © 2026 agent-guide contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 *
 * 「此刻」的本地化展示（问候语 + 日期时间行）——问候与钟表共用同一套规则，
 * 避免两处各自计算再次漂移。
 *
 * 时区规范（2026-12-01 定案）：
 * - 「现在」类展示一律用**设备时区**（不传 timeZone）。设备时区是用户此刻
 *   物理处境的唯一可信来源，随旅行与 DST 自动正确；
 * - 用户资料里的 user_timezone 是**排期偏好**（默认 UTC），只用于明确标注时区
 *   的场合（如个人资料页的「10:04 UTC」），不用于问候与时钟；
 * - 同一行内的星期/日期/时间必须同一时区，否则跨午夜会出现日期与时间错位。
 */
import { useMemo } from "react";
import { useTranslation } from "@plane/i18n";
// hooks
import { useCurrentTime } from "@/hooks/use-current-time";

export type TGreetingPeriod = "morning" | "afternoon" | "evening";

/** i18n 语言码含非 BCP-47 值（"ua" / "ka-ge"），直接交给 Intl 会抛 RangeError。 */
export function resolveIntlLocale(language?: string): string | undefined {
  if (!language) return undefined;
  try {
    // 构造即校验：非法 tag 抛 RangeError；返回值无需使用
    return Intl.DateTimeFormat.supportedLocalesOf([language]).length > 0 ? language : undefined;
  } catch {
    return undefined;
  }
}

export const useLocalClock = (): { greeting: TGreetingPeriod; dateTimeLine: string } => {
  const { currentTime } = useCurrentTime();
  const { currentLocale } = useTranslation();
  const locale = resolveIntlLocale(currentLocale);

  return useMemo(() => {
    // 时段判定固定用 24 小时制数字；展示按语言习惯（en-US 12 小时、zh-CN 24 小时）。
    // 注意：中文等语言的 numeric 小时会带字（"5时"），必须取 formatToParts 的
    // hour 段，直接 Number(整串) 会得到 NaN → 时段判断永远落 evening。
    const hourPart = new Intl.DateTimeFormat(locale, { hour: "numeric", hourCycle: "h23" })
      .formatToParts(currentTime)
      .find((part) => part.type === "hour")?.value;
    const hour = Number(hourPart ?? 0);
    const greeting: TGreetingPeriod = hour < 12 ? "morning" : hour < 18 ? "afternoon" : "evening";

    const dateTimeLine = new Intl.DateTimeFormat(locale, {
      weekday: "long",
      month: "short",
      day: "numeric",
      hour: "2-digit",
      minute: "2-digit",
    }).format(currentTime);

    return { greeting, dateTimeLine };
  }, [currentTime, locale]);
};
