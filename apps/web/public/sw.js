/* 2026-12-01 dev 定案：禁用 PWA 缓存——Workbox SW 缓存 JS/CSS 导致
 * 开发期改动永不生效（多次「改了没变」事故根因）。此文件自注销：
 * 浏览器检测到字节变化 → 激活本文件 → 注销旧 SW + 清空全部缓存。
 * 生产构建会重新生成正式 SW，本文件仅覆盖 dev。 */
self.addEventListener("install", () => {
  self.skipWaiting();
});
self.addEventListener("activate", (event) => {
  event.waitUntil(
    (async () => {
      const keys = await caches.keys();
      await Promise.all(keys.map((key) => caches.delete(key)));
      await self.clients.claim();
      await self.registration.unregister();
    })()
  );
});
