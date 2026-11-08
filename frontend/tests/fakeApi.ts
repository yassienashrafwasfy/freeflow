import type { AnnT, ClassT, ImageT, ProjectT } from "../src/lib/api";

/** In-memory stand-in for the backend, used by the BDD suite instead of hand-written mocks. */
export const server = {
  users: new Map<string, string>(),
  projects: [] as ProjectT[],
  classes: new Map<number, ClassT[]>(),
  images: new Map<number, ImageT[]>(),
  annotations: new Map<number, AnnT[]>(),
  saved: new Map<number, AnnT[]>(),
  nextId: 1,
};

export function resetServer(): void {
  server.users.clear();
  server.projects = [];
  server.classes.clear();
  server.images.clear();
  server.annotations.clear();
  server.saved.clear();
  server.nextId = 1;
}

const id = () => server.nextId++;

export function addProject(name: string, classNames: string[]): ProjectT {
  const p = { id: id(), name };
  server.projects.push(p);
  server.classes.set(
    p.id,
    classNames.map((n, position) => ({ id: id(), name: n, color: "#123456", position })),
  );
  server.images.set(p.id, []);
  return p;
}

export function addImage(pid: number, filename: string, width: number, height: number): ImageT {
  const im = { id: id(), filename, width, height, annotation_count: 0 };
  server.images.get(pid)?.push(im);
  return im;
}

export const fakeApi = {
  login: (email: string, password: string) =>
    server.users.get(email) === password
      ? Promise.resolve()
      : Promise.reject(new Error('401 {"detail":"invalid credentials"}')),
  register: (email: string, password: string) => {
    server.users.set(email, password);
    return Promise.resolve({ id: id(), email });
  },
  projects: () => Promise.resolve([...server.projects]),
  createProject: (name: string) => Promise.resolve(addProject(name, [])),
  classes: (pid: number) => Promise.resolve([...(server.classes.get(pid) ?? [])]),
  addClass: (pid: number, name: string) => {
    const list = server.classes.get(pid) ?? [];
    const c = { id: id(), name, color: "#654321", position: list.length };
    server.classes.set(pid, [...list, c]);
    return Promise.resolve(c);
  },
  images: (pid: number) => Promise.resolve([...(server.images.get(pid) ?? [])]),
  upload: (pid: number, files: File[]) =>
    Promise.resolve(files.map((f) => addImage(pid, f.name, 200, 100))),
  annotations: (iid: number) => Promise.resolve(server.annotations.get(iid) ?? []),
  saveAnnotations: (iid: number, anns: AnnT[]) => {
    server.saved.set(iid, anns);
    return Promise.resolve(anns);
  },
  imageBlobUrl: () => Promise.resolve("blob:fake"),
  exportUrl: (pid: number, fmt: string) => `/api/projects/${String(pid)}/export?format=${fmt}`,
};
