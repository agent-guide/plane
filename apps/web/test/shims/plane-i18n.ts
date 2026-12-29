// 渲染测试用 i18n 替身：从 zh-CN 语言包取文案并做 {param} 替换。
// 生产 i18next-icu 的插值是既有机制，本测试验证的是组件传参与收起行为。
import agentTeams from "../../../../packages/i18n/src/locales/zh-CN/agent-teams.json";

export function useTranslation() {
  const t = (key: string, params?: Record<string, unknown>) => {
    let text = (agentTeams as Record<string, string>)[key] ?? key;
    for (const [k, v] of Object.entries(params ?? {})) {
      text = text.replaceAll(`{${k}}`, String(v));
    }
    return text;
  };
  return { t, currentLocale: "zh-CN", changeLanguage: () => {}, languages: [] };
}
