import { api, setToken } from "./api";

interface Call {
  url: string;
  init: RequestInit;
  headers: Headers;
}

function mockFetch(status: number, body: unknown) {
  const calls: Call[] = [];
  const fn = vi.fn((url: string, init: RequestInit) => {
    calls.push({ url, init, headers: new Headers(init.headers) });
    return Promise.resolve({
      ok: status < 400,
      status,
      json: () => Promise.resolve(body),
      text: () => Promise.resolve(JSON.stringify(body)),
      blob: () => Promise.resolve(new Blob(["x"])),
    });
  });
  vi.stubGlobal("fetch", fn);
  return calls;
}

const only = (calls: Call[]): Call => {
  expect(calls).toHaveLength(1);
  return calls[0]!;
};

afterEach(() => {
  vi.unstubAllGlobals();
  setToken("");
});

describe("api", () => {
  it("login stores the token and sends it on later calls", async () => {
    mockFetch(200, { access_token: "tok" });
    await api.login("a@b.co", "pw");
    const calls = mockFetch(200, []);
    await api.projects();
    const c = only(calls);
    expect(c.url).toBe("/api/projects");
    expect(c.headers.get("Authorization")).toBe("Bearer tok");
  });

  it("sends no Authorization header before login", async () => {
    const calls = mockFetch(200, []);
    await api.projects();
    expect(only(calls).headers.has("Authorization")).toBe(false);
  });

  it("starts without a token in a fresh module", async () => {
    vi.resetModules();
    const fresh = await import("./api");
    const calls = mockFetch(200, []);
    await fresh.api.projects();
    expect(only(calls).headers.has("Authorization")).toBe(false);
  });

  it("sends JSON bodies with a content type", async () => {
    const calls = mockFetch(201, { id: 1, name: "p" });
    await api.createProject("p");
    const c = only(calls);
    expect(c.url).toBe("/api/projects");
    expect(c.init.method).toBe("POST");
    expect(c.init.body).toBe(JSON.stringify({ name: "p" }));
    expect(c.headers.get("Content-Type")).toBe("application/json");
  });

  it("login posts credentials to /auth/login", async () => {
    const calls = mockFetch(200, { access_token: "t" });
    await api.login("a@b.co", "secret123");
    const c = only(calls);
    expect(c.url).toBe("/api/auth/login");
    expect(c.init.method).toBe("POST");
    expect(c.init.body).toBe(JSON.stringify({ email: "a@b.co", password: "secret123" }));
  });

  it("throws with status and body on errors", async () => {
    mockFetch(409, { detail: "dup" });
    await expect(api.addClass(1, "cat")).rejects.toThrow('409 {"detail":"dup"}');
  });

  it("handles 204 without parsing", async () => {
    mockFetch(204, null);
    await expect(api.saveAnnotations(1, [])).resolves.toBeUndefined();
  });

  it("saves annotations with PUT", async () => {
    const calls = mockFetch(200, []);
    const anns = [{ class_id: 1, x: 1, y: 2, w: 3, h: 4 }];
    await api.saveAnnotations(5, anns);
    const c = only(calls);
    expect(c.url).toBe("/api/images/5/annotations");
    expect(c.init.method).toBe("PUT");
    expect(c.init.body).toBe(JSON.stringify(anns));
  });

  it("asks for presigned upload URLs with the declared files", async () => {
    const calls = mockFetch(201, { uploads: [{ upload_id: 4 }] });
    const files = [{ filename: "a.png", content_type: "image/png" as const, size: 3 }];
    const r = await api.presignUploads(3, files);
    const c = only(calls);
    expect(c.url).toBe("/api/projects/3/uploads");
    expect(c.init.method).toBe("POST");
    expect(c.init.body).toBe(JSON.stringify({ files }));
    expect(r).toEqual([{ upload_id: 4 }]);
  });

  it("completes uploads by id and returns the per-file report", async () => {
    const calls = mockFetch(200, { results: [{ upload_id: 4, status: "ready" }] });
    const r = await api.completeUploads(3, [4, 5]);
    const c = only(calls);
    expect(c.url).toBe("/api/projects/3/uploads/complete");
    expect(c.init.body).toBe(JSON.stringify({ upload_ids: [4, 5] }));
    expect(r).toEqual([{ upload_id: 4, status: "ready" }]);
  });

  it.each([
    ["register", () => api.register("a@b.co", "pw"), "POST", "/api/auth/register"],
    ["classes", () => api.classes(1), undefined, "/api/projects/1/classes"],
    ["addClass", () => api.addClass(1, "x"), "POST", "/api/projects/1/classes"],
    ["images", () => api.images(1), undefined, "/api/projects/1/images"],
    ["annotations", () => api.annotations(2), undefined, "/api/images/2/annotations"],
  ])("%s calls the right endpoint", async (_name, fn, method, url) => {
    const calls = mockFetch(200, []);
    await fn();
    const c = only(calls);
    expect(c.url).toBe(url);
    expect(c.init.method).toBe(method);
  });

  it("register and addClass post their payloads", async () => {
    const calls = mockFetch(200, {});
    await api.register("a@b.co", "pw12345678");
    await api.addClass(1, "cat");
    expect(calls[0]?.init.body).toBe(JSON.stringify({ email: "a@b.co", password: "pw12345678" }));
    expect(calls[1]?.init.body).toBe(JSON.stringify({ name: "cat" }));
  });

  it("builds export urls", () => {
    expect(api.exportUrl(4, "coco")).toBe("/api/projects/4/export?format=coco");
  });

  it("fetches the presigned url of an image, authenticated", async () => {
    setToken("tok");
    const calls = mockFetch(200, { url: "https://s3.test/o/9?sig=1", expires_in: 3600 });
    expect(await api.imageUrl(9)).toBe("https://s3.test/o/9?sig=1");
    const c = only(calls);
    expect(c.url).toBe("/api/images/9/url");
    expect(c.headers.get("Authorization")).toBe("Bearer tok");
  });
});

describe("api.putObject", () => {
  class FakeXhr {
    static last: FakeXhr;
    method = "";
    url = "";
    headers: Record<string, string> = {};
    body: unknown = null;
    status = 200;
    upload: { onprogress: ((e: ProgressEvent) => void) | null } = { onprogress: null };
    onload: (() => void) | null = null;
    onerror: (() => void) | null = null;
    constructor() {
      FakeXhr.last = this;
    }
    open(method: string, url: string) {
      this.method = method;
      this.url = url;
    }
    setRequestHeader(name: string, value: string) {
      this.headers[name] = value;
    }
    send(body: unknown) {
      this.body = body;
    }
  }
  const file = new File(["abc"], "a.png", { type: "image/png" });
  const target = { url: "https://s3.test/put/1?sig=x", headers: { "Content-Type": "image/png" } };

  beforeEach(() => {
    vi.stubGlobal("XMLHttpRequest", FakeXhr);
  });

  it("PUTs the file with the signed headers and no bearer token", async () => {
    setToken("tok");
    const done = api.putObject(target, file, () => undefined);
    const x = FakeXhr.last;
    expect([x.method, x.url, x.body]).toEqual(["PUT", target.url, file]);
    expect(x.headers).toEqual({ "Content-Type": "image/png" });
    x.onload?.();
    await expect(done).resolves.toBeUndefined();
  });

  it("reports progress as a fraction, only when the length is known", async () => {
    const seen: number[] = [];
    const done = api.putObject(target, file, (f) => seen.push(f));
    const x = FakeXhr.last;
    x.upload.onprogress?.({ lengthComputable: true, loaded: 1, total: 4 } as ProgressEvent);
    x.upload.onprogress?.({ lengthComputable: false, loaded: 2, total: 0 } as ProgressEvent);
    x.onload?.();
    await done;
    expect(seen).toEqual([0.25]);
  });

  it.each([199, 300, 403, 500])("rejects with the status %i", async (status) => {
    const done = api.putObject(target, file, () => undefined);
    FakeXhr.last.status = status;
    FakeXhr.last.onload?.();
    await expect(done).rejects.toThrow(`storage answered ${String(status)}`);
  });

  it("accepts every 2xx status", async () => {
    for (const status of [200, 204, 299]) {
      const done = api.putObject(target, file, () => undefined);
      FakeXhr.last.status = status;
      FakeXhr.last.onload?.();
      await expect(done).resolves.toBeUndefined();
    }
  });

  it("rejects when storage cannot be reached", async () => {
    const done = api.putObject(target, file, () => undefined);
    FakeXhr.last.onerror?.();
    await expect(done).rejects.toThrow("could not reach storage");
  });
});
