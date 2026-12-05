import { useEffect, useRef, useState } from "react";
import { api, pictureFor, projectPath, titleOf } from "./types";
import type { Aspect, Language, ProjectTools, Shot } from "./types";
import { Field } from "./ui";
import FrameRegion, { validRegion } from "./FrameRegion";
import KnownDefects, { technicalCategory, validFinding } from "./KnownDefects";
import type { FrameFinding } from "./KnownDefects";
type ActionReview = "auto" | "handoff" | "general";
type EvidenceStatus = "supported" | "unverified" | "contradicted";
type HandoffEvidence = {
  status: EvidenceStatus;
  details?: string;
  checks: Record<string, { status: EvidenceStatus; description: string; frames: number[] }>;
  observations?: { frame: number; observation: string }[];
  tracks?: { frame_count: number };
};
type Iteration = {
  iteration: number;
  mistake_ratio: number;
  affected_frames: number;
  frame_count: number;
  fps: number;
  frame_times?: number[];
  duration_seconds?: number;
  unassessed_frames: number;
  retained: boolean;
  findings: (FrameFinding & { origin?: string })[];
  unassessed_ranges?: [number, number][];
  scene_comparison?: { requires_review: boolean; reason: string };
  handoff_evidence?: HandoffEvidence;
  family_evidence?: {
    status: "supported" | "missing" | "unverified";
    comparison?: {
      difference_or_agreement: string;
      beginning: { frame: number; visible: string };
      middle: { frame: number; visible: string };
      ending: { frame: number; visible: string };
    };
    reason?: string;
    error?: string;
  };
  action_evidence?: {
    status: "supported" | "missing" | "unverified";
    observations: {
      phase: "before" | "event" | "after";
      frame: number;
      visibility: "shown" | "contradicted" | "unreadable";
      observation: string;
    }[];
    error?: string;
  };
};
type RepairJob = {
  id: string;
  kind: string;
  shot_id: string;
  aspect: Aspect;
  status: string;
  mode: "visual" | "technical";
  max_iterations: number;
  target_reduction: number;
  created_at: string;
  error?: string;
  can_retry_review?: boolean;
  files?: Record<string, string>;
  result?: {
    history: Iteration[];
    interrupted_iterations?: number[];
    verification_gaps?: FrameFinding[];
    editorial_notes?: string[];
    baseline_ratio?: number;
    best_ratio?: number;
    best_iteration?: number;
    output_iteration?: number;
    output_feedback?: string[];
    relative_reduction?: number;
    stop_reason?: string;
    asset_id?: string;
  };
};
const percent = (ratio: number) =>
  new Intl.NumberFormat(undefined, {
    style: "percent",
    maximumFractionDigits: 2,
  }).format(ratio);
const pending = (job: RepairJob) => ["queued", "running"].includes(job.status);
const takeName = (index: number) =>
  index === 0 ? "Baseline" : "Repair " + index;
const stopLabels: Record<string, string> = {
  baseline_clear: "No measured defects in the baseline",
  target_reached: "Reduction target reached",
  iteration_limit: "Repair limit reached",
  review_inconclusive: "Review inconclusive",
  handoff_supported: "Handoff supported by frame evidence",
  action_supported: "Requested action supported by frame evidence",
};

function evidenceUrl(file: string, item: Iteration, finding: Pick<FrameFinding, "start_frame" | "end_frame">) {
  const start =
    item.frame_times?.[finding.start_frame] ?? finding.start_frame / item.fps;
  const next = finding.end_frame + 1;
  const end =
    (next === item.frame_count
      ? item.duration_seconds
      : item.frame_times?.[next]) ?? next / item.fps;
  return file + "#t=" + start.toFixed(6) + "," + end.toFixed(6);
}

const handoffChecks: Record<string, string> = {
  grip_topology: "Grip formation",
  shared_support: "Support during release",
  solo_carry: "Carry after release",
};

function FrameCitation({ item, file, frame }: { item: Iteration; file?: string; frame: number }) {
  const label = "Frame " + frame;
  return file && item.fps > 0 ? (
    <a href={evidenceUrl(file, item, { start_frame: frame, end_frame: frame })}
      target="_blank" rel="noreferrer">{label}</a>
  ) : <>{label}</>;
}

function ActionResults({ item, file }: { item: Iteration; file?: string }) {
  const evidence = item.action_evidence;
  if (!evidence) return null;
  return (
    <details>
      <summary>Requested action · {titleOf(evidence.status)}</summary>
      {evidence.error && <p>{evidence.error}</p>}
      {evidence.observations.length > 0 && (
        <ol>
          {evidence.observations.map(pose => (
            <li key={pose.phase}>
              <strong>{titleOf(pose.phase)}</strong> · <FrameCitation item={item} file={file} frame={pose.frame} />
              {" · "}{titleOf(pose.visibility)}. {pose.observation}
            </li>
          ))}
        </ol>
      )}
    </details>
  );
}

function BriefComparison({ item, file }: { item: Iteration; file?: string }) {
  const evidence = item.family_evidence;
  if (!evidence) return null;
  const comparison = evidence.comparison;
  return (
    <details>
      <summary>Visible action compared with the brief · {titleOf(evidence.status)}</summary>
      {evidence.reason && <p>{evidence.reason}</p>}
      {evidence.error && <p>{evidence.error}</p>}
      {comparison && <>
        <p>{comparison.difference_or_agreement}</p>
        <ol>
          {[comparison.beginning, comparison.middle, comparison.ending].map(pose => (
            <li key={pose.frame}>
              <FrameCitation item={item} file={file} frame={pose.frame} /> · {pose.visible}
            </li>
          ))}
        </ol>
      </>}
    </details>
  );
}

function HandoffResults({ item, file }: { item: Iteration; file?: string }) {
  const evidence = item.handoff_evidence;
  if (!evidence) return null;
  return (
    <div>
      <p><strong>Handoff · {titleOf(evidence.status)}</strong></p>
      {evidence.details && <p>{evidence.details}</p>}
      <ul>
        {Object.entries(evidence.checks).map(([key, check]) => (
          <li key={key}>
            <strong>{handoffChecks[key] ?? titleOf(key)}</strong> · {titleOf(check.status)}
            <p>{check.description}</p>
            {check.frames.map((frame, i) => (
              <span key={frame}>{i > 0 && " · "}<FrameCitation item={item} file={file} frame={frame} /></span>
            ))}
          </li>
        ))}
      </ul>
      {evidence.tracks && <p>{evidence.tracks.frame_count} source frames examined for both working hands and the cup.</p>}
      {!!evidence.observations?.length && (
        <details>
          <summary>Frame observations ({evidence.observations.length})</summary>
          <ul>
            {evidence.observations.map((pose) => (
              <li key={pose.frame}><FrameCitation item={item} file={file} frame={pose.frame} /> · {pose.observation}</li>
            ))}
          </ul>
        </details>
      )}
    </div>
  );
}

function RepairResults({ job }: { job: RepairJob }) {
  const result = job.result;
  const history = result?.history ?? [];
  const interrupted = result?.interrupted_iterations ?? [];
  return (
    <div className="repair-results">
      <p role="status">
        <strong>
          {job.status === "completed" && result?.stop_reason
            ? (stopLabels[result.stop_reason] ?? titleOf(result.stop_reason))
            : titleOf(job.status)}
        </strong>
        {" · "}
        {job.mode === "technical" ? "Technical review" : "Visual review"}
        {pending(job) &&
          history.length > 0 &&
          " · " +
            (history.length - 1 + interrupted.length) +
            " of " +
            job.max_iterations +
            " repair attempts used"}
      </p>
      {job.error && <p role="alert">{job.error}</p>}
      {!!result?.editorial_notes?.length && (
        <div>
          <strong>Editorial notes on the starting take</strong>
          <ul>
            {result.editorial_notes.map((note, i) => (
              <li key={i}>{note}</li>
            ))}
          </ul>
        </div>
      )}
      {!!result?.verification_gaps?.length && (
        <div>
          <strong>Known defects the reviewer could not verify</strong>
          <ul>
            {result.verification_gaps.map((finding, i) => (
              <li key={i}>
                Frames {finding.start_frame}–{finding.end_frame} ·{" "}
                {titleOf(finding.category)} · {finding.description}
              </li>
            ))}
          </ul>
        </div>
      )}
      {interrupted.length > 0 && (
        <p>Interrupted repair attempts · {interrupted.join(", ")}</p>
      )}
      {result && history.length > 0 && (
        <>
          <dl className="measure-list">
            <div>
              <dt>Baseline defect ratio</dt>
              <dd>
                {result.baseline_ratio == null
                  ? "Pending"
                  : percent(result.baseline_ratio)}
              </dd>
            </div>
            <div>
              <dt>Lowest measured defect ratio</dt>
              <dd>
                {result.best_ratio == null
                  ? "Pending"
                  : percent(result.best_ratio)}
              </dd>
            </div>
            <div>
              <dt>Measured reduction</dt>
              <dd>
                {result.relative_reduction == null
                  ? "Unavailable"
                  : percent(result.relative_reduction)}{" "}
                (target {percent(job.target_reduction)})
              </dd>
            </div>
          </dl>
          {history.map((item) => (
            <details className="evidence-row" key={item.iteration}>
              <summary>
                {takeName(item.iteration)} · {percent(item.mistake_ratio)}
                {item.action_evidence && " · Requested action " + item.action_evidence.status}
                {item.handoff_evidence && " · Handoff " + item.handoff_evidence.status}
                {item.iteration === result.best_iteration &&
                  " · Lowest measured ratio"}
                {!item.retained && " · Earlier take kept"}
              </summary>
              <p>
                {item.affected_frames} affected of {item.frame_count} frames ·{" "}
                {item.unassessed_frames} unassessed
              </p>
              {item.scene_comparison?.requires_review && <p>{item.scene_comparison.reason}</p>}
              <ActionResults item={item} file={job.files?.["take_" + item.iteration]} />
              <BriefComparison item={item} file={job.files?.["take_" + item.iteration]} />
              <HandoffResults item={item} file={job.files?.["take_" + item.iteration]} />
              {job.files?.["take_" + item.iteration] && (
                <a href={job.files["take_" + item.iteration]} target="_blank" rel="noreferrer">Watch this take</a>
              )}
              {!!item.unassessed_ranges?.length && (
                <p>Frames needing review · {item.unassessed_ranges.map(([a, b]) => a === b ? a : a + "–" + b).join(", ")}</p>
              )}
              {item.findings.length > 0 && (
                <ul>
                  {item.findings.map((finding, i) => (
                    <li key={i}>
                      <strong>
                        {finding.start_frame === finding.end_frame
                          ? "Frame " + finding.start_frame
                          : "Frames " +
                            finding.start_frame +
                            "–" +
                            finding.end_frame}
                      </strong>
                      {" · "}
                      {titleOf(finding.category)}
                      {" · "}
                      {titleOf(finding.severity)}
                      {" · "}
                      {finding.origin === "editor" ? "Editor" : "Detected"}
                      <p>{finding.description}</p>
                      {job.files?.["take_" + item.iteration] &&
                        item.fps > 0 && (
                          <a
                            href={evidenceUrl(
                              job.files["take_" + item.iteration],
                              item,
                              finding,
                            )}
                            target="_blank"
                            rel="noreferrer"
                          >
                            View flagged frames
                          </a>
                        )}
                    </li>
                  ))}
                </ul>
              )}
            </details>
          ))}
        </>
      )}
      {job.files?.best_video && result?.output_iteration != null && (
        <div>
          <p><strong>{result.output_iteration === 0
            ? "Starting take retained"
            : "Repair " + result.output_iteration + (result.stop_reason === "handoff_supported"
              ? " shows the required handoff"
              : result.stop_reason === "action_supported" ? " shows the requested action"
              : " met the measured target")}</strong></p>
          {!!result.output_feedback?.length && (
            <div role="status">
              <strong>Changes required on the reviewed take</strong>
              <ul>{result.output_feedback.map((note, i) => <li key={i}>{note}</li>)}</ul>
            </div>
          )}
          <video
            className="repair-preview"
            src={job.files.best_video}
            controls
            preload="metadata"
            aria-label={result.output_iteration === 0 ? "Starting take" : "Reviewed repair"}
          />
        </div>
      )}
      {job.files?.report && (
        <a className="asset-link" href={job.files.report}>
          Download repair report
        </a>
      )}
    </div>
  );
}

type Props = Pick<ProjectTools, "p" | "busy" | "run" | "reload"> & {
  shot: Shot;
  aspect: Aspect;
  language: Language;
  dirty: boolean;
};

export default function ShotRepair({
  p,
  busy,
  run,
  reload,
  shot,
  aspect,
  language,
  dirty,
}: Props) {
  const videos = p.assets.filter((asset) =>
    asset.media_type.startsWith("video/"),
  );
  const selectedVideo = videos.find(
    (asset) => asset.id === pictureFor(shot, aspect),
  );
  const [source, setSource] = useState<string | null>(null);
  const sourceId = source ?? selectedVideo?.id ?? "";
  const sourceVideo = videos.find((asset) => asset.id === sourceId);
  const exceedsDuration = sourceId
    ? Number(sourceVideo?.duration_seconds) > 15.001
    : shot.duration > 15;
  const [customInstruction, setInstruction] = useState<string | null>(null);
  const instruction = customInstruction ?? shot.description.slice(0, 3000);
  const [mode, setMode] = useState<RepairJob["mode"]>("visual");
  const [actionReview, setActionReview] = useState<ActionReview>("auto");
  const [openingBySource, setOpeningBySource] = useState<Record<string, string>>({});
  const opening = openingBySource[sourceId] ?? "";
  const [limit, setLimit] = useState("10");
  const [target, setTarget] = useState("50");
  const [useRegion, setUseRegion] = useState(false);
  const [bounds, setBounds] = useState([25, 25, 75, 75]);
  const focus = useRegion && mode === "visual";
  const [defectsBySource, setDefectsBySource] = useState<
    Record<string, FrameFinding[]>
  >({});
  const known = defectsBySource[sourceId] ?? [];
  const validKnown = known.every(
    (item) =>
      validFinding(item) &&
      (mode === "visual" || technicalCategory(item.category)),
  );
  const [open, setOpen] = useState(false);
  const [jobs, setJobs] = useState<RepairJob[]>([]);
  const [selected, setSelected] = useState("");
  const [loaded, setLoaded] = useState(false);
  const [watchError, setWatchError] = useState("");
  const [refresh, setRefresh] = useState(0);
  const base = projectPath(p, "/jobs");
  const job = jobs.find((item) => item.id === selected) ?? jobs[0];
  const activeIds = jobs
    .filter(pending)
    .map((item) => item.id)
    .sort()
    .join(",");
  const editor = useRef({ dirty, reload });
  useEffect(() => {
    editor.current = { dirty, reload };
  }, [dirty, reload]);
  useEffect(() => {
    if (!open) return;
    let live = true;
    setLoaded(false);
    const query = new URLSearchParams({
      kind: "repair-loop",
      shot_id: shot.id,
    });
    api<RepairJob[]>(base + "?" + query)
      .then((all) => {
        if (!live) return;
        setJobs(
          all.filter(
            (item) =>
              item.kind === "repair-loop" &&
              item.shot_id === shot.id &&
              item.aspect === aspect,
          ),
        );
        setLoaded(true);
        setWatchError("");
      })
      .catch((error: Error) => {
        if (live) setWatchError(error.message);
      });
    return () => {
      live = false;
    };
  }, [open, refresh, base, shot.id, aspect]);
  useEffect(() => {
    if (!open || !loaded || !activeIds) return;
    let live = true;
    let timer: ReturnType<typeof setTimeout>;
    async function check() {
      try {
        const updates = await Promise.all(
          activeIds.split(",").map((id) => api<RepairJob>(base + "/" + id)),
        );
        if (!live) return;
        setJobs((current) =>
          current.map(
            (item) => updates.find((next) => next.id === item.id) ?? item,
          ),
        );
        setWatchError("");
        if (
          !editor.current.dirty &&
          updates.some((item) => !pending(item) && item.result?.asset_id)
        ) {
          await editor.current.reload();
        }
        if (live && updates.some(pending)) timer = setTimeout(check, 2000);
      } catch (error) {
        if (live) setWatchError((error as Error).message);
      }
    }
    timer = setTimeout(check, 1500);
    return () => {
      live = false;
      clearTimeout(timer);
    };
  }, [open, loaded, activeIds, base]);

  const start = () =>
    run(async () => {
      const queued = await api<RepairJob>(
        projectPath(
          p,
          "/shots/" + encodeURIComponent(shot.id) + "/repair-loop",
        ),
        "POST",
        {
          version: p.version,
          aspect,
          language,
          instruction: instruction.trim(),
          mode,
          ...(mode === "visual" && { action_review: actionReview }),
          source_asset_id: sourceId || null,
          ...(sourceId && opening && mode === "visual" && { corrected_opening_id: opening }),
          max_iterations: Number(limit),
          target_reduction: Number(target) / 100,
          ...(focus && { region: bounds.map((v) => v / 100) }),
          ...(sourceId &&
            known.length && {
              confirmed_findings: known.map((item) => ({
                ...item,
                description: item.description.trim(),
              })),
            }),
        },
      );
      setJobs((current) => [
        queued,
        ...current.filter((item) => item.id !== queued.id),
      ]);
      setSelected(queued.id);
    }, "Repair loop queued");
  const updateJob = (id: string, action: "cancel" | "retry-review") =>
    run(async () => {
      await api(base + "/" + id + "/" + action, "POST");
      setRefresh((value) => value + 1);
    });
  return (
    <details
      className="inset repair-loop"
      onToggle={(event) => setOpen(event.currentTarget.open)}
    >
      <summary>Review and repair video</summary>
      <form
        onSubmit={(e) => {
          e.preventDefault();
          void start();
        }}
      >
        <Field
          label="Starting take"
          hint="A whole video take or a new shot up to 15 seconds."
        >
          <select value={sourceId} onChange={(e) => setSource(e.target.value)}>
            <option value="">Generate a new video from the shot</option>
            {videos.map((asset) => (
              <option key={asset.id} value={asset.id}>
                {asset.name}
                {asset.id === selectedVideo?.id && " · selected picture"}
              </option>
            ))}
          </select>
        </Field>
        <Field
          label="Review method"
          hint={
            mode === "technical"
              ? "Checks for isolated flashes and frozen motion."
              : "Checks action, anatomy and contact across consecutive frames with the visual reviewer."
          }
        >
          <select
            value={mode}
            onChange={(e) => setMode(e.target.value as RepairJob["mode"])}
          >
            <option value="visual">
              Visual continuity and technical defects
            </option>
            <option value="technical">Technical frame defects only</option>
          </select>
        </Field>
        {mode === "visual" && (
          <Field label="Action review" hint="Handoff review looks for grip formation, shared support, release and solo carry.">
            <select value={actionReview} onChange={(e) => setActionReview(e.target.value as ActionReview)}>
              <option value="auto">Detect handoffs from the shot direction</option>
              <option value="handoff">Require handoff evidence</option>
              <option value="general">General visual review</option>
            </select>
          </Field>
        )}
        {sourceId && mode === "visual" && (
          <Field label="Corrected opening frame" hint="Choose an edited project image to regenerate the entire performance from that pose.">
            <select value={opening} onChange={(e) => setOpeningBySource({ ...openingBySource, [sourceId]: e.target.value })}>
              <option value="">Use the starting take</option>
              {p.assets.filter((a) => a.media_type.startsWith("image/")).map((a) => (
                <option key={a.id} value={a.id}>{a.name}</option>
              ))}
            </select>
          </Field>
        )}
        <Field
          label="Action to preserve"
          hint="Describe what must stay visible and physically consistent through the shot."
        >
          <textarea
            required
            maxLength={3000}
            rows={3}
            value={instruction}
            onChange={(e) => setInstruction(e.target.value)}
          />
        </Field>
        {mode === "visual" && (
          <fieldset className="region-editor">
            <label className="check">
              <input
                type="checkbox"
                checked={useRegion}
                onChange={(e) => setUseRegion(e.target.checked)}
              />{" "}
              Magnify a region for visual review
            </label>
            {focus && (
              <FrameRegion bounds={bounds} onChange={setBounds}>
                {sourceVideo && (
                  <video
                    src={sourceVideo.url}
                    controls
                    preload="metadata"
                    aria-label="Review region on starting take"
                  />
                )}
              </FrameRegion>
            )}
          </fieldset>
        )}
        {sourceId && (
          <KnownDefects
            findings={known}
            technical={mode === "technical"}
            onChange={(items) =>
              setDefectsBySource((current) => ({
                ...current,
                [sourceId]: items,
              }))
            }
          />
        )}
        <div className="pair">
          <Field
            label="Target reduction (%)"
            hint="Relative decrease in the share of frames with confirmed defects."
          >
            <input
              required
              type="number"
              min="0"
              max="100"
              step="any"
              value={target}
              onChange={(e) => setTarget(e.target.value)}
            />
          </Field>
          <Field label="Maximum repairs" hint="After the baseline review.">
            <input
              required
              type="number"
              min="1"
              max="10"
              step="1"
              value={limit}
              onChange={(e) => setLimit(e.target.value)}
            />
          </Field>
        </div>
        {dirty && (
          <p className="muted">Save the shot edits before starting a repair.</p>
        )}
        {exceedsDuration && (
          <p role="alert">
            This take exceeds the 15-second limit. Choose a shorter take.
          </p>
        )}
        <button
          type="submit"
          disabled={
            busy ||
            dirty ||
            !loaded ||
            !!activeIds ||
            !instruction.trim() ||
            Number(target) <= 0 ||
            exceedsDuration ||
            !validKnown ||
            (focus && !validRegion(bounds))
          }
        >
          Start review and repair
        </button>
      </form>
      {watchError && (
        <div role="alert">
          <p>{watchError}</p>
          <button
            type="button"
            onClick={() => setRefresh((value) => value + 1)}
          >
            Retry job status
          </button>
        </div>
      )}
      {job && (
        <div className="top-gap">
          {jobs.length > 1 && (
            <Field label="Repair run">
              <select
                value={job.id}
                onChange={(e) => setSelected(e.target.value)}
              >
                {jobs.map((item) => (
                  <option key={item.id} value={item.id}>
                    {new Date(item.created_at).toLocaleString()} ·{" "}
                    {titleOf(item.status)}
                  </option>
                ))}
              </select>
            </Field>
          )}
          <RepairResults job={job} />
          {pending(job) && (
            <button
              type="button"
              disabled={busy}
                onClick={() => void updateJob(job.id, "cancel")}
            >
              Cancel repair loop
            </button>
          )}
          {job.can_retry_review && (
            <button type="button" disabled={busy} onClick={() => void updateJob(job.id, "retry-review")}>
              Retry review of saved take
            </button>
          )}
        </div>
      )}
    </details>
  );
}
