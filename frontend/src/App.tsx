import { useCallback, useEffect, useRef, useState } from "react";
import type { FormEvent } from "react";
import {
  ArrowRight,
  AudioLines,
  BookOpen,
  CheckCircle2,
  ChevronRight,
  CircleHelp,
  Clapperboard,
  Film,
  FolderOpen,
  Layers3,
  ListVideo,
  LoaderCircle,
  PanelLeft,
  Plus,
  Radio,
  Settings2,
  SlidersHorizontal,
  X,
} from "lucide-react";
import { api, clock, formats, projectPath } from "./types";
import type {
  Format,
  Language,
  Project,
  ProjectInfo,
  ProjectTools,
  Provider,
} from "./types";
import { Action, Brand, Field, Section, Slate } from "./ui";
import { Ingredients, Story, StoryStructure } from "./Story";
import { Boards, Timeline } from "./Shots";
import { Deliver, Providers } from "./Delivery";
import Archive from "./Archive";
import Longform from "./Longform";

const sections = [
  { name: "Overview", icon: PanelLeft },
  { name: "Script", icon: BookOpen },
  { name: "Ingredients", icon: Layers3 },
  { name: "Storyboard", icon: Clapperboard },
  { name: "Timeline", icon: ListVideo },
  { name: "Delivery", icon: Radio },
] as const;
type Tab =
  | (typeof sections)[number]["name"]
  | "Projects"
  | "Providers"
  | "Create";
export default function App() {
  const [tab, setTab] = useState<Tab>("Projects"),
    [projects, setProjects] = useState<ProjectInfo[]>([]),
    [p, setProject] = useState<Project | null>(null),
    [providers, setProviders] = useState<Provider[]>([]);
  const [busy, setBusy] = useState(false),
    [loading, setLoading] = useState(true),
    [error, setError] = useState(""),
    [notice, setNotice] = useState(""),
    [menu, setMenu] = useState(false);
  const lock = useRef(false),
    active = useRef<string | null>(null);
  const loadList = useCallback(async () => {
    setProjects(await api<ProjectInfo[]>("/projects"));
  }, []);
  const fetchProviders = useCallback(async () => {
    setProviders(await api<Provider[]>("/providers"));
  }, []);
  const init = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      await loadList();
    } catch (e) {
      setError(String((e as Error).message || e));
    } finally {
      setLoading(false);
    }
  }, [loadList]);
  useEffect(() => {
    void init();
    void fetchProviders().catch(() => {});
  }, [init, fetchProviders]);
  useEffect(() => {
    if (notice) {
      const t = setTimeout(() => setNotice(""), 5500);
      return () => clearTimeout(t);
    }
  }, [notice]);
  const run = async (fn: () => Promise<void>, message?: string) => {
    if (lock.current) return false;
    lock.current = true;
    setBusy(true);
    setError("");
    try {
      await fn();
      if (message) setNotice(message);
      return true;
    } catch (e) {
      setError((e as Error).message || "The request failed.");
      return false;
    } finally {
      lock.current = false;
      setBusy(false);
    }
  };
  const nav = (t: Tab) => {
    setTab(t);
    setMenu(false);
    setError("");
    window.scrollTo({ top: 0 });
    if (t === "Providers")
      void fetchProviders().catch((e) => setError(e.message));
  };
  const reload = async () => {
    if (!active.current) return;
    const id = active.current;
    const current = await api<Project>("/projects/" + id);
    if (id === active.current) setProject(current);
    await loadList();
  };
  const open = async (id: string) => {
    await run(async () => {
      const current = await api<Project>("/projects/" + id);
      active.current = id;
      setProject(current);
      nav("Overview");
    });
  };
  const save = async (changes: Partial<Project>, message = "Changes saved") =>
    run(async () => {
      if (!p) return;
      await api(projectPath(p, ""), "PATCH", { version: p.version, changes });
      await reload();
    }, message);
  const create = async (data: unknown) =>
    run(async () => {
      const current = await api<Project>("/projects", "POST", data);
      active.current = current.id;
      await reload();
      nav("Overview");
    }, "Production created");
  const projectTabs = !["Projects", "Create", "Providers"].includes(tab);
  const t = p ? { p, busy, save, run, reload } : null;
  return (
    <div className="app">
      <a className="skip" href="#workspace">
        Skip to workspace
      </a>
      <header className="topbar">
        <button
          className="brandlink"
          onClick={() => nav("Projects")}
          aria-label="Cutroom projects"
        >
          <Brand />
        </button>
        <span className="topbar-label">Production studio</span>
        <span className="grow" />
        <button
          className="mobile-menu icon"
          aria-label="Toggle navigation"
          aria-expanded={menu}
          onClick={() => setMenu(!menu)}
        >
          {menu ? <X /> : <PanelLeft />}
        </button>
        <button className="top-settings" onClick={() => nav("Providers")}>
          <Settings2 size={16} /> Connections
        </button>
      </header>
      <div className="shell">
        <aside className={menu ? "sidebar open" : "sidebar"}>
          <div>
            <button
              className={
                "navitem " +
                (["Projects", "Create"].includes(tab) ? "current" : "")
              }
              onClick={() => nav("Projects")}
            >
              <FolderOpen />
              Projects
            </button>
          </div>
          {p && (
            <div className="project-nav">
              <span className="navlabel">Production workspace</span>
              <div className="nav-title">{p.title}</div>
              {sections.map(({ name, icon: Icon }) => (
                <button
                  key={name}
                  className={"navitem " + (tab === name ? "current" : "")}
                  onClick={() => nav(name)}
                  aria-current={tab === name ? "page" : undefined}
                >
                  <Icon />
                  {name}
                </button>
              ))}
            </div>
          )}
          <button
            className={
              "navitem connection-item " +
              (tab === "Providers" ? "current" : "")
            }
            onClick={() => nav("Providers")}
          >
            <SlidersHorizontal />
            Connections
          </button>
        </aside>
        <main id="workspace">
          <div className="crumb">
            <button onClick={() => nav("Projects")}>Workspace</button>
            <ChevronRight size={13} />
            {projectTabs && p ? (
              <>
                <button onClick={() => nav("Overview")}>{p.title}</button>
                <ChevronRight size={13} />
              </>
            ) : null}
            <span>{tab === "Create" ? "New production" : tab}</span>
          </div>
          {error && (
            <div className="alert" role="alert">
              <CircleHelp />
              <span>{error}</span>
              <button
                className="icon"
                aria-label="Dismiss error"
                onClick={() => setError("")}
              >
                <X />
              </button>
            </div>
          )}
          {notice && (
            <div className="toast" role="status">
              <CheckCircle2 size={17} />
              {notice}
              <button
                className="icon"
                onClick={() => setNotice("")}
                aria-label="Dismiss notification"
              >
                <X />
              </button>
            </div>
          )}
          {tab === "Projects" && (
            <>
              <div className="pagehead">
                <div>
                  <p className="eyebrow">Studio library</p>
                  <h1>Projects</h1>
                </div>
                <div className="actions library-actions">
                  <Archive
                    onRestore={(id) => {
                      void loadList();
                      void open(id);
                    }}
                  />
                  <button className="primary" onClick={() => nav("Create")}>
                    <Plus size={17} />
                    New production
                  </button>
                </div>
              </div>
              {loading ? (
                <p className="loading">
                  <LoaderCircle className="spin" /> Loading projects
                </p>
              ) : projects.length ? (
                <Section title="All productions">
                  <div className="projectlist">
                    {projects.map((s, i) => (
                      <button
                        key={s.id}
                        onClick={() => void open(s.id)}
                        disabled={busy}
                        className="projectrow"
                      >
                        <span className={"mini-frame frame" + (i % 4)}>
                          <Clapperboard size={21} />
                        </span>
                        <span className="projecttext">
                          <strong>{s.title}</strong>
                          <small>{formats[s.format]?.label || s.format}</small>
                        </span>
                        <span className="time">{clock(s.duration)}</span>
                        <ArrowRight size={18} />
                      </button>
                    ))}
                  </div>
                </Section>
              ) : error ? (
                <button onClick={() => void init()}>
                  Retry loading projects
                </button>
              ) : (
                <div className="welcome">
                  <div className="welcome-copy">
                    <p className="eyebrow">Production desk</p>
                    <h2>
                      Your first
                      <br />
                      production.
                    </h2>
                    <p>
                      Start with a blank brief, a product shoot or a morning
                      at a neighborhood café.
                    </p>
                    <button className="primary" onClick={() => nav("Create")}>
                      Create a project <ArrowRight size={17} />
                    </button>
                  </div>
                  <div className="slate-stage">
                    <Slate
                      title="First assembly"
                      format="Advertisement"
                      duration={30}
                    />
                  </div>
                </div>
              )}
            </>
          )}
          {tab === "Create" && (
            <Create busy={busy} create={create} back={() => nav("Projects")} />
          )}
          {tab === "Providers" && (
            <Providers
              providers={providers}
              run={run}
              busy={busy}
              refresh={fetchProviders}
            />
          )}
          {t && p && projectTabs && (
            <div key={p.id}>
              <div className="pagehead">
                <div>
                  <p className="eyebrow">
                    {formats[p.format]?.label || p.format} <i />{" "}
                    {clock(p.duration)}
                  </p>
                  <h1>{tab === "Overview" ? p.title : tab}</h1>
                </div>
                <span className="version">Revision {p.version}</span>
              </div>
              {tab === "Overview" && <Overview {...t} nav={nav} />}
              {tab === "Script" && <Story {...t} providers={providers} />}
              {tab === "Ingredients" && (
                <Ingredients {...t} providers={providers} />
              )}
              {tab === "Storyboard" && <Boards {...t} providers={providers} />}
              {tab === "Timeline" && <Timeline {...t} />}
              {tab === "Delivery" && <Deliver {...t} />}
            </div>
          )}
        </main>
      </div>
    </div>
  );
}
function Create({
  busy,
  create,
  back,
}: {
  busy: boolean;
  create: (d: unknown) => Promise<boolean>;
  back: () => void;
}) {
  const [title, setTitle] = useState(""),
    [format, setFormat] = useState<Format>("ad"),
    [duration, setDuration] = useState(30),
    [template, setTemplate] = useState<NonNullable<Project["template"]>>("product"),
    [langs, setLangs] = useState<Language[]>(["en", "tr"]);
  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (title.trim() && langs.length)
      void create({
        title: title.trim(),
        format,
        duration,
        languages: langs,
        ...(format === "ad" && template !== "blank" ? { template } : {}),
      });
  };
  return (
    <>
      <div className="pagehead">
        <div>
          <p className="eyebrow">Studio library</p>
          <h1>New production</h1>
        </div>
      </div>
      <div className="newgrid">
        <form onSubmit={submit} className="form-panel">
          <Field label="Production title">
            <input
              required
              autoFocus
              maxLength={180}
              value={title}
              onChange={(e) => setTitle(e.target.value)}
              placeholder="Give this production a title"
            />
          </Field>
          <div className="pair">
            <Field label="Format">
              <select
                value={format}
                onChange={(e) => {
                  const f = e.target.value as Format;
                  setFormat(f);
                  setDuration(formats[f].initial);
                }}
              >
                {Object.entries(formats).map(([id, f]) => (
                  <option key={id} value={id}>
                    {f.label}
                  </option>
                ))}
              </select>
            </Field>
            <Field
              label="Runtime (seconds)"
              hint={
                clock(formats[format].min) + " to " + clock(formats[format].max)
              }
            >
              <input
                required
                type="number"
                min={formats[format].min}
                max={formats[format].max}
                value={duration || ""}
                onChange={(e) => setDuration(Number(e.target.value))}
              />
            </Field>
          </div>
          <fieldset>
            <legend>Production languages</legend>
            <div className="checks">
              {(["en", "tr"] as Language[]).map((l) => (
                <label key={l}>
                  <input
                    type="checkbox"
                    checked={langs.includes(l)}
                    onChange={(e) =>
                      setLangs(
                        e.target.checked
                          ? [...langs, l]
                          : langs.filter((s) => s !== l),
                      )
                    }
                  />
                  {l === "en" ? "English" : "Türkçe"}
                </label>
              ))}
            </div>
          </fieldset>
          {format === "ad" && (
            <Field label="Starting point">
              <select
                value={template}
                onChange={(e) =>
                  setTemplate(e.target.value as NonNullable<Project["template"]>)
                }
              >
                <option value="product">Forma bottle · product advertisement</option>
                <option value="cafe">Neighborhood café · human performance</option>
                <option value="blank">Blank production</option>
              </select>
            </Field>
          )}
          <div className="actions">
            <Action disabled={busy || !langs.length || !title.trim()}>
              Create production
            </Action>
            <button type="button" className="linkbutton" onClick={back}>
              Cancel
            </button>
          </div>
        </form>
        <div className="slate-stage">
          <Slate
            title={title || "Untitled production"}
            format={formats[format].label}
            duration={duration}
          />
        </div>
      </div>
    </>
  );
}
function Overview({
  p,
  busy,
  run,
  reload,
  save,
  nav,
}: ProjectTools & { nav: (t: Tab) => void }) {
  const [brief, setBrief] = useState(p.brief || ""),
    [title, setTitle] = useState(p.title),
    [budget, setBudget] = useState(
      Number((p as Project & { budget_usd?: number }).budget_usd || 0),
    );
  useEffect(() => {
    setBrief(p.brief || "");
    setTitle(p.title);
    setBudget(Number((p as Project & { budget_usd?: number }).budget_usd || 0));
  }, [p.brief, p.title, (p as Project & { budget_usd?: number }).budget_usd]);
  return (
    <>
      <div className="overview-grid">
        <Section title="Production brief">
          <form
            onSubmit={(e) => {
              e.preventDefault();
              void save({
                title: title.trim(),
                brief,
                budget_usd: budget,
              } as Partial<Project>);
            }}
          >
            <Field label="Title">
              <input
                required
                value={title}
                onChange={(e) => setTitle(e.target.value)}
              />
            </Field>
            <Field label="Brief">
              <textarea
                rows={5}
                value={brief}
                onChange={(e) => setBrief(e.target.value)}
                placeholder="Audience, proposition, creative direction and required claims"
              />
            </Field>
            <Field label="Hosted assistant budget (USD)">
              <input
                type="number"
                min="0"
                step=".01"
                value={budget}
                onChange={(e) => setBudget(Number(e.target.value))}
              />
            </Field>
            <button type="submit" disabled={busy || !title.trim()}>
              Save brief
            </button>
          </form>
        </Section>
        <div className="overview-side">
          <div className="slate-stage">
            <Slate
              title={p.title}
              duration={p.duration}
              format={formats[p.format]?.label}
              shots={p.shots.length}
            />
          </div>
          <div className="overview-links">
            <button onClick={() => nav("Script")}>
              <BookOpen />
              Open script
              <ArrowRight />
            </button>
            <button onClick={() => nav("Storyboard")}>
              <Film />
              Review storyboard
              <ArrowRight />
            </button>
            <button onClick={() => nav("Delivery")}>
              <AudioLines />
              Check delivery
              <ArrowRight />
            </button>
          </div>
        </div>
      </div>
      <StoryStructure p={p} busy={busy} save={save} />
      <Longform p={p} busy={busy} run={run} reload={reload} />
    </>
  );
}
