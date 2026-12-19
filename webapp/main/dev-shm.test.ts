/**
 * Unit tests for the Linux /dev/shm startup check.
 */
import * as fs from "fs";
import { describe, expect, it, vi } from "vitest";
import { checkDevShm, devShmErrorMessage, shouldReportDevShmCrash } from "./dev-shm";

function directory() {
  return { isDirectory: () => true };
}

describe("TestCheckDevShm", () => {
  it("accepts a writable directory", () => {
    const stat = vi.fn(() => directory());
    const access = vi.fn();

    expect(checkDevShm("/dev/shm", stat, access)).toBeNull();

    expect(stat).toHaveBeenCalledWith("/dev/shm");
    expect(access).toHaveBeenCalledWith("/dev/shm", fs.constants.W_OK | fs.constants.X_OK);
  });

  it("rejects a path that is not a directory", () => {
    const access = vi.fn();

    const reason = checkDevShm("/dev/shm", () => ({ isDirectory: () => false }), access);

    expect(reason).toBe("/dev/shm is not a directory");
    expect(access).not.toHaveBeenCalled();
  });

  it("reports a directory whose stat fails", () => {
    const error = Object.assign(new Error("ENOENT: no such file or directory, stat '/dev/shm'"), { code: "ENOENT" });
    const access = vi.fn();

    const reason = checkDevShm(
      "/dev/shm",
      () => {
        throw error;
      },
      access,
    );

    expect(reason).toBe("/dev/shm is not usable: ENOENT: no such file or directory, stat '/dev/shm'");
    expect(access).not.toHaveBeenCalled();
  });

  it("reports a directory that cannot be accessed", () => {
    const error = Object.assign(new Error("EACCES: permission denied, access '/dev/shm'"), { code: "EACCES" });

    const reason = checkDevShm(
      "/dev/shm",
      () => directory(),
      () => {
        throw error;
      },
    );

    expect(reason).toBe("/dev/shm is not usable: EACCES: permission denied, access '/dev/shm'");
  });

  it("reports a non-error throw as text", () => {
    const access = vi.fn();

    const reason = checkDevShm(
      "/dev/shm",
      () => {
        throw "no shm";
      },
      access,
    );

    expect(reason).toBe("/dev/shm is not usable: no shm");
    expect(access).not.toHaveBeenCalled();
  });
});

describe("TestShouldReportDevShmCrash", () => {
  it("checks /dev/shm after a Linux crash", () => {
    const check = vi.fn(() => "/dev/shm is not usable: ENOENT");

    expect(shouldReportDevShmCrash("crashed", "linux", false, check)).toBe("/dev/shm is not usable: ENOENT");
    expect(check).toHaveBeenCalledTimes(1);
  });

  it("treats every abnormal reason as a crash", () => {
    for (const reason of ["abnormal-exit", "oom", "launch-failed", "integrity-failure"]) {
      const check = vi.fn(() => "/dev/shm is unusable");
      expect(shouldReportDevShmCrash(reason, "linux", false, check)).toBe("/dev/shm is unusable");
      expect(check).toHaveBeenCalledTimes(1);
    }
  });

  it("ignores a clean exit and a killed process", () => {
    for (const reason of ["clean-exit", "killed"]) {
      const check = vi.fn(() => "/dev/shm is unusable");
      expect(shouldReportDevShmCrash(reason, "linux", false, check)).toBeNull();
      expect(check).not.toHaveBeenCalled();
    }
  });

  it("ignores the crash outside Linux", () => {
    for (const platform of ["win32", "darwin"] as NodeJS.Platform[]) {
      const check = vi.fn(() => "/dev/shm is unusable");
      expect(shouldReportDevShmCrash("crashed", platform, false, check)).toBeNull();
      expect(check).not.toHaveBeenCalled();
    }
  });

  it("ignores the crash when Chromium already avoids /dev/shm", () => {
    const check = vi.fn(() => "/dev/shm is unusable");

    expect(shouldReportDevShmCrash("crashed", "linux", true, check)).toBeNull();
    expect(check).not.toHaveBeenCalled();
  });

  it("reports nothing when /dev/shm is fine", () => {
    const check = vi.fn(() => null);

    expect(shouldReportDevShmCrash("crashed", "linux", false, check)).toBeNull();
    expect(check).toHaveBeenCalledTimes(1);
  });
});

describe("TestDevShmErrorMessage", () => {
  it("contains the reason and the fix hints", () => {
    expect(devShmErrorMessage("/dev/shm is not a directory")).toBe(
      "Alasio cannot start: /dev/shm is not a directory.\n" +
        "Chromium needs a writable /dev/shm to create shared memory for its renderer processes.\n" +
        "Mount a tmpfs there (sudo mount -t tmpfs -o mode=1777 tmpfs /dev/shm) or fix its permissions (sudo chmod 1777 /dev/shm), then start Alasio again.",
    );
  });
});
