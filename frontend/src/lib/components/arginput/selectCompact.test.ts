/**
 * Tests for the pure helpers that pick the input component of the compact
 * select datatypes (selectCompact.ts).
 */
import { describe, expect, it } from "vitest";
import type { ArgData } from "$lib/components/arg/utils.svelte";
import { secondarySelectCompactView, secondarySelectSingleGroup, selectCompactView } from "./selectCompact";

function arg(overrides: Partial<ArgData> = {}): ArgData {
  return {
    task: "Test",
    group: "Select",
    arg: "Value",
    dt: "secondary-select-compact",
    value: "x",
    ...overrides,
  };
}

describe("TestSelectCompactView", () => {
  it("shows a single option as static", () => {
    expect(selectCompactView(arg({ dt: "select-compact", option: ["only"] }))).toBe("static");
  });

  it("keeps the normal select for several options", () => {
    expect(selectCompactView(arg({ dt: "select-compact", option: ["a", "b"] }))).toBe("select");
  });

  it("keeps the normal select for zero options", () => {
    expect(selectCompactView(arg({ dt: "select-compact", option: [] }))).toBe("select");
    expect(selectCompactView(arg({ dt: "select-compact", option: undefined }))).toBe("select");
  });
});

describe("TestSecondarySelectCompactView", () => {
  it("shows a single option in several empty groups as static", () => {
    expect(secondarySelectCompactView(arg({ value: "x", option_group: { a: ["x"], b: [] } }))).toBe("static");
  });

  it("shows a single option of a single group as static", () => {
    expect(secondarySelectCompactView(arg({ value: "x", option_group: { a: ["x"] } }))).toBe("static");
  });

  it("shows a single group with several options as a plain select", () => {
    expect(secondarySelectCompactView(arg({ value: "x", option_group: { a: ["x", "y"] } }))).toBe("select");
  });

  it("keeps the secondary select for several groups", () => {
    expect(secondarySelectCompactView(arg({ value: "x", option_group: { a: ["x", "y"], b: ["z"] } }))).toBe(
      "secondary-select",
    );
  });

  it("counts an empty group as a group", () => {
    const emptyFirst = arg({ value: "x", option_group: { a: [], b: ["x", "y"] } });
    const emptyLast = arg({ value: "x", option_group: { a: ["x", "y"], b: [] } });
    expect(secondarySelectCompactView(emptyFirst)).toBe("secondary-select");
    expect(secondarySelectCompactView(emptyLast)).toBe("secondary-select");
  });

  it("falls back to the secondary select without option_group", () => {
    expect(secondarySelectCompactView(arg({ value: "x", option_group: undefined }))).toBe("secondary-select");
  });
});

describe("TestSecondarySelectSingleGroup", () => {
  it("returns the only group and its options in order", () => {
    const data = arg({ value: "b", option_group: { "20261221": ["a", "b", "c"] } });
    expect(secondarySelectSingleGroup(data)).toEqual({ group: "20261221", options: ["a", "b", "c"] });
  });

  it("returns an empty option list for the only empty group", () => {
    expect(secondarySelectSingleGroup(arg({ option_group: { a: [] } }))).toEqual({ group: "a", options: [] });
  });

  it("returns null for several groups, including an empty one", () => {
    expect(secondarySelectSingleGroup(arg({ option_group: { a: ["x"], b: [] } }))).toBeNull();
  });

  it("returns null without option_group", () => {
    expect(secondarySelectSingleGroup(arg({ option_group: undefined }))).toBeNull();
  });
});
