/**
 * Tests for the agenda of the task queue component (agenda.ts)
 *
 * The agenda groups the scheduler queues by the distance of NextRun from now:
 * due rows under `now`, then today, tomorrow, one group per calendar day up to
 * LATER_DAYS - 1 days ahead and a single `later` group from LATER_DAYS days on.
 * Every row carries a short time (`HH:mm:ss`, null for running / pending rows
 * that the component labels itself) and a full time (`YYYY/M/D HH:mm:ss`).
 * Every fixture is built in local time so the assertions hold in any timezone.
 */
import { describe, expect, it } from "vitest";
import { DEFAULT_TIME, DEFAULT_TIME_DISPLAY, DEFAULT_TIME_MS } from "../arg/utils.svelte";
import { buildAgenda, formatClock, formatDate, formatFullTime, LATER_DAYS } from "./agenda";
import type { TaskItem } from "../scheduler/types";

/** Local timestamp of a date-time */
function local(year: number, month: number, day: number, hour = 0, minute = 0, second = 0): number {
  return new Date(year, month - 1, day, hour, minute, second).getTime();
}

/** A queue item whose NextRun is an epoch second (the shape of the topic) */
function task(name: string, ms: number): TaskItem {
  return { TaskName: name, NextRun: ms / 1000 };
}

/** 2026-12-30 12:00:00 local */
const NOW = local(2026, 12, 30, 12, 0, 0);

/** The group kinds of an agenda, in display order */
function kinds(groups: ReturnType<typeof buildAgenda>): string[] {
  return groups.map((group) => group.kind);
}

/** All row names of a group, in display order */
function names(group: ReturnType<typeof buildAgenda>[number] | undefined): string[] {
  return (group?.rows ?? []).map((row) => row.name);
}

describe("TestFormatting", () => {
  it("formats the columns as HH:mm:ss, YYYY-MM-DD and YYYY/M/D HH:mm:ss", () => {
    expect(formatClock(local(2026, 1, 2, 3, 4, 5))).toBe("03:04:05");
    expect(formatDate(local(2026, 1, 2, 3, 4, 5))).toBe("2026/1/2");
    expect(formatFullTime(local(2026, 1, 2, 3, 4, 5))).toBe("2026/1/2 03:04:05");
  });

  it("keeps the month and day unpadded but the clock padded", () => {
    expect(formatFullTime(local(2026, 8, 15, 1, 3, 20))).toBe("2026/8/15 01:03:20");
    expect(formatFullTime(local(2026, 12, 31, 23, 59, 59))).toBe("2026/12/31 23:59:59");
  });

  it("shows the default time sentinel as the default time, not the local timezone", () => {
    // The sentinel is 2020-01-01T00:00:00Z: in any timezone but UTC the local
    // conversion would move it to another date or clock
    expect(formatFullTime(DEFAULT_TIME_MS)).toBe(DEFAULT_TIME_DISPLAY);
    expect(formatClock(DEFAULT_TIME_MS)).toBe("00:00:00");
  });
});

describe("TestBuildAgendaEmpty", () => {
  it("returns no group for an empty input", () => {
    expect(buildAgenda(NOW, {})).toEqual([]);
    expect(buildAgenda(NOW, { taskRunning: "", taskPending: [], taskWaiting: [] })).toEqual([]);
  });
});

describe("TestBuildAgendaNowGroup", () => {
  it("lists running, then pending in backend order, then stale waiting by time", () => {
    const groups = buildAgenda(NOW, {
      taskRunning: "Running",
      taskPending: [task("PendingB", NOW + 5_000), task("PendingA", NOW - 5_000)],
      taskWaiting: [
        task("StaleLate", NOW - 1_000),
        task("StaleEarly", NOW - 60_000),
        task("Later", local(2026, 12, 30, 13, 0)),
      ],
    });

    expect(kinds(groups)[0]).toBe("now");
    expect(groups[0].key).toBe("now");
    expect(groups[0].date).toBeNull();
    expect(names(groups[0])).toEqual(["Running", "PendingB", "PendingA", "StaleEarly", "StaleLate"]);
  });

  it("gives every row its short and full time columns", () => {
    const groups = buildAgenda(NOW, {
      taskRunning: "Running",
      taskPending: [task("Pending", NOW + 5_000)],
      taskWaiting: [task("Stale", local(2026, 12, 30, 11, 30, 5))],
    });
    const rows = groups[0].rows;
    // Running and pending leave the short column to their kind (no time)
    expect(rows[0]).toEqual({ name: "Running", kind: "running", shortTime: null, fullTime: "" });
    expect(rows[1]).toEqual({
      name: "Pending",
      kind: "pending",
      shortTime: null,
      fullTime: formatFullTime(NOW + 5_000),
    });
    // A stale waiting row keeps both times: the full one carries the date
    expect(rows[2]).toEqual({
      name: "Stale",
      kind: "waiting",
      shortTime: "11:30:05",
      fullTime: "2026/12/30 11:30:05",
    });
  });

  it("puts a waiting row whose NextRun equals now into the now group", () => {
    const groups = buildAgenda(NOW, { taskWaiting: [task("Due", NOW)] });
    expect(kinds(groups)).toEqual(["now"]);
    expect(groups[0].rows[0]).toMatchObject({ shortTime: "12:00:00", fullTime: "2026/12/30 12:00:00" });
  });

  it("shows the default time sentinel of a never scheduled task as the default time", () => {
    const groups = buildAgenda(NOW, {
      // The topic sends the sentinel as ISO, an epoch second is accepted too
      taskPending: [{ TaskName: "Never", NextRun: DEFAULT_TIME }],
      taskWaiting: [task("DefaultWaiting", DEFAULT_TIME_MS)],
    });
    expect(kinds(groups)).toEqual(["now"]);
    expect(groups[0].rows).toEqual([
      { name: "Never", kind: "pending", shortTime: null, fullTime: DEFAULT_TIME_DISPLAY },
      { name: "DefaultWaiting", kind: "waiting", shortTime: "00:00:00", fullTime: DEFAULT_TIME_DISPLAY },
    ]);
  });

  it("keeps a row with an unusable timestamp visible in the now group", () => {
    const groups = buildAgenda(NOW, {
      taskWaiting: [{ TaskName: "Broken", NextRun: "not-a-date" }],
    });
    expect(kinds(groups)).toEqual(["now"]);
    expect(groups[0].rows[0]).toEqual({
      name: "Broken",
      kind: "waiting",
      shortTime: null,
      fullTime: "not-a-date",
    });
  });

  it("does not reorder the caller's arrays", () => {
    const waiting = [task("Later", NOW + 3 * 3600_000), task("Soon", NOW + 3600_000)];
    const snapshot = waiting.map((item) => item.TaskName);
    buildAgenda(NOW, { taskWaiting: waiting });
    expect(waiting.map((item) => item.TaskName)).toEqual(snapshot);
  });

  it("accepts ISO strings as NextRun", () => {
    const groups = buildAgenda(NOW, {
      taskWaiting: [{ TaskName: "Iso", NextRun: new Date(local(2026, 12, 30, 15, 0, 0)).toISOString() }],
    });
    expect(kinds(groups)).toEqual(["today"]);
    expect(groups[0].rows[0]).toMatchObject({ shortTime: "15:00:00", fullTime: "2026/12/30 15:00:00" });
  });
});

describe("TestBuildAgendaDayBoundaries", () => {
  it.each([
    ["today later", local(2026, 12, 30, 23, 59, 59), "today", "2026/12/30", "23:59:59", "2026/12/30 23:59:59"],
    [
      "tomorrow first second",
      local(2026, 12, 31, 0, 0, 0),
      "tomorrow",
      "2026/12/31",
      "00:00:00",
      "2026/12/31 00:00:00",
    ],
    ["two days ahead", local(2027, 1, 1, 0, 0, 0), "date", "2027/1/1", "00:00:00", "2027/1/1 00:00:00"],
    [
      "last date group (six days ahead)",
      local(2027, 1, 5, 8, 30, 0),
      "date",
      "2027/1/5",
      "08:30:00",
      "2027/1/5 08:30:00",
    ],
    ["first later row (seven days ahead)", local(2027, 1, 6, 8, 30, 0), "later", null, "08:30:00", "2027/1/6 08:30:00"],
    ["eight days ahead", local(2027, 1, 7, 8, 30, 0), "later", null, "08:30:00", "2027/1/7 08:30:00"],
  ])("groups a row %s", (_label, at, kind, date, shortTime, fullTime) => {
    const groups = buildAgenda(NOW, { taskWaiting: [task("Task", at)] });
    expect(groups).toHaveLength(1);
    expect(groups[0].kind).toBe(kind);
    expect(groups[0].date).toBe(date);
    expect(groups[0].rows[0]).toMatchObject({ shortTime, fullTime });
  });

  it("keeps a row 30 seconds into the next day in tomorrow", () => {
    // 23:59 -> 00:01 is one calendar day, not zero as a 24h division would say
    const now = local(2026, 12, 30, 23, 59, 0);
    const groups = buildAgenda(now, { taskWaiting: [task("Task", local(2026, 12, 31, 0, 1, 0))] });
    expect(kinds(groups)).toEqual(["tomorrow"]);
  });

  it("keeps a row 30 seconds ahead in today before midnight", () => {
    const now = local(2026, 12, 30, 23, 59, 0);
    const groups = buildAgenda(now, { taskWaiting: [task("Task", local(2026, 12, 30, 23, 59, 30))] });
    expect(kinds(groups)).toEqual(["today"]);
  });

  it("uses LATER_DAYS as the threshold of the later group", () => {
    expect(LATER_DAYS).toBe(7);
    const atLimit = local(2026, 12, 30 + LATER_DAYS - 1, 12, 0, 0);
    const past = local(2026, 12, 30 + LATER_DAYS, 12, 0, 0);
    expect(kinds(buildAgenda(NOW, { taskWaiting: [task("A", atLimit)] }))).toEqual(["date"]);
    expect(kinds(buildAgenda(NOW, { taskWaiting: [task("B", past)] }))).toEqual(["later"]);
  });
});

describe("TestBuildAgendaOrdering", () => {
  it("orders the groups by distance and the rows within a group by time", () => {
    const groups = buildAgenda(NOW, {
      taskWaiting: [
        task("LaterB", local(2027, 2, 3, 8, 0)),
        task("Day3", local(2027, 1, 2, 9, 0)),
        task("TodayLate", local(2026, 12, 30, 20, 0)),
        task("LaterA", local(2027, 1, 15, 8, 0)),
        task("Tomorrow", local(2026, 12, 31, 8, 0)),
        task("TodayEarly", local(2026, 12, 30, 13, 0)),
        task("Day2", local(2027, 1, 1, 12, 0)),
      ],
    });

    expect(kinds(groups)).toEqual(["today", "tomorrow", "date", "date", "later"]);
    expect(groups.map((group) => group.key)).toEqual(["today", "tomorrow", "date:2027/1/1", "date:2027/1/2", "later"]);
    expect(names(groups[0])).toEqual(["TodayEarly", "TodayLate"]);
    expect(names(groups[1])).toEqual(["Tomorrow"]);
    expect(names(groups[2])).toEqual(["Day2"]);
    expect(names(groups[3])).toEqual(["Day3"]);
    expect(names(groups[4])).toEqual(["LaterA", "LaterB"]);
  });

  it("omits empty groups and still keeps now first", () => {
    const groups = buildAgenda(NOW, {
      taskRunning: "Running",
      taskWaiting: [task("Tomorrow", local(2026, 12, 31, 8, 0))],
    });
    expect(kinds(groups)).toEqual(["now", "tomorrow"]);
    expect(names(groups[0])).toEqual(["Running"]);
  });
});
