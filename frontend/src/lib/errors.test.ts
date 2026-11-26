import { authMessage, errorMessage } from "./errors";

describe("errorMessage", () => {
  it("uses the message of Error instances", () => {
    expect(errorMessage(new Error("boom"))).toBe("boom");
  });
  it("stringifies anything else", () => {
    expect(errorMessage("text")).toBe("text");
    expect(errorMessage(42)).toBe("42");
  });
});

describe("authMessage", () => {
  it.each([
    ['401 {"detail":"invalid credentials"}', "Email or password is incorrect"],
    ["409 exists", "already exists. Log in instead"],
    ["422 [...]", "a password of 8–128 characters"],
    ["500 boom", "Something went wrong on our side"],
  ])("explains %s", (message, text) => {
    expect(authMessage(new Error(message))).toContain(text);
  });
  it("blames the connection when there is no HTTP status", () => {
    expect(authMessage(new TypeError("Failed to fetch"))).toContain("Can’t reach the server");
    expect(authMessage("offline")).toContain("Check your connection");
  });
});
