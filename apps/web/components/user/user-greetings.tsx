/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

/* 单一实现（2026-12-01）：问候与日期时间行只保留一套时区/本地化规则，
   本文件从首页实现转出，避免两处逻辑再次分叉。 */
export { UserGreetingsView, type IUserGreetingsView } from "@/components/home/user-greetings";
