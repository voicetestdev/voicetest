import type { DiagnosisSettings } from "./types";

export const DEFAULT_DIAGNOSIS_SETTINGS: DiagnosisSettings = {
  score_tolerance: 0.1,
  max_calls: 50,
  write_skill_to_disk: false,
};

export function diagnosisSettingsErrors(d: DiagnosisSettings): Partial<Record<keyof DiagnosisSettings, string>> {
  const errors: Partial<Record<keyof DiagnosisSettings, string>> = {};
  const tolerance = Number(d.score_tolerance);
  if (!Number.isFinite(tolerance) || tolerance < 0 || tolerance > 1) {
    errors.score_tolerance = "Score tolerance must be between 0 and 1";
  }
  const maxCalls = Number(d.max_calls);
  if (!Number.isInteger(maxCalls) || maxCalls < 1) {
    errors.max_calls = "Max calls must be a whole number of at least 1";
  }
  return errors;
}
