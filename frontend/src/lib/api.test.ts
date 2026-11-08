import { api, setToken } from "./api";

function mockFetch(status: number, body: unknown) {
  const fn = vi.fn().mockResolvedValue({
    ok: status < 400,
    status,
    json: async () => body,
    text: async () => JSON.stringify(body),
    blob: async () => new Blob(["x"]),
  });
  vi.stubGlobal("fetch", fn);
  return fn;
}

afterEach(() => { vi.unstubAllGlobals(); setToken(""); });

describe("api", () => {
  it("login stores the token and sends it on later calls", async () => {
    mockFetch(200, { access_token: "tok" });
    await api.login("a@b.co", "pw");
    const fn = mockFetch(200, []);
    await api.projects();
    const [url, init] = fn.mock.calls[0]!;
    expect(url).toBe("/api/projects");
    expect((init.headers as Headers).get("Authorization")).toBe("Bearer tok");
  });

  it("sends JSON bodies with a content type", async () => {
    const fn = mockFetch(201, { id: 1, name: "p" });
    await api.createProject("p");
    const [, init] = fn.mock.calls[0]!;
    expect(init.method).toBe("POST");
    expect(init.body).toBe(JSON.stringify({ name: "p" }));
    expect((init.headers as Headers).get("Content-Type")).toBe("application/json");
  });

  it("throws with status and body on errors", async () => {
    mockFetch(409, { detail: "dup" });
    await expect(api.addClass(1, "cat")).rejects.toThrow("409");
  });

  it("handles 204 without parsing", async () => {
    mockFetch(204, null);
    await expect(api.saveAnnotations(1, [])).resolves.toBeUndefined();
  });

  it("uploads files as multipart without a JSON content type", async () => {
    const fn = mockFetch(201, []);
    await api.upload(3, [new File(["x"], "a.png")]);
    const [url, init] = fn.mock.calls[0]!;
    expect(url).toBe("/api/projects/3/images");
    expect(init.body).toBeInstanceOf(FormData);
    expect((init.headers as Headers).has("Content-Type")).toBe(false);
  });

  it("covers simple GET/POST helpers", async () => {
    const fn = mockFetch(200, []);
    await api.register("a@b.co", "pw");
    await api.classes(1);
    await api.images(1);
    await api.annotations(2);
    await api.addClass(1, "x");
    expect(fn).toHaveBeenCalledTimes(5);
    expect(api.exportUrl(4, "coco")).toBe("/api/projects/4/export?format=coco");
  });

  it("builds a blob url for images", async () => {
    mockFetch(200, {});
    URL.createObjectURL = vi.fn().mockReturnValue("blob:1");
    expect(await api.imageBlobUrl(9)).toBe("blob:1");
  });
});
