import type { components } from "./api-types";

type Schemas = components["schemas"];

export type ProjectT = Schemas["ProjectOut"];
export type ClassT = Schemas["ClassOut"];
export type ImageT = Schemas["ImageOut"];
export type AnnT = Schemas["AnnotationIn"];
export type UploadSpecT = Schemas["UploadFileIn"];
export type PresignedT = Schemas["PresignedUploadOut"];
export type UploadResultT = Schemas["UploadResultOut"];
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
  async presignUploads(pid: number, files: UploadSpecT[]): Promise<PresignedT[]> {
    const r = await call<Schemas["UploadsOut"]>(
      `/projects/${String(pid)}/uploads`,
      json("POST", { files }),
    );
    return r.uploads;
  },
  async completeUploads(pid: number, uploadIds: number[]): Promise<UploadResultT[]> {
    const r = await call<Schemas["CompleteOut"]>(
      `/projects/${String(pid)}/uploads/complete`,
      json("POST", { upload_ids: uploadIds }),
    );
    return r.results;
  },
  /** PUT straight to object storage (no bearer token: the URL itself is the credential). */
  putObject(
    target: Pick<PresignedT, "url" | "headers">,
    file: File,
    onProgress: (fraction: number) => void,
  ): Promise<void> {
    return new Promise((resolve, reject) => {
      const xhr = new XMLHttpRequest();
      xhr.open("PUT", target.url);
      Object.entries(target.headers).forEach(([name, value]) => {
        xhr.setRequestHeader(name, value);
      });
      xhr.upload.onprogress = (e) => {
        if (e.lengthComputable) onProgress(e.loaded / e.total);
      };
      xhr.onload = () => {
        if (xhr.status >= 200 && xhr.status < 300) resolve();
        else reject(new Error(`storage answered ${String(xhr.status)}`));
      };
      xhr.onerror = () => {
        reject(new Error("could not reach storage"));
      };
      xhr.send(file);
    });
  },
  annotations: (iid: number) => call<AnnT[]>(`/images/${String(iid)}/annotations`),
  saveAnnotations: (iid: number, anns: AnnT[]) =>
    call<AnnT[]>(`/images/${String(iid)}/annotations`, json("PUT", anns)),
  /** A short-lived presigned URL; the browser then loads the bytes straight from storage. */
  async imageUrl(iid: number): Promise<string> {
    return (await call<Schemas["ImageUrlsOut"]>(`/images/${String(iid)}/url`)).url;
  },
  exportUrl: (pid: number, fmt: string) => `/api/projects/${String(pid)}/export?format=${fmt}`,
};
