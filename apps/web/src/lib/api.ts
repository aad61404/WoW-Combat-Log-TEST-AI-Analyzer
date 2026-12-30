export type Fight = {
  id: number;
  name: string;
  start_time: number;
  end_time: number;
  kill: boolean;
  difficulty: number | null;
  fight_percentage: number | null;
  boss_percentage: number | null;
};
export type Site = "retail" | "classic" | "fresh" | "sod" | "vanilla";
const CLASSIC_SITES: Site[] = ["classic", "fresh", "sod", "vanilla"];
export type Report = {
  code: string;
  site: Site;
  title: string;
  owner: string;
  fights: Fight[];
  actors: { type: string; name: string }[];
};
export type Evidence = {
  player_id: number | null;
  timestamp: number;
  type: string;
  severity: string;
  player: string | null;
  description: string;
};
export type Death = {
  player_id: number | null;
  timestamp: number;
  player: string;
  killing_blow: string | null;
  damage_taken_last_5s: {
    timestamp: number;
    source: string;
    ability: string;
    amount: number;
  }[];
};
export type Analysis = {
  demo: boolean;
  report: Report;
  rule_notice: string;
  fight: Fight;
  analysis: {
    total_deaths: number;
    fight_duration_seconds: number;
    evidence: Evidence[];
    deaths: Death[];
  };
  coach_report: {
    source: string;
    wipe_summary: string;
    primary_causes: string[];
    priority_fixes: string[];
    player_advice: {
      player: string;
      issues: string[];
      suggestions: string[];
    }[];
  };
};
export type AbilityUsage = {
  ability_id: number;
  ability_name: string;
  casts: number;
  hits: number;
  total: number;
  critical_hits: number;
};
export type PlayerCombatSummary = {
  actor_id: number;
  name: string;
  class_name: string;
  spec: string;
  role: "tank" | "healer" | "dps";
  item_level: number;
  total_damage: number;
  dps: number;
  total_healing: number;
  hps: number;
  deaths: number;
  interrupts: number;
  active_time_percentage: number;
  top_abilities: AbilityUsage[];
};
export type FightCombatData = {
  data_origin: "fixture";
  notice: string;
  fight_id: number;
  duration_seconds: number;
  player_count: number;
  players: PlayerCombatSummary[];
};
const base = (
  process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000"
).replace(/\/$/, "");
// The label right before warcraftlogs.com is the site; a language prefix
// (tw.warcraftlogs.com, tw.classic.warcraftlogs.com) comes before it.
function siteFromHost(hostname: string): Site {
  const label = hostname.split(".").at(-3) ?? "";
  return CLASSIC_SITES.find((site) => site === label) ?? "retail";
}
export function reportCode(input: string): { code: string; site: Site } {
  const text = input.trim();
  if (/^[a-zA-Z0-9]{16}$/.test(text)) return { code: text, site: "retail" };
  try {
    const url = new URL(text);
    if (
      !/^https?:$/.test(url.protocol) ||
      !(
        url.hostname === "warcraftlogs.com" ||
        url.hostname.endsWith(".warcraftlogs.com")
      )
    )
      throw new Error();
    const match = url.pathname.match(/^\/reports\/([a-zA-Z0-9]{16})(?:\/|$)/);
    if (match) return { code: match[1], site: siteFromHost(url.hostname) };
  } catch {}
  throw new Error("請貼上有效的 Warcraft Logs 戰報網址，或 16 碼報告代碼。");
}
async function request<T>(
  path: string,
  method = "GET",
  timeout = 90000,
  body?: unknown,
): Promise<T> {
  try {
    const response = await fetch(`${base}/api${path}`, {
      method,
      headers: body === undefined ? undefined : { "Content-Type": "application/json" },
      body: body === undefined ? undefined : JSON.stringify(body),
      signal: AbortSignal.timeout(timeout),
      cache: "no-store",
    });
    const data: unknown = await response.json().catch(() => null);
    if (!response.ok) {
      const detail =
        data !== null &&
        typeof data === "object" &&
        "detail" in data &&
        typeof data.detail === "string"
          ? data.detail
          : "服務暫時無法完成請求，請稍後重試。";
      const requestId = response.headers.get("x-request-id");
      throw new Error(requestId ? `${detail}（追蹤碼：${requestId}）` : detail);
    }
    if (data === null)
      throw new Error("服務回傳了無法辨識的資料，請稍後重試。");
    return data as T;
  } catch (error) {
    if (error instanceof TypeError)
      throw new Error(
        "無法連線到後端，請確認 make dev 已啟動、8000 port 可用。",
      );
    if (error instanceof DOMException)
      throw new Error("請求逾時，請稍後重試或選擇較短的戰鬥。");
    throw error;
  }
}
export const fetchReport = (code: string, site: Site, demo: boolean) =>
  request<Report>(
    demo
      ? "/demo/report"
      : `/reports/${encodeURIComponent(code)}?site=${site}`,
  );
export const importReport = (url: string, site: Site) =>
  request<Report>("/reports/import", "POST", 90000, { url, site });
export const fetchAnalysis = (
  code: string,
  site: Site,
  id: number,
  demo: boolean,
) =>
  request<Analysis>(
    demo
      ? `/demo/fights/${id}/analysis`
      : `/reports/${encodeURIComponent(code)}/fights/${id}/analysis?site=${site}`,
    "POST",
  );
export const fetchDemoCombatData = (fightId: number) =>
  request<FightCombatData>(`/demo/fights/${fightId}/combat-data`);
export type StoredDemoSnapshot = {
  schema_version: 1;
  data_origin: "fixture";
  storage: "database";
  database_engine: "postgresql" | "sqlite";
  saved_at: string;
  analysis: Analysis;
  combat_data: FightCombatData;
};
export const saveDemoSnapshot = () =>
  request<StoredDemoSnapshot>("/demo/import", "POST");
export const fetchStoredDemo = () =>
  request<StoredDemoSnapshot>("/demo/stored");
export function time(ms: number) {
  const seconds = Math.floor(ms / 1000);
  return `${Math.floor(seconds / 60)
    .toString()
    .padStart(2, "0")}:${(seconds % 60).toString().padStart(2, "0")}`;
}

export type ServiceStatusData = {
  wcl_configured: boolean;
  gemini_configured: boolean;
  demo_available: boolean;
};
export const fetchServiceStatus = () =>
  request<ServiceStatusData>("/status", "GET", 5000);
