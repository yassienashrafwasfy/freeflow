import type { components } from "./api-types";

type Schemas = components["schemas"];

export type ProjectT = Schemas["ProjectOut"];
export type ClassT = Schemas["ClassOut"];
export type ImageT = Schemas["ImageOut"];
export type AnnT = Schemas["AnnotationIn"];
type UserT = Schemas["UserOut"];
type TokenT = Schemas["TokenOut"];

let token = "";
export const setToken = (t: string): void => {
  token = t;
};

async function call<T>(path: string, init: RequestInit = {}): Promise<T> {
  const headers = new Headers(init.headers);
  if (token) headers.set("Authorization", `Bearer ${token}`);
  if (typeof init.body === "string") headers.set("Content-Type", "application/json");
  const r = await fetch(`/api${path}`, { ...init, headers });
  if (!r.ok) throw new Error(`${String(r.status)} ${await r.text()}`);
  return r.status === 204 ? (undefined as T) : ((await r.json()) as T);
}

const json = (method: string, body: unknown): RequestInit => ({
  method,
  body: JSON.stringify(body),
});

export const api = {
  async login(email: string, password: string): Promise<void> {
    const r = await call<TokenT>("/auth/login", json("POST", { email, password }));
    setToken(r.access_token);
  },
  register: (email: string, password: string) =>
    call<UserT>("/auth/register", json("POST", { email, password })),
  projects: () => call<ProjectT[]>("/projects"),
  createProject: (name: string) => call<ProjectT>("/projects", json("POST", { name })),
  classes: (pid: number) => call<ClassT[]>(`/projects/${String(pid)}/classes`),
  addClass: (pid: number, name: string) =>
    call<ClassT>(`/projects/${String(pid)}/classes`, json("POST", { name })),
  images: (pid: number) => call<ImageT[]>(`/projects/${String(pid)}/images`),
  upload(pid: number, files: File[]): Promise<ImageT[]> {
    const form = new FormData();
    files.forEach((f) => {
      form.append("files", f);
    });
    return call<ImageT[]>(`/projects/${String(pid)}/images`, { method: "POST", body: form });
  },
  annotations: (iid: number) => call<AnnT[]>(`/images/${String(iid)}/annotations`),
  saveAnnotations: (iid: number, anns: AnnT[]) =>
    call<AnnT[]>(`/images/${String(iid)}/annotations`, json("PUT", anns)),
  async imageBlobUrl(iid: number): Promise<string> {
    const r = await fetch(`/api/images/${String(iid)}/content`, {
      headers: { Authorization: `Bearer ${token}` },
    });
    return URL.createObjectURL(await r.blob());
  },
  exportUrl: (pid: number, fmt: string) => `/api/projects/${String(pid)}/export?format=${fmt}`,
};
