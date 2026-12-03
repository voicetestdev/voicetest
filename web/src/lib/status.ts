import type { Component } from "svelte";
import type { LucideProps } from "@lucide/svelte";
import Ban from "@lucide/svelte/icons/ban";
import CircleAlert from "@lucide/svelte/icons/circle-alert";
import CircleCheck from "@lucide/svelte/icons/circle-check";
import CircleDot from "@lucide/svelte/icons/circle-dot";
import CircleHelp from "@lucide/svelte/icons/circle-help";
import CircleMinus from "@lucide/svelte/icons/circle-minus";
import CircleOff from "@lucide/svelte/icons/circle-off";
import CircleSlash from "@lucide/svelte/icons/circle-slash";
import CircleX from "@lucide/svelte/icons/circle-x";
import Download from "@lucide/svelte/icons/download";
import Equal from "@lucide/svelte/icons/equal";
import LoaderCircle from "@lucide/svelte/icons/loader-circle";
import Minus from "@lucide/svelte/icons/minus";
import SearchX from "@lucide/svelte/icons/search-x";
import TrendingDown from "@lucide/svelte/icons/trending-down";
import TrendingUp from "@lucide/svelte/icons/trending-up";
import WandSparkles from "@lucide/svelte/icons/wand-sparkles";

export type StatusDomain = "finding" | "verdict" | "outcome" | "result";

export interface StatusToken {
  label: string;
  token: string;
  icon: Component<LucideProps>;
}

export const STATUS_TOKENS: Record<StatusDomain, Record<string, StatusToken>> = {
  finding: {
    open: { label: "Open", token: "open", icon: CircleDot },
    fix_proposed: { label: "Fix proposed", token: "fix-proposed", icon: WandSparkles },
    fixed: { label: "Fixed", token: "fixed", icon: CircleCheck },
    not_reproduced: { label: "Not reproduced", token: "not-reproduced", icon: SearchX },
    false_positive: { label: "False positive", token: "false-positive", icon: CircleSlash },
    wont_fix: { label: "Won't fix", token: "wont-fix", icon: CircleMinus },
  },
  verdict: {
    fixed: { label: "Fixed", token: "fixed", icon: CircleCheck },
    improved: { label: "Improved", token: "improved", icon: TrendingUp },
    no_change: { label: "No change", token: "no-change", icon: Equal },
    regressed: { label: "Regressed", token: "regressed", icon: TrendingDown },
    not_reproduced: { label: "Not reproduced", token: "not-reproduced", icon: SearchX },
  },
  outcome: {
    improved: { label: "Improved", token: "improved", icon: TrendingUp },
    unchanged: { label: "Unchanged", token: "unchanged", icon: Minus },
    regressed: { label: "Regressed", token: "regressed", icon: TrendingDown },
    error: { label: "Error", token: "error", icon: CircleAlert },
    not_rejudgeable: { label: "Not re-judgeable", token: "not-rejudgeable", icon: CircleOff },
  },
  result: {
    pass: { label: "Pass", token: "pass", icon: CircleCheck },
    fail: { label: "Fail", token: "fail", icon: CircleX },
    error: { label: "Error", token: "error", icon: CircleAlert },
    imported: { label: "Imported", token: "imported", icon: Download },
    running: { label: "Running", token: "running", icon: LoaderCircle },
    cancelled: { label: "Cancelled", token: "cancelled", icon: Ban },
  },
};

export function statusToken(domain: StatusDomain, status: string): StatusToken {
  return (
    STATUS_TOKENS[domain][status] ?? {
      label: status.replace(/_/g, " "),
      token: "unknown",
      icon: CircleHelp,
    }
  );
}

export function statusColor(token: string): string {
  return `var(--status-${token})`;
}
