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

  it("uploads files as multipart without a JSON content type", async () => {
    const calls = mockFetch(201, []);
    await api.upload(3, [new File(["x"], "a.png"), new File(["y"], "b.png")]);
    const c = only(calls);
    expect(c.url).toBe("/api/projects/3/images");
    expect(c.init.method).toBe("POST");
    expect(c.init.body).toBeInstanceOf(FormData);
    expect((c.init.body as FormData).getAll("files")).toHaveLength(2);
    expect(c.headers.has("Content-Type")).toBe(false);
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

  it("builds a blob url for images, authenticated", async () => {
    setToken("tok");
    const calls = mockFetch(200, {});
    URL.createObjectURL = vi.fn().mockReturnValue("blob:1");
    expect(await api.imageBlobUrl(9)).toBe("blob:1");
    const c = only(calls);
    expect(c.url).toBe("/api/images/9/content");
    expect(c.headers.get("Authorization")).toBe("Bearer tok");
  });
});
