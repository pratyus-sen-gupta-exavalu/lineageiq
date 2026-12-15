import { createContext, useContext } from "react";

export interface UiConfig {
  app: { name: string; tagline: string; version: string };
  systems: { name: string; color: string; order: number; impact_start?: boolean }[];
  methods: { id: string; label: string; color: string; inferred: boolean }[];
  impact_node_types: string[];
  graph: { default_hops: number; hop_options: number[]; height: number };
  confidence_bands: { high: number; mid: number };
  refresh_poll_ms: number;
  fallback_color: string;
  levels: Record<string, string>;
  setting_choices: Record<string, string[]>;
  setting_ranges: Record<string, [number, number, number]>;
  source_databases: { id: string; label: string }[];   // databases a source can be: Oracle, or a SQL engine
  bi_tools: string[];   // BI / downstream tools offered as targets besides Power BI and Tableau (described by a metadata file)
  pairs: { id: string; source: string; target: string; label: string; description: string }[];
}

export const ConfigContext = createContext<UiConfig | null>(null);
export const useConfig = () => {
  const c = useContext(ConfigContext);
  if (!c) throw new Error("config not loaded");
  return c;
};

export function useColors() {
  const c = useConfig();
  return {
    system: (n: string) => c.systems.find((s) => s.name === n)?.color ?? c.fallback_color,
    method: (id: string) => c.methods.find((m) => m.id === id)?.color ?? c.fallback_color,
    methodLabel: (id: string) => c.methods.find((m) => m.id === id)?.label ?? id,
    inferred: (id: string) => c.methods.find((m) => m.id === id)?.inferred ?? false,
    systemNames: [...c.systems].sort((a, b) => a.order - b.order).map((s) => s.name),
    impactStart: c.systems.filter((s) => s.impact_start).map((s) => s.name),
    band: (conf: number) => (conf >= c.confidence_bands.high ? "success" : conf >= c.confidence_bands.mid ? "warning" : "destructive") as "success" | "warning" | "destructive",
  };
}
