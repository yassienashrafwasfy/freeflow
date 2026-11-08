import { useState } from "react";
import { api, type ProjectT } from "../lib/api";
import { Labeler } from "./Labeler";

function Auth({ onDone }: { onDone: () => void }) {
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState("");
  const submit = async (register: boolean) => {
    try {
      if (register) await api.register(email, password);
      await api.login(email, password);
      onDone();
    } catch (e) {
      setError((e as Error).message);
    }
  };
  return (
    <div className="page">
      <h1>freeflow</h1>
      <input aria-label="email" value={email} onChange={(e) => setEmail(e.target.value)} />
      <input aria-label="password" type="password" value={password} onChange={(e) => setPassword(e.target.value)} />
      <div className="row">
        <button onClick={() => submit(false)}>Log in</button>
        <button onClick={() => submit(true)}>Register</button>
      </div>
      {error && <p role="alert">{error}</p>}
    </div>
  );
}

function Projects({ onOpen }: { onOpen: (p: ProjectT) => void }) {
  const [projects, setProjects] = useState<ProjectT[] | null>(null);
  const [name, setName] = useState("");
  if (projects === null) {
    void api.projects().then(setProjects);
    return <div className="page">Loading…</div>;
  }
  return (
    <div className="page">
      <h1>Projects</h1>
      {projects.map((p) => (
        <button key={p.id} onClick={() => onOpen(p)}>{p.name}</button>
      ))}
      <div className="row">
        <input aria-label="new project" value={name} onChange={(e) => setName(e.target.value)} />
        <button
          onClick={async () => {
            const p = await api.createProject(name);
            setProjects([...projects, p]);
            setName("");
          }}
        >
          Create
        </button>
      </div>
    </div>
  );
}

export function App() {
  const [authed, setAuthed] = useState(false);
  const [project, setProject] = useState<ProjectT | null>(null);
  if (!authed) return <Auth onDone={() => setAuthed(true)} />;
  if (!project) return <Projects onOpen={setProject} />;
  return <Labeler project={project} onExit={() => setProject(null)} />;
}
