import { useEffect, useState } from "react";
import { api, type ProjectT } from "../lib/api";
import { errorMessage } from "../lib/errors";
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
      setError(errorMessage(e));
    }
  };
  return (
    <div className="page">
      <h1>freeflow</h1>
      <input
        aria-label="email"
        value={email}
        onChange={(e) => {
          setEmail(e.target.value);
        }}
      />
      <input
        aria-label="password"
        type="password"
        value={password}
        onChange={(e) => {
          setPassword(e.target.value);
        }}
      />
      <div className="row">
        <button
          type="button"
          onClick={() => {
            void submit(false);
          }}
        >
          Log in
        </button>
        <button
          type="button"
          onClick={() => {
            void submit(true);
          }}
        >
          Register
        </button>
      </div>
      {error && <p role="alert">{error}</p>}
    </div>
  );
}

function Projects({ onOpen }: { onOpen: (p: ProjectT) => void }) {
  const [projects, setProjects] = useState<ProjectT[] | null>(null);
  const [name, setName] = useState("");
  const [error, setError] = useState("");
  useEffect(() => {
    api
      .projects()
      .then(setProjects)
      .catch((e: unknown) => {
        setError(errorMessage(e));
      });
  }, []);
  const create = async (projects: ProjectT[]) => {
    try {
      const p = await api.createProject(name);
      setProjects([...projects, p]);
      setName("");
    } catch (e) {
      setError(errorMessage(e));
    }
  };
  if (projects === null) {
    return <div className="page">{error ? <p role="alert">{error}</p> : "Loading…"}</div>;
  }
  return (
    <div className="page">
      <h1>Projects</h1>
      {projects.map((p) => (
        <button
          type="button"
          key={p.id}
          onClick={() => {
            onOpen(p);
          }}
        >
          {p.name}
        </button>
      ))}
      <div className="row">
        <input
          aria-label="new project"
          value={name}
          onChange={(e) => {
            setName(e.target.value);
          }}
        />
        <button
          type="button"
          onClick={() => {
            void create(projects);
          }}
        >
          Create
        </button>
      </div>
      {error && <p role="alert">{error}</p>}
    </div>
  );
}

export function App() {
  const [authed, setAuthed] = useState(false);
  const [project, setProject] = useState<ProjectT | null>(null);
  if (!authed) {
    return (
      <Auth
        onDone={() => {
          setAuthed(true);
        }}
      />
    );
  }
  if (!project) return <Projects onOpen={setProject} />;
  return (
    <Labeler
      project={project}
      onExit={() => {
        setProject(null);
      }}
    />
  );
}
