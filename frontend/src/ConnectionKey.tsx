import { useState } from "react";
import { api, type Provider } from "./types";
import { Field } from "./ui";

type KeyStatus = { managed: boolean; environment_override: boolean };

export default function ConnectionKey({ provider, refresh }: { provider: Provider; refresh: () => Promise<void> }) {
  const [status, setStatus] = useState<KeyStatus | null>(null);
  const [model, setModel] = useState(String(provider.model || ""));
  const [key, setKey] = useState("");
  const [input, setInput] = useState("");
  const [output, setOutput] = useState("");
  const [message, setMessage] = useState("");
  const [working, setWorking] = useState(false);
  const path = "/providers/" + provider.id + "/credential";
  async function load() {
    try { setStatus(await api<KeyStatus>(path)); }
    catch { setMessage("Use the credential manager on the studio host."); }
  }
  async function change(remove = false) {
    setWorking(true);
    try {
      if (remove) await api(path, "DELETE");
      else await api(path, "PUT", { key, model, input_rate: Number(input), output_rate: Number(output) });
      setKey("");
      await load();
      await refresh();
      setMessage(remove ? "Studio key removed." : "Studio connection saved.");
    } catch (error) {
      setMessage((error as Error).message);
    } finally { setWorking(false); }
  }
  return <details className="credential-controls" onToggle={event => {
      if (event.currentTarget.open) { void load(); } else { setKey(""); }
    }}>
    <summary>Manage studio key</summary>
    {status && !status.environment_override && <form className="form-stack" onSubmit={event => { event.preventDefault(); void change(); }}>
      <Field label="API key"><input autoComplete="off" type="password" required value={key} onChange={e => setKey(e.target.value)} /></Field>
      <Field label="Model ID"><input required value={model} onChange={e => setModel(e.target.value)} /></Field>
      <Field label="Input USD per million tokens"><input type="number" step="any" min="0.000000001" required value={input} onChange={e => setInput(e.target.value)} /></Field>
      <Field label="Output USD per million tokens"><input type="number" step="any" min="0.000000001" required value={output} onChange={e => setOutput(e.target.value)} /></Field>
      <button disabled={working} type="submit">{status.managed ? "Replace studio key" : "Save studio key"}</button>
    </form>}
    {status?.environment_override && <p>This key is supplied by the host environment.</p>}
    {status?.managed && <button disabled={working} type="button" onClick={() => void change(true)}>Remove studio key</button>}
    {message && <p role="status">{message}</p>}
  </details>
}
