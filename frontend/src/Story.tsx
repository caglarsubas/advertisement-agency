import { useCallback, useEffect, useState } from "react";
import {
  ArrowRight,
  Check,
  File,
  Plus,
  ShieldCheck,
  Sparkles,
  Trash2,
  Upload,
  X,
} from "lucide-react";
import { api, projectPath, titleOf, uid } from "./types";
import type {
  Asset,
  Aspect,
  Entity,
  Production,
  Project,
  ProjectTools,
  Proposal,
  Provider,
  Unit,
} from "./types";
import { Action, Empty, Field, Section, Status } from "./ui";
import PlanDraft from "./PlanDraft";
type Props = ProjectTools & { providers: Provider[] };
const txt = (v: unknown) =>
  typeof v === "string" ? v : JSON.stringify(v, null, 2);
export function Assistant({
  p,
  busy,
  run,
  reload,
  providers,
  targets,
}: {
  p: Project;
  busy: boolean;
  run: ProjectTools["run"];
  reload: ProjectTools["reload"];
  providers: Provider[];
  targets: { path: string; label: string }[];
}) {
  const [target, setTarget] = useState(targets[0]?.path || ""),
    [instruction, setInstruction] = useState(""),
    [provider, setProvider] = useState("offline"),
    [proposals, setProposals] = useState<Proposal[]>([]),
    [cost, setCost] = useState<number | null>(null),
    [error, setError] = useState("");
  const load = useCallback(
    async () =>
      setProposals(await api<Proposal[]>(projectPath(p, "/proposals"))),
    [p.id],
  );
  useEffect(() => {
    void load().catch((e) => setError(e.message));
  }, [load, p.version]);
  useEffect(() => {
    setCost(null);
  }, [target, instruction, provider, p.version]);
  useEffect(() => {
    if (!targets.some((t) => t.path === target))
      setTarget(targets[0]?.path || "");
  }, [targets, target]);
  const hosted = !["offline", "ollama"].includes(provider);
  const request = async () => {
    const body = { target, instruction, provider };
    await run(async () => {
      if (hosted && cost === null) {
        const quote = await api<Record<string, unknown>>(
          projectPath(p, "/proposals/estimate"),
          "POST",
          body,
        );
        const n = Number(
          quote.max_cost_usd ??
            quote.estimated_cost_usd ??
            quote.estimated_usd ??
            quote.cost_usd ??
            quote.authorized_cost_usd,
        );
        if (!Number.isFinite(n) || n < 0)
          throw new Error("The provider did not return a usable estimate.");
        setCost(n);
        return;
      }
      await api(projectPath(p, "/proposals"), "POST", {
        ...body,
        ...(hosted ? { authorized_cost_usd: cost } : {}),
      });
      setInstruction("");
      setCost(null);
      await load();
      await reload();
    });
  };
  const decide = async (id: string, d: string) =>
    run(
      async () => {
        await api(projectPath(p, "/proposals/" + id + "/" + d), "POST", {});
        await reload();
        await load();
      },
      d === "accept" ? "Proposal applied" : "Proposal dismissed",
    );
  const visible = proposals.filter(
    (s) =>
      targets.some((t) => t.path === s.target) &&
      (!s.status ||
        s.status === "pending" ||
        s.status === "proposed" ||
        s.status === "open"),
  );
  return (
    <Section title="Production assistant" action={<Sparkles size={18} />}>
      <form
        className="assistant-form"
        onSubmit={(e) => {
          e.preventDefault();
          void request();
        }}
      >
        <div className="pair">
          <Field label="Adjust">
            <select value={target} onChange={(e) => setTarget(e.target.value)}>
              {targets.map((t) => (
                <option key={t.path} value={t.path}>
                  {t.label}
                </option>
              ))}
            </select>
          </Field>
          <Field label="Provider">
            <select
              value={provider}
              onChange={(e) => setProvider(e.target.value)}
            >
              {!providers.some((x) => x.id === "offline") && (
                <option value="offline">Offline assistant</option>
              )}
              {providers.map((x) => (
                <option
                  key={x.id}
                  value={x.id}
                  disabled={!x.configured && x.id !== "offline"}
                >
                  {x.label || titleOf(x.id)}
                  {!x.configured && x.id !== "offline" ? " · Unconfigured" : ""}
                </option>
              ))}
            </select>
          </Field>
        </div>
        <Field label="Direction">
          <textarea
            required
            rows={2}
            value={instruction}
            placeholder="Describe the change you want to review"
            onChange={(e) => setInstruction(e.target.value)}
          />
        </Field>
        <button disabled={busy || !target || !instruction.trim()}>
          {hosted && cost === null
            ? "Estimate proposal"
            : hosted
              ? "Authorize up to $" + cost?.toFixed(4) + " and propose"
              : "Propose a change"}
          <ArrowRight size={15} />
        </button>
      </form>
      {error && <p role="alert">{error}</p>}
      {visible.map((s) => (
        <div key={s.id} className="proposal">
          <small>
            {targets.find((t) => t.path === s.target)?.label} ·{" "}
            {s.provider || provider}
          </small>
          <h3>Proposed change</h3>
          <details>
            <summary>Current version</summary>
            <p className="preserve">{txt(s.before)}</p>
          </details>
          <p className="preserve">{txt(s.after)}</p>
          <div className="actions">
            <button
              className="primary"
              disabled={busy}
              onClick={() => void decide(s.id, "accept")}
            >
              <Check size={15} />
              Accept
            </button>
            <button disabled={busy} onClick={() => void decide(s.id, "reject")}>
              <X size={15} />
              Reject
            </button>
          </div>
        </div>
      ))}
    </Section>
  );
}
export function Approval({
  p,
  busy,
  run,
  reload,
  stage,
  aspect,
}: {
  p: Project;
  busy: boolean;
  run: ProjectTools["run"];
  reload: ProjectTools["reload"];
  stage: "script" | "boards" | "final";
  aspect?: Aspect;
}) {
  const [name, setName] = useState(""),
    [notes, setNotes] = useState("");
  const entries = Array.isArray(p.approvals)
    ? p.approvals
    : Object.entries((p.approvals || {}) as Record<string, unknown>).map(
        ([stage, value]) => ({
          stage,
          ...(typeof value === "object" ? (value as object) : { value }),
        }),
      );
  const record = entries
    .filter(
      (v: Record<string, unknown>) =>
        v?.stage === stage && (!aspect || !v.aspect || v.aspect === aspect),
    )
    .at(-1);
  const approved =
    !!record &&
    record.approved !== false &&
    record.status !== "stale" &&
    record.value !== false;
  return (
    <Section
      title={
        stage === "boards"
          ? "Storyboard approval"
          : stage === "final"
            ? "Final approval" + (aspect ? " · " + aspect : "")
            : "Script approval"
      }
      action={<ShieldCheck size={18} />}
    >
      <Status
        ok={approved}
        label={
          approved
            ? "Approved" + (record.reviewer ? " by " + record.reviewer : "")
            : "Awaiting review"
        }
      />
      <form
        className="top-gap"
        onSubmit={(e) => {
          e.preventDefault();
          void run(async () => {
            await api(projectPath(p, "/approvals"), "POST", {
              stage,
              aspect,
              reviewer: name.trim(),
              notes,
              version: p.version,
            });
            await reload();
          }, "Approval recorded");
        }}
      >
        <div className="pair">
          <Field label="Reviewer">
            <input
              required
              value={name}
              placeholder="Reviewer name"
              onChange={(e) => setName(e.target.value)}
            />
          </Field>
          <Field label="Review notes">
            <input
              value={notes}
              placeholder="Optional"
              onChange={(e) => setNotes(e.target.value)}
            />
          </Field>
        </div>
        <button disabled={busy || !name.trim()}>
          <Check size={15} />
          Approve{" "}
          {stage === "boards"
            ? "storyboard"
            : stage === "final"
              ? "final cut"
              : "script"}
        </button>
      </form>
    </Section>
  );
}
export function Story(props: Props) {
  const { p, busy, save } = props;
  const [script, setScript] = useState(p.script || "");
  useEffect(() => setScript(p.script || ""), [p.script]);
  return (
    <>
      <PlanDraft {...props} />
      <div className="editorgrid">
        <Section title="Screenplay">
          <form
            onSubmit={(e) => {
              e.preventDefault();
              void save({ script }, "Screenplay saved");
            }}
          >
            <Field label="Script text">
              <textarea
                className="screenplay"
                rows={18}
                value={script}
                placeholder="INT. LOCATION — DAY"
                onChange={(e) => setScript(e.target.value)}
              />
            </Field>
            <button disabled={busy || script === p.script}>
              Save screenplay
            </button>
          </form>
        </Section>
        <div>
          <Assistant
            {...props}
            targets={[
              { path: "/script", label: "Screenplay" },
              { path: "/brief", label: "Production brief" },
              { path: "/production/series_bible", label: "Series bible" },
              { path: "/production/continuity", label: "Continuity notes" },
              { path: "/rights_notes", label: "Production clearance" },
              { path: "/delivery_spec", label: "Recipient specification" },
            ]}
          />
          <Approval {...props} stage="script" />
        </div>
      </div>
    </>
  );
}
export function Media({ asset }: { asset: Asset }) {
  const url = asset.url;
  const type = asset.media_type || "";
  return !url ? (
    <File />
  ) : type.startsWith("image/") ? (
    <img loading="lazy" src={url} alt={asset.name} />
  ) : type.startsWith("video/") ? (
    <video src={url} controls preload="metadata" />
  ) : type.startsWith("audio/") ? (
    <audio src={url} controls preload="metadata" />
  ) : (
    <a href={url} className="asset-link" target="_blank" rel="noreferrer">
      <File size={20} /> Open file
    </a>
  );
}
export function Ingredients(props: Props) {
  const { p, busy, run, save, reload } = props;
  const [selected, setSelected] = useState(""),
    [file, setFile] = useState<File | null>(null),
    [kind, setKind] = useState("reference"),
    [rights, setRights] = useState(""),
    [uploadKey, setUploadKey] = useState(0);
  const blank = (): Entity => ({
    id: uid(),
    kind: "character",
    name: "",
    description: "",
    asset_ids: [],
  });
  const [draft, setDraft] = useState<Entity>(blank);
  const entity = p.entities.find((x) => x.id === selected);
  useEffect(() => setDraft(entity ? { ...entity } : blank()), [entity]);
  const choose = (id: string) => {
    setSelected(id);
    if (!id) setDraft(blank());
  };
  const submitEntity = async () => {
    if (
      await save(
        {
          entities: entity
            ? p.entities.map((x) => (x.id === selected ? draft : x))
            : [...p.entities, draft],
        },
        "Ingredient saved",
      )
    )
      setSelected(draft.id);
  };
  const upload = async () => {
    if (!file) return;
    await run(async () => {
      const data = new FormData();
      data.append("file", file);
      data.append("kind", kind);
      data.append("rights", rights);
      await api(projectPath(p, "/assets"), "POST", data);
      setFile(null);
      setUploadKey((n) => n + 1);
      setRights("");
      await reload();
    }, "Asset imported");
  };
  return (
    <>
      <div className="editorgrid">
        <Section title="Reference bible">
          <div className="selector">
            <label htmlFor="entity">Ingredient</label>
            <select
              id="entity"
              value={selected}
              onChange={(e) => choose(e.target.value)}
            >
              <option value="">New ingredient</option>
              {p.entities.map((x) => (
                <option value={x.id} key={x.id}>
                  {x.name}
                </option>
              ))}
            </select>
          </div>
          <form
            onSubmit={(e) => {
              e.preventDefault();
              void submitEntity();
            }}
          >
            <div className="pair">
              <Field label="Name">
                <input
                  required
                  value={draft.name}
                  onChange={(e) => setDraft({ ...draft, name: e.target.value })}
                />
              </Field>
              <Field label="Kind">
                <select
                  value={draft.kind}
                  onChange={(e) => setDraft({ ...draft, kind: e.target.value })}
                >
                  {[
                    ...new Set([
                      "character",
                      "location",
                      "scene",
                      "product",
                      "prop",
                      "wardrobe",
                      "style",
                      "sound",
                      "brand",
                      draft.kind,
                    ]),
                  ].map((x) => (
                    <option key={x} value={x}>
                      {titleOf(x)}
                    </option>
                  ))}
                </select>
              </Field>
            </div>
            <Field label="Description">
              <textarea
                rows={5}
                value={draft.description}
                onChange={(e) =>
                  setDraft({ ...draft, description: e.target.value })
                }
                placeholder="Appearance, sound, setting and details to preserve"
              />
            </Field>
            {p.assets.length > 0 && (
              <Field
                label="Reference assets"
                hint="Use Command or Control to select more than one."
              >
                <select
                  multiple
                  value={draft.asset_ids || []}
                  onChange={(e) =>
                    setDraft({
                      ...draft,
                      asset_ids: [...e.target.selectedOptions].map(
                        (o) => o.value,
                      ),
                    })
                  }
                >
                  {p.assets.map((a) => (
                    <option value={a.id} key={a.id}>
                      {a.name}
                    </option>
                  ))}
                </select>
              </Field>
            )}
            <button disabled={busy || !draft.name.trim()}>
              Save ingredient
            </button>
          </form>
        </Section>
        <Section title="Import asset" action={<Upload size={18} />}>
          <form
            onSubmit={(e) => {
              e.preventDefault();
              void upload();
            }}
          >
            <Field label="Media or document">
              <input
                key={uploadKey}
                type="file"
                required
                onChange={(e) => setFile(e.target.files?.[0] || null)}
              />
            </Field>
            <Field label="Asset role">
              <select value={kind} onChange={(e) => setKind(e.target.value)}>
                {[
                  "reference",
                  "image",
                  "video",
                  "audio",
                  "logo",
                  "product",
                  "voice",
                  "music",
                  "effects",
                  "document",
                  "caption",
                ].map((x) => (
                  <option key={x} value={x}>
                    {titleOf(x)}
                  </option>
                ))}
              </select>
            </Field>
            <Field label="Rights and consent">
              <textarea
                required
                rows={3}
                value={rights}
                onChange={(e) => setRights(e.target.value)}
                placeholder="Owner, permitted uses, territory and expiry"
              />
            </Field>
            <Action disabled={busy || !file || !rights.trim()}>
              Import asset
            </Action>
          </form>
        </Section>
      </div>
      <Section
        title="Asset library"
        action={<span className="count">{p.assets.length} assets</span>}
      >
        {!p.assets.length ? (
          <Empty>
            Import an image, sound, clip or production document to use it in
            your shot plan.
          </Empty>
        ) : (
          <div className="assetgrid">
            {p.assets.map((a) => (
              <article key={a.id}>
                <div className="media">
                  <Media asset={a} />
                </div>
                <div className="asset-meta">
                  <small>{titleOf(a.kind)}</small>
                  <h3>{a.name}</h3>
                  <p>{a.rights || "Rights unrecorded"}</p>
                </div>
                <AssetTools
                  key={a.id + ":" + String(a.rights_version || 1)}
                  {...props}
                  asset={a}
                />
              </article>
            ))}
          </div>
        )}
      </Section>
      {entity && (
        <Assistant
          {...props}
          targets={[
            {
              path: "/entities/" + p.entities.indexOf(entity) + "/description",
              label: entity.name + " description",
            },
          ]}
        />
      )}
    </>
  );
}
const emptyProduction: Production = {
  series_bible: "",
  continuity: "",
  units: [],
};
export function StoryStructure({
  p,
  busy,
  save,
}: Pick<ProjectTools, "p" | "busy" | "save">) {
  const [prod, setProd] = useState<Production>(p.production || emptyProduction);
  useEffect(() => {
    setProd(p.production || emptyProduction);
  }, [p.production]);
  const change = (index: number, u: Unit) =>
    setProd({
      ...prod,
      units: prod.units.map((old, i) => (index === i ? u : old)),
    });
  return (
    <details
      className="structure"
      open={p.format === "film" || p.format === "series"}
    >
      <summary>Story structure and continuity</summary>
      <form
        onSubmit={(e) => {
          e.preventDefault();
          void save({ production: prod }, "Story structure saved");
        }}
      >
        <div className="pair">
          <Field label="Series bible">
            <textarea
              rows={4}
              value={prod.series_bible}
              onChange={(e) =>
                setProd({ ...prod, series_bible: e.target.value })
              }
            />
          </Field>
          <Field label="Continuity notes">
            <textarea
              rows={4}
              value={prod.continuity}
              onChange={(e) => setProd({ ...prod, continuity: e.target.value })}
            />
          </Field>
        </div>
        {prod.units.map((u, i) => (
          <div className="unit" key={u.id}>
            <div className="sectionhead">
              <h3>{u.title || "New story unit"}</h3>
              <button
                type="button"
                disabled={u.locked}
                className="icon"
                aria-label={"Remove " + (u.title || "unit")}
                onClick={() =>
                  setProd({
                    ...prod,
                    units: prod.units.filter((x) => x.id !== u.id),
                  })
                }
              >
                <Trash2 />
              </button>
            </div>
            {p.production?.units.find((v) => v.id === u.id)?.locked ? (
              <div className="actions">
                <Status ok label="Unit locked" />
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => {
                    const current = p.production!;
                    void save(
                      {
                        production: {
                          ...current,
                          units: current.units.map((v) =>
                            v.id === u.id ? { ...v, locked: false } : v,
                          ),
                        },
                      },
                      "Unit unlocked",
                    );
                  }}
                >
                  Unlock unit
                </button>
              </div>
            ) : (
              <fieldset>
                <div className="pair">
                  <Field label="Unit title">
                    <input
                      required
                      value={u.title}
                      onChange={(e) =>
                        change(i, { ...u, title: e.target.value })
                      }
                    />
                  </Field>
                  <Field label="Unit type">
                    <select
                      value={u.kind}
                      onChange={(e) =>
                        change(i, {
                          ...u,
                          kind: e.target.value as Unit["kind"],
                        })
                      }
                    >
                      {["episode", "sequence", "act", "reel"].map((k) => (
                        <option key={k}>{k}</option>
                      ))}
                    </select>
                  </Field>
                </div>
                <Field label="Unit description">
                  <textarea
                    value={u.description}
                    onChange={(e) =>
                      change(i, { ...u, description: e.target.value })
                    }
                  />
                </Field>
                <Field label="Shots in unit">
                  <select
                    multiple
                    value={u.shot_ids}
                    onChange={(e) =>
                      change(i, {
                        ...u,
                        shot_ids: [...e.target.selectedOptions].map(
                          (x) => x.value,
                        ),
                      })
                    }
                  >
                    {p.shots.map((s) => (
                      <option value={s.id} key={s.id}>
                        {s.title}
                      </option>
                    ))}
                  </select>
                </Field>
                <Field label="Assigned to">
                  <input
                    value={u.assignee || ""}
                    onChange={(e) =>
                      change(i, { ...u, assignee: e.target.value })
                    }
                  />
                </Field>
                <Field label="Unit notes">
                  <textarea
                    value={u.notes || ""}
                    onChange={(e) => change(i, { ...u, notes: e.target.value })}
                  />
                </Field>
                <label className="check">
                  <input
                    type="checkbox"
                    checked={u.locked || false}
                    onChange={(e) =>
                      change(i, { ...u, locked: e.target.checked })
                    }
                  />{" "}
                  Lock this unit on save
                </label>
              </fieldset>
            )}
          </div>
        ))}
        <div className="actions">
          <button
            type="button"
            onClick={() =>
              setProd({
                ...prod,
                units: [
                  ...prod.units,
                  {
                    id: uid(),
                    kind: p.format === "film" ? "act" : "episode",
                    title: "",
                    description: "",
                    shot_ids: [],
                  },
                ],
              })
            }
          >
            <Plus size={15} />
            Add story unit
          </button>
          <button disabled={busy}>Save structure</button>
        </div>
      </form>
    </details>
  );
}
function AssetTools({
  asset,
  p,
  busy,
  run,
  reload,
  save,
}: ProjectTools & { asset: Asset }) {
  const a = asset;
  const [excerptStart, setExcerptStart] = useState("0"),
    [excerptEnd, setExcerptEnd] = useState(String(a.duration_seconds ?? ""));
  const [rights, setRights] = useState(a.rights || ""),
    [owner, setOwner] = useState(String(a.owner || "")),
    [territory, setTerritory] = useState(String(a.territory || "")),
    [consent, setConsent] = useState(String(a.consent || "")),
    [expiry, setExpiry] = useState(String(a.expiry || "")),
    [direction, setDirection] = useState(""),
    [inspection, setInspection] = useState<{
      text: string;
      method: string;
      scope: string;
    } | null>(null);
  const update = () =>
    run(async () => {
      await api(projectPath(p, "/assets/" + a.id + "/rights"), "PATCH", {
        expected_rights_version: Number(a.rights_version || 1),
        rights,
        owner,
        territory,
        consent,
        expiry: expiry || null,
      });
      await reload();
    }, "Asset rights updated");
  const inspect = () =>
    run(
      async () =>
        setInspection(
          await api(projectPath(p, "/assets/" + a.id + "/inspect"), "POST", {
            instruction: direction,
          }),
        ),
      "Inspection ready",
    );
  const createExcerpt = () =>
    run(async () => {
      await api(projectPath(p, "/assets/" + a.id + "/excerpt"), "POST", {
        start: Number(excerptStart),
        end: Number(excerptEnd),
      });
      await reload();
    }, "Audio excerpt added to ingredients");
  return (
    <div className="asset-actions">
      {a.media_type?.startsWith("audio/") && (
        <details>
          <summary>Audio excerpt</summary>
          <form
            onSubmit={(event) => {
              event.preventDefault();
              void createExcerpt();
            }}
          >
            <Field label="Start (seconds)">
              <input
                required type="number" min="0" step="any" value={excerptStart}
                onChange={(e) => setExcerptStart(e.target.value)}
              />
            </Field>
            <Field label="End (seconds)">
              <input
                required type="number" min="0" step="any" value={excerptEnd}
                max={typeof a.duration_seconds === "number" ? a.duration_seconds : undefined}
                onChange={(e) => setExcerptEnd(e.target.value)}
              />
            </Field>
            <button disabled={busy || !excerptStart || Number(excerptEnd) <= Number(excerptStart)}>
              Create WAV excerpt
            </button>
          </form>
        </details>
      )}
      <details>
        <summary>Inspect asset</summary>
        <Field label="Inspection direction">
          <textarea
            value={direction}
            onChange={(e) => setDirection(e.target.value)}
            placeholder="Optional"
            rows={2}
          />
        </Field>
        <button disabled={busy} onClick={() => void inspect()}>
          Inspect
        </button>
        {inspection && (
          <div className="top-gap">
            <small>{inspection.method}</small>
            <Field label="Inspection notes">
              <textarea
                value={inspection.text}
                rows={4}
                onChange={(e) =>
                  setInspection({ ...inspection, text: e.target.value })
                }
              />
            </Field>
            <p>{inspection.scope}</p>
            <button
              disabled={busy || !inspection.text.trim()}
              onClick={() =>
                void save(
                  {
                    entities: [
                      ...p.entities,
                      {
                        id: uid(),
                        name: a.name,
                        kind: "reference",
                        description: inspection.text,
                        asset_ids: [a.id],
                      },
                    ],
                  },
                  "Reference ingredient created",
                )
              }
            >
              Use as ingredient
            </button>
          </div>
        )}
      </details>
      <details>
        <summary>Asset rights</summary>
        <form
          onSubmit={(e) => {
            e.preventDefault();
            void update();
          }}
        >
          <Field label="Rights statement">
            <textarea
              required
              value={rights}
              onChange={(e) => setRights(e.target.value)}
            />
          </Field>
          <Field label="Rights owner">
            <input value={owner} onChange={(e) => setOwner(e.target.value)} />
          </Field>
          <Field label="Territory">
            <input
              value={territory}
              onChange={(e) => setTerritory(e.target.value)}
            />
          </Field>
          <Field label="Consent">
            <input
              value={consent}
              onChange={(e) => setConsent(e.target.value)}
            />
          </Field>
          <Field label="Rights expiry">
            <input
              type="date"
              value={expiry}
              onChange={(e) => setExpiry(e.target.value)}
            />
          </Field>
          <button disabled={busy}>Save asset rights</button>
        </form>
      </details>
    </div>
  );
}
