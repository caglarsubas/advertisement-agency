import { useEffect, useState } from "react";
import {
  ArrowDown,
  ArrowUp,
  Check,
  Clapperboard,
  Music,
  Plus,
  Trash2,
} from "lucide-react";
import { api, clock, pictureFor, projectPath, titleOf, uid } from "./types";
import type { Aspect, Language, ProjectTools, Provider, Shot } from "./types";
import { Action, Empty, Field, Section, Status } from "./ui";
import { Approval, Assistant, Media } from "./Story";
import HostedMotion from "./HostedMotion";
type Props = ProjectTools & { providers: Provider[] };
function blankShot(): Shot {
  return {
    id: uid(),
    title: "",
    description: "",
    duration: 5,
    asset_id: null,
    voiceover: {},
    composition: {},
    overlay: {},
    approved: false,
  };
}
type Job = {
  id: string;
  status: string;
  error?: string;
  result?: { asset_id?: string };
};
export function Boards(props: Props) {
  const { p, busy, save, run, reload } = props;
  const [selection, setSelection] = useState<string | null>(
      p.shots[0]?.id || null,
    ),
    [draft, setDraft] = useState<Shot>(() => p.shots[0] || blankShot()),
    [language, setLanguage] = useState<Language>(p.languages[0] || "en"),
    [aspect, setAspect] = useState<Aspect>("16:9"),
    [gen, setGen] = useState("image"),
    [takePrompt, setTakePrompt] = useState(""),
    [takeRef, setTakeRef] = useState(""),
    [endRef, setEndRef] = useState(""),
    [useRegion, setUseRegion] = useState(false),
    [region, setRegion] = useState([25, 25, 75, 75]),
    [job, setJob] = useState<Job | null>(null),
    [watchError, setWatchError] = useState("");
  const [models, setModels] = useState<
    Record<
      string,
      { model: string; configured: boolean; reason?: string; capabilities?: string[] }
    >
  >({});
  const [modelError, setModelError] = useState("");
  const supportsEndFrame =
    gen === "video" && models.video?.capabilities?.includes("first_last_frame_to_video");
  useEffect(() => {
    setEndRef("");
  }, [selection]);
  useEffect(() => {
    api<typeof models>("/local-models")
      .then(setModels)
      .catch((e) => setModelError(e.message));
  }, []);
  const index = p.shots.findIndex((s) => s.id === selection),
    source = p.shots[index];
  useEffect(
    () => setDraft(source ? { ...source } : blankShot()),
    [source, selection],
  );
  const asset = p.assets.find((x) => x.id === pictureFor(draft, aspect));
  const update = <K extends keyof Shot>(key: K, value: Shot[K]) =>
    setDraft((old) => ({ ...old, [key]: value }));
  const submit = async () => {
    const ok = await save(
      {
        shots: source
          ? p.shots.map((s) => (s.id === selection ? draft : s))
          : [...p.shots, draft],
      },
      "Shot saved",
    );
    if (ok) setSelection(draft.id);
  };
  const [reloadSerial, setReloadSerial] = useState(0);
  useEffect(() => {
    if (
      !job ||
      ["completed", "failed", "cancelled", "succeeded"].includes(job.status)
    )
      return;
    let live = true,
      timer: ReturnType<typeof setTimeout>;
    const check = async () => {
      try {
        const next = await api<Job>(projectPath(p, "/jobs/" + job.id));
        if (!live) return;
        setWatchError("");
        if (next.status === "completed" || next.status === "succeeded") {
          setJob(next);
          await reload();
          return;
        }
        if (next.status === "failed" || next.status === "cancelled") {
          setJob(next);
          return;
        }
        timer = setTimeout(check, 1500);
      } catch (e) {
        if (live) setWatchError((e as Error).message);
      }
    };
    timer = setTimeout(check, 900);
    return () => {
      live = false;
      clearTimeout(timer);
    };
  }, [job?.id, job?.status, reloadSerial, p.id]);
  const regionSource =
    gen === "image" && takeRef
      ? p.assets.find(
          (a) => a.id === takeRef && a.media_type.startsWith("image/"),
        )
      : undefined;
  const regionValid =
    region.every((v) => Number.isFinite(v) && v >= 0 && v <= 100) &&
    region[0] < region[2] &&
    region[1] < region[3];
  const generate = () =>
    run(async () => {
      const j = await api<Job>(
        projectPath(p, "/shots/" + selection + "/generate"),
        "POST",
        {
          kind: gen,
          language,
          aspect,
          seed: 42,
          prompt: takePrompt,
          reference_id: takeRef || null,
          ...(supportsEndFrame && endRef ? { end_reference_id: endRef } : {}),
          ...(regionSource && useRegion
            ? { region: region.map((n) => n / 100) }
            : {}),
        },
      );
      setJob(j);
      setWatchError("");
    }, "Generation queued");
  const adjusted = JSON.stringify(draft) !== JSON.stringify(source);
  return (
    <>
      <div className="boardsgrid">
        <section className="shotlist">
          <div className="sectionhead">
            <h2>Shot list</h2>
            <button
              className="icon"
              aria-label="Add shot"
              onClick={() => {
                setSelection(null);
                setDraft(blankShot());
              }}
            >
              <Plus />
            </button>
          </div>
          {p.shots.map((s, i) => (
            <button
              key={s.id}
              className={"shotrow " + (s.id === selection ? "active" : "")}
              onClick={() => setSelection(s.id)}
            >
              <span className="shot-index">
                {String(i + 1).padStart(2, "0")}
              </span>
              <span>
                <strong>{s.title}</strong>
                <small>
                  {clock(s.duration)}
                  {s.approved ? " · Approved" : ""}
                </small>
              </span>
            </button>
          ))}
          {!p.shots.length && (
            <Empty>Add the first shot to your storyboard.</Empty>
          )}
        </section>
        <Section
          title={source ? source.title : "New shot"}
          action={
            source ? (
              <Status
                ok={source.approved}
                label={source.approved ? "Approved" : "In review"}
              />
            ) : undefined
          }
        >
          <form
            onSubmit={(e) => {
              e.preventDefault();
              void submit();
            }}
          >
            <div className="pair">
              <Field label="Shot title">
                <input
                  value={draft.title}
                  required
                  onChange={(e) => update("title", e.target.value)}
                />
              </Field>
              <Field label="Length (seconds)">
                <input
                  type="number"
                  required
                  min=".01"
                  step=".01"
                  max={p.duration}
                  value={draft.duration || ""}
                  onChange={(e) => update("duration", Number(e.target.value))}
                />
              </Field>
            </div>
            <Field label="Scene and action">
              <textarea
                required
                rows={3}
                value={draft.description}
                onChange={(e) => update("description", e.target.value)}
              />
            </Field>
            <div className="pair">
              <Field label="Language">
                <select
                  value={language}
                  onChange={(e) => setLanguage(e.target.value as Language)}
                >
                  {p.languages.map((l) => (
                    <option key={l} value={l}>
                      {l === "tr" ? "Türkçe" : "English"}
                    </option>
                  ))}
                </select>
              </Field>
              <Field label="Composition">
                <select
                  value={aspect}
                  onChange={(e) => setAspect(e.target.value as Aspect)}
                >
                  <option>16:9</option>
                  <option>9:16</option>
                </select>
              </Field>
            </div>
            <Field label={"Voiceover · " + language.toUpperCase()}>
              <textarea
                rows={2}
                value={draft.voiceover?.[language] || ""}
                onChange={(e) =>
                  update("voiceover", {
                    ...draft.voiceover,
                    [language]: e.target.value,
                  })
                }
              />
            </Field>
            <Field label={"On-screen copy · " + language.toUpperCase()}>
              <input
                value={draft.overlay?.[language] || ""}
                onChange={(e) =>
                  update("overlay", {
                    ...draft.overlay,
                    [language]: e.target.value,
                  })
                }
              />
            </Field>
            <Field label={"Framing notes · " + aspect}>
              <input
                value={draft.composition?.[aspect] || ""}
                onChange={(e) =>
                  update("composition", {
                    ...draft.composition,
                    [aspect]: e.target.value,
                  })
                }
              />
            </Field>
            <Field label="Still camera move">
              <select
                value={draft.camera_move || "static"}
                disabled={asset?.media_type.startsWith("video/")}
                onChange={(e) => update("camera_move", e.target.value as Shot["camera_move"])}
              >
                <option value="static">Static</option>
                <option value="push-in">Push in 6%</option>
                <option value="pull-back">Pull back from 106%</option>
              </select>
            </Field>
            <details className="inset">
              <summary>References and audio</summary>
              <Field label="Reference ingredients">
                <select
                  multiple
                  value={(draft.entity_ids as string[]) || []}
                  onChange={(e) =>
                    update(
                      "entity_ids",
                      [...e.target.selectedOptions].map((o) => o.value),
                    )
                  }
                >
                  {p.entities.map((e) => (
                    <option key={e.id} value={e.id}>
                      {e.name}
                    </option>
                  ))}
                </select>
              </Field>
              <Field label="Anchor frame">
                <select
                  value={(draft.keyframe_id as string) || ""}
                  onChange={(e) =>
                    update("keyframe_id", e.target.value || null)
                  }
                >
                  <option value="">No frame selected</option>
                  {p.assets
                    .filter((a) => a.media_type?.startsWith("image/"))
                    .map((a) => (
                      <option key={a.id} value={a.id}>
                        {a.name}
                      </option>
                    ))}
                </select>
              </Field>
              <Field label={"Voice recording · " + language.toUpperCase()}>
                <select
                  value={
                    (typeof draft.voice_asset_id === "string"
                      ? draft.voice_asset_id
                      : (draft.voice_asset_id as Record<string, string>)?.[
                          language
                        ]) || ""
                  }
                  onChange={(e) => {
                    const voices = {
                      ...(typeof draft.voice_asset_id === "string"
                        ? Object.fromEntries(
                            p.languages.map((l) => [l, draft.voice_asset_id]),
                          )
                        : (draft.voice_asset_id as Record<string, string>)),
                    };
                    if (e.target.value) voices[language] = e.target.value;
                    else delete voices[language];
                    update("voice_asset_id", voices);
                  }}
                >
                  <option value="">No recording selected</option>
                  {p.assets
                    .filter((a) => a.media_type?.startsWith("audio/"))
                    .map((a) => (
                      <option key={a.id} value={a.id}>
                        {a.name}
                      </option>
                    ))}
                </select>
              </Field>
            </details>
            <Field label="Selected visual">
              <select
                value={draft.asset_id || ""}
                onChange={(e) => update("asset_id", e.target.value || null)}
              >
                <option value="">No visual selected</option>
                {p.assets
                  .filter((a) => /^(image|video)\//.test(a.media_type))
                  .map((a) => (
                    <option key={a.id} value={a.id}>
                      {a.name}
                    </option>
                  ))}
              </select>
            </Field>
            <Field label={"Picture override · " + aspect}>
              <select
                value={draft.aspect_assets?.[aspect] || ""}
                onChange={(e) => {
                  const overrides = { ...draft.aspect_assets };
                  if (e.target.value) overrides[aspect] = e.target.value;
                  else delete overrides[aspect];
                  update("aspect_assets", overrides);
                }}
              >
                <option value="">Use shared selected visual</option>
                {p.assets
                  .filter((a) => /^(image|video)\//.test(a.media_type))
                  .map((a) => (
                    <option key={a.id} value={a.id}>
                      {a.name}
                    </option>
                  ))}
              </select>
            </Field>
            {asset && (
              <div className="shot-media">
                <Media asset={asset} />
              </div>
            )}
            <div className="actions">
              <Action disabled={busy || !draft.title.trim() || !adjusted}>
                Save shot
              </Action>
              {source && (
                <button
                  type="button"
                  disabled={busy || adjusted || source.approved}
                  onClick={() =>
                    void save(
                      {
                        shots: p.shots.map((s) =>
                          s.id === selection ? { ...s, approved: true } : s,
                        ),
                      },
                      "Shot approved",
                    )
                  }
                >
                  <Check size={15} />
                  Approve shot
                </button>
              )}
            </div>
          </form>
        </Section>
      </div>
      {source && (
        <div className="editorgrid">
          <Assistant
            {...props}
            targets={[
              {
                path: "/shots/" + index + "/description",
                label: "Shot description",
              },
              {
                path: "/shots/" + index + "/voiceover/" + language,
                label: "Voiceover · " + language.toUpperCase(),
              },
              { path: "/shots/" + index + "/title", label: "Shot title" },
              {
                path: "/shots/" + index + "/overlay/" + language,
                label: "On-screen copy · " + language.toUpperCase(),
              },
              {
                path: "/shots/" + index + "/composition/" + aspect,
                label: "Framing notes · " + aspect,
              },
            ]}
          />
          <div>
            <Section title="Generate take" action={<Clapperboard size={18} />}>
              <Field label="Output">
                <select
                  value={gen}
                  onChange={(e) => {
                    setGen(e.target.value);
                    setTakeRef("");
                    setEndRef("");
                    setUseRegion(false);
                    setTakePrompt("");
                  }}
                >
                  <option value="image">Storyboard image</option>
                  <option value="video">Video take</option>
                  <option value="voice">Voice take</option>
                </select>
              </Field>
              <Field
                label={
                  gen === "voice"
                    ? "Spoken text for this take"
                    : "Take direction"
                }
                hint={
                  gen === "voice"
                    ? "Use phonetic spelling to adjust pronunciation. Leave blank to use the saved voiceover."
                    : undefined
                }
              >
                <textarea
                  rows={2}
                  value={takePrompt}
                  onChange={(e) => setTakePrompt(e.target.value)}
                  placeholder={
                    gen === "voice"
                      ? "Optional voiceover override"
                      : "Optional direction for this take"
                  }
                />
              </Field>
              <Field
                label={gen === "video" ? "Starting image" : "Conditioning reference"}
              >
                <select
                  value={takeRef}
                  onChange={(e) => setTakeRef(e.target.value)}
                >
                  <option value="">Use shot defaults</option>
                  {p.assets
                    .filter((a) =>
                      a.media_type.startsWith(
                        gen === "voice" ? "audio/" : "image/",
                      ),
                    )
                    .map((a) => (
                      <option key={a.id} value={a.id}>
                        {a.name}
                      </option>
                    ))}
                </select>
              </Field>
              {supportsEndFrame && (
                <Field
                  label="Ending image"
                  hint="Pair with a starting image from this form or the saved shot."
                >
                  <select value={endRef} onChange={(e) => setEndRef(e.target.value)}>
                    <option value="">Let the action determine the ending</option>
                    {p.assets
                      .filter((a) => a.media_type.startsWith("image/"))
                      .map((a) => (
                        <option key={a.id} value={a.id}>{a.name}</option>
                      ))}
                  </select>
                </Field>
              )}
              {regionSource && (
                <fieldset className="region-editor">
                  <legend>Image edit area</legend>
                  <label className="check">
                    <input
                      type="checkbox"
                      checked={useRegion}
                      onChange={(e) => setUseRegion(e.target.checked)}
                    />{" "}
                    Restrict edits to a rectangle
                  </label>
                  {useRegion && (
                    <>
                      <div className="region-frame">
                        <img
                          src={regionSource.url}
                          alt={"Edit region on " + regionSource.name}
                        />
                        {regionValid && (
                          <span
                            aria-hidden="true"
                            style={{
                              left: region[0] + "%",
                              top: region[1] + "%",
                              width: region[2] - region[0] + "%",
                              height: region[3] - region[1] + "%",
                            }}
                          />
                        )}
                      </div>
                      <div className="region-bounds">
                        {["Left", "Top", "Right", "Bottom"].map((name, i) => (
                          <Field key={name} label={name + " (%)"}>
                            <input
                              type="number"
                              min="0"
                              max="100"
                              step=".1"
                              value={
                                Number.isFinite(region[i]) ? region[i] : ""
                              }
                              onChange={(e) =>
                                setRegion(
                                  region.map((v, j) =>
                                    i === j ? e.target.valueAsNumber : v,
                                  ),
                                )
                              }
                            />
                          </Field>
                        ))}
                      </div>
                      {!regionValid && (
                        <p role="alert">
                          Keep the rectangle within 0–100% and give it a
                          positive width and height.
                        </p>
                      )}
                    </>
                  )}
                </fieldset>
              )}
              <p className="muted">
                {models[gen]?.model} {models[gen]?.reason || modelError}
              </p>
              <p className="muted">
                Uses this saved shot in {language.toUpperCase()} at {aspect}.
                New takes appear in the asset library for selection.
              </p>
              <button
                disabled={
                  busy ||
                  !models[gen]?.configured ||
                  (!!regionSource && useRegion && !regionValid) ||
                  adjusted ||
                  (!!job &&
                    !["completed", "failed", "cancelled", "succeeded"].includes(
                      job.status,
                    ))
                }
                onClick={() => void generate()}
              >
                Generate take
              </button>
              {job && (
                <p role="status">
                  {titleOf(job.status)}
                  {job.error ? " · " + job.error : ""}
                </p>
              )}
              {watchError && (
                <button onClick={() => setReloadSerial((v) => v + 1)}>
                  Retry job status
                </button>
              )}
            </Section>
            <HostedMotion {...props} shot={source} aspect={aspect} />
            <Approval {...props} stage="boards" />
          </div>
        </div>
      )}
    </>
  );
}
type Clip = {
  asset_id: string;
  start: number;
  duration?: number;
  gain?: number;
  language?: Language;
};
type Track = { kind: "music" | "effects" | "voice"; clips: Clip[] };
export function Timeline({ p, busy, save, run, reload }: ProjectTools) {
  const [pictureFile, setPictureFile] = useState<File | null>(null);
  const actual = p.shots.reduce((v, s) => v + s.duration, 0),
    assets = p.assets.filter((a) => a.media_type?.startsWith("audio/"));
  const tracks = (p.timeline?.tracks || []) as Track[];
  const [kind, setKind] = useState<Track["kind"]>("music"),
    [asset, setAsset] = useState(""),
    [start, setStart] = useState(0),
    [length, setLength] = useState(""),
    [gain, setGain] = useState(1),
    [lang, setLang] = useState("");
  const move = (a: number, b: number) => {
    const shots = [...p.shots];
    [shots[a], shots[b]] = [shots[b], shots[a]];
    void save({ shots }, "Shot order saved");
  };
  const add = async () => {
    const clip: Clip = {
      asset_id: asset,
      start,
      gain,
      ...(length ? { duration: Number(length) } : {}),
      ...(lang ? { language: lang as Language } : {}),
    };
    const existing = tracks.some((t) => t.kind === kind);
    await save(
      {
        timeline: {
          ...p.timeline,
          tracks: existing
            ? tracks.map((t) =>
                t.kind === kind ? { ...t, clips: [...t.clips, clip] } : t,
              )
            : [...tracks, { kind, clips: [clip] }],
        },
      },
      "Audio clip added",
    );
  };
  return (
    <>
      <Section
        title="Picture edit"
        action={
          <Status
            ok={Math.abs(actual - p.duration) < 0.02}
            label={clock(actual) + " / " + clock(p.duration)}
          />
        }
      >
        <div className="filmstrip" aria-label="Relative shot durations">
          {p.shots.map((s, i) => (
            <div
              key={s.id}
              style={{ flexGrow: s.duration }}
              title={s.title + " · " + clock(s.duration)}
            >
              {String(i + 1).padStart(2, "0")}
            </div>
          ))}
        </div>
        {p.shots.map((s, i) => (
          <div className="timeline-row" key={s.id}>
            <span className="shot-index">{String(i + 1).padStart(2, "0")}</span>
            <b>{s.title}</b>
            <span className="time">{clock(s.duration)}</span>
            <button
              className="icon"
              aria-label={"Move " + s.title + " earlier"}
              disabled={busy || i === 0}
              onClick={() => move(i, i - 1)}
            >
              <ArrowUp />
            </button>
            <button
              className="icon"
              aria-label={"Move " + s.title + " later"}
              disabled={busy || i === p.shots.length - 1}
              onClick={() => move(i, i + 1)}
            >
              <ArrowDown />
            </button>
          </div>
        ))}
        {!p.shots.length && (
          <Empty>
            Add shots in the storyboard to assemble your picture track.
          </Empty>
        )}
      </Section>
      <details className="plan-draft">
        <summary>Conform a picture edit from OTIO</summary>
        <p>
          Import the Picture track from an edited studio timeline. This updates
          cuts, shot order and source trims. Existing audio tracks stay on the
          timeline.
        </p>
        <Field label="Editorial timeline">
          <input
            type="file"
            accept=".otio"
            onChange={(e) => setPictureFile(e.target.files?.[0] || null)}
          />
        </Field>
        <button
          disabled={busy || !pictureFile}
          onClick={() =>
            void run(async () => {
              if (!pictureFile) return;
              const body = new FormData();
              body.append("file", pictureFile);
              body.append("version", String(p.version));
              await api(projectPath(p, "/timeline/import"), "POST", body);
              await reload();
              setPictureFile(null);
            }, "Picture edit conformed")
          }
        >
          Import picture edit
        </button>
      </details>
      <Section title="Audio tracks" action={<Music size={18} />}>
        {tracks.map((t, i) =>
          t.clips.map((c, j) => (
            <div className="track-row" key={i + "-" + j}>
              <div>
                <strong>
                  {p.assets.find((a) => a.id === c.asset_id)?.name ||
                    c.asset_id}
                </strong>
                <small>
                  {titleOf(t.kind)} · {clock(c.start)}
                  {c.language ? " · " + c.language.toUpperCase() : ""}
                </small>
              </div>
              <button
                className="icon"
                aria-label="Remove audio clip"
                disabled={busy}
                onClick={() =>
                  void save(
                    {
                      timeline: {
                        tracks: tracks
                          .map((old, k) =>
                            k === i
                              ? {
                                  ...old,
                                  clips: old.clips.filter((_, v) => v !== j),
                                }
                              : old,
                          )
                          .filter((x) => x.clips.length),
                      },
                    },
                    "Audio clip removed",
                  )
                }
              >
                <Trash2 />
              </button>
            </div>
          )),
        )}
        {!assets.length ? (
          <Empty>
            Import an audio file in Ingredients to add music, effects or a voice
            track.
          </Empty>
        ) : (
          <form
            onSubmit={(e) => {
              e.preventDefault();
              void add();
            }}
          >
            <div className="pair">
              <Field label="Audio asset">
                <select
                  required
                  value={asset}
                  onChange={(e) => setAsset(e.target.value)}
                >
                  <option value="">Select asset</option>
                  {assets.map((a) => (
                    <option key={a.id} value={a.id}>
                      {a.name}
                    </option>
                  ))}
                </select>
              </Field>
              <Field label="Track">
                <select
                  value={kind}
                  onChange={(e) => setKind(e.target.value as Track["kind"])}
                >
                  {["music", "effects", "voice"].map((x) => (
                    <option key={x} value={x}>
                      {titleOf(x)}
                    </option>
                  ))}
                </select>
              </Field>
            </div>
            <div className="pair">
              <Field label="Start (seconds)">
                <input
                  type="number"
                  min="0"
                  max={p.duration - 0.01}
                  step=".01"
                  required
                  value={start}
                  onChange={(e) => setStart(Number(e.target.value))}
                />
              </Field>
              <Field label="Clip length (seconds)">
                <input
                  type="number"
                  min=".01"
                  max={p.duration - start}
                  step=".01"
                  value={length}
                  placeholder="Use source length"
                  onChange={(e) => setLength(e.target.value)}
                />
              </Field>
            </div>
            <div className="pair">
              <Field label="Gain">
                <input
                  type="number"
                  min="0"
                  max="8"
                  step=".01"
                  value={gain}
                  onChange={(e) => setGain(Number(e.target.value))}
                />
              </Field>
              <Field label="Audio language">
                <select value={lang} onChange={(e) => setLang(e.target.value)}>
                  <option value="">All languages</option>
                  {p.languages.map((x) => (
                    <option key={x}>{x}</option>
                  ))}
                </select>
              </Field>
            </div>
            <button disabled={!asset || busy}>
              <Plus size={15} />
              Add clip
            </button>
          </form>
        )}
      </Section>
    </>
  );
}
