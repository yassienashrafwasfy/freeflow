import { errorMessage } from "./errors";

describe("errorMessage", () => {
  it("uses the message of Error instances", () => {
    expect(errorMessage(new Error("boom"))).toBe("boom");
  });
  it("stringifies anything else", () => {
    expect(errorMessage("text")).toBe("text");
    expect(errorMessage(42)).toBe("42");
  });
});
