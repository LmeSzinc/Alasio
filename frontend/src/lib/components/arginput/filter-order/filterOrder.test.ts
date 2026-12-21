/**
 * Tests of the pure helpers of dt="filter-order" (filterOrder.ts)
 *
 * The dialog keeps every list operation in these functions, so the drop math
 * (cross-column moves, same-list reordering, dropping on a column) is covered
 * here instead of through the dnd gestures, which jsdom cannot drive. For the
 * same reason the cut of the pill lines (cutPills) is covered here instead of
 * through the layout, which jsdom does not do.
 *
 * Note the file name: on a case insensitive file system "FilterOrder.test.ts"
 * would be the same file as "filterOrder.test.ts", so the component test of the
 * same component is "FilterOrder.svelte.test.ts".
 */
import { describe, expect, it } from "vitest";
import {
  type PillBox,
  type RegexLevel,
  appendItem,
  composeOption,
  cutPills,
  decodeRegex,
  defaultItem,
  duplicateIndexes,
  encodeRegex,
  formatFilterText,
  formatTokenList,
  hasOptionGroup,
  hasSecondary,
  hasTokens,
  insertRow,
  isGrouped,
  isOptionGroup,
  isSelectGroup,
  isTwoLevel,
  moveItem,
  moveRow,
  primaryOf,
  parseFilterText,
  regexCandidates,
  regexOutOfTable,
  removeAt,
  removeItem,
  sameList,
  setRegexLevel,
  splitOption,
  validItems,
} from "./filterOrder";

describe("TestSameList", () => {
  it("compares the items and the order", () => {
    expect(sameList([], [])).toBe(true);
    expect(sameList(["a", "b"], ["a", "b"])).toBe(true);
    expect(sameList(["a", "b"], ["a"])).toBe(false);
    expect(sameList(["a"], ["a", "b"])).toBe(false);
    // The order is part of the value
    expect(sameList(["a", "b"], ["b", "a"])).toBe(false);
  });
});

describe("TestDuplicateIndexes", () => {
  it("marks the later occurrences of an item, not the first one", () => {
    // The first occurrence is where the item belongs, every later one is the
    // leftover that has to be dropped
    expect([...duplicateIndexes(["a", "b", "a", "c", "b"])]).toEqual([2, 4]);
  });

  it("clears the mark of an item whose first occurrence is removed", () => {
    // Deleting the first row must leave the later one legal, not keep it marked
    const rest = removeAt(["a", "b", "a"], 0);

    expect(rest).toEqual(["b", "a"]);
    expect(duplicateIndexes(rest).size).toBe(0);
  });

  it.each([{ list: [] as string[] }, { list: ["a"] }, { list: ["a", "b", "c"] }])(
    "finds no duplicate in $list",
    ({ list }) => {
      expect(duplicateIndexes(list).size).toBe(0);
    },
  );

  it("marks every occurrence after the first", () => {
    expect([...duplicateIndexes(["a", "a", "a"])]).toEqual([1, 2]);
  });

  it("marks a later occurrence that is not adjacent to the first one", () => {
    expect([...duplicateIndexes(["a", "b", "c", "a"])]).toEqual([3]);
  });
});

describe("TestMoveItem", () => {
  it("moves an item up and down", () => {
    expect(moveItem(["a", "b", "c"], 2, -1)).toEqual(["a", "c", "b"]);
    expect(moveItem(["a", "b", "c"], 0, 1)).toEqual(["b", "a", "c"]);
  });

  it("is a no-op when the move leaves the list", () => {
    // The first item cannot move up, the last one cannot move down
    expect(moveItem(["a", "b"], 0, -1)).toEqual(["a", "b"]);
    expect(moveItem(["a", "b"], 1, 1)).toEqual(["a", "b"]);
    // An out of range index must not break the call
    expect(moveItem(["a", "b"], -1, 1)).toEqual(["a", "b"]);
    expect(moveItem(["a", "b"], 2, -1)).toEqual(["a", "b"]);
    expect(moveItem([], 0, 1)).toEqual([]);
  });

  it("returns a copy, the input stays untouched", () => {
    const list = ["a", "b"];
    const next = moveItem(list, 0, 1);
    expect(next).not.toBe(list);
    expect(list).toEqual(["a", "b"]);
  });
});

describe("TestAppendItem", () => {
  it("appends at the end", () => {
    expect(appendItem([], "a")).toEqual(["a"]);
    expect(appendItem(["a"], "b")).toEqual(["a", "b"]);
  });

  it("never adds an item twice", () => {
    expect(appendItem(["a"], "a")).toEqual(["a"]);
  });
});

describe("TestRemoveAt", () => {
  it("removes the row at the index, not every row of that value", () => {
    // A repeated item has one valid occurrence, a delete must keep it
    expect(removeAt(["a", "b", "a"], 2)).toEqual(["a", "b"]);
    expect(removeAt(["a", "b", "a"], 0)).toEqual(["b", "a"]);
  });

  it.each([{ index: -1 }, { index: 3 }])("is a no-op for the out of range index $index", ({ index }) => {
    expect(removeAt(["a", "b"], index)).toEqual(["a", "b"]);
  });
});

describe("TestRemoveItem", () => {
  it("removes the item", () => {
    expect(removeItem(["a", "b", "c"], "b")).toEqual(["a", "c"]);
  });

  it("is a no-op for a missing item", () => {
    expect(removeItem(["a"], "b")).toEqual(["a"]);
    expect(removeItem([], "a")).toEqual([]);
  });
});

describe("TestInsertRow", () => {
  it("inserts an item before / after a selected row", () => {
    expect(insertRow(["a", "b"], "c", { kind: "selected", index: 0, position: "top" })).toEqual(["c", "a", "b"]);
    expect(insertRow(["a", "b"], "c", { kind: "selected", index: 0, position: "bottom" })).toEqual(["a", "c", "b"]);
    expect(insertRow(["a", "b"], "c", { kind: "selected", index: 1, position: "bottom" })).toEqual(["a", "b", "c"]);
  });

  it("drops on the column: the top area inserts first, the rest appends last", () => {
    expect(insertRow(["a", "b"], "c", { kind: "selected", position: "top" })).toEqual(["c", "a", "b"]);
    expect(insertRow(["a", "b"], "c", { kind: "selected", position: "bottom" })).toEqual(["a", "b", "c"]);
    expect(insertRow([], "c", { kind: "selected", position: "bottom" })).toEqual(["c"]);
  });

  it("leaves the order alone when the row is dropped on the unused column", () => {
    expect(insertRow(["a"], "c", { kind: "unused" })).toEqual(["a"]);
  });

  it("clamps an index outside the list", () => {
    expect(insertRow(["a"], "c", { kind: "selected", index: 9, position: "bottom" })).toEqual(["a", "c"]);
    expect(insertRow(["a"], "c", { kind: "selected", index: -3, position: "top" })).toEqual(["c", "a"]);
  });
});

describe("TestMoveRow", () => {
  it("reorders a row around another row", () => {
    // Moving down over a later row inserts after it
    expect(moveRow(["a", "b", "c"], 0, { kind: "selected", index: 2, position: "bottom" })).toEqual(["b", "c", "a"]);
    // Moving up over an earlier row inserts before it
    expect(moveRow(["a", "b", "c"], 2, { kind: "selected", index: 0, position: "top" })).toEqual(["c", "a", "b"]);
  });

  it("drops on the column: the top area inserts first, the rest appends last", () => {
    expect(moveRow(["a", "b", "c"], 0, { kind: "selected", position: "bottom" })).toEqual(["b", "c", "a"]);
    expect(moveRow(["a", "b", "c"], 2, { kind: "selected", position: "top" })).toEqual(["c", "a", "b"]);
  });

  it("drops on the unused column: the row only leaves the order", () => {
    expect(moveRow(["a", "b"], 0, { kind: "unused" })).toEqual(["b"]);
  });

  it("drops a row on its own position without moving it", () => {
    expect(moveRow(["a", "b"], 0, { kind: "selected", index: 0, position: "top" })).toEqual(["a", "b"]);
    expect(moveRow(["a", "b"], 0, { kind: "selected", index: 0, position: "bottom" })).toEqual(["a", "b"]);
  });

  it("is a no-op for an index outside the list", () => {
    expect(moveRow(["a"], 3, { kind: "selected", position: "top" })).toEqual(["a"]);
    expect(moveRow(["a"], -1, { kind: "unused" })).toEqual(["a"]);
  });

  it("moves only the dragged row of a repeated value", () => {
    // Two rows hold "a"; dragging the second one to the front must not take the
    // first one along, they are different rows of the same value
    expect(moveRow(["a", "b", "a"], 2, { kind: "selected", index: 0, position: "top" })).toEqual(["a", "a", "b"]);
    // ... and dragging the first one to the end keeps the other one in place
    expect(moveRow(["a", "b", "a"], 0, { kind: "selected", index: 2, position: "bottom" })).toEqual(["b", "a", "a"]);
  });
});

describe("TestCutPills", () => {
  /**
   * Boxes of `total` pills of 100px, `perLine` of them per line (4px gap in
   * between), the lines 22px apart: the right edges of a line are 100, 204, ...
   */
  function boxes(total: number, perLine = 2): PillBox[] {
    return Array.from({ length: total }, (_, index) => ({
      top: Math.floor(index / perLine) * 22,
      right: (index % perLine) * 104 + 100,
    }));
  }

  it("keeps every pill that fits into the lines", () => {
    // 8 pills of 2 per line fill 4 lines
    expect(cutPills(boxes(8), 40, 4, 208, 5)).toBe(8);
    // 10 pills exactly fill the 5 lines: nothing is cut, so no marker is placed
    expect(cutPills(boxes(10), 40, 4, 208, 5)).toBe(10);
    expect(cutPills([], 40, 4, 208, 5)).toBe(0);
  });

  it("cuts at the fifth line, the marker ends the line of the last pill", () => {
    // 14 pills over 7 lines, the marker fits next to pill 10 (line 5, slot 2)
    expect(cutPills(boxes(14), 40, 4, 300, 5)).toBe(10);
    // 204 + 4 + 40 exactly reaches the edge of the line
    expect(cutPills(boxes(14), 40, 4, 248, 5)).toBe(10);
    // A line without a gap before the marker, the same pills fit
    expect(cutPills(boxes(14), 40, 0, 244, 5)).toBe(10);
  });

  it("drops pills of the last line until the marker fits", () => {
    // 204 + 4 + 40 is wider than the line, pill 10 moves behind the marker
    expect(cutPills(boxes(14), 40, 4, 247, 5)).toBe(9);
    // 100 + 4 + 40 exactly reaches the edge: pill 9 keeps it
    expect(cutPills(boxes(14), 40, 4, 144, 5)).toBe(9);
  });

  it("walks back into the line before the cut when the last line is too narrow", () => {
    // Line 5 holds a single wide pill, line 4 ends with a narrow one: the marker
    // has to move up a line to fit next to pill 4
    const geometry: PillBox[] = [
      { top: 0, right: 100 },
      { top: 22, right: 100 },
      { top: 44, right: 100 },
      { top: 66, right: 80 },
      { top: 88, right: 300 },
      { top: 110, right: 300 },
    ];
    expect(cutPills(geometry, 40, 4, 150, 5)).toBe(4);
  });

  it("never cuts away the last pill, the marker wraps below it instead", () => {
    // The marker fits next to no pill at all (100 + 4 + 40 > 120)
    expect(cutPills(boxes(6, 1), 40, 4, 120, 5)).toBe(1);
  });
});

describe("TestSplitOption", () => {
  it.each([
    ["PlateT4-gun", ["PlateT4", "gun"]],
    ["Chip", ["Chip", null]],
    // split on the first separator only
    ["PlateT4-gun-x", ["PlateT4", "gun-x"]],
    ["Chip-", ["Chip", ""]],
  ])("splits %s", (item, expected) => {
    expect(splitOption(item)).toEqual(expected);
  });

  it("reads the primary item of both kinds of item", () => {
    expect(primaryOf("PlateT4-gun")).toBe("PlateT4");
    expect(primaryOf("Chip")).toBe("Chip");
  });
});

describe("TestComposeOption", () => {
  it("joins a primary item with its secondary option", () => {
    expect(composeOption("PlateT4", "gun")).toBe("PlateT4-gun");
  });

  it.each([null, undefined, ""])("keeps the bare item for %s", (secondary) => {
    expect(composeOption("Chip", secondary)).toBe("Chip");
  });

  it("round-trips an item", () => {
    const [primary, secondary] = splitOption("PlateT4-gun");
    expect(composeOption(primary, secondary)).toBe("PlateT4-gun");
  });
});

describe("TestValidItems", () => {
  it("lists the options themselves without secondary options", () => {
    expect([...validItems(["Fleet-1", "Fleet-2"], null, "filter-order", null)]).toEqual(["Fleet-1", "Fleet-2"]);
  });

  it("ignores the option dictionary of a one level datatype", () => {
    // The dt alone decides the shape, a leftover option_dict changes nothing
    expect([...validItems(["Fleet-1"], { "Fleet-1": ["a"] }, "filter-order", null)]).toEqual(["Fleet-1"]);
  });

  it("expands a primary item into its own secondary options only", () => {
    const valid = validItems(
      ["PlateT4", "BookT3", "Chip"],
      {
        PlateT4: ["gun", "general"],
        BookT3: ["red"],
      },
      "filter-order-select",
      null,
    );

    expect([...valid]).toEqual(["PlateT4-gun", "PlateT4-general", "BookT3-red", "Chip"]);
    // a secondary option of another item is not a legal item of this one
    expect(valid.has("PlateT4-red")).toBe(false);
    expect(valid.has("Chip-gun")).toBe(false);
  });

  it("expands the pairs of a filter-order-pair the same way", () => {
    const valid = validItems(["BookT3"], { BookT3: ["red", "blue"] }, "filter-order-pair", null);

    expect([...valid]).toEqual(["BookT3-red", "BookT3-blue"]);
  });

  it("lists the flat options themselves for a filter-order-group", () => {
    // The value of a filter-order-group stores the option itself, the backend
    // sends the flattened members of option_group as "option"
    const valid = validItems(["RedT3", "BlueT3", "Major"], null, "filter-order-group", null);

    expect([...valid]).toEqual(["RedT3", "BlueT3", "Major"]);
    expect(valid.has("BookT3-RedT3")).toBe(false);
  });

  it("expands the pairs of a filter-order-select-group like filter-order-select", () => {
    const valid = validItems(
      ["PlateT4", "BookT3", "Chip"],
      { PlateT4: ["gun", "general"], BookT3: ["red"] },
      "filter-order-select-group",
      null,
    );

    expect([...valid]).toEqual(["PlateT4-gun", "PlateT4-general", "BookT3-red", "Chip"]);
    expect(valid.has("PlateT4")).toBe(false);
    expect(valid.has("PlateT4-red")).toBe(false);
  });

  it("keeps a primary without options as itself in a filter-order-select-group", () => {
    const valid = validItems(["Major", "PlateT4"], { PlateT4: ["gun"] }, "filter-order-select-group", null);

    expect([...valid]).toEqual(["Major", "PlateT4-gun"]);
  });

  it("includes the optionCommand of a filter-order-pair", () => {
    // A command is stored as itself, so a value holding it is not invalid
    const valid = validItems(["Major"], null, "filter-order-pair", ["shortest"]);

    expect([...valid]).toEqual(["Major", "shortest"]);
  });

  it("includes the optionCommand of a filter-order-group", () => {
    const valid = validItems(["Major"], null, "filter-order-group", ["shortest"]);

    expect([...valid]).toEqual(["Major", "shortest"]);
  });

  it("leaves an undeclared command out", () => {
    const valid = validItems(["Major"], null, "filter-order-pair", []);

    expect(valid.has("shortest")).toBe(false);
  });

  it("ignores optionCommand of a datatype that has none", () => {
    const valid = validItems(["Fleet-1"], null, "filter-order", ["shortest"]);

    expect([...valid]).toEqual(["Fleet-1"]);
  });

  it("requires the secondary option of a primary that declares one", () => {
    const valid = validItems(["PlateT4"], { PlateT4: ["gun"] }, "filter-order-select", null);

    expect(valid.has("PlateT4")).toBe(false);
  });

  it("accepts the items of the legacy filter-order as str", () => {
    expect([...validItems([1, 2], null, "filter-order", null)]).toEqual(["1", "2"]);
  });
});

describe("TestDtPredicates", () => {
  it.each([
    ["filter-order", false, false, false, false, false, false, false],
    ["filter-order-select", true, true, false, false, false, false, false],
    ["filter-order-select-group", true, true, false, false, false, true, true],
    ["filter-order-pair", true, false, true, false, true, false, false],
    ["filter-order-group", false, false, false, true, true, true, false],
  ])("classifies %s", (dt, twoLevel, secondary, grouped, optionGroup, tokens, optionGroups, selectGroup) => {
    expect(isTwoLevel(dt)).toBe(twoLevel);
    expect(hasSecondary(dt)).toBe(secondary);
    expect(isGrouped(dt)).toBe(grouped);
    expect(isOptionGroup(dt)).toBe(optionGroup);
    expect(hasTokens(dt)).toBe(tokens);
    expect(hasOptionGroup(dt)).toBe(optionGroups);
    expect(isSelectGroup(dt)).toBe(selectGroup);
  });
});

describe("TestDefaultItem", () => {
  it("starts an unused primary at its first secondary option", () => {
    expect(defaultItem("PlateT4", { PlateT4: ["gun", "general"] })).toBe("PlateT4-gun");
  });

  it("adds a primary without secondary options as itself", () => {
    expect(defaultItem("Chip", { PlateT4: ["gun"] })).toBe("Chip");
    expect(defaultItem("Chip")).toBe("Chip");
  });
});

/** The decoder of the tests, in the javascript named group syntax */
const RESEARCH_PATTERN = "(?<series>S[1-9])?-?(?<family>DR|PRY|agir|[BCDEGHQT])?-?(?<detail>\\d{3}|\\d\\.\\d|\\d\\d?)?";

/** levels of a research filter, normalized by the backend: most specific table first */
const RESEARCH_LEVELS: RegexLevel[] = [
  { name: "series", option: [{ match: [], option: { "": ["S8", "S9"] } }] },
  {
    name: "family",
    option: [
      { match: ["series"], option: { S9: ["B", "C", "D", "Q", "DR", "agir", "E"] } },
      { match: [], option: { "": ["B", "C", "D", "Q", "DR"] } },
    ],
  },
  {
    name: "detail",
    option: [
      { match: ["series", "family"], option: { "S9-E": ["2", "031", "315"] } },
      { match: ["family"], option: { Q: ["0.5", "1", "2", "4"] } },
      { match: [], option: { "": ["0.5", "1", "2"] } },
    ],
  },
];

describe("TestDecodeRegex", () => {
  it("reads one value per level", () => {
    expect(decodeRegex(RESEARCH_PATTERN, "S9-E-315")).toEqual({
      series: "S9",
      family: "E",
      detail: "315",
    });
  });

  it("leaves an unset level as the empty string", () => {
    expect(decodeRegex(RESEARCH_PATTERN, "0.5")).toEqual({ series: "", family: "", detail: "0.5" });
    expect(decodeRegex(RESEARCH_PATTERN, "Q-1")).toEqual({ series: "", family: "Q", detail: "1" });
  });

  it("reads the ALAS spelling without the level separator", () => {
    expect(decodeRegex(RESEARCH_PATTERN, "S9-DR0.5")).toEqual({
      series: "S9",
      family: "DR",
      detail: "0.5",
    });
  });

  it("returns null for an item the pattern does not read", () => {
    expect(decodeRegex(RESEARCH_PATTERN, "S9-X-1")).toBeNull();
    expect(decodeRegex(RESEARCH_PATTERN, "reset")).toBeNull();
  });

  it("reads an empty item as every level being any", () => {
    expect(decodeRegex(RESEARCH_PATTERN, "")).toEqual({ series: "", family: "", detail: "" });
  });

  it("returns null for a missing or an uncompilable pattern", () => {
    expect(decodeRegex(null, "S9")).toBeNull();
    expect(decodeRegex("(", "S9")).toBeNull();
  });
});

describe("TestEncodeRegex", () => {
  it("joins the set levels with the level separator", () => {
    expect(encodeRegex(RESEARCH_LEVELS, { series: "S9", family: "DR", detail: "0.5" })).toBe("S9-DR-0.5");
  });

  it("skips a level that is any", () => {
    expect(encodeRegex(RESEARCH_LEVELS, { series: "", family: "E", detail: "315" })).toBe("E-315");
    expect(encodeRegex(RESEARCH_LEVELS, { detail: "0.5" })).toBe("0.5");
  });

  it("is the empty string when nothing is set", () => {
    expect(encodeRegex(RESEARCH_LEVELS, {})).toBe("");
  });
});

describe("TestRegexCandidates", () => {
  const family = RESEARCH_LEVELS[1];
  const detail = RESEARCH_LEVELS[2];

  it("offers the table of the most specific matching key", () => {
    expect(regexCandidates(family, { series: "S9" })).toEqual(["B", "C", "D", "Q", "DR", "agir", "E"]);
  });

  it("falls back to the table of no key", () => {
    expect(regexCandidates(family, { series: "S8" })).toEqual(["B", "C", "D", "Q", "DR"]);
    expect(regexCandidates(family, {})).toEqual(["B", "C", "D", "Q", "DR"]);
  });

  it("prefers the key of two levels", () => {
    expect(regexCandidates(detail, { series: "S9", family: "E" })).toEqual(["2", "031", "315"]);
    expect(regexCandidates(detail, { family: "E" })).toEqual(["0.5", "1", "2"]);
    expect(regexCandidates(detail, { family: "Q" })).toEqual(["0.5", "1", "2", "4"]);
  });

  it("offers nothing without a matching table", () => {
    expect(regexCandidates({ name: "x", option: [{ match: ["series"], option: { S9: ["a"] } }] }, {})).toEqual([]);
  });
});

describe("TestRegexOutOfTable", () => {
  it("accepts an item whose every level value is offered", () => {
    expect(regexOutOfTable(RESEARCH_LEVELS, { series: "S9", family: "E", detail: "315" })).toBe(false);
    expect(regexOutOfTable(RESEARCH_LEVELS, { series: "S8", family: "Q", detail: "4" })).toBe(false);
  });

  it("accepts an unset level, it means any", () => {
    expect(regexOutOfTable(RESEARCH_LEVELS, { series: "", family: "", detail: "0.5" })).toBe(false);
    expect(regexOutOfTable(RESEARCH_LEVELS, {})).toBe(false);
  });

  it("rejects a value only another series offers", () => {
    // "agir" is offered by the S9 table of the family level only, so it is a
    // value left behind by an edit of the series
    expect(regexOutOfTable(RESEARCH_LEVELS, { series: "S8", family: "agir", detail: "0.5" })).toBe(true);
  });

  it("rejects a value no table offers", () => {
    // "PRY" is read by the pattern and declared by no table, whatever the
    // other levels say: the predicate only ever never matches
    expect(regexOutOfTable(RESEARCH_LEVELS, { series: "S8", family: "PRY", detail: "0.5" })).toBe(true);
    expect(regexOutOfTable(RESEARCH_LEVELS, { series: "S9", family: "PRY", detail: "0.5" })).toBe(true);
  });

  it("reads the table of the most specific key", () => {
    // The detail "4" is offered by the family Q table only, not by the fallback
    expect(regexOutOfTable(RESEARCH_LEVELS, { series: "", family: "Q", detail: "4" })).toBe(false);
    expect(regexOutOfTable(RESEARCH_LEVELS, { series: "", family: "B", detail: "4" })).toBe(true);
  });

  it("rejects every value of a level without a matching table", () => {
    const levels: RegexLevel[] = [{ name: "x", option: [{ match: ["series"], option: { S9: ["a"] } }] }];

    expect(regexOutOfTable(levels, { series: "S8", x: "a" })).toBe(true);
    expect(regexOutOfTable(levels, { series: "S9", x: "a" })).toBe(false);
  });

  it("has nothing to check without levels", () => {
    expect(regexOutOfTable([], { x: "a" })).toBe(false);
  });
});

describe("TestSetRegexLevel", () => {
  it("changes one level and keeps the others", () => {
    expect(setRegexLevel(RESEARCH_LEVELS, RESEARCH_PATTERN, "S9-DR-0.5", "family", "Q")).toBe("S9-Q-0.5");
  });

  it("clears a level to any", () => {
    expect(setRegexLevel(RESEARCH_LEVELS, RESEARCH_PATTERN, "S9-E-315", "series", "")).toBe("E-315");
  });

  it("sets a level that was any", () => {
    expect(setRegexLevel(RESEARCH_LEVELS, RESEARCH_PATTERN, "0.5", "detail", "4")).toBe("4");
  });

  it("returns null for an item it can not read", () => {
    expect(setRegexLevel(RESEARCH_LEVELS, RESEARCH_PATTERN, "reset", "series", "S9")).toBeNull();
  });
});

describe("TestFormatFilterText", () => {
  it.each([
    { items: [] as string[], format: "lines" as const, expected: "" },
    { items: [] as string[], format: "compact" as const, expected: "" },
    { items: ["a"], format: "lines" as const, expected: "a" },
    { items: ["a"], format: "compact" as const, expected: "a" },
    // One item per line, every line after the first opens with the separator
    { items: ["a", "b"], format: "lines" as const, expected: "a\n> b" },
    {
      items: ["Fleet-1", "Fleet-2", "Submarine"],
      format: "lines" as const,
      expected: "Fleet-1\n> Fleet-2\n> Submarine",
    },
    // The compact form joins everything on one line
    { items: ["a", "b"], format: "compact" as const, expected: "a > b" },
    {
      items: ["Fleet-1", "Fleet-2", "Submarine"],
      format: "compact" as const,
      expected: "Fleet-1 > Fleet-2 > Submarine",
    },
    {
      items: ["PlateT4-gun", "BookT3-red", "Chip"],
      format: "compact" as const,
      expected: "PlateT4-gun > BookT3-red > Chip",
    },
    { items: ["UrgentCube-1:30", "shortest"], format: "compact" as const, expected: "UrgentCube-1:30 > shortest" },
  ])("writes $expected for $format", ({ items, format, expected }) => {
    expect(formatFilterText(items, format)).toBe(expected);
  });
});

describe("TestFormatTokenList", () => {
  it.each([
    { tokens: [] as string[], expected: "" },
    { tokens: ["a"], expected: "a" },
    { tokens: ["a", "b"], expected: "a、b" },
    { tokens: ["a", "b", "c"], expected: "a、b、c" },
    // More than three: the rest is an ellipsis
    { tokens: ["a", "b", "c", "d"], expected: "a、b、c…" },
    // Duplicates are dropped, the first-seen order is kept
    { tokens: ["b", "a", "b", "c"], expected: "b、a、c" },
  ])("writes $expected", ({ tokens, expected }) => {
    expect(formatTokenList(tokens)).toBe(expected);
  });

  it("honours a custom limit", () => {
    expect(formatTokenList(["a", "b", "c"], 2)).toBe("a、b…");
  });
});

describe("TestParseFilterText", () => {
  it.each([
    // Separators
    { text: "", expected: [] as string[] },
    { text: "   ", expected: [] },
    { text: "> >", expected: [] },
    { text: "a", expected: ["a"] },
    { text: "a > b", expected: ["a", "b"] },
    { text: "a>b>c", expected: ["a", "b", "c"] },
    { text: "a\nb\r\nc", expected: ["a", "b", "c"] },
    { text: " a > > b > ", expected: ["a", "b"] },
    // Look-alike characters are folded to ">"
    { text: "a ＞ b", expected: ["a", "b"] },
    { text: "a ﹥ b", expected: ["a", "b"] },
    { text: "a › b » c", expected: ["a", "b", "c"] },
    { text: "a ❯ b ❱ c ❭ 〉 d", expected: ["a", "b", "c", "d"] },
    { text: "a ⟩ b 〉 c", expected: ["a", "b", "c"] },
    { text: "a 》 b", expected: ["a", "b"] },
    // Not separators
    { text: "a → b", expected: ["a → b"] },
    { text: "a ⇒ b ➡ c", expected: ["a ⇒ b ➡ c"] },
    { text: "a ≥ b", expected: ["a ≥ b"] },
    { text: "a -> b", expected: ["a -", "b"] },
    // Invisible characters
    { text: "a\u200B > \uFEFFb", expected: ["a", "b"] },
    // Duplicates and order are kept
    { text: "a > b > a", expected: ["a", "b", "a"] },
    // Item internal separators are kept
    { text: "PlateT4-gun > BookT3-red", expected: ["PlateT4-gun", "BookT3-red"] },
    { text: "S9-E-315 > reset", expected: ["S9-E-315", "reset"] },
    // Unicode
    { text: "你好 ＞ 世界", expected: ["你好", "世界"] },
  ])("parses $text", ({ text, expected }) => {
    expect(parseFilterText(text)).toEqual(expected);
  });

  it("keeps a look-alike character that is part of an item split", () => {
    // Documented tradeoff: the character is read as a separator
    expect(parseFilterText("A＞B")).toEqual(["A", "B"]);
  });

  it("round trips a value without look-alike characters", () => {
    const items = ["Fleet-1", "Fleet-2", "Submarine"];
    for (const format of ["lines", "compact"] as const) {
      expect(parseFilterText(formatFilterText(items, format))).toEqual(items);
      expect(parseFilterText(formatFilterText([], format))).toEqual([]);
    }
  });
});
