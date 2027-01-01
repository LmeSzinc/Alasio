import { describe, expect, it } from "vitest";
import {
  type ArgData,
  type CardData,
  type ConfigViewData,
  type InfoData,
  cardIsAllAdvanced,
  cardIsFullyAdvanced,
  dashboardExpandedEntries,
  getAdvancedLevel,
  getArgName,
  getDashboardPairText,
  i18nTextToLines,
  i18nTextToOneLine,
  isArgModified,
  isDashboardInternalArg,
  isDashboardPairArg,
  isGroupModified,
  viewCardAdvanced,
  visibleEntries,
} from "./utils.svelte";

function pairArg(value: any): ArgData {
  return { task: "Dashboard", group: "Planner", arg: "Arg", dt: "input-int", value };
}

describe("TestGetDashboardPairText", () => {
  it("returns empty without a complete pair", () => {
    expect(getDashboardPairText({})).toBe("");
    expect(getDashboardPairText({ Value: pairArg(8) })).toBe("");
    expect(getDashboardPairText({ Total: pairArg(10) })).toBe("");
  });

  it("renders one pair", () => {
    expect(
      getDashboardPairText({
        GreenValue: pairArg(8),
        GreenTotal: pairArg(10),
      }),
    ).toBe("8 / 10");
  });

  it("renders multiple pairs in Value order", () => {
    expect(
      getDashboardPairText({
        GreenValue: pairArg(33),
        GreenTotal: pairArg(33),
        BlueValue: pairArg(22),
        BlueTotal: pairArg(44),
      }),
    ).toBe("(33, 22) / (33, 44)");
  });

  it("keeps the Value order when the pairs are interleaved", () => {
    expect(
      getDashboardPairText({
        GreenValue: pairArg(33),
        BlueTotal: pairArg(44),
        BlueValue: pairArg(22),
        GreenTotal: pairArg(33),
      }),
    ).toBe("(33, 22) / (33, 44)");
  });

  it("ignores unpaired args next to a complete pair", () => {
    expect(
      getDashboardPairText({
        Value: pairArg(8),
        Total: pairArg(10),
        SoloValue: pairArg(1),
        OrphanTotal: pairArg(2),
      }),
    ).toBe("8 / 10");
  });
});

function namedArg(name: string | string[] | undefined): ArgData {
  return { task: "Task", group: "Group", arg: "Mode", dt: "input", value: "", name };
}

describe("TestGetArgName", () => {
  it("keeps a name of one line and a name of multiple lines as is", () => {
    expect(getArgName(namedArg("The mode"))).toBe("The mode");
    expect(getArgName(namedArg(["The mode", "of the task"]))).toEqual(["The mode", "of the task"]);
  });

  it("falls back to {group}.{arg} without a name", () => {
    expect(getArgName(namedArg(undefined))).toBe("Group.Mode");
    expect(getArgName({ group: "", arg: "_info", card: "card" } as InfoData)).toBe("<UnknownGroup>._info");
  });
});

function defaultedArg(value: any, defaultValue: any, hasDefault = true): ArgData {
  const arg: ArgData = { task: "Task", group: "Group", arg: "Mode", dt: "input", value };
  if (hasDefault) arg.default = defaultValue;
  return arg;
}

function advancedArg(advanced: ArgData["advanced"]): ArgData {
  return { task: "Task", group: "Group", arg: "Mode", dt: "input", value: 1, advanced };
}

describe("TestGetAdvancedLevel", () => {
  it("reads a row without the field as a plain setting", () => {
    expect(getAdvancedLevel({ task: "Task", group: "Group", arg: "Mode", dt: "input", value: 1 })).toBe(0);
    expect(getAdvancedLevel(advancedArg(0))).toBe(0);
    expect(getAdvancedLevel(advancedArg(false))).toBe(0);
  });

  it("keeps the explicit levels", () => {
    expect(getAdvancedLevel(advancedArg(1))).toBe(1);
    expect(getAdvancedLevel(advancedArg(2))).toBe(2);
  });

  it("reads the legacy bool as the level it stood for", () => {
    // a config generated before the levels existed wrote `advanced: true` for
    // a row that waited for the advanced settings, which is level 1
    expect(getAdvancedLevel(advancedArg(true))).toBe(1);
  });
});

describe("TestIsArgModified", () => {
  it("treats a row without a default as unchanged", () => {
    expect(isArgModified(defaultedArg("changed", undefined, false))).toBe(false);
    expect(isArgModified({ task: "Task", group: "Group", arg: "Mode", dt: "input", value: 1 })).toBe(false);
  });

  it("compares scalar values by value", () => {
    expect(isArgModified(defaultedArg(1, 1))).toBe(false);
    expect(isArgModified(defaultedArg(1, 2))).toBe(true);
    expect(isArgModified(defaultedArg(0, 0))).toBe(false);
    expect(isArgModified(defaultedArg("cn", "cn"))).toBe(false);
    expect(isArgModified(defaultedArg("cn", "en"))).toBe(true);
    expect(isArgModified(defaultedArg("", ""))).toBe(false);
    expect(isArgModified(defaultedArg(false, false))).toBe(false);
    expect(isArgModified(defaultedArg(false, true))).toBe(true);
    expect(isArgModified(defaultedArg(null, null))).toBe(false);
    expect(isArgModified(defaultedArg(null, false))).toBe(true);
  });

  it("compares the arrays of a filter value in order", () => {
    expect(isArgModified(defaultedArg(["a", "b"], ["a", "b"]))).toBe(false);
    expect(isArgModified(defaultedArg(["a", "b"], ["b", "a"]))).toBe(true);
    expect(isArgModified(defaultedArg(["a"], ["a", "b"]))).toBe(true);
    expect(isArgModified(defaultedArg([], []))).toBe(false);
  });

  it("compares nested objects regardless of their key order", () => {
    expect(isArgModified(defaultedArg({ a: 1, b: [2, 3] }, { b: [2, 3], a: 1 }))).toBe(false);
    expect(isArgModified(defaultedArg({ a: 1, b: [2, 3] }, { a: 1, b: [3, 2] }))).toBe(true);
  });
});

describe("TestI18nTextToLines", () => {
  it("keeps a text of one line as one row", () => {
    expect(i18nTextToLines("The mode")).toEqual(["The mode"]);
  });

  it("keeps the rows of a text of multiple lines", () => {
    expect(i18nTextToLines(["The mode", "of the task"])).toEqual(["The mode", "of the task"]);
  });

  it("returns no row for a missing or empty text", () => {
    expect(i18nTextToLines(undefined)).toEqual([]);
    expect(i18nTextToLines(null)).toEqual([]);
    expect(i18nTextToLines("")).toEqual([]);
    expect(i18nTextToLines([])).toEqual([]);
  });
});

describe("TestI18nTextToOneLine", () => {
  it("joins the lines of a text with a space", () => {
    expect(i18nTextToOneLine(["The mode", "of the task"])).toBe("The mode of the task");
  });

  it("keeps a text of one line as is", () => {
    expect(i18nTextToOneLine("The mode")).toBe("The mode");
  });

  it("returns an empty str for a missing or empty text", () => {
    expect(i18nTextToOneLine(undefined)).toBe("");
    expect(i18nTextToOneLine(null)).toBe("");
    expect(i18nTextToOneLine("")).toBe("");
    expect(i18nTextToOneLine([])).toBe("");
  });
});

describe("TestIsGroupModified", () => {
  it("ignores the meta rows of the group", () => {
    const group = {
      _info: advancedArg(1),
      Row: defaultedArg(1, 1),
    } as unknown as Record<string, ArgData>;
    expect(isGroupModified(group)).toBe(false);
  });

  it("is true when any row differs from its default", () => {
    const group = { A: defaultedArg(1, 1), B: defaultedArg(2, 3) };
    expect(isGroupModified(group)).toBe(true);
  });

  it("is false for rows without a default", () => {
    const group = { A: defaultedArg(1, undefined, false) };
    expect(isGroupModified(group)).toBe(false);
  });
});

describe("TestVisibleEntries", () => {
  function group(): Record<string, ArgData> {
    return {
      _info: advancedArg(0),
      Plain: { task: "Task", group: "Group", arg: "Plain", dt: "input", value: 1 },
      Changed: { ...defaultedArg(2, 1), advanced: 1 },
      AtDefault: { ...defaultedArg(1, 1), advanced: 1 },
      Deep: { task: "Task", group: "Group", arg: "Deep", dt: "input", value: 3, advanced: 2 },
    };
  }

  function keys(entries: [string, ArgData][]): string[] {
    return entries.map(([key]) => key);
  }

  it("skips the meta rows and keeps the plain rows", () => {
    expect(keys(visibleEntries(group(), false))).toEqual(["Plain", "Changed"]);
  });

  it("shows every row while the advanced settings are open", () => {
    expect(keys(visibleEntries(group(), true))).toEqual(["Plain", "Changed", "AtDefault", "Deep"]);
  });
});

/** The `_info` row of a dashboard group of the given type */
function dashboardInfo(dashboard: string): ArgData {
  return {
    task: "Task",
    group: "Group",
    arg: "_info",
    dt: `dashboard-${dashboard.toLowerCase()}`,
    value: "",
    dashboard,
  };
}

describe("TestDashboardInternalArg", () => {
  it("hides the record value of every type but a planner", () => {
    expect(isDashboardInternalArg("Value", "Amount")).toBe(true);
    expect(isDashboardInternalArg("Value", "SoftTotal")).toBe(true);
    expect(isDashboardInternalArg("Value", "AmountReserve")).toBe(true);
    expect(isDashboardInternalArg("Value", "Planner")).toBe(false);
  });

  it("hides the Total of a dynamic or soft total only", () => {
    expect(isDashboardInternalArg("Total", "DynamicTotal")).toBe(true);
    expect(isDashboardInternalArg("Total", "SoftTotal")).toBe(true);
    expect(isDashboardInternalArg("Total", "Amount")).toBe(false);
    expect(isDashboardInternalArg("Total", "Planner")).toBe(false);
  });

  it("hides the Reserve of an amount with a reserve only", () => {
    expect(isDashboardInternalArg("Reserve", "AmountReserve")).toBe(true);
    expect(isDashboardInternalArg("Reserve", "SoftTotal")).toBe(false);
    expect(isDashboardInternalArg("Reserve", "Amount")).toBe(false);
  });

  it("hides the progress and eta of a planner only", () => {
    expect(isDashboardInternalArg("Progress", "Planner")).toBe(true);
    expect(isDashboardInternalArg("Eta", "Planner")).toBe(true);
    expect(isDashboardInternalArg("Progress", "Amount")).toBe(false);
    expect(isDashboardInternalArg("Eta", "SoftTotal")).toBe(false);
  });

  it("hides the meta rows and the record time of every type", () => {
    expect(isDashboardInternalArg("_info", "Amount")).toBe(true);
    expect(isDashboardInternalArg("Time", "Amount")).toBe(true);
    expect(isDashboardInternalArg("ServerUpdate", "Amount")).toBe(true);
    expect(isDashboardInternalArg("Control", "Amount")).toBe(false);
  });
});

describe("TestDashboardPairArg", () => {
  function pairArgs(): Record<string, ArgData> {
    return {
      Value: { task: "Task", group: "Group", arg: "Value", dt: "input-int", value: 8 },
      GreenValue: { task: "Task", group: "Group", arg: "GreenValue", dt: "input-int", value: 8 },
      GreenTotal: { task: "Task", group: "Group", arg: "GreenTotal", dt: "input-int", value: 10 },
      BlueValue: { task: "Task", group: "Group", arg: "BlueValue", dt: "input-int", value: 8 },
      Custom: { task: "Task", group: "Group", arg: "Custom", dt: "input", value: "x" },
    };
  }

  it("matches both sides of a complete pair", () => {
    expect(isDashboardPairArg("GreenValue", pairArgs())).toBe(true);
    expect(isDashboardPairArg("GreenTotal", pairArgs())).toBe(true);
  });

  it("leaves an unpaired arg and an arg outside a pair alone", () => {
    expect(isDashboardPairArg("BlueValue", pairArgs())).toBe(false);
    expect(isDashboardPairArg("Value", pairArgs())).toBe(false);
    expect(isDashboardPairArg("Custom", pairArgs())).toBe(false);
  });
});

describe("TestDashboardExpandedEntries", () => {
  function group(): Record<string, ArgData> {
    return {
      _info: dashboardInfo("Amount"),
      Time: { task: "Task", group: "Group", arg: "Time", dt: "datetime", value: "2020-01-01T00:00:00Z" },
      Value: { task: "Task", group: "Group", arg: "Value", dt: "input-int", value: 119 },
      Control: { task: "Task", group: "Group", arg: "Control", dt: "select", value: "auto" },
      Deep: { task: "Task", group: "Group", arg: "Deep", dt: "input", value: 3, advanced: 2 },
    };
  }

  function keys(entries: [string, ArgData][]): string[] {
    return entries.map(([key]) => key);
  }

  it("expands the settings of the group, not the record its summary row shows", () => {
    expect(keys(dashboardExpandedEntries(group(), false))).toEqual(["Control"]);
  });

  it("follows the advanced settings of the card", () => {
    expect(keys(dashboardExpandedEntries(group(), true))).toEqual(["Control", "Deep"]);
  });

  it("leaves the Total of a record to the summary row", () => {
    const softTotal = {
      _info: dashboardInfo("SoftTotal"),
      Value: { task: "Task", group: "Group", arg: "Value", dt: "input-int", value: 100 },
      Total: { task: "Task", group: "Group", arg: "Total", dt: "input-int", value: 150 },
      Control: { task: "Task", group: "Group", arg: "Control", dt: "select", value: "auto" },
    };
    expect(keys(dashboardExpandedEntries(softTotal, false))).toEqual(["Control"]);
  });

  it("leaves the Reserve of an amount with a reserve to the summary row", () => {
    const amountReserve = {
      _info: dashboardInfo("AmountReserve"),
      Value: { task: "Task", group: "Group", arg: "Value", dt: "input-int", value: 123 },
      Reserve: { task: "Task", group: "Group", arg: "Reserve", dt: "input-int", value: 2000 },
      Control: { task: "Task", group: "Group", arg: "Control", dt: "select", value: "auto" },
    };
    expect(keys(dashboardExpandedEntries(amountReserve, false))).toEqual(["Control"]);
  });

  it("leaves the progress, eta and pairs of a planner to the summary row", () => {
    const planner = {
      _info: dashboardInfo("Planner"),
      Progress: { task: "Task", group: "Group", arg: "Progress", dt: "input-int", value: 80 },
      Eta: { task: "Task", group: "Group", arg: "Eta", dt: "input", value: "5d" },
      GreenValue: { task: "Task", group: "Group", arg: "GreenValue", dt: "input-int", value: 8 },
      GreenTotal: { task: "Task", group: "Group", arg: "GreenTotal", dt: "input-int", value: 10 },
      Custom: { task: "Task", group: "Group", arg: "Custom", dt: "input", value: "hidden" },
    };
    expect(keys(dashboardExpandedEntries(planner, false))).toEqual(["Custom"]);
  });

  it("expands a pair of a type that prints no pair line", () => {
    // only a planner prints its Value/Total pairs in the summary row
    const amount = {
      _info: dashboardInfo("Amount"),
      Value: { task: "Task", group: "Group", arg: "Value", dt: "input-int", value: 119 },
      DamageValue: { task: "Task", group: "Group", arg: "DamageValue", dt: "input-int", value: 8 },
      DamageTotal: { task: "Task", group: "Group", arg: "DamageTotal", dt: "input-int", value: 10 },
    };
    expect(keys(dashboardExpandedEntries(amount, false))).toEqual(["DamageValue", "DamageTotal"]);
  });
});

describe("TestCardIsFullyAdvanced", () => {
  function card(groups: Record<string, Record<string, ArgData>>): CardData {
    return { _info: { group: "Group", arg: "_info", card: "card" }, ...groups } as unknown as CardData;
  }

  function dashboardGroup(advanced: 0 | 1 | 2, args: Record<string, ArgData> = {}): Record<string, ArgData> {
    const info: ArgData = {
      task: "T",
      group: "Dashboard",
      arg: "_info",
      dt: "dashboard-amount",
      value: "",
      dashboard: "Amount",
    };
    if (advanced > 0) info.advanced = advanced;
    return { ...args, _info: info };
  }

  it("is false without a card or without any advanced content", () => {
    expect(cardIsFullyAdvanced(undefined)).toBe(false);
    expect(cardIsFullyAdvanced(card({ Plain: { A: defaultedArg(1, 1) } }))).toBe(false);
    expect(cardIsFullyAdvanced(card({}))).toBe(false);
  });

  it("is true when every row is advanced", () => {
    const allAdvanced = card({
      Group: {
        A: { ...defaultedArg(1, 1, false), advanced: 1 },
        B: { ...defaultedArg(2, 2, false), advanced: 2 },
      },
    });
    expect(cardIsFullyAdvanced(allAdvanced)).toBe(true);
  });

  it("is false while a plain row is on screen", () => {
    const mixed = card({
      Group: {
        Plain: defaultedArg(1, 1),
        Advanced: { ...defaultedArg(2, 2, false), advanced: 2 },
      },
    });
    expect(cardIsFullyAdvanced(mixed)).toBe(false);
  });

  it("folds only while no level 1 row is changed", () => {
    const unchanged = card({ Group: { A: { ...defaultedArg(1, 1), advanced: 1 } } });
    expect(cardIsFullyAdvanced(unchanged)).toBe(true);

    const modified = card({ Group: { A: { ...defaultedArg(1, 2), advanced: 1 } } });
    expect(cardIsFullyAdvanced(modified)).toBe(false);
  });

  it("counts the summary row of a dashboard group as its content", () => {
    expect(cardIsFullyAdvanced(card({ Dashboard: dashboardGroup(2) }))).toBe(true);
    expect(cardIsFullyAdvanced(card({ Dashboard: dashboardGroup(0) }))).toBe(false);
  });

  it("keeps a level 1 dashboard summary on screen while a row of the group is changed", () => {
    const unchanged = card({ Dashboard: dashboardGroup(1, { Value: defaultedArg(1, 1) }) });
    expect(cardIsFullyAdvanced(unchanged)).toBe(true);

    const modified = card({ Dashboard: dashboardGroup(1, { Value: defaultedArg(1, 2) }) });
    expect(cardIsFullyAdvanced(modified)).toBe(false);
  });

  it("never folds a card with a Scheduler group", () => {
    const withScheduler = {
      ...card({ Group: { A: { ...defaultedArg(1, 1, false), advanced: 2 } } }),
      Scheduler: { Enable: defaultedArg(1, 1, false) },
    } as unknown as CardData;
    expect(cardIsFullyAdvanced(withScheduler)).toBe(false);
  });

  it("does not count an empty group as content", () => {
    expect(cardIsFullyAdvanced(card({ Empty: {}, Group: { A: { ...defaultedArg(1, 1, false), advanced: 2 } } }))).toBe(
      true,
    );
  });
});

/**
 * The cog mark of the navigation: a card whose every row waits behind the
 * advanced toggle keeps the mark while a changed level 1 row brings its content
 * back on screen, so the row it keeps reads as an advanced card.
 */
describe("TestCardIsAllAdvanced", () => {
  function card(groups: Record<string, Record<string, ArgData>>): CardData {
    return { _info: { group: "Group", arg: "_info", card: "card" }, ...groups } as unknown as CardData;
  }

  it("is false without a card or without advanced content", () => {
    expect(cardIsAllAdvanced(undefined)).toBe(false);
    expect(cardIsAllAdvanced(card({ Plain: { A: defaultedArg(1, 1) } }))).toBe(false);
    expect(cardIsAllAdvanced(card({}))).toBe(false);
  });

  it("is true when every row is advanced, at its default or changed", () => {
    const unchanged = card({ Group: { A: { ...defaultedArg(1, 1), advanced: 1 } } });
    const changed = card({ Group: { A: { ...defaultedArg(1, 2), advanced: 1 } } });
    expect(cardIsAllAdvanced(unchanged)).toBe(true);
    expect(cardIsAllAdvanced(changed)).toBe(true);
    // the changed card is on screen, the mark names the shape of the card only
    expect(cardIsFullyAdvanced(changed)).toBe(false);
  });

  it("is false while a plain row is on the card", () => {
    const mixed = card({
      Group: {
        Plain: defaultedArg(1, 1),
        Advanced: { ...defaultedArg(2, 2, false), advanced: 2 },
      },
    });
    expect(cardIsAllAdvanced(mixed)).toBe(false);
  });

  it("never marks a card with a Scheduler group", () => {
    const withScheduler = {
      ...card({ Group: { A: { ...defaultedArg(1, 1, false), advanced: 2 } } }),
      Scheduler: { Enable: defaultedArg(1, 1, false) },
    } as unknown as CardData;
    expect(cardIsAllAdvanced(withScheduler)).toBe(false);
  });
});

/**
 * The marks of a card of the navigation read from the ConfigArg snapshot: the
 * live snapshot of the displayed nav decides both marks, every other snapshot
 * falls back to the static `advanced` mark of the generated nav index.
 */
describe("TestViewCardAdvanced", () => {
  /** A nav view holding one card: a single level 1 advanced row */
  function view(nav: string, value: any): ConfigViewData {
    const card = {
      _info: { group: "Fold", arg: "_info", card: "card-Adv" },
      Fold: { Row: { ...defaultedArg(value, false), advanced: 1 } },
    } as unknown as CardData;
    return { _info: { nav }, "card-Adv": card };
  }

  it("falls back to the static mark of the nav index", () => {
    // no snapshot yet, and a snapshot of another nav
    expect(viewCardAdvanced(undefined, "main", "card-Adv", true)).toEqual({ advanced: true, folded: true });
    expect(viewCardAdvanced(view("other", false), "main", "card-Adv", true)).toEqual({
      advanced: true,
      folded: true,
    });
    expect(viewCardAdvanced(view("main", false), "main", "missing", true)).toEqual({
      advanced: true,
      folded: true,
    });
    // a card of plain settings is not marked by the index either
    expect(viewCardAdvanced(undefined, "main", "card-Plain", false)).toEqual({ advanced: false, folded: false });
  });

  it("folds a card of advanced rows only while its level 1 row is at its default", () => {
    expect(viewCardAdvanced(view("main", false), "main", "card-Adv", true)).toEqual({
      advanced: true,
      folded: true,
    });
    // the changed row brings the card back, the cog mark stays
    expect(viewCardAdvanced(view("main", true), "main", "card-Adv", true)).toEqual({
      advanced: true,
      folded: false,
    });
  });
});
