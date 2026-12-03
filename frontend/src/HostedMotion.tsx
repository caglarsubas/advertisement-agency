import { useEffect, useState } from "react";
import { api, projectPath, titleOf, uid } from "./types";
import type { Aspect, ProjectTools, Shot } from "./types";
import { Field } from "./ui";

type Configuration = {
  configured: boolean;
  model?: string;
  usd_per_second?: number;
  reason?: string;
};
type Item = {
  id: string;
  status: string;
  model: string;
  max_cost_usd: number;
  expires_at: string;
  message?: string;
  input: {
    shot_id: string;
    version: number;
    prompt: string;
    duration: number;
    aspect: Aspect;
  };
};
const paid = (n: number) =>
  "$" + n.toFixed(6).replace(/0+$/, "").replace(/\.$/, "");
export default function HostedMotion({
  p,
  busy,
  run,
  reload,
  shot,
  aspect,
}: { shot: Shot; aspect: Aspect } & Pick<
  ProjectTools,
  "p" | "busy" | "run" | "reload"
>) {
  const [config, setConfig] = useState<Configuration | null>(null),
    [jobs, setJobs] = useState<Item[]>([]),
    [error, setError] = useState("");
  const [prompt, setPrompt] = useState(shot.description),
    [duration, setDuration] = useState(
      Math.max(1, Math.min(15, Math.ceil(shot.duration))),
    ),
    [watch, setWatch] = useState(true);
  const [quoteId, setQuoteId] = useState(""),
    [requestId, setRequestId] = useState(uid);
  const base = projectPath(p, "/premium-motion");
  useEffect(() => {
    let live = true;
    Promise.all([api<Configuration>("/premium-motion"), api<Item[]>(base)])
      .then(([configuration, items]) => {
        if (live) {
          setConfig(configuration);
          setJobs(items);
          setError("");
        }
      })
      .catch((e) => {
        if (live) setError(e.message);
      });
    return () => {
      live = false;
    };
  }, [base, p.version]);
  useEffect(() => {
    setPrompt(shot.description);
    setDuration(Math.max(1, Math.min(15, Math.ceil(shot.duration))));
    setQuoteId("");
    setRequestId(uid());
  }, [shot.id, shot.description, shot.duration, aspect]);
  const matches = jobs.filter((j) => j.input.shot_id === shot.id);
  const pending = matches
    .filter((j) => j.status === "pending")
    .map((j) => j.id)
    .sort()
    .join(",");
  const quote = matches.find(
    (j) =>
      j.id === quoteId &&
      j.status === "quoted" &&
      j.input.version === p.version &&
      j.input.prompt === prompt &&
      j.input.duration === duration &&
      j.input.aspect === aspect,
  );
  function keep(job: Item) {
    setJobs((old) => [job, ...old.filter((j) => j.id !== job.id)]);
  }
  useEffect(() => {
    if (!pending || !watch || !config?.configured) return;
    let live = true,
      attempts = 0,
      timer: ReturnType<typeof setTimeout>;
    async function check() {
      try {
        const results = await Promise.all(
          pending
            .split(",")
            .map((id) => api<Item>(base + "/" + id + "/collect", "POST", {})),
        );
        if (!live) return;
        results.forEach(keep);
        if (results.some((j) => j.status === "completed")) await reload();
        if (!live) return;
        if (++attempts >= 30) {
          setWatch(false);
          return;
        }
        timer = setTimeout(check, 10000);
      } catch (e) {
        if (live) {
          setError((e as Error).message);
          setWatch(false);
        }
      }
    }
    timer = setTimeout(check, 7500);
    return () => {
      live = false;
      clearTimeout(timer);
    };
  }, [pending, base, watch, config?.configured]);
  const refresh = () =>
    run(async () => {
      setError("");
      setJobs(await api<Item[]>(base));
      setWatch(true);
    });
  const estimate = () =>
    run(async () => {
      const previous = matches.find((j) => j.id === requestId);
      const id =
        previous &&
        (previous.input.version !== p.version ||
          Date.parse(previous.expires_at) <= Date.now())
          ? uid()
          : requestId;
      setRequestId(id);
      const next = await api<Item>(base + "/quote", "POST", {
        request_id: id,
        version: p.version,
        shot_id: shot.id,
        prompt,
        duration,
        aspect,
      });
      keep(next);
      setQuoteId(next.id);
    });
  const submit = (item: Item) =>
    run(async () => {
      const next = await api<Item>(base + "/" + item.id + "/submit", "POST", {
        authorized_cost_usd: item.max_cost_usd,
      });
      keep(next);
      setRequestId(uid());
      setQuoteId("");
      setWatch(true);
    }, "Motion request recorded");
  return (
    <details className="inset">
      <summary>Hosted xAI motion</summary>
      {error && <p role="alert">{error}</p>}
      {!config?.configured ? (
        <p className="muted">{config?.reason || "Loading motion route."}</p>
      ) : (
        <>
          <p className="muted">
            {config.model} · 720p · {paid(config.usd_per_second || 0)} per
            second. Only the prompt, duration and frame are sent to xAI.
          </p>
          <Field label="Text-to-video prompt">
            <textarea
              required
              maxLength={4000}
              value={prompt}
              onChange={(e) => {
                setPrompt(e.target.value);
                setQuoteId("");
                setRequestId(uid());
              }}
              rows={3}
            />
          </Field>
          <Field label="Generated seconds">
            <input
              type="number"
              min="1"
              max="15"
              step="1"
              required
              value={duration || ""}
              onChange={(e) => {
                setDuration(Number(e.target.value));
                setQuoteId("");
                setRequestId(uid());
              }}
            />
          </Field>
          <div className="actions">
            <button
              type="button"
              disabled={
                busy ||
                !prompt.trim() ||
                !Number.isInteger(duration) ||
                duration < 1 ||
                duration > 15
              }
              onClick={() => void estimate()}
            >
              Get motion quote
            </button>
            {quote && (
              <button
                type="button"
                className="primary"
                disabled={busy || Date.parse(quote.expires_at) <= Date.now()}
                onClick={() => void submit(quote)}
              >
                Authorize {paid(quote.max_cost_usd)} and generate
              </button>
            )}
          </div>
        </>
      )}
      {matches.some((j) => j.status !== "quoted") && (
        <div className="top-gap">
          <button type="button" disabled={busy} onClick={() => void refresh()}>
            Refresh hosted requests
          </button>
          {matches
            .filter((j) => j.status !== "quoted")
            .map((j) => (
              <div className="evidence-row" key={j.id}>
                <strong>
                  {titleOf(j.status)} · {j.input.duration}s · {j.input.aspect}
                </strong>
                <p className="muted">{j.message}</p>
              </div>
            ))}
        </div>
      )}
    </details>
  );
}
