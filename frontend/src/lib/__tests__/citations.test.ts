import { describe, expect, it } from "vitest";
import { baseName, citationsOf, formatRange, githubAnchor, hasLines, tidyCitations } from "../citations";

describe("citation helpers", () => {
  it("formats line ranges", () => {
    expect(formatRange({ path: "a.py", start_line: 12, end_line: 40 })).toBe("L12–40");
    expect(formatRange({ path: "a.py", start_line: 7, end_line: 7 })).toBe("L7");
    expect(formatRange({ path: "a.py", start_line: null, end_line: null })).toBe("");
    expect(hasLines({ path: "a.py", start_line: 1, end_line: 2 })).toBe(true);
  });

  it("builds GitHub line anchors", () => {
    expect(githubAnchor(12, 40)).toBe("#L12-L40");
    expect(githubAnchor(7, 7)).toBe("#L7");
  });

  it("falls back to plain file paths for old messages", () => {
    expect(citationsOf({ id: "1", role: "assistant", content: "", sources: ["a.py"] })).toEqual([{ path: "a.py", start_line: null, end_line: null }]);
    const c = [{ path: "b.py", start_line: 1, end_line: 3 }];
    expect(citationsOf({ id: "1", role: "assistant", content: "", sources: ["a.py"], citations: c })).toBe(c);
    expect(baseName("app/core/auth.py")).toBe("auth.py");
  });
});

describe("tidyCitations (answers saved before the backend fix)", () => {
  it.each([
    ["sections 【1†L102-L115】 【5†L31-L52】.", "sections [1] [5]."],
    ["see 【4:0†source】 and 【 3 † L7 】", "see [4] and [3]"],
    ["a 【source】 b", "a  b"],
    ["normal [1][2], arr[3], [link](https://github.com)", "normal [1][2], arr[3], [link](https://github.com)"],
  ])("%s", (raw, clean) => {
    expect(tidyCitations(raw)).toBe(clean);
  });
});
