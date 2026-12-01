/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { useEffect, useState } from "react";

/**
 * 「现在」——时间戳本身与时区无关（epoch），Formatter 决定显示时区。
 *
 * 刷新策略（2026-12-01 修正）：
 * 1. 对齐到下一个整分再刷新，而不是固定 60s 间隔——固定间隔会相对钟表漂移，
 *    页面上分钟数会比系统时钟慢/快最多半分钟；
 * 2. 标签页从后台恢复时立即补一次——后台标签的定时器会被浏览器节流甚至挂起，
 *    回到前台若不刷新，显示停在离开那一刻（"现在是晚上却显示早上"的另一种成因）。
 */
export const useCurrentTime = () => {
  const [currentTime, setCurrentTime] = useState(() => new Date());

  useEffect(() => {
    let timer: ReturnType<typeof setTimeout> | undefined;

    const scheduleNextMinute = () => {
      const now = new Date();
      const msIntoMinute = now.getSeconds() * 1000 + now.getMilliseconds();
      timer = setTimeout(() => {
        setCurrentTime(new Date());
        scheduleNextMinute();
      }, 60_000 - msIntoMinute);
    };

    const refreshNow = () => setCurrentTime(new Date());
    const handleVisibility = () => {
      if (document.visibilityState === "visible") refreshNow();
    };

    scheduleNextMinute();
    document.addEventListener("visibilitychange", handleVisibility);
    return () => {
      if (timer) clearTimeout(timer);
      document.removeEventListener("visibilitychange", handleVisibility);
    };
  }, []);

  return { currentTime };
};
