import { useEffect, useState } from "react";
import {
  ArrowDownToLine,
  CheckCircle2,
  Circle,
  Download,
  ExternalLink,
  Film,
  Link,
  RefreshCw,
} from "lucide-react";
import { api, projectPath, titleOf } from "./types";
import type {
  Aspect,
  Language,
  Project,
  ProjectTools,
  Provider,
  QC,
  RenderJob,
} from "./types";
import { Action, Empty, Field, Section, Status } from "./ui";
import { Approval } from "./Story";
import Metrics from "./Metrics";
import Profile from "./Profile";
import ConnectionKey from "./ConnectionKey";
const terminal = (s: string) =>
  ["completed", "failed", "succeeded", "cancelled"].includes(s);
export function Providers({
  providers,
  busy,
  run,
  refresh,
}: {
  providers: Provider[];
  busy: boolean;
  run: ProjectTools["run"];
  refresh: () => Promise<void>;
}) {
  const [tests, setTests] = useState<
    Record<string, { ok: boolean; message: string }>
  >({});
  return (
    <>
      <div className="pagehead">
        <div>
          <p className="eyebrow">Studio settings</p>
          <h1>Connections</h1>
        </div>
        <button
          disabled={busy}
          onClick={() => void run(refresh, "Connections refreshed")}
        >
          <RefreshCw size={15} />
          Refresh
        </button>
      </div>
      <Section title="Assistant providers">
        <p className="muted">
          The studio reads provider credentials on its host. For a hosted route,
          configure its key, model and matching token prices, then test the
          connection.
        </p>
        {providers.map((v) => (
          <div className="provider-row" key={v.id}>
            <div className="provider-name">
              <strong>{v.label || titleOf(v.id)}</strong>
              <small>
                {String(v.model || "")} ·{" "}
                {(v.capabilities || []).map(titleOf).join(", ")}
              </small>
              <span className="provider-config">
                {String(v.reason || "")}
                {v.env_var && (
                  <details>
                    <summary>Configuration</summary>
                    <span>
                      On the studio host, run{" "}
                      <code>{`uv run python -m studio.credentials set ${v.id} --model MODEL_ID --input-rate INPUT_PRICE --output-rate OUTPUT_PRICE`}</code>{" "}
                      and enter the key at the hidden prompt. Prices are USD per
                      million tokens.{" "}
                    </span>
                    <span>
                      For environment-based configuration, set{" "}
                      <code>{v.env_var}</code> or <code>{v.env_var}_FILE</code>,{" "}
                      <code>STUDIO_{v.id.toUpperCase()}_MODEL</code> and{" "}
                      <code>STUDIO_{v.id.toUpperCase()}_PRICING</code> on the
                      studio host. Pricing uses the model ID, input USD per
                      million tokens and output USD per million tokens,
                      separated by commas.
                    </span>
                  </details>
                )}
              </span>
              {v.env_var && <ConnectionKey provider={v} refresh={refresh} />}
              {tests[v.id] && (
                <p className="test-result" role="status">
                  {tests[v.id].message}
                </p>
              )}
            </div>
            <Status
              ok={v.configured}
              label={v.configured ? "Configured" : "Setup required"}
            />
            <button
              disabled={busy || !v.configured}
              onClick={() =>
                void run(async () => {
                  const result = await api<{ ok: boolean; message: string }>(
                    "/providers/" + v.id + "/test",
                    "POST",
                    {},
                  );
                  setTests({ ...tests, [v.id]: result });
                })
              }
            >
              Test
            </button>
          </div>
        ))}
        {!providers.length && (
          <Empty>Refresh to load the configured provider catalog.</Empty>
        )}
      </Section>
    </>
  );
}
type AdReview = {
  realistic_digital_character: boolean;
  replica_endorsement: boolean;
  disclosure: Partial<Record<Language, string>>;
};
const emptyAdReview: AdReview = {
  realistic_digital_character: false,
  replica_endorsement: false,
  disclosure: {},
};
type Extended = Project & {
  delivery_spec?: string;
  rights_notes?: string;
  ad_review?: AdReview;
};
type ReviewEntry = {
  id: string;
  label: string;
  version: number;
  status: string;
  reviewer?: string;
  notes?: string;
  expires: string;
};
type Revision = { version: number; reason: string; timestamp: string };
export function Deliver(props: ProjectTools) {
  const { p, busy, run, save, reload } = props;
  const doc: Extended = p;
  const [qc, setQC] = useState<QC | null>(null),
    [checksError, setChecksError] = useState(""),
    [language, setLanguage] = useState<Language>(p.languages[0] || "en"),
    [aspect, setAspect] = useState<Aspect>("16:9"),
    [profile, setProfile] = useState("social"),
    [mode, setMode] = useState("preview"),
    [previewHeight, setPreviewHeight] = useState(p.template === "cafe" ? 720 : 360),
    [requireVideoTakes, setRequireVideoTakes] = useState(p.template === "cafe");
  const [spec, setSpec] = useState(doc.delivery_spec || ""),
    [rights, setRights] = useState(doc.rights_notes || ""),
    [adReview, setAdReview] = useState<AdReview>(
      doc.ad_review || emptyAdReview,
    ),
    [jobs, setJobs] = useState<RenderJob[]>(p.deliverables || []),
    [history, setHistory] = useState<Revision[]>([]),
    [rev, setRev] = useState(""),
    [label, setLabel] = useState(""),
    [reviewUrl, setReviewUrl] = useState(""),
    [reviewJob, setReviewJob] = useState("latest"),
    [reviewRows, setReviewRows] = useState<ReviewEntry[]>([]),
    [pollError, setPollError] = useState(""),
    [pollSerial, setPollSerial] = useState(0);
  useEffect(() => {
    setSpec(doc.delivery_spec || "");
    setRights(doc.rights_notes || "");
    setAdReview(doc.ad_review || emptyAdReview);
  }, [doc.delivery_spec, doc.rights_notes, doc.ad_review]);
  useEffect(() => {
    setJobs(p.deliverables || []);
  }, [p.deliverables]);
  useEffect(() => {
    let live = true;
    Promise.all([
      api<QC>(
        projectPath(
          p,
          "/qc?language=" + language + "&aspect=" + encodeURIComponent(aspect),
        ),
      ),
      api<Revision[]>(projectPath(p, "/revisions")),
    ])
      .then(([q, h]) => {
        if (live) {
          setQC(q);
          setHistory(h);
          setChecksError("");
        }
      })
      .catch((e) => {
        if (live) setChecksError(e.message);
      });
    return () => {
      live = false;
    };
  }, [p.id, p.version, language, aspect]);
  const active = jobs
    .filter((j) => !terminal(j.status))
    .map((j) => j.id)
    .sort()
    .join(",");
  useEffect(() => {
    if (!active) return;
    let live = true,
      timer: ReturnType<typeof setTimeout>;
    const check = async () => {
      try {
        const updated = await Promise.all(
          active
            .split(",")
            .map((id) => api<RenderJob>(projectPath(p, "/renders/" + id))),
        );
        if (!live) return;
        setPollError("");
        setJobs((old) =>
          old.map((j) => updated.find((x) => x.id === j.id) || j),
        );
        timer = setTimeout(check, 1800);
      } catch (e) {
        if (live) setPollError((e as Error).message);
      }
    };
    timer = setTimeout(check, 800);
    return () => {
      live = false;
      clearTimeout(timer);
    };
  }, [active, p.id, pollSerial]);
  const render = () =>
    run(async () => {
      const j = await api<RenderJob>(projectPath(p, "/renders"), "POST", {
        language,
        aspect,
        mode,
        profile,
        settings: {
          ...(mode === "preview" ? { preview_height: previewHeight } : {}),
          require_video_takes: requireVideoTakes,
        },
      });
      setJobs((old) => [j, ...old.filter((x) => x.id !== j.id)]);
    }, "Render queued");
  const refreshReviews = async () =>
    setReviewRows(await api<ReviewEntry[]>(projectPath(p, "/reviews")));
  useEffect(() => {
    void refreshReviews().catch((e) => setChecksError(e.message));
  }, [p.id]);
  const finishedJobs = jobs.filter(
    (j) => j.status === "completed" && j.files?.video,
  );
  const review = () =>
    run(async () => {
      const r = await api<{ url: string }>(projectPath(p, "/reviews"), "POST", {
        label,
        job_id:
          reviewJob === "latest"
            ? finishedJobs[0]?.id || null
            : reviewJob || null,
      });
      setReviewUrl(r.url);
      await refreshReviews();
    }, "Review link created");
  return (
    <>
      <div className="editorgrid">
        <Section title="Export cut" action={<Film size={18} />}>
          <form
            onSubmit={(e) => {
              e.preventDefault();
              void render();
            }}
          >
            <div className="pair">
              <Field label="Language">
                <select
                  value={language}
                  onChange={(e) => setLanguage(e.target.value as Language)}
                >
                  {p.languages.map((l) => (
                    <option key={l} value={l}>
                      {l === "en" ? "English" : "Türkçe"}
                    </option>
                  ))}
                </select>
              </Field>
              <Field label="Frame">
                <select
                  value={aspect}
                  onChange={(e) => setAspect(e.target.value as Aspect)}
                >
                  <option value="16:9">16:9 · Landscape</option>
                  <option value="9:16">9:16 · Vertical</option>
                </select>
              </Field>
            </div>
            <div className="pair">
              <Field label="Delivery profile">
                <select
                  value={profile}
                  onChange={(e) => setProfile(e.target.value)}
                >
                  <option value="social">Social media</option>
                  <option value="tv-review">Television review</option>
                  <option value="clean">Clean picture</option>
                </select>
              </Field>
              <Field label="Output">
                <select value={mode} onChange={(e) => setMode(e.target.value)}>
                  <option value="preview">Working preview</option>
                  <option value="master">Approved master</option>
                </select>
              </Field>
            </div>
            {mode === "preview" && (
              <Field label="Preview resolution">
                <select value={previewHeight} onChange={e => setPreviewHeight(Number(e.target.value))}>
                  <option value={360}>360p</option>
                  <option value={720}>720p</option>
                  <option value={1080}>1080p</option>
                </select>
              </Field>
            )}
            <label className="check">
              <input type="checkbox" checked={requireVideoTakes} onChange={e => setRequireVideoTakes(e.target.checked)} />
              Require a full-length video take for every shot
            </label>
            <Action
              disabled={
                busy || !p.shots.length || (mode === "master" && !qc?.ready)
              }
            >
              Render {mode}
            </Action>
          </form>
        </Section>
        <Section
          title="Preflight checks"
          action={
            qc && (
              <Status
                ok={qc.ready}
                label={qc.ready ? "Ready" : "In progress"}
              />
            )
          }
        >
          {checksError && <p role="alert">{checksError}</p>}
          {qc?.checks.map((c) => (
            <div className="qc-row" key={c.id}>
              {c.ok ? (
                <CheckCircle2 className="good" size={16} />
              ) : (
                <Circle size={15} />
              )}
              <div>
                <b>{c.label}</b>
                {!c.ok && <small>{c.detail}</small>}
              </div>
            </div>
          ))}
        </Section>
      </div>
      <Profile p={p} save={save} busy={busy} aspect={aspect} />
      <Section
        title="Renders"
        action={
          <a
            className="button"
            href={projectPath(
              p,
              "/bundle?aspect=" + encodeURIComponent(aspect),
            ).replace(/^/, "/api")}
          >
            <Download size={15} />
            Project bundle
          </a>
        }
      >
        {!jobs.length && (
          <Empty>
            Render a preview to review the current cut, captions and manifest.
          </Empty>
        )}
        {pollError && (
          <button onClick={() => setPollSerial((v) => v + 1)}>
            Retry render status
          </button>
        )}
        {jobs.map((j) => (
          <div className="render-row" key={j.id}>
            <div className="sectionhead">
              <h3>
                {titleOf(j.mode)} · {j.aspect} · {j.language?.toUpperCase()}
              </h3>
              <Status
                ok={j.status === "completed" || j.status === "succeeded"}
                label={titleOf(j.status)}
              />
            </div>
            {j.error && <p role="alert">{j.error}</p>}
            {j.result?.conformance === "manual_pending" && (
              <p className="muted">
                Measured recipient requirements passed. Manual review is
                pending.
              </p>
            )}
            {j.result?.conformance === "passed" && (
              <p className="muted">
                Measured recipient requirements passed. Recipient acceptance is
                recorded separately.
              </p>
            )}
            {j.result?.conformance === "preview_only" && (
              <p className="muted">
                The recipient QC report measures this preview. Master
                qualification requires a master render.
              </p>
            )}
            {j.files?.video && (
              <video
                className="render-video"
                controls
                preload="metadata"
                src={j.files.video}
              />
            )}
            <div className="actions">
              {Object.entries(j.files || {})
                .filter(([, v]) => typeof v === "string")
                .map(([k, v]) => (
                  <a className="download" href={v} key={k} download>
                    <ArrowDownToLine size={14} />
                    {k === "qc_report" ? "Recipient QC report" : titleOf(k)}
                  </a>
                ))}
            </div>
          </div>
        ))}
      </Section>
      <div className="editorgrid">
        <Section title="Delivery and clearance">
          <form
            onSubmit={(e) => {
              e.preventDefault();
              void save(
                {
                  rights_notes: rights,
                  delivery_spec: spec,
                  ...(p.format === "ad" ? { ad_review: adReview } : {}),
                } as Partial<Project>,
                "Delivery notes saved",
              );
            }}
          >
            <Field label="Recipient delivery specification">
              <textarea
                rows={3}
                value={spec}
                onChange={(e) => setSpec(e.target.value)}
                placeholder="Recipient, profile reference and technical constraints"
              />
            </Field>
            <Field label="Production rights review">
              <textarea
                rows={3}
                value={rights}
                onChange={(e) => setRights(e.target.value)}
                placeholder="Claims, consent, permitted territories and disclosure"
              />
            </Field>
            {p.format === "ad" && (
              <fieldset className="ad-review">
                <legend>Advertising review</legend>
                <label className="check">
                  <input
                    type="checkbox"
                    checked={adReview.realistic_digital_character}
                    onChange={(e) =>
                      setAdReview({
                        ...adReview,
                        realistic_digital_character: e.target.checked,
                      })
                    }
                  />
                  Uses a realistic digital character
                </label>
                <label className="check">
                  <input
                    type="checkbox"
                    checked={adReview.replica_endorsement}
                    onChange={(e) =>
                      setAdReview({
                        ...adReview,
                        replica_endorsement: e.target.checked,
                      })
                    }
                  />
                  Uses a digital replica to endorse the product
                </label>
                {adReview.replica_endorsement && (
                  <p className="policy-note" role="status">
                    The studio’s Turkish advertising profile blocks ad masters
                    with a declared digital replica endorsement.
                  </p>
                )}
                {adReview.realistic_digital_character &&
                  p.languages.map((l) => (
                    <Field
                      key={l}
                      label={"On-screen disclosure · " + l.toUpperCase()}
                    >
                      <input
                        value={adReview.disclosure?.[l] || ""}
                        onChange={(e) =>
                          setAdReview({
                            ...adReview,
                            disclosure: {
                              ...adReview.disclosure,
                              [l]: e.target.value,
                            },
                          })
                        }
                      />
                    </Field>
                  ))}
              </fieldset>
            )}
            <button disabled={busy}>Save delivery notes</button>
          </form>
        </Section>
        <Approval {...props} stage="final" aspect={aspect} />
      </div>
      <div className="editorgrid">
        <Section title="Review link">
          <form
            onSubmit={(e) => {
              e.preventDefault();
              void review();
            }}
          >
            <Field label="Review cut">
              <select
                value={reviewJob}
                onChange={(e) => setReviewJob(e.target.value)}
              >
                <option value="latest">
                  {finishedJobs.length
                    ? "Latest completed render"
                    : "Current project notes"}
                </option>
                {finishedJobs.length > 0 && (
                  <option value="">Current project notes only</option>
                )}
                {finishedJobs.map((j) => (
                  <option key={j.id} value={j.id}>
                    {titleOf(j.mode)} · {j.language.toUpperCase()} · {j.aspect}{" "}
                    · {j.id.slice(0, 8)}
                  </option>
                ))}
              </select>
            </Field>
            <Field label="Review label">
              <input
                required
                value={label}
                onChange={(e) => setLabel(e.target.value)}
                placeholder="Producer review"
              />
            </Field>
            <button disabled={busy || !label.trim()}>
              <Link size={15} />
              Create review link
            </button>
          </form>
          {reviewUrl && (
            <a
              className="review-url"
              href={reviewUrl}
              target="_blank"
              rel="noreferrer"
            >
              Open review <ExternalLink size={14} />
            </a>
          )}
          <details className="inset">
            <summary>Reviewer feedback ({reviewRows.length})</summary>
            <button
              disabled={busy}
              onClick={() => void run(refreshReviews, "Feedback refreshed")}
            >
              Refresh feedback
            </button>
            {reviewRows.map((r) => (
              <article key={r.id} className="evidence-row">
                <h3>
                  {r.label} · {titleOf(r.status)}
                </h3>
                <small>
                  Revision {r.version} · Expires {r.expires}
                </small>
                {r.reviewer && (
                  <p>
                    {r.reviewer}
                    {r.notes ? " · " + r.notes : ""}
                  </p>
                )}
                {r.status === "open" && (
                  <button
                    disabled={busy}
                    onClick={() =>
                      void run(async () => {
                        await api(projectPath(p, "/reviews/" + r.id), "DELETE");
                        await refreshReviews();
                      }, "Review link revoked")
                    }
                  >
                    Revoke link
                  </button>
                )}
              </article>
            ))}
          </details>
        </Section>
        <Section title="Revision history">
          <form
            onSubmit={(e) => {
              e.preventDefault();
              void run(async () => {
                await api(
                  projectPath(p, "/revisions/" + rev + "/restore"),
                  "POST",
                  { version: p.version },
                );
                setRev("");
                await reload();
              }, "Revision restored as a new revision");
            }}
          >
            <Field label="Earlier revision">
              <select value={rev} onChange={(e) => setRev(e.target.value)}>
                <option value="">Select a revision</option>
                {history
                  .filter((r) => r.version !== p.version)
                  .map((r) => (
                    <option key={r.version} value={r.version}>
                      {r.version} · {r.reason}
                    </option>
                  ))}
              </select>
            </Field>
            <button disabled={busy || !rev}>Restore as new revision</button>
          </form>
        </Section>
      </div>
      <Metrics p={p} busy={busy} run={run} jobs={jobs} aspect={aspect} />
    </>
  );
}
