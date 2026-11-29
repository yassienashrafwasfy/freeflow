import {
  CONCURRENCY,
  MAX_BATCH,
  MAX_COMPLETE_ATTEMPTS,
  initialStates,
  uploadFiles,
  type FileState,
  type UploadApi,
} from "./uploader";
import type { ImageT, PresignedT, UploadResultT, UploadSpecT } from "./api";

const png = (name: string, size = 3, type = "image/png") =>
  new File([new Uint8Array(size)], name, { type });

const image = (id: number, filename: string): ImageT => ({
  id,
  filename,
  width: 10,
  height: 10,
  annotation_count: 0,
  thumbnail_status: "pending",
  thumbnail_url: null,
});

interface Harness {
  api: UploadApi;
  states: FileState[];
  update: (i: number, patch: Partial<FileState>) => void;
  images: ImageT[];
  onImages: (added: ImageT[]) => void;
  batches: UploadSpecT[][];
  completed: number[][];
  inFlight: { now: number; max: number };
}

/** A storage double: presign numbers uploads from 1, PUT can fail per name, complete is scripted. */
function harness(
  files: File[],
  {
    failPut = new Set<string>(),
    verdict = (id: number, name: string): UploadResultT => ({
      upload_id: id,
      filename: name,
      status: "ready",
      image: image(id, name),
    }),
  }: {
    failPut?: Set<string>;
    verdict?: (id: number, name: string, attempt: number) => UploadResultT;
  } = {},
): Harness {
  const states = initialStates(files);
  const names = new Map<number, string>();
  const attempts = new Map<number, number>();
  const batches: UploadSpecT[][] = [];
  const completed: number[][] = [];
  const inFlight = { now: 0, max: 0 };
  let next = 1;
  const api: UploadApi = {
    presignUploads: (_pid, specs) => {
      batches.push(specs);
      return Promise.resolve(
        specs.map((s): PresignedT => {
          const upload_id = next++;
          names.set(upload_id, s.filename);
          return {
            upload_id,
            filename: s.filename,
            method: "PUT",
            url: `https://s3.test/${s.filename}`,
            headers: { "Content-Type": s.content_type },
            expires_in: 900,
          };
        }),
      );
    },
    putObject: async (_target, file, onProgress) => {
      inFlight.now++;
      inFlight.max = Math.max(inFlight.max, inFlight.now);
      await Promise.resolve();
      onProgress(0.5);
      await Promise.resolve();
      inFlight.now--;
      if (failPut.has(file.name)) throw new Error("storage answered 403");
    },
    completeUploads: (_pid, ids) => {
      completed.push(ids);
      return Promise.resolve(
        ids.map((id) => {
          const attempt = (attempts.get(id) ?? 0) + 1;
          attempts.set(id, attempt);
          return verdict(id, names.get(id) ?? "", attempt);
        }),
      );
    },
  };
  const images: ImageT[] = [];
  return {
    api,
    states,
    update: (i, patch) => {
      Object.assign(states[i]!, patch);
    },
    images,
    onImages: (added) => images.push(...added),
    batches,
    completed,
    inFlight,
  };
}

const run = (files: File[], h: Harness, concurrency?: number) =>
  uploadFiles(1, files, h.api, h.update, h.onImages, concurrency);

describe("uploadFiles", () => {
  it("presigns, PUTs, completes and reports the new images", async () => {
    const files = [png("a.png"), png("b.png")];
    const h = harness(files);
    await run(files, h);
    expect(h.batches).toEqual([
      [
        { filename: "a.png", content_type: "image/png", size: 3 },
        { filename: "b.png", content_type: "image/png", size: 3 },
      ],
    ]);
    expect(h.completed).toEqual([[1, 2]]);
    expect(h.states.map((s) => s.status)).toEqual(["ready", "ready"]);
    expect(h.states.map((s) => s.progress)).toEqual([1, 1]);
    expect(h.images.map((i) => i.filename)).toEqual(["a.png", "b.png"]);
  });

  it("starts from queued states named after the files", () => {
    expect(initialStates([png("a.png")])).toEqual([
      { name: "a.png", status: "queued", progress: 0 },
    ]);
  });

  it("never has more PUTs in flight than the limit", async () => {
    const files = Array.from({ length: 10 }, (_, i) => png(`f${String(i)}.png`));
    const h = harness(files);
    await run(files, h);
    expect(h.inFlight.max).toBe(CONCURRENCY);
    const h2 = harness(files);
    await run(files, h2, 2);
    expect(h2.inFlight.max).toBe(2);
    expect(h2.states.every((s) => s.status === "ready")).toBe(true);
  });

  it("refuses unsupported types and empty files without calling the server for them", async () => {
    const files = [png("doc.pdf", 3, "application/pdf"), png("empty.png", 0), png("ok.png")];
    const h = harness(files);
    await run(files, h);
    expect(h.states.map((s) => [s.status, s.error])).toEqual([
      ["failed", "not a supported image type"],
      ["failed", "the file is empty"],
      ["ready", undefined],
    ]);
    expect(h.batches[0]?.map((s) => s.filename)).toEqual(["ok.png"]);
    expect(h.completed).toEqual([[1]]);
  });

  it("makes no request at all when nothing is eligible", async () => {
    const files = [png("x.txt", 3, "text/plain")];
    const h = harness(files);
    await run(files, h);
    expect(h.batches).toEqual([]);
    expect(h.completed).toEqual([]);
    expect(h.images).toEqual([]);
  });

  it("marks a file whose PUT fails and completes only the others", async () => {
    const files = [png("a.png"), png("bad.png"), png("c.png")];
    const h = harness(files, { failPut: new Set(["bad.png"]) });
    await run(files, h);
    expect(h.states.map((s) => s.status)).toEqual(["ready", "failed", "ready"]);
    expect(h.states[1]?.error).toBe("storage answered 403");
    expect(h.completed).toEqual([[1, 3]]);
  });

  it("does not call complete when every PUT failed", async () => {
    const files = [png("a.png")];
    const h = harness(files, { failPut: new Set(["a.png"]) });
    await run(files, h);
    expect(h.completed).toEqual([]);
    expect(h.states[0]?.status).toBe("failed");
  });

  it("reports duplicates and rejected files from the server's verdict", async () => {
    const files = [png("a.png"), png("b.png"), png("c.png")];
    const h = harness(files, {
      verdict: (id, filename) =>
        id === 1
          ? { upload_id: id, filename, status: "duplicate", duplicate_of: 9 }
          : id === 2
            ? { upload_id: id, filename, status: "failed", error: "not a valid image" }
            : { upload_id: id, filename, status: "failed" },
    });
    await run(files, h);
    expect(h.states.map((s) => [s.status, s.error])).toEqual([
      ["duplicate", "already in the project"],
      ["failed", "not a valid image"],
      ["failed", "storage did not receive the file"],
    ]);
    expect(h.images).toEqual([]);
  });

  it("treats a ready verdict without an image as failed", async () => {
    const files = [png("a.png")];
    const h = harness(files, {
      verdict: (id, filename) => ({ upload_id: id, filename, status: "ready" }),
    });
    await run(files, h);
    expect(h.states[0]?.status).toBe("failed");
  });

  it("asks again for pending files, only for those, and then succeeds", async () => {
    const files = [png("a.png"), png("slow.png")];
    const h = harness(files, {
      verdict: (id, filename, attempt) =>
        filename === "slow.png" && attempt < 3
          ? { upload_id: id, filename, status: "pending" }
          : { upload_id: id, filename, status: "ready", image: image(id, filename) },
    });
    await run(files, h);
    expect(h.completed).toEqual([[1, 2], [2], [2]]);
    expect(h.states.map((s) => s.status)).toEqual(["ready", "ready"]);
  });

  it("gives up on files that stay pending", async () => {
    const files = [png("a.png")];
    const h = harness(files, {
      verdict: (id, filename) => ({ upload_id: id, filename, status: "pending" }),
    });
    await run(files, h);
    expect(h.completed).toHaveLength(MAX_COMPLETE_ATTEMPTS);
    expect(h.states[0]).toMatchObject({
      status: "failed",
      error: "storage did not receive the file",
    });
  });

  it("ignores verdicts for uploads it did not ask about", async () => {
    const files = [png("a.png")];
    const h = harness(files, {
      verdict: (id, filename) => ({ upload_id: id + 100, filename, status: "ready" }),
    });
    await run(files, h);
    expect(h.states[0]?.status).toBe("verifying");
    expect(h.images).toEqual([]);
  });

  it("splits large selections into batches and delivers images batch by batch", async () => {
    const files = Array.from({ length: MAX_BATCH + 5 }, (_, i) => png(`f${String(i)}.png`));
    const h = harness(files);
    const sizes: number[] = [];
    await uploadFiles(1, files, h.api, h.update, (added) => {
      sizes.push(added.length);
      h.onImages(added);
    });
    expect(h.batches.map((b) => b.length)).toEqual([MAX_BATCH, 5]);
    expect(sizes).toEqual([MAX_BATCH, 5]);
    expect(h.images).toHaveLength(MAX_BATCH + 5);
  });

  it("marks the whole batch failed when presign fails, and carries on with the next", async () => {
    const files = Array.from({ length: MAX_BATCH + 1 }, (_, i) => png(`f${String(i)}.png`));
    const h = harness(files);
    const presign = h.api.presignUploads;
    let calls = 0;
    h.api.presignUploads = (pid, specs) =>
      ++calls === 1 ? Promise.reject(new Error("413 too big")) : presign(pid, specs);
    await run(files, h);
    expect(h.states.slice(0, MAX_BATCH).every((s) => s.error === "413 too big")).toBe(true);
    expect(h.states[MAX_BATCH]?.status).toBe("ready");
    expect(h.images).toHaveLength(1);
  });

  it("keeps verdicts already given when a later complete call fails", async () => {
    const files = [png("a.png"), png("slow.png")];
    const h = harness(files, {
      verdict: (id, filename) =>
        filename === "slow.png"
          ? { upload_id: id, filename, status: "pending" }
          : { upload_id: id, filename, status: "ready", image: image(id, filename) },
    });
    const complete = h.api.completeUploads;
    let calls = 0;
    h.api.completeUploads = (pid, ids) =>
      ++calls === 1 ? complete(pid, ids) : Promise.reject(new Error("502 bad gateway"));
    await run(files, h);
    expect(h.states.map((s) => [s.status, s.error])).toEqual([
      ["ready", undefined],
      ["failed", "502 bad gateway"],
    ]);
    // the image created before the failure is still handed over
    expect(h.images.map((i) => i.filename)).toEqual(["a.png"]);
  });

  it("fails the batch when the server returns fewer upload URLs than files", async () => {
    const files = [png("a.png"), png("b.png")];
    const h = harness(files);
    const presign = h.api.presignUploads;
    h.api.presignUploads = async (pid, specs) => (await presign(pid, specs)).slice(0, 1);
    await run(files, h);
    expect(h.states.map((s) => s.error)).toEqual([
      "the server returned too few upload URLs",
      "the server returned too few upload URLs",
    ]);
    expect(h.completed).toEqual([]);
  });
});
