import { describe, it, expect } from "vitest";
import { DEFAULT_DIAGNOSIS_SETTINGS, diagnosisSettingsErrors } from "./settings-validation";

describe("diagnosisSettingsErrors", () => {
  it("accepts the defaults", () => {
    expect(diagnosisSettingsErrors(DEFAULT_DIAGNOSIS_SETTINGS)).toEqual({});
  });

  it("accepts the bounds of the tolerance range", () => {
    expect(diagnosisSettingsErrors({ ...DEFAULT_DIAGNOSIS_SETTINGS, score_tolerance: 0 })).toEqual({});
    expect(diagnosisSettingsErrors({ ...DEFAULT_DIAGNOSIS_SETTINGS, score_tolerance: 1 })).toEqual({});
  });

  it.each([-0.1, 1.5, Number.NaN])("rejects tolerance %s", (score_tolerance) => {
    const errors = diagnosisSettingsErrors({ ...DEFAULT_DIAGNOSIS_SETTINGS, score_tolerance });
    expect(errors.score_tolerance).toBeDefined();
    expect(errors.max_calls).toBeUndefined();
  });

  it.each([0, -3, 2.5])("rejects max calls %s", (max_calls) => {
    const errors = diagnosisSettingsErrors({ ...DEFAULT_DIAGNOSIS_SETTINGS, max_calls });
    expect(errors.max_calls).toBeDefined();
  });
});
