import { existsSync, readFileSync, readdirSync } from "node:fs";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import * as yaml from "js-yaml";
import { describe, expect, it } from "vitest";
import { SUPPORTED_LANGS } from "./i18ngen/constants";

/**
 * Guard for the packaged electron locale packs.
 *
 * electron-builder prunes the locale packs down to the entries of
 * `electronLanguages` in electron-builder.yml. Chromium resolves the
 * application locale against the packs that survive, so a supported GUI
 * language whose pack was pruned silently degrades app.getLocale() to
 * en-US for every user of that language — the display language, the tray
 * and the embedded frontend's first paint all follow that value (the
 * frontend reads it through navigator.languages, which puts the
 * application locale first).
 *
 * The packs live in a different place per platform, and so do their names:
 *
 * - windows / linux: `<dist>/locales/<language>.pak`, e.g. `ja.pak`
 * - macOS: the packs are directory bundles inside the framework at
 *   `<dist>/Electron.app/Contents/Frameworks/Electron Framework.framework/
 *   Versions/<version>/Resources/<language>.lproj/locale.pak`, e.g.
 *   `ja.lproj` — the *directory* name is the language
 *
 * Both layouts reach the same pruning rule, which is file-name based: an
 * entry keeps a pack when the entry equals the pack name or starts with
 * `<pack>-` / `<pack>_`. That is how a single `ja-JP` entry keeps `ja.pak`,
 * and why the config lists the underscore spellings (`zh_CN`, `zh_TW`): the
 * macOS bundle names use them, and the rule does not translate between
 * spellings. The pruning is not normalised here either, so dropping an
 * underscore entry fails this test instead of silently shipping an
 * English-only client on macOS.
 *
 * These tests read the real electron distribution, so a mismatch between
 * the configured entries and the shipped packs fails here instead of
 * silently shipping an English-only client.
 *
 * The distribution only exists when the electron binary was downloaded, and
 * the ci webapp job installs with ELECTRON_SKIP_BINARY_DOWNLOAD=1: the checks
 * that need the packs are skipped there and run in the smoke job, which
 * installs the very binary this client ships.
 */

const webappRoot = fileURLToPath(new URL("..", import.meta.url));
const electronDist = join(webappRoot, "node_modules", "electron", "dist");

/** A directory holding locale packs, and the suffix its entries carry. */
interface PackRoot {
  dir: string;
  suffix: string;
}

/**
 * Candidate pack roots of an electron distribution, in lookup order.
 *
 * The flat `locales` directory is the windows / linux layout and is tried
 * first; macOS keeps the packs inside the framework bundle, under a version
 * directory that is `A` in the shipped build and reachable as `Current`
 * through the framework's symlink.
 *
 * Args:
 *     dist (str): Root of the electron distribution
 *
 * Returns:
 *     list[PackRoot]: Roots to probe, most likely first
 */
function packRoots(dist: string): PackRoot[] {
  const versions = join(dist, "Electron.app", "Contents", "Frameworks", "Electron Framework.framework", "Versions");
  return [
    { dir: join(dist, "locales"), suffix: ".pak" },
    { dir: join(versions, "A", "Resources"), suffix: ".lproj" },
    { dir: join(versions, "Current", "Resources"), suffix: ".lproj" },
  ];
}

/**
 * The pack root of an installed electron distribution.
 *
 * Args:
 *     dist (str): Root of the electron distribution
 *     exists (function): Path probe, injectable for tests
 *
 * Returns:
 *     PackRoot | null: The first root that exists, null when the binary was
 *         never downloaded
 */
function findPackRoot(dist: string, exists: (path: string) => boolean = (path) => existsSync(path)): PackRoot | null {
  for (const root of packRoots(dist)) {
    if (exists(root.dir)) return root;
  }
  return null;
}

/**
 * Language names of the packs in one root, in the comparison space.
 *
 * The suffix (`.pak` or `.lproj`) is dropped and the name lowercased, so a
 * pack file, a pack directory and a config entry are compared as the same
 * kind of string.
 *
 * Args:
 *     dir (str): Directory holding the packs
 *     suffix (str): Suffix of its entries (`.pak` or `.lproj`)
 *     read (function): Directory listing, injectable for tests
 *
 * Returns:
 *     list[str]: Lowercased language names, without the suffix
 */
function packNames(
  dir: string,
  suffix: string,
  read: (path: string) => string[] = (path) => readdirSync(path),
): string[] {
  return read(dir)
    .filter((name) => name.endsWith(suffix))
    .map((name) => name.slice(0, -suffix.length).toLowerCase());
}

/**
 * Apply the electron-builder keep rule to a list of pack names.
 *
 * Args:
 *     wanted (list[str]): Configured electronLanguages entries
 *     packs (list[str]): Pack names in the distribution
 *
 * Returns:
 *     list[str]: Pack names that survive packaging
 */
function keptPacks(wanted: readonly string[], packs: readonly string[]): string[] {
  const entries = wanted.map((entry) => entry.trim().toLowerCase()).filter((entry) => entry.length > 0);
  if (entries.length === 0) {
    return [...packs];
  }
  return packs.filter((pack) => {
    const language = pack.toLowerCase();
    return entries.some(
      (entry) => entry === language || entry.startsWith(`${language}-`) || entry.startsWith(`${language}_`),
    );
  });
}

/**
 * Whether a kept pack can satisfy a supported GUI language.
 *
 * The two layouts spell a region differently for the same language: the flat
 * packs use the hyphen (`zh-CN.pak`) and the macOS bundles the underscore
 * (`zh_CN.lproj`). The comparison is therefore separator insensitive, unlike
 * the pruning rule above, which mirrors the builder and stays literal: a pack
 * is spelled one way or the other, never both, so normalising here can not
 * hide a missing pack.
 *
 * Chromium picks the exact pack when it exists and the bare language pack
 * otherwise (ja-JP -> ja, es-ES -> es).
 *
 * Args:
 *     kept (list[str]): Pack names that survive packaging
 *     lang (str): Supported GUI language
 *
 * Returns:
 *     bool: True when at least one kept pack serves the language
 */
function resolvesLanguage(kept: readonly string[], lang: string): boolean {
  const normalize = (name: string) => name.toLowerCase().replace(/_/g, "-");
  const wanted = normalize(lang);
  const base = wanted.split("-")[0];
  return kept.some((pack) => {
    const name = normalize(pack);
    return name === wanted || name === base;
  });
}

interface BuilderConfig {
  electronLanguages?: string[];
  mac?: {
    extendInfo?: {
      CFBundleLocalizations?: string[];
    };
  };
}

/**
 * Read electron-builder.yml.
 *
 * Returns:
 *     BuilderConfig: Parsed configuration, empty object when blank
 */
function readBuilderConfig(): BuilderConfig {
  const file = join(webappRoot, "electron-builder.yml");
  return (yaml.load(readFileSync(file, "utf-8")) as BuilderConfig | undefined) ?? {};
}

/**
 * Read the configured pack entries from electron-builder.yml.
 *
 * Returns:
 *     list[str]: `electronLanguages` entries, empty when the field is absent
 *         (absent means nothing is pruned)
 */
function configuredLanguages(): string[] {
  return readBuilderConfig().electronLanguages ?? [];
}

/**
 * Read macOS CFBundleLocalizations entries from electron-builder.yml.
 *
 * Returns:
 *     list[str]: Declared bundle localizations, empty when absent
 */
function configuredMacLocalizations(): string[] {
  return readBuilderConfig().mac?.extendInfo?.CFBundleLocalizations ?? [];
}

const packRoot = findPackRoot(electronDist);

/**
 * Pack names of the installed electron distribution.
 *
 * Returns:
 *     list[str]: Pack names of the distribution
 */
function requireShippedPacks(): string[] {
  const root = packRoot;
  if (!root) {
    throw new Error("the electron distribution is not installed");
  }
  return packNames(root.dir, root.suffix);
}

describe("TestPackRoots", () => {
  it("probes the flat locales directory of windows and linux first", () => {
    const [first] = packRoots("/opt/electron");
    expect(first).toEqual({ dir: join("/opt/electron", "locales"), suffix: ".pak" });
  });

  it("probes the framework bundle of macOS with the lproj suffix", () => {
    const roots = packRoots("/opt/electron");
    const mac = roots.filter((root) => root.suffix === ".lproj");
    expect(mac.length).toBeGreaterThan(0);
    for (const root of mac) {
      expect(root.dir).toContain(join("Electron.app", "Contents", "Frameworks"));
      expect(root.dir).toContain("Versions");
    }
  });

  it("takes the first root that exists", () => {
    const roots = packRoots("/opt/electron");
    const root = findPackRoot("/opt/electron", (path) => path === roots[1].dir);
    expect(root).toEqual(roots[1]);
  });

  it("reports no root when the binary was never downloaded", () => {
    expect(findPackRoot("/opt/electron", () => false)).toBeNull();
  });
});

describe("TestPackNames", () => {
  it("drops the pak suffix and lowercases the language", () => {
    const names = packNames("/dist/locales", ".pak", () => ["en-US.pak", "zh-CN.pak", "ja.pak"]);
    expect(names).toEqual(["en-us", "zh-cn", "ja"]);
  });

  it("reads the lproj directory names of the macOS bundle", () => {
    const names = packNames("/framework/Resources", ".lproj", () => ["zh_CN.lproj", "zh_TW.lproj", "en.lproj"]);
    expect(names).toEqual(["zh_cn", "zh_tw", "en"]);
  });

  it("ignores entries that are not packs", () => {
    const names = packNames("/framework/Resources", ".lproj", () => ["locales", "en.lproj", "icon.icns", "app.asar"]);
    expect(names).toEqual(["en"]);
  });
});

describe("TestKeptPacks", () => {
  it("keeps the pack named exactly like the entry", () => {
    expect(keptPacks(["en-US"], ["en-us", "de"])).toEqual(["en-us"]);
  });

  it("keeps the bare language pack of a regional entry", () => {
    // 'ja-JP' has no pack of its own; chromium falls back to the language pack
    expect(keptPacks(["ja-JP"], ["ja", "ko"])).toEqual(["ja"]);
  });

  it("keeps both chinese variants through the underscore entries", () => {
    // the macOS bundles are spelled zh_CN / zh_TW, and the rule does not
    // translate the hyphen spelling into the underscore one
    expect(keptPacks(["zh-CN", "zh_CN", "zh-TW", "zh_TW"], ["zh_cn", "zh_tw", "de"])).toEqual(["zh_cn", "zh_tw"]);
  });

  it("keeps a bare language pack through the regional entry", () => {
    // 'zh-CN' keeps 'zh' too: the entry starts with the pack name and a
    // separator, which is the same rule that keeps 'ja' for 'ja-JP'
    expect(keptPacks(["zh-CN"], ["zh", "de"])).toEqual(["zh"]);
  });

  it("needs the underscore entry to keep a mac bundle for a hyphen entry", () => {
    expect(keptPacks(["zh-CN"], ["zh_cn"])).toEqual([]);
  });

  it("prunes a language that is not configured", () => {
    expect(keptPacks(["en-US"], ["en", "de", "fr"])).toEqual(["en"]);
  });

  it("keeps every pack when nothing is configured", () => {
    // an absent electronLanguages field leaves the pruning to nobody
    expect(keptPacks([], ["en", "de"])).toEqual(["en", "de"]);
    expect(keptPacks(["  "], ["en", "de"])).toEqual(["en", "de"]);
  });
});

describe("TestResolvesLanguage", () => {
  it("resolves a regional language through its exact pack", () => {
    expect(resolvesLanguage(["en-us", "de"], "en-US")).toBe(true);
  });

  it("resolves a regional language through the bare language pack", () => {
    expect(resolvesLanguage(["ja", "ko"], "ja-JP")).toBe(true);
    expect(resolvesLanguage(["es"], "es-ES")).toBe(true);
  });

  it("resolves the underscore spelling of the macOS bundles", () => {
    expect(resolvesLanguage(["zh_cn", "zh_tw"], "zh-CN")).toBe(true);
    expect(resolvesLanguage(["zh_cn", "zh_tw"], "zh-TW")).toBe(true);
  });

  it("does not resolve a language whose pack was pruned", () => {
    expect(resolvesLanguage(["en", "es"], "zh-CN")).toBe(false);
  });

  it("does not let one chinese variant stand in for the other", () => {
    // chromium falls back to the bare language pack, never from zh-CN to
    // zh-TW: a pruned variant degrades to the base language, not to its sibling
    expect(resolvesLanguage(["zh_cn"], "zh-TW")).toBe(false);
    expect(resolvesLanguage(["zh_tw"], "zh-CN")).toBe(false);
  });
});

describe("TestPackagedLocalePacks", () => {
  it("configures packs that all belong to a supported GUI language", () => {
    const supported = SUPPORTED_LANGS.map((lang) => lang.toLowerCase());
    const bases = new Set(supported.map((lang) => lang.split("-")[0]));
    for (const entry of configuredLanguages()) {
      const normalized = entry.trim().toLowerCase().replace(/_/g, "-");
      const belongs = supported.includes(normalized) || bases.has(normalized.split("-")[0]);
      expect(belongs, `electronLanguages entry ${entry} matches no supported language`).toBe(true);
    }
  });

  it("declares macOS CFBundleLocalizations covering every supported GUI language", () => {
    // electron-builder's copyDir() skips empty directories when copying a
    // custom electronDist, dropping Contents/Resources/*.lproj on macOS.
    // Declaring CFBundleLocalizations in Info.plist keeps CoreFoundation's
    // preferredLocalizations intact so app.getLocale() does not fall back to en-US.
    const localizations = configuredMacLocalizations();
    for (const lang of SUPPORTED_LANGS) {
      expect(
        resolvesLanguage(localizations, lang),
        `mac.extendInfo.CFBundleLocalizations does not cover ${lang}; declared: ${localizations.join(", ")}`,
      ).toBe(true);
    }
  });

  it("declares macOS CFBundleLocalizations that all belong to a supported GUI language", () => {
    const supported = SUPPORTED_LANGS.map((lang) => lang.toLowerCase());
    const bases = new Set(supported.map((lang) => lang.split("-")[0]));
    for (const entry of configuredMacLocalizations()) {
      const normalized = entry.trim().toLowerCase().replace(/_/g, "-");
      const belongs = supported.includes(normalized) || bases.has(normalized.split("-")[0]);
      expect(belongs, `CFBundleLocalizations entry ${entry} matches no supported language`).toBe(true);
    }
  });
});

// the pack list is a property of the electron build, it cannot be known without
// the binary: these are the checks the smoke job exists for
describe.skipIf(!packRoot)("TestShippedLocalePacks", () => {
  it("keeps a locale pack for every supported GUI language", () => {
    const kept = keptPacks(configuredLanguages(), requireShippedPacks());
    for (const lang of SUPPORTED_LANGS) {
      expect(resolvesLanguage(kept, lang), `no locale pack kept for ${lang}; kept packs: ${kept.join(", ")}`).toBe(
        true,
      );
    }
  });

  it("still prunes the packs of unsupported languages", () => {
    // The point of the entry list is a small bundle; leaving it absent (or
    // listing everything) would ship 26MB of strings the client never uses.
    const packs = requireShippedPacks();
    const kept = keptPacks(configuredLanguages(), packs);
    expect(kept.length).toBeLessThan(packs.length);
  });
});
