/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { useCallback, useEffect, useLayoutEffect, useRef } from "react";

/**
 * 文本域自动撑高——IME 安全版（2026-12-10 修复「中文输入只显示最后字母」）。
 *
 * 原实现每次 value 变化都在 useLayoutEffect 里同步「height=0 → 测 scrollHeight
 * → 设高度」：输入法组合（拼音候选）过程中 value 持续变化，同步改高度会打断
 * 组合窗口，浏览器丢弃拼音缓冲 → 输入框只剩最后落定的那个字母、候选出不来。
 *
 * 修法：
 * 1) 组合中（compositionstart→end）跳过 DOM 高度操作，compositionend 再补一次；
 * 2) 高度测量/写入延迟到 requestAnimationFrame，避免同步 reflow 叠加组合抖动。
 */
export const useAutoResizeTextArea = (
  textAreaRef: React.RefObject<HTMLTextAreaElement | null>,
  value: string | number | readonly string[]
) => {
  const composingRef = useRef(false);
  const rafRef = useRef<number | null>(null);

  const resize = useCallback(() => {
    const textArea = textAreaRef.current;
    if (!textArea || composingRef.current) return;
    // 高度先清到 0 再取 scrollHeight，才能让内容变短时正确收缩；组合中不执行
    textArea.style.height = "0px";
    textArea.style.height = `${textArea.scrollHeight}px`;
  }, [textAreaRef]);

  // 组合状态监听：compositionstart 标记、compositionend 解除并立即补一次撑高
  useEffect(() => {
    const textArea = textAreaRef.current;
    if (!textArea) return;
    const onStart = () => {
      composingRef.current = true;
    };
    const onEnd = () => {
      composingRef.current = false;
      resize();
    };
    textArea.addEventListener("compositionstart", onStart);
    textArea.addEventListener("compositionend", onEnd);
    return () => {
      textArea.removeEventListener("compositionstart", onStart);
      textArea.removeEventListener("compositionend", onEnd);
    };
  }, [textAreaRef, resize]);

  useLayoutEffect(() => {
    if (composingRef.current) return;
    if (rafRef.current != null) cancelAnimationFrame(rafRef.current);
    rafRef.current = requestAnimationFrame(resize);
    return () => {
      if (rafRef.current != null) cancelAnimationFrame(rafRef.current);
    };
  }, [value, resize]);
};
