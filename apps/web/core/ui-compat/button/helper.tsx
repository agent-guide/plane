/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

export type TButtonVariant =
  | "primary"
  | "accent-primary"
  | "outline-primary"
  | "neutral-primary"
  | "link-primary"
  | "danger"
  | "accent-danger"
  | "outline-danger"
  | "link-danger"
  | "tertiary-danger"
  | "link-neutral"
  | "secondary"
  | "error-fill"
  | "error-outline"
  | "tertiary"
  | "ghost"
  | "link";

export type TButtonSizes = "sm" | "md" | "base" | "lg" | "xl";

export interface IButtonStyling {
  [key: string]: {
    default: string;
    hover: string;
    pressed: string;
    disabled: string;
  };
}

enum buttonSizeStyling {
  /* 2026-11-30 二次定尺（密集精确风，对齐 propel --control-* 终尺）：
   * sm 24/r6 · md(base) 28/r8/10px · lg 32/r8/14px/12.5px 文字 */
  sm = `h-6 px-2.5 font-normal text-12 rounded-md flex items-center gap-1.5 whitespace-nowrap transition-all justify-center`,
  base = `h-7 px-2.5 font-normal text-13 rounded-lg flex items-center gap-1.5 whitespace-nowrap transition-all justify-center`,
  md = `h-7 px-2.5 font-normal text-13 rounded-lg flex items-center gap-1.5 whitespace-nowrap transition-all justify-center`,
  lg = `h-8 px-3.5 font-medium text-[12.5px] rounded-lg flex items-center gap-1.5 whitespace-nowrap transition-all justify-center`,
  xl = `h-9 px-4 font-normal text-13 rounded-lg flex items-center gap-1.5 whitespace-nowrap transition-all justify-center`,
}

enum buttonIconStyling {
  base = "h-3.5 w-3.5 flex justify-center items-center overflow-hidden my-0.5 flex-shrink-0",
  sm = "h-3 w-3 flex justify-center items-center overflow-hidden my-0.5 flex-shrink-0",
  md = "h-3.5 w-3.5 flex justify-center items-center overflow-hidden my-0.5 flex-shrink-0",
  lg = "h-4 w-4 flex justify-center items-center overflow-hidden my-0.5 flex-shrink-0",
  xl = "h-4 w-4 flex justify-center items-center overflow-hidden my-0.5 flex-shrink-0 ",
}

export const buttonStyling: IButtonStyling = {
  primary: {
    default: `font-medium text-on-color bg-accent-primary`,
    hover: `hover:bg-accent-primary-hover`,
    pressed: `focus:bg-accent-primary-active`,
    disabled: `cursor-not-allowed !bg-layer-1 !text-on-color-disabled`,
  },
  "accent-primary": {
    default: `bg-accent-primary/20 text-accent-primary`,
    hover: `hover:bg-accent-primary/10 hover:text-accent-secondary`,
    pressed: `focus:bg-accent-primary/10`,
    disabled: `cursor-not-allowed !text-accent-primary/60`,
  },
  "outline-primary": {
    default: `text-primary bg-transparent border border-strong`,
    hover: `hover:bg-layer-2`,
    pressed: `focus:bg-layer-2-active`,
    disabled: `cursor-not-allowed !text-placeholder !border-subtle-1`,
  },
  "neutral-primary": {
    default: `text-secondary bg-surface-1 border border-subtle`,
    hover: `hover:bg-surface-2`,
    pressed: `focus:text-tertiary focus:bg-surface-2`,
    disabled: `cursor-not-allowed !bg-layer-1 !text-placeholder`,
  },
  "link-primary": {
    default: `text-accent-primary bg-surface-1`,
    hover: `hover:text-accent-secondary`,
    pressed: `focus:text-accent-primary/80 `,
    disabled: `cursor-not-allowed !text-accent-primary/60`,
  },
  danger: {
    default: `font-semibold bg-danger-primary text-on-color`,
    hover: ` hover:bg-danger-primary-hover`,
    pressed: `focus:bg-danger-primary-active`,
    disabled: `cursor-not-allowed bg-layer-disabled! text-disabled!`,
  },
  "accent-danger": {
    default: `text-danger-primary bg-red-50`,
    hover: `hover:text-danger-primary hover:bg-red-100`,
    pressed: `focus:text-danger-primary focus:bg-red-100`,
    disabled: `cursor-not-allowed !bg-layer-1 !text-placeholder`,
  },
  "outline-danger": {
    default: `bg-layer-2 text-danger-primary border border-danger-strong`,
    hover: `hover:bg-danger-subtle`,
    pressed: `focus:bg-danger-subtle-hover`,
    disabled: `cursor-not-allowed text-disabled! border-subtle-1!`,
  },
  "link-danger": {
    default: `text-danger-primary bg-surface-1`,
    hover: `hover:text-danger-primary`,
    pressed: `focus:text-danger-primary`,
    disabled: `cursor-not-allowed !bg-layer-1 !text-placeholder`,
  },
  "tertiary-danger": {
    default: `text-danger-primary bg-surface-1 border border-danger-subtle`,
    hover: `hover:bg-red-50 hover:border-danger-subtle`,
    pressed: `focus:text-danger-primary`,
    disabled: `cursor-not-allowed !bg-layer-1 !text-placeholder`,
  },
  "link-neutral": {
    default: `text-tertiary`,
    hover: `hover:text-secondary`,
    pressed: `focus:text-primary`,
    disabled: `cursor-not-allowed !bg-layer-1 !text-placeholder`,
  },
  "secondary": {
    default: `text-secondary bg-surface-1 border border-subtle`,
    hover: `hover:bg-surface-2`,
    pressed: `focus:text-tertiary focus:bg-surface-2`,
    disabled: `cursor-not-allowed !bg-layer-1 !text-placeholder`,
  },
  "error-fill": {
    default: `text-ondanger-primary bg-danger-primary`,
    hover: `hover:bg-danger-primary-hover`,
    pressed: `focus:bg-danger-primary-active`,
    disabled: `cursor-not-allowed !bg-danger-primary/60 !text-ondanger-primary`,
  },
  "error-outline": {
    default: `text-danger-primary bg-surface-1 border border-danger-subtle`,
    hover: `hover:bg-red-50 hover:border-danger-subtle`,
    pressed: `focus:text-danger-primary`,
    disabled: `cursor-not-allowed !bg-layer-1 !text-placeholder`,
  },
  /* —— ui-refresh 品类变体（2026-11-24 定案，2026-11-28 随主题层迁移补入）—— */
  tertiary: {
    default: `text-secondary bg-layer-2`,
    hover: `hover:bg-layer-3`,
    pressed: `focus:text-primary focus:bg-layer-3`,
    disabled: `cursor-not-allowed !bg-layer-1 !text-placeholder`,
  },
  ghost: {
    default: `text-secondary bg-transparent`,
    hover: `hover:bg-layer-1`,
    pressed: `focus:text-primary focus:bg-layer-1`,
    disabled: `cursor-not-allowed !text-placeholder`,
  },
  link: {
    default: `text-accent-primary bg-transparent underline-offset-4 hover:underline px-0`,
    hover: `hover:text-accent-secondary`,
    pressed: `focus:text-accent-secondary`,
    disabled: `cursor-not-allowed !text-placeholder`,
  },
};

export const getButtonStyling = (variant: TButtonVariant, size: TButtonSizes, disabled: boolean = false): string => {
  let tempVariant: string = ``;
  const currentVariant = buttonStyling[variant];

  tempVariant = `${currentVariant.default} ${disabled ? currentVariant.disabled : currentVariant.hover} ${
    currentVariant.pressed
  }`;

  let tempSize: string = ``;
  if (size) tempSize = buttonSizeStyling[size];
  return `${tempVariant} ${tempSize}`;
};

export const getIconStyling = (size: TButtonSizes): string => {
  let icon: string = ``;
  if (size) icon = buttonIconStyling[size];
  return icon;
};
