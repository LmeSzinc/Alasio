/**
 * Unit tests for the deploy config loading helpers.
 */
import { describe, expect, it } from "vitest";
import { platformPythonExecutable } from "./config";

describe("TestPlatformPythonExecutable", () => {
  it("keeps the .exe suffix on windows", () => {
    expect(platformPythonExecutable("./toolkit/python.exe", "win32")).toBe("./toolkit/python.exe");
    expect(platformPythonExecutable("C:\\Alasio\\toolkit\\python.exe", "win32")).toBe(
      "C:\\Alasio\\toolkit\\python.exe",
    );
  });

  it("appends the .exe suffix on windows when missing", () => {
    expect(platformPythonExecutable("./toolkit/python", "win32")).toBe("./toolkit/python.exe");
    expect(platformPythonExecutable("C:\\Alasio\\toolkit\\python", "win32")).toBe("C:\\Alasio\\toolkit\\python.exe");
    expect(platformPythonExecutable("./toolkit/bin/python3.8", "win32")).toBe("./toolkit/bin/python3.8.exe");
  });

  it("keeps the .exe suffix on windows case-insensitively", () => {
    expect(platformPythonExecutable("./toolkit/python.EXE", "win32")).toBe("./toolkit/python.EXE");
    expect(platformPythonExecutable("./toolkit/python.Exe", "win32")).toBe("./toolkit/python.Exe");
  });

  it("strips the .exe suffix on macOS and linux", () => {
    expect(platformPythonExecutable("./toolkit/python.exe", "darwin")).toBe("./toolkit/python");
    expect(platformPythonExecutable("./toolkit/python.exe", "linux")).toBe("./toolkit/python");
    expect(platformPythonExecutable("/opt/Alasio/toolkit/python.exe", "linux")).toBe("/opt/Alasio/toolkit/python");
  });

  it("strips .exe case-insensitively on unix platforms", () => {
    expect(platformPythonExecutable("./toolkit/python.EXE", "linux")).toBe("./toolkit/python");
    expect(platformPythonExecutable("./toolkit/python.Exe", "darwin")).toBe("./toolkit/python");
  });

  it("leaves paths without a .exe suffix alone on unix platforms", () => {
    expect(platformPythonExecutable("./toolkit/python", "linux")).toBe("./toolkit/python");
    expect(platformPythonExecutable("./toolkit/bin/python3.8", "darwin")).toBe("./toolkit/bin/python3.8");
    expect(platformPythonExecutable("/usr/bin/python3", "linux")).toBe("/usr/bin/python3");
  });

  it("only adapts the trailing .exe suffix", () => {
    expect(platformPythonExecutable("./toolkit.exe/python", "linux")).toBe("./toolkit.exe/python");
    expect(platformPythonExecutable("./toolkit/python.exe.bak", "linux")).toBe("./toolkit/python.exe.bak");
    expect(platformPythonExecutable("./toolkit.exe/python", "win32")).toBe("./toolkit.exe/python.exe");
  });
});
