import { cloneElement, useId } from "react";
import type { ReactElement, ReactNode } from "react";
import { ArrowRight, Check, Circle } from "lucide-react";
import { clock } from "./types";
export function Field({
  label,
  children,
  hint,
}: {
  label: string;
  children: ReactElement<{ id?: string; "aria-describedby"?: string }>;
  hint?: string;
}) {
  const id = useId();
  return (
    <div className="field">
      <label htmlFor={id}>{label}</label>
      {cloneElement(children, {
        id,
        "aria-describedby": hint ? id + "-hint" : undefined,
      })}
      {hint && <small id={id + "-hint"}>{hint}</small>}
    </div>
  );
}
export function Section({
  title,
  action,
  children,
}: {
  title: string;
  action?: ReactNode;
  children: ReactNode;
}) {
  return (
    <section className="section">
      <div className="sectionhead">
        <h2>{title}</h2>
        {action}
      </div>
      {children}
    </section>
  );
}
export function Status({ ok, label }: { ok: boolean; label: string }) {
  return (
    <span className={"status " + (ok ? "positive" : "")}>
      {ok ? <Check size={13} /> : <Circle size={10} />} {label}
    </span>
  );
}
export function Action({
  children,
  disabled = false,
}: {
  children: ReactNode;
  disabled?: boolean;
}) {
  return (
    <button type="submit" className="primary" disabled={disabled}>
      {children}
      <ArrowRight size={16} />
    </button>
  );
}
export function Brand() {
  return (
    <div className="brand">
      <span className="mark" aria-hidden="true">
        <i />
        <i />
        <i />
      </span>
      <b>Cutroom</b>
    </div>
  );
}
export function Slate({
  title,
  duration,
  format,
  shots,
}: {
  title: string;
  duration: number;
  format: string;
  shots?: number;
}) {
  const patternId = useId();
  return (
    <div className="slate">
      <svg
        className="slate-top"
        viewBox="0 0 332 35"
        preserveAspectRatio="none"
        aria-hidden="true"
      >
        <defs>
          <pattern
            id={patternId}
            patternUnits="userSpaceOnUse"
            width="76"
            height="35"
          >
            <path
              d="M-14 35L12 0H47L21 35M62 35L88 0H123L97 35"
              fill="#e4e5d8"
            />
          </pattern>
        </defs>
        <rect width="332" height="35" fill={"url(#" + patternId + ")"} />
      </svg>
      <div className="slatebody">
        <div className="slatelabel">PRODUCTION</div>
        <strong>{title.trim() || "Untitled production"}</strong>
        <div className="slategrid">
          <div>
            <span>FORMAT</span>
            <b>{format}</b>
          </div>
          <div>
            <span>RUNTIME</span>
            <b>{clock(duration)}</b>
          </div>
          {shots !== undefined && (
            <div>
              <span>SHOTS</span>
              <b>{shots}</b>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
export function Empty({ children }: { children: ReactNode }) {
  return <p className="empty">{children}</p>;
}
