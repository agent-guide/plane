/**
 * Copyright © 2026 agent-guide contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE.txt file in the repository root for details.
 *
 * 面向用户的语义化日期显示（概念稿 kanban-final .m 规格）：今日/明日直说、
 * 逾期给天数、其余「{date} 截止」。与上游 DateSelect 同一外壳（DateSelectShell
 * + Calendar），仅替换触发器文案的计算——日历交互/无障碍行为零改动。
 * 文案走 i18n `dates` 命名空间（22 语言全量）；数字日期按界面语言本地化
 * （上游 renderFormattedDate 无 locale、恒英文，混排在中文界面里是 i18n 缺陷）。
 */
import { useState } from "react";
import { differenceInCalendarDays, format } from "date-fns";
import { enUS, zhCN, zhTW, ja, ko, de, fr, es, it, ptBR, ru, uk, tr, nl, pl, cs, sk, ro, bg, id, vi, ka } from "date-fns/locale";
// plane imports
import { useTranslation } from "@plane/i18n";
import { Calendar } from "@makeplane/propel/components/calendar";
import { cn } from "@plane/utils";
import { DateSelectShell, buildDisabledMatchers } from "@plane/blocks/property-select";
import type { DateSelectCommonProps, WeekStart } from "@plane/blocks/property-select";

/** i18n 语言 → date-fns locale + 数字日期 token（非字母语言用本地习惯写法）。 */
const DATE_LOCALES: Record<string, { locale: Locale; token: string }> = {
  "en":     { locale: enUS,  token: "MMM d" },
  "zh-CN":  { locale: zhCN,  token: "M月d日" },
  "zh-TW":  { locale: zhTW,  token: "M月d日" },
  "ja":     { locale: ja,    token: "M月d日" },
  "ko":     { locale: ko,    token: "M월 d일" },
  "de":     { locale: de,    token: "d. MMM" },
  "fr":     { locale: fr,    token: "d MMM" },
  "es":     { locale: es,    token: "d MMM" },
  "it":     { locale: it,    token: "d MMM" },
  "pt-BR":  { locale: ptBR,  token: "d MMM" },
  "ru":     { locale: ru,    token: "d MMM" },
  "ua":     { locale: uk,    token: "d MMM" },
  "tr-TR":  { locale: tr,    token: "d MMM" },
  "nl":     { locale: nl,    token: "d MMM" },
  "pl":     { locale: pl,    token: "d MMM" },
  "cs":     { locale: cs,    token: "d MMM" },
  "sk":     { locale: sk,    token: "d MMM" },
  "ro":     { locale: ro,    token: "d MMM" },
  "bg":     { locale: bg,    token: "d MMM" },
  "id":     { locale: id,    token: "d MMM" },
  "vi-VN":  { locale: vi,    token: "d MMM" },
  "ka-ge":  { locale: ka,    token: "d MMM" },
};

/** 按界面语言本地化的数字日期（如 zh「11月30日」/ en「Nov 30」）。 */
function useLocalizedDate() {
  const { currentLocale } = useTranslation();
  const lang = currentLocale ?? "en";
  const cfg = DATE_LOCALES[lang] ?? DATE_LOCALES[lang.split("-")[0]] ?? DATE_LOCALES.en;
  return (date: Date) => format(date, cfg.token, { locale: cfg.locale });
}

type SemanticDateSelectProps = Omit<DateSelectCommonProps, "formatToken"> & {
  value: Date | null;
  onChange: (date: Date | null) => void;
};

/** 语义化触发器文案：今日（带非零时刻）/ 明日 / 逾期 N 天 / {date} 截止。 */
function useSemanticDateLabel(value: Date | null, placeholder: string, formatDate: (d: Date) => string) {
  const { t } = useTranslation();
  if (!value) return placeholder;
  const days = differenceInCalendarDays(value, new Date());
  if (days === 0) {
    const hasTime = value.getHours() !== 0 || value.getMinutes() !== 0;
    return hasTime
      ? t("today_at", { ns: "dates", time: format(value, "HH:mm") })
      : t("today", { ns: "dates" });
  }
  if (days === 1) return t("tomorrow", { ns: "dates" });
  if (days < 0) return t("overdue_days", { ns: "dates", days: -days });
  const dateText = value.getFullYear() === new Date().getFullYear() ? formatDate(value) : `${formatDate(value)} ${format(value, "yyyy")}`;
  return t("due_on", { ns: "dates", date: dateText });
}

export function SemanticDateSelect(props: SemanticDateSelectProps) {
  const { value, onChange, placeholder = "", minDate, maxDate, weekStartsOn, defaultMonth, disabled, clearable = false, onClose, className, ...rest } = props;
  const [isOpen, setIsOpen] = useState(props.defaultOpen ?? false);
  const { t } = useTranslation();
  const formatDate = useLocalizedDate();
  const label = useSemanticDateLabel(value, placeholder, formatDate);

  const handleOpenChange = (open: boolean) => {
    setIsOpen(open);
    if (!open) onClose?.();
  };
  const disabledMatchers = buildDisabledMatchers(minDate, maxDate);

  return (
    <DateSelectShell
      {...rest}
      disabled={disabled}
      minDate={minDate}
      maxDate={maxDate}
      clearable={clearable}
      weekStartsOn={weekStartsOn as WeekStart | undefined}
      defaultMonth={defaultMonth}
      placeholder={placeholder}
      isOpen={isOpen}
      onOpenChange={handleOpenChange}
      /* 有值与占位的状态区分（概念稿：有值的日期是「内容」次级黑，占位是弱灰） */
      className={cn(value ? "text-secondary" : "text-placeholder", className)}
      label={label}
      isEmpty={!value}
      tooltipContent={value ? format(value, "yyyy-MM-dd") : ""}
      canClear={clearable && value !== null}
      onClear={() => {
        onChange(null);
        handleOpenChange(false);
      }}
    >
      <Calendar
        mode="single"
        selected={value ?? undefined}
        defaultMonth={value ?? defaultMonth}
        disabled={disabledMatchers}
        weekStartsOn={weekStartsOn}
        onSelect={(date) => {
          if (!date && !clearable) return;
          onChange(date ?? null);
          handleOpenChange(false);
        }}
      />
    </DateSelectShell>
  );
}
