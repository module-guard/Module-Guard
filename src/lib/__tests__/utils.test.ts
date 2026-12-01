import { describe, expect, it } from "vitest";
import { cn } from "../utils";

describe("cn", () => {
  it("keeps a text color next to a font-size token", () => {
    expect(cn("bg-brand text-white text-13")).toBe("bg-brand text-white text-13");
    expect(cn("text-14 text-13")).toBe("text-13");
  });
});
