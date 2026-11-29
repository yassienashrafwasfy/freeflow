import { errorMessage } from "./errors";
import type { ImageT, PresignedT, UploadResultT, UploadSpecT } from "./api";

/** Most files per presign request (the server accepts up to 100). */
export const MAX_BATCH = 100;
/** Simultaneous PUTs to object storage. */
export const CONCURRENCY = 4;
/** `complete` is repeated for files that answer "pending" (storage had no object yet). */
export const MAX_COMPLETE_ATTEMPTS = 3;

export const ALLOWED_TYPES = [
  "image/png",
  "image/jpeg",
  "image/webp",
  "image/gif",
  "image/bmp",
  "image/tiff",
] as const;

export type FileStatus = "queued" | "uploading" | "verifying" | "ready" | "duplicate" | "failed";

export interface FileState {
  name: string;
  status: FileStatus;
  /** 0..1 of the PUT. */
  progress: number;
  error?: string;
}

export interface UploadApi {
  presignUploads: (pid: number, files: UploadSpecT[]) => Promise<PresignedT[]>;
  putObject: (
    target: Pick<PresignedT, "url" | "headers">,
    file: File,
    onProgress: (fraction: number) => void,
  ) => Promise<void>;
  completeUploads: (pid: number, uploadIds: number[]) => Promise<UploadResultT[]>;
}

export type Update = (index: number, patch: Partial<FileState>) => void;

export const initialStates = (files: File[]): FileState[] =>
  files.map((f) => ({ name: f.name, status: "queued", progress: 0 }));

const isAllowed = (type: string): boolean => (ALLOWED_TYPES as readonly string[]).includes(type);

/** Run `work` over `items` with at most `limit` in flight. */
async function pool<T>(items: T[], limit: number, work: (item: T) => Promise<void>): Promise<void> {
  const it = items[Symbol.iterator]();
  const lane = async () => {
    for (let r = it.next(); !r.done; r = it.next()) await work(r.value);
  };
  await Promise.all(Array.from({ length: Math.min(limit, items.length) }, lane));
}

async function putOne(
  api: UploadApi,
  file: File,
  target: PresignedT,
  i: number,
  update: Update,
): Promise<boolean> {
  update(i, { status: "uploading", progress: 0 });
  try {
    await api.putObject(target, file, (progress) => {
      update(i, { progress });
    });
    update(i, { status: "verifying", progress: 1 });
    return true;
  } catch (e) {
    update(i, { status: "failed", error: errorMessage(e) });
    return false;
  }
}

/** Tell the server the PUTs are done; ask again for the files it could not find yet. */
async function complete(
  pid: number,
  api: UploadApi,
  ids: Map<number, number>,
  update: Update,
  added: ImageT[],
): Promise<void> {
  let waiting = [...ids.keys()];
  for (let attempt = 1; waiting.length; attempt++) {
    const results = await api.completeUploads(pid, waiting);
    const again: number[] = [];
    for (const r of results) {
      const i = ids.get(r.upload_id);
      if (i === undefined) continue;
      if (r.status === "ready" && r.image) {
        added.push(r.image);
        update(i, { status: "ready" });
      } else if (r.status === "duplicate") {
        update(i, { status: "duplicate", error: "already in the project" });
      } else if (r.status === "pending" && attempt < MAX_COMPLETE_ATTEMPTS) {
        again.push(r.upload_id);
      } else {
        update(i, { status: "failed", error: r.error ?? "storage did not receive the file" });
      }
    }
    waiting = again;
  }
}

interface Entry {
  index: number;
  file: File;
}

async function uploadBatch(
  pid: number,
  api: UploadApi,
  entries: Entry[],
  update: Update,
  concurrency: number,
  added: ImageT[],
): Promise<void> {
  const specs = entries.map(({ file }) => ({
    filename: file.name,
    content_type: file.type as UploadSpecT["content_type"],
    size: file.size,
  }));
  const targets = await api.presignUploads(pid, specs);
  const jobs = entries.map((entry, n) => {
    const target = targets[n];
    if (!target) throw new Error("the server returned too few upload URLs");
    return { ...entry, target };
  });
  const ids = new Map<number, number>();
  await pool(jobs, concurrency, async ({ index, file, target }) => {
    if (await putOne(api, file, target, index, update)) ids.set(target.upload_id, index);
  });
  await complete(pid, api, ids, update, added);
}

/**
 * Upload `files` straight to object storage. `onImages` receives the images the server created,
 * after each batch of up to MAX_BATCH files. Never rejects: every problem is reported per file
 * through `update`.
 */
export async function uploadFiles(
  pid: number,
  files: File[],
  api: UploadApi,
  update: Update,
  onImages: (images: ImageT[]) => void,
  concurrency = CONCURRENCY,
): Promise<void> {
  const finished = new Set<number>();
  const track: Update = (i, patch) => {
    if (patch.status === "ready" || patch.status === "duplicate" || patch.status === "failed") {
      finished.add(i);
    }
    update(i, patch);
  };
  const eligible: Entry[] = [];
  files.forEach((file, index) => {
    if (!isAllowed(file.type)) {
      track(index, { status: "failed", error: "not a supported image type" });
    } else if (file.size === 0) {
      track(index, { status: "failed", error: "the file is empty" });
    } else {
      eligible.push({ index, file });
    }
  });
  for (let start = 0; start < eligible.length; start += MAX_BATCH) {
    const entries = eligible.slice(start, start + MAX_BATCH);
    const added: ImageT[] = [];
    try {
      await uploadBatch(pid, api, entries, track, concurrency, added);
    } catch (e) {
      // presign or complete failed as a whole: only files without a verdict yet are marked
      entries
        .filter(({ index }) => !finished.has(index))
        .forEach(({ index }) => {
          track(index, { status: "failed", error: errorMessage(e) });
        });
    }
    if (added.length) onImages(added);
  }
}
