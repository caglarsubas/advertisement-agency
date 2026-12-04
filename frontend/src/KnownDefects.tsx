import { Field } from "./ui";
import { titleOf } from "./types";

export type FrameFinding = {
  category: string;
  start_frame: number;
  end_frame: number;
  description: string;
  severity: string;
};

const categories = [
  "anatomy",
  "contact",
  "object_continuity",
  "motion",
  "scene_continuity",
  "action",
  "luminance_flash",
  "freeze",
  "temporal_jump",
  "contrast_rebound",
];
export const technicalCategory = (category: string) =>
  ["luminance_flash", "freeze", "temporal_jump", "contrast_rebound"].includes(category);
export function validFinding(item: FrameFinding) {
  return (
    item.description.trim().length >= 4 &&
    Number.isInteger(item.start_frame) &&
    item.start_frame >= 0 &&
    Number.isInteger(item.end_frame) &&
    item.end_frame >= item.start_frame &&
    item.end_frame < 1200
  );
}

export default function KnownDefects({
  findings,
  onChange,
  technical,
}: {
  findings: FrameFinding[];
  onChange: (items: FrameFinding[]) => void;
  technical: boolean;
}) {
  function update(index: number, patch: Partial<FrameFinding>) {
    onChange(
      findings.map((item, i) => (i === index ? { ...item, ...patch } : item)),
    );
  }
  return (
    <fieldset className="inset">
      <legend>Known defects in the starting take</legend>
      {findings.length > 0 && (
        <p className="muted">Use inclusive frame numbers, starting at zero.</p>
      )}
      {findings.map((finding, i) => (
        <fieldset key={i} className="evidence-row">
          <legend>Defect {i + 1}</legend>
          <div className="pair">
            <Field label="Defect category">
              <select
                value={finding.category}
                onChange={(e) => update(i, { category: e.target.value })}
              >
                {categories
                  .filter(
                    (name) =>
                      !technical ||
                      technicalCategory(name) ||
                      name === finding.category,
                  )
                  .map((name) => (
                    <option
                      key={name}
                      value={name}
                      disabled={technical && !technicalCategory(name)}
                    >
                      {titleOf(name)}
                    </option>
                  ))}
              </select>
            </Field>
            <Field label="Severity">
              <select
                value={finding.severity}
                onChange={(e) => update(i, { severity: e.target.value })}
              >
                {["minor", "major", "critical"].map((name) => (
                  <option key={name} value={name}>
                    {titleOf(name)}
                  </option>
                ))}
              </select>
            </Field>
          </div>
          <div className="pair">
            <Field label="First frame">
              <input
                type="number"
                required
                min="0"
                max="1199"
                step="1"
                value={
                  Number.isFinite(finding.start_frame)
                    ? finding.start_frame
                    : ""
                }
                onChange={(e) =>
                  update(i, { start_frame: e.target.valueAsNumber })
                }
              />
            </Field>
            <Field label="Last frame">
              <input
                type="number"
                required
                max="1199"
                min={
                  Number.isFinite(finding.start_frame) ? finding.start_frame : 0
                }
                step="1"
                value={
                  Number.isFinite(finding.end_frame) ? finding.end_frame : ""
                }
                onChange={(e) =>
                  update(i, { end_frame: e.target.valueAsNumber })
                }
              />
            </Field>
          </div>
          <Field label="What goes wrong">
            <textarea
              required
              rows={2}
              minLength={4}
              maxLength={600}
              value={finding.description}
              onChange={(e) => update(i, { description: e.target.value })}
            />
          </Field>
          <button
            type="button"
            onClick={() => onChange(findings.filter((_, index) => i !== index))}
          >
            Remove defect {i + 1}
          </button>
        </fieldset>
      ))}
      {technical &&
        findings.some((item) => !technicalCategory(item.category)) && (
          <p role="alert">
            Choose visual review to check the marked action or continuity
            defect.
          </p>
        )}
      <button
        type="button"
        disabled={findings.length >= 12}
        onClick={() =>
          onChange([
            ...findings,
            {
              category: technical ? "luminance_flash" : "anatomy",
              start_frame: 0,
              end_frame: 0,
              severity: "major",
              description: "",
            },
          ])
        }
      >
        Add known defect
      </button>
    </fieldset>
  );
}
