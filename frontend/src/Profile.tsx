import { useEffect, useState } from "react";
import type { Aspect, Project, ProjectTools } from "./types";
import { Field, Section, Status } from "./ui";

type ProfileSpec = {
  recipient: string;
  specification: string;
  width: number;
  height: number;
  fps: string;
  codec: string;
  duration_seconds: number | null;
  duration_tolerance_frames: number;
  loudness_lufs: number;
  loudness_tolerance_lu: number;
  maximum_true_peak_dbtp: number;
  allow_silence: boolean;
  captions: ("srt" | "vtt")[];
  manual_requirements: string[];
};
type Settings = Record<string, unknown> & {
  recipient_profile?: ProfileSpec | null;
};
type Delivery = Partial<Record<Aspect, Settings>>;
const empty = (aspect: Aspect): ProfileSpec => ({
  recipient: "",
  specification: "",
  width: aspect === "16:9" ? 1920 : 1080,
  height: aspect === "16:9" ? 1080 : 1920,
  fps: "25",
  codec: "h264",
  duration_seconds: null,
  duration_tolerance_frames: 1,
  loudness_lufs: -23,
  loudness_tolerance_lu: 1,
  maximum_true_peak_dbtp: -1,
  allow_silence: false,
  captions: [],
  manual_requirements: [],
});
export default function Profile({
  p,
  busy,
  save,
  aspect,
}: { aspect: Aspect } & Pick<ProjectTools, "p" | "busy" | "save">) {
  const delivery = (p as Project & { delivery?: Delivery }).delivery || {};
  const stored = delivery[aspect]?.recipient_profile;
  const [enabled, setEnabled] = useState(!!stored),
    [spec, setSpec] = useState<ProfileSpec>(stored || empty(aspect));
  useEffect(() => {
    setEnabled(!!stored);
    setSpec(stored || empty(aspect));
  }, [aspect, stored]);
  const fields: <K extends keyof ProfileSpec>(
    k: K,
    v: ProfileSpec[K],
  ) => void = (key, value) => setSpec((old) => ({ ...old, [key]: value }));
  async function submit() {
    const values = { ...delivery[aspect] };
    if (enabled) values.recipient_profile = spec;
    else delete values.recipient_profile;
    await save(
      { delivery: { ...delivery, [aspect]: values } } as Partial<Project>,
      "Recipient profile saved",
    );
  }
  return (
    <Section
      title={"Recipient specification · " + aspect}
      action={
        <Status
          ok={!!stored}
          label={stored ? stored.recipient : "Unconfigured"}
        />
      }
    >
      <details className="inset">
        <summary>Edit recipient requirements</summary>
        <form
          onSubmit={(e) => {
            e.preventDefault();
            void submit();
          }}
        >
          <label className="check">
            <input
              type="checkbox"
              checked={enabled}
              onChange={(e) => setEnabled(e.target.checked)}
            />{" "}
            Apply a named recipient specification to this frame
          </label>
          {enabled && (
            <>
              <p className="muted top-gap">
                Enter the values from the recipient’s specification. The studio
                measures the encoded output and provides a downloadable QC
                report.
              </p>
              <div className="pair">
                <Field label="Recipient">
                  <input
                    required
                    maxLength={160}
                    value={spec.recipient}
                    onChange={(e) => fields("recipient", e.target.value)}
                  />
                </Field>
                <Field label="Specification reference and revision">
                  <input
                    required
                    maxLength={800}
                    value={spec.specification}
                    onChange={(e) => fields("specification", e.target.value)}
                    placeholder="Delivery sheet, edition or reference URL"
                  />
                </Field>
              </div>
              <div className="pair">
                {(["width", "height"] as const).map((key) => (
                  <Field
                    key={key}
                    label={
                      key === "width" ? "Width (pixels)" : "Height (pixels)"
                    }
                  >
                    <input
                      required
                      type="number"
                      min="1"
                      max="16384"
                      value={spec[key] || ""}
                      onChange={(e) => fields(key, Number(e.target.value))}
                    />
                  </Field>
                ))}
              </div>
              <div className="pair">
                <Field
                  label="Exact frame rate"
                  hint="Use a rational value for fractional rates, e.g. 24000/1001."
                >
                  <input
                    required
                    value={spec.fps}
                    onChange={(e) => fields("fps", e.target.value)}
                  />
                </Field>
                <Field
                  label="Video codec"
                  hint="FFprobe codec name, e.g. h264 or prores."
                >
                  <input
                    required
                    pattern="[a-z0-9_]+"
                    value={spec.codec}
                    onChange={(e) => fields("codec", e.target.value)}
                  />
                </Field>
              </div>
              <div className="pair">
                <Field
                  label="Recipient runtime (seconds)"
                  hint={
                    "Leave blank for project runtime (" +
                    p.duration +
                    " seconds)."
                  }
                >
                  <input
                    type="number"
                    min=".001"
                    max="7200"
                    step="any"
                    value={spec.duration_seconds ?? ""}
                    onChange={(e) =>
                      fields(
                        "duration_seconds",
                        e.target.value ? Number(e.target.value) : null,
                      )
                    }
                  />
                </Field>
                <Field label="Runtime tolerance (frames)">
                  <input
                    type="number"
                    required
                    min="0"
                    max="12"
                    step="any"
                    value={spec.duration_tolerance_frames}
                    onChange={(e) =>
                      fields(
                        "duration_tolerance_frames",
                        Number(e.target.value),
                      )
                    }
                  />
                </Field>
              </div>
              <div className="pair">
                <Field label="Programme loudness (LUFS)">
                  <input
                    type="number"
                    min="-70"
                    max="0"
                    step=".1"
                    required
                    value={spec.loudness_lufs}
                    onChange={(e) =>
                      fields("loudness_lufs", Number(e.target.value))
                    }
                  />
                </Field>
                <Field label="Loudness tolerance (LU)">
                  <input
                    type="number"
                    min="0"
                    max="10"
                    step=".1"
                    required
                    value={spec.loudness_tolerance_lu}
                    onChange={(e) =>
                      fields("loudness_tolerance_lu", Number(e.target.value))
                    }
                  />
                </Field>
              </div>
              <Field label="Maximum true peak (dBTP)">
                <input
                  type="number"
                  min="-60"
                  max="0"
                  step=".1"
                  required
                  value={spec.maximum_true_peak_dbtp}
                  onChange={(e) =>
                    fields("maximum_true_peak_dbtp", Number(e.target.value))
                  }
                />
              </Field>
              <label className="check">
                <input
                  type="checkbox"
                  checked={spec.allow_silence}
                  onChange={(e) => fields("allow_silence", e.target.checked)}
                />{" "}
                Recipient accepts a completely silent audio track
              </label>
              <fieldset className="top-gap">
                <legend>Required timed captions</legend>
                <div className="checks">
                  {(["srt", "vtt"] as const).map((c) => (
                    <label key={c}>
                      <input
                        type="checkbox"
                        checked={spec.captions.includes(c)}
                        onChange={(e) =>
                          fields(
                            "captions",
                            e.target.checked
                              ? [...spec.captions, c]
                              : spec.captions.filter((x) => x !== c),
                          )
                        }
                      />
                      {c.toUpperCase()}
                    </label>
                  ))}
                </div>
              </fieldset>
              <Field
                label="Manual checks"
                hint="Enter one requirement per line. Record the reviewer’s decision against the rendered cut under Production economics and evidence."
              >
                <textarea
                  rows={3}
                  value={spec.manual_requirements.join("\n")}
                  onChange={(e) =>
                    fields("manual_requirements", e.target.value.split("\n"))
                  }
                  onBlur={() =>
                    fields(
                      "manual_requirements",
                      spec.manual_requirements
                        .map((x) => x.trim())
                        .filter(Boolean),
                    )
                  }
                />
              </Field>
            </>
          )}
          <button className="top-gap" disabled={busy}>
            Save recipient profile
          </button>
        </form>
      </details>
    </Section>
  );
}
