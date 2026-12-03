import {useRef, useState} from "react";

export default function Archive({onRestore}: {onRestore: (id: string) => void}) {
  const input = useRef<HTMLInputElement>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  async function restore(file?: File) {
    if (!file) return;
    setBusy(true);
    setError("");
    const body = new FormData();
    body.append("file", file);
    try {
      const response = await fetch("/api/archives/restore", {method: "POST", body});
      const result = await response.json();
      if (!response.ok) throw new Error(result.detail || "Archive could not be restored.");
      onRestore(result.id);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Archive could not be restored.");
    } finally {
      setBusy(false);
      if (input.current) input.current.value = "";
    }
  }
  return <div><input ref={input} type="file" accept=".zip" hidden onChange={e => void restore(e.target.files?.[0])}/>
    <button type="button" disabled={busy} onClick={() => input.current?.click()}>{busy ? "Restoring archive…" : "Restore project archive"}</button>
    {error && <p role="alert">{error}</p>}</div>;
}
