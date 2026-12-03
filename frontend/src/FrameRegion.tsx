import type { ReactNode } from "react";
import { Field } from "./ui";

export const validRegion = (bounds: number[]) =>
  bounds.every((v) => Number.isFinite(v) && v >= 0 && v <= 100) &&
  bounds[0] < bounds[2] &&
  bounds[1] < bounds[3];

export default function FrameRegion({
  bounds,
  onChange,
  children,
}: {
  bounds: number[];
  onChange: (bounds: number[]) => void;
  children?: ReactNode;
}) {
  const valid = validRegion(bounds);
  return (
    <>
      {children && (
        <div className="region-frame">
          {children}
          {valid && (
            <span
              aria-hidden="true"
              style={{
                left: bounds[0] + "%",
                top: bounds[1] + "%",
                width: bounds[2] - bounds[0] + "%",
                height: bounds[3] - bounds[1] + "%",
              }}
            />
          )}
        </div>
      )}
      <div className="region-bounds">
        {["Left", "Top", "Right", "Bottom"].map((name, i) => (
          <Field key={name} label={name + " (%)"}>
            <input
              type="number"
              min="0"
              max="100"
              step=".1"
              required
              value={Number.isFinite(bounds[i]) ? bounds[i] : ""}
              onChange={(e) =>
                onChange(
                  bounds.map((v, j) => (j === i ? e.target.valueAsNumber : v)),
                )
              }
            />
          </Field>
        ))}
      </div>
      {!valid && (
        <p role="alert">
          Keep the rectangle within 0–100% and give it a positive width and
          height.
        </p>
      )}
    </>
  );
}
