import { useCallback, useEffect, useState } from "react";
import type { FormEvent } from "react";
import type { Aspect, ProjectTools, RenderJob } from "./types";
import { api, pictureFor, projectPath, titleOf, uid } from "./types";
import { Field, Section } from "./ui";

type Entry = {
  id: string;
  recorder: string;
  version: number;
  evidence: string;
  recorded_at: string;
};
type MetricsResult = {
  generated_retake_ids?: string[];
  accepted_shots: number;
  total_shots: number;
  finished_minutes: number;
  editor_hours: number;
  recorded_cost_usd: number;
  has_recorded_cost: boolean;
  cost_per_accepted_shot_usd: number | null;
  cost_per_finished_minute_usd: number | null;
  completed_previews: number;
  completed_masters: number;
  selected_defects: number;
  hosted_usage_usd: Record<string, number>;
  cost_by_category_usd: Record<string, number>;
  costs: (Entry & { category: string; hours: number; amount_usd: number })[];
  defects: (Entry & {
    description: string;
    shot_title: string;
    selected: boolean;
  })[];
  qualifications: (Entry & {
    scope: string;
    decision: string;
    reviewer: string;
    affiliation: string;
    current_cut: boolean;
    mode: string;
    render_version: number;
    aspect: string;
    language: string;
  })[];
};
const usd = (amount: number | null) =>
  amount === null
    ? "—"
    : new Intl.NumberFormat("en-US", {
        style: "currency",
        currency: "USD",
        maximumFractionDigits: 4,
      }).format(amount);
const labels = {
  costs: "Cost or editor time",
  defects: "Continuity defect",
  qualifications: "Qualification decision",
};
type Kind = keyof typeof labels;
const examples = {
  ad: "For advertising, identify the agreed cut and the producer or buyer who signed off.",
  short:
    "For a short episode, log a vertical playback check as capacity evidence. Record an external producer’s editorial decision separately.",
  series:
    "For a series episode, record the external story editor’s continuity review against the specific episode cut.",
  film: "For a feature, identify the delivery master and record the external buyer’s written decision with its review reference.",
};
export default function Metrics({
  p,
  busy,
  run,
  jobs,
  aspect,
}: Pick<ProjectTools, "p" | "busy" | "run"> & {
  jobs: RenderJob[];
  aspect: Aspect;
}) {
  const [data, setData] = useState<MetricsResult | null>(null),
    [error, setError] = useState("");
  const [kind, setKind] = useState<Kind>("costs"),
    [category, setCategory] = useState("editor"),
    [amount, setAmount] = useState(""),
    [hours, setHours] = useState("");
  const [asset, setAsset] = useState("");
  const [shot, setShot] = useState(""),
    [description, setDescription] = useState("");
  const [scope, setScope] = useState("capacity"),
    [render, setRender] = useState(""),
    [decision, setDecision] = useState("passed"),
    [reviewer, setReviewer] = useState(""),
    [affiliation, setAffiliation] = useState("external");
  const [recorder, setRecorder] = useState(""),
    [evidence, setEvidence] = useState("");
  const [requestId, setRequestId] = useState(uid);
  const load = useCallback(async () => {
    const result = await api<MetricsResult>(projectPath(p, "/metrics"));
    setData(result);
    setError("");
  }, [p.id]);
  const renderState = jobs.map((j) => j.id + ":" + j.status).join(",");
  useEffect(() => {
    void load().catch((e) => setError(e.message));
  }, [load, p.version, renderState]);
  const candidates = p.assets.filter((a) =>
    a.provenance?.review_iteration != null || data?.generated_retake_ids?.includes(a.id),
  );
  const shots = p.shots.filter((s) => pictureFor(s, aspect) || candidates.some((a) => a.provenance?.shot === s.id));
  const selectedShot = shots.find((s) => s.id === shot);
  const selectedPicture = selectedShot && pictureFor(selectedShot, aspect);
  const renders = jobs.filter(
    (j) => j.status === "completed" && j.files?.video,
  );
  async function submit(event: FormEvent) {
    event.preventDefault();
    const fields =
      kind === "costs"
        ? { category, amount_usd: Number(amount), hours: Number(hours) }
        : kind === "defects"
          ? { shot_id: shot, description, aspect, ...(asset && { asset_id: asset }) }
          : { render_id: render, scope, decision, reviewer, affiliation };
    await run(async () => {
      await api(projectPath(p, "/metrics/" + kind), "POST", {
        ...fields,
        request_id: requestId,
        version: p.version,
        recorder,
        evidence,
      });
      setRequestId(uid());
      setEvidence("");
      setDescription("");
      setAmount("");
      setHours("");
      await load();
    }, "Evidence recorded");
  }
  return (
    <Section title="Production economics and evidence">
      {error && (
        <p role="alert">
          {error}{" "}
          <button onClick={() => void load().catch((e) => setError(e.message))}>
            Retry
          </button>
        </p>
      )}
      {data && (
        <>
          <dl className="metric-grid">
            {[
              [
                "Recorded cost",
                usd(data.has_recorded_cost ? data.recorded_cost_usd : null),
              ],
              [
                "Accepted shots",
                data.accepted_shots + " / " + data.total_shots,
              ],
              ["Cost per accepted shot", usd(data.cost_per_accepted_shot_usd)],
              [
                "Cost per finished minute",
                usd(data.cost_per_finished_minute_usd),
              ],
              ["Editor hours", data.editor_hours],
              ["Selected-take defect reports", data.selected_defects],
            ].map(([label, value]) => (
              <div key={label}>
                <dt>{label}</dt>
                <dd>{value}</dd>
              </div>
            ))}
          </dl>
          <details className="inset">
            <summary>Measurement basis</summary>
            <p className="muted">
              Unit costs use recorded production costs and reported or estimated
              hosted usage across all attempts. A shot counts after a visual is
              selected and approved. Finished minutes count the duration of a
              current-revision completed master once across variants.
            </p>
            <p className="muted">
              {data.completed_previews} completed previews ·{" "}
              {data.completed_masters} completed masters ·{" "}
              {Number(data.finished_minutes.toFixed(2))} finished minutes on
              this revision.
            </p>
            <dl className="measure-list">
              {Object.entries(data.cost_by_category_usd).map(([k, v]) => (
                <div key={k}>
                  <dt>{titleOf(k)}</dt>
                  <dd>{usd(v)}</dd>
                </div>
              ))}
              {["reported", "estimated", "reserved", "unconfirmed"].map((k) => (
                <div key={k}>
                  <dt>
                    Hosted usage · {k}
                    {["reserved", "unconfirmed"].includes(k)
                      ? " (excluded from cost)"
                      : ""}
                  </dt>
                  <dd>{usd(data.hosted_usage_usd[k] ?? 0)}</dd>
                </div>
              ))}
            </dl>
          </details>
          <details className="inset">
            <summary>
              Recorded evidence (
              {data.costs.length +
                data.defects.length +
                data.qualifications.length}
              )
            </summary>
            {data.qualifications.map((q) => (
              <article key={q.id} className="evidence-row">
                <h3>
                  {titleOf(q.scope)} · {titleOf(q.decision)}
                </h3>
                <small>
                  {titleOf(q.affiliation)} reviewer {q.reviewer} · {q.mode} v
                  {q.render_version} · {q.language.toUpperCase()} {q.aspect} ·{" "}
                  {q.current_cut ? "Current revision" : "Earlier revision"}
                </small>
                <p>{q.evidence}</p>
                <small>Recorded by {q.recorder}</small>
              </article>
            ))}
            {data.defects.map((d) => (
              <article key={d.id} className="evidence-row">
                <h3>
                  {d.shot_title} ·{" "}
                  {d.selected ? "Selected take" : "Previous take"}
                </h3>
                <p>{d.description}</p>
                <small>
                  {d.recorder} · v{d.version} · {d.evidence}
                </small>
              </article>
            ))}
            {data.costs.map((c) => (
              <article key={c.id} className="evidence-row">
                <h3>
                  {titleOf(c.category)} · {usd(c.amount_usd)}
                </h3>
                <small>
                  {c.recorder} · v{c.version}
                  {c.hours ? " · " + c.hours + " hours" : ""} · {c.evidence}
                </small>
              </article>
            ))}
          </details>
        </>
      )}
      <details className="inset">
        <summary>Record evidence</summary>
        <form onSubmit={(e) => void submit(e)}>
          <Field label="Record type">
            <select
              value={kind}
              onChange={(e) => {
                setKind(e.target.value as Kind);
                setRequestId(uid());
              }}
            >
              {Object.entries(labels).map(([id, v]) => (
                <option key={id} value={id}>
                  {v}
                </option>
              ))}
            </select>
          </Field>
          {kind === "costs" && (
            <>
              <div className="pair">
                <Field label="Cost category">
                  <select
                    value={category}
                    onChange={(e) => setCategory(e.target.value)}
                  >
                    {["editor", "gpu", "cpu", "other_invoice"].map((c) => (
                      <option key={c} value={c}>
                        {titleOf(c)}
                      </option>
                    ))}
                  </select>
                </Field>
                <Field
                  label="Additional cost (USD)"
                  hint="Exclude costs already recorded here or in the hosted usage ledger."
                >
                  <input
                    type="number"
                    min="0"
                    step="any"
                    required
                    value={amount}
                    onChange={(e) => setAmount(e.target.value)}
                  />
                </Field>
              </div>
              {category === "editor" && (
                <Field label="Editor hours">
                  <input
                    type="number"
                    min=".0001"
                    step="any"
                    required
                    value={hours}
                    onChange={(e) => setHours(e.target.value)}
                  />
                </Field>
              )}
            </>
          )}
          {kind === "defects" && (
            <>
              <Field label="Selected shot">
                <select
                  required
                  value={shot}
                  onChange={(e) => { setShot(e.target.value); setAsset(""); }}
                >
                  <option value="">Select a shot</option>
                  {shots.map((s) => (
                    <option key={s.id} value={s.id}>
                      {s.title} ·{" "}
                      {
                        p.assets.find((a) => a.id === pictureFor(s, aspect))
                          ?.name
                      }
                    </option>
                  ))}
                </select>
              </Field>
              {selectedShot && (
                <Field label="Reviewed picture">
                  <select required={!selectedPicture} value={asset} onChange={(e) => setAsset(e.target.value)}>
                    <option value="">{selectedPicture ? "Selected shot picture" : "Choose a repair candidate"}</option>
                    {candidates.filter((a) => a.provenance?.shot === shot && a.id !== selectedPicture).map((a) => (
                      <option key={a.id} value={a.id}>{a.name}</option>
                    ))}
                  </select>
                </Field>
              )}
              <Field label="Continuity defect">
                <textarea
                  rows={2}
                  required
                  value={description}
                  onChange={(e) => setDescription(e.target.value)}
                />
              </Field>
            </>
          )}
          {kind === "qualifications" && (
            <>
              <p className="muted">{examples[p.format]}</p>
              <div className="pair">
                <Field label="Qualification scope">
                  <select
                    value={scope}
                    onChange={(e) => {
                      setScope(e.target.value);
                      if (e.target.value === "buyer")
                        setAffiliation("external");
                    }}
                  >
                    <option value="capacity">Technical capacity</option>
                    <option value="creative">Creative review</option>
                    <option value="buyer">Buyer decision</option>
                  </select>
                </Field>
                <Field label="Completed render">
                  <select
                    required
                    value={render}
                    onChange={(e) => setRender(e.target.value)}
                  >
                    <option value="">Choose a cut</option>
                    {renders.map((j) => (
                      <option key={j.id} value={j.id}>
                        {titleOf(j.mode)} · {j.language.toUpperCase()} ·{" "}
                        {j.aspect} · {j.id.slice(0, 8)}
                      </option>
                    ))}
                  </select>
                </Field>
              </div>
              <div className="pair">
                <Field label="Human reviewer">
                  <input
                    required
                    value={reviewer}
                    onChange={(e) => setReviewer(e.target.value)}
                  />
                </Field>
                <Field label="Reviewer affiliation">
                  <select
                    value={affiliation}
                    disabled={scope === "buyer"}
                    onChange={(e) => setAffiliation(e.target.value)}
                  >
                    <option value="external">External</option>
                    <option value="internal">Internal</option>
                  </select>
                </Field>
              </div>
              <Field label="Recorded decision">
                <select
                  value={decision}
                  onChange={(e) => setDecision(e.target.value)}
                >
                  <option value="passed">Passed</option>
                  <option value="changes_requested">Changes requested</option>
                </select>
              </Field>
            </>
          )}
          <div className="pair">
            <Field label="Recorded by">
              <input
                required
                value={recorder}
                onChange={(e) => setRecorder(e.target.value)}
              />
            </Field>
            <Field label="Evidence reference">
              <input
                required
                value={evidence}
                onChange={(e) => setEvidence(e.target.value)}
                placeholder="Invoice line, timecode or signed review reference"
              />
            </Field>
          </div>
          <button disabled={busy}>Save evidence record</button>
        </form>
      </details>
    </Section>
  );
}
