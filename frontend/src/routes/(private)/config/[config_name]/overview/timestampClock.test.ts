/**
 * Tests for the burned-in clock of the preview card.
 *
 * The clock is laid out over a live frame, so the only input it has is the pixels
 * under each glyph: `relativeLuminance` turns an sRGB color into perceived
 * brightness, `pickInk` chooses between white and black by WCAG contrast,
 * `averageLuminance` / `inkAt` answer the same question for a rect of pixels, and
 * `clockLineRect` / `clockMetrics` / `layoutClock` place the glyphs in frame pixels and
 * give every one of them the ink of the pixels it covers.
 */
import { describe, expect, it } from "vitest";
import {
  averageLuminance,
  clockLineRect,
  clockMetrics,
  frameClockMetrics,
  inkAt,
  layoutClock,
  pickInk,
  relativeLuminance,
  type ClockMetrics,
  type PixelRect,
  type PixelSource,
} from "./timestampClock";

/** Builds an RGBA source of the given size, filled by `paint` */
function source(
  width: number,
  height: number,
  paint: (x: number, y: number) => readonly [number, number, number],
): PixelSource {
  const data = new Uint8ClampedArray(width * height * 4);
  for (let y = 0; y < height; y++) {
    for (let x = 0; x < width; x++) {
      const offset = (y * width + x) * 4;
      const [red, green, blue] = paint(x, y);
      data[offset] = red;
      data[offset + 1] = green;
      data[offset + 2] = blue;
      data[offset + 3] = 255;
    }
  }
  return { data, width, height };
}

/** A source of one solid color */
const solid = (width: number, height: number, value: number): PixelSource =>
  source(width, height, () => [value, value, value]);

/** WCAG contrast ratio between two relative luminances */
const contrast = (a: number, b: number): number => (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05);

describe("TestRelativeLuminance", () => {
  it("puts black at 0 and white at 1", () => {
    expect(relativeLuminance(0, 0, 0)).toBe(0);
    expect(relativeLuminance(255, 255, 255)).toBeCloseTo(1, 10);
  });

  it("follows the sRGB transfer curve", () => {
    // 128 is not half light: the sRGB mid gray is about 21.6% luminance
    expect(relativeLuminance(128, 128, 128)).toBeCloseTo(0.21586, 4);
  });

  it("weights the channels as perceived brightness does", () => {
    expect(relativeLuminance(255, 0, 0)).toBeCloseTo(0.2126, 4);
    expect(relativeLuminance(0, 255, 0)).toBeCloseTo(0.7152, 4);
    expect(relativeLuminance(0, 0, 255)).toBeCloseTo(0.0722, 4);
  });

  it("clamps channels outside the 8 bit range", () => {
    expect(relativeLuminance(-40, 300, 128)).toBe(relativeLuminance(0, 255, 128));
  });
});

describe("TestPickInk", () => {
  it("picks the ink with the higher WCAG contrast", () => {
    const backgrounds = [0, 0.02, 0.1, 0.17, 0.19, 0.35, 0.5, 0.9, 1];
    for (const luminance of backgrounds) {
      const ink = pickInk(luminance);
      const chosen = contrast(luminance, ink === "light" ? 1 : 0);
      const other = contrast(luminance, ink === "light" ? 0 : 1);
      expect(chosen).toBeGreaterThanOrEqual(other);
    }
  });

  it("switches from white to black where the two contrasts cross", () => {
    // The cross is at luminance sqrt(0.0525) - 0.05, about 0.179
    expect(pickInk(0)).toBe("light");
    expect(pickInk(0.17)).toBe("light");
    expect(pickInk(0.179)).toBe("light");
    expect(pickInk(0.18)).toBe("dark");
    expect(pickInk(0.5)).toBe("dark");
    expect(pickInk(1)).toBe("dark");
  });
});

describe("TestAverageLuminance", () => {
  it("reads a solid color back", () => {
    expect(averageLuminance(solid(4, 4, 0), { x: 0, y: 0, width: 4, height: 4 })).toBe(0);
    expect(averageLuminance(solid(4, 4, 255), { x: 0, y: 0, width: 4, height: 4 })).toBeCloseTo(1, 10);
  });

  it("averages in linear light", () => {
    // Half of the pixels are white, half are black: the average light is half of white,
    // whatever the sRGB numbers of the pixels are
    const half = source(2, 1, (x) => (x === 0 ? [255, 255, 255] : [0, 0, 0]));
    expect(averageLuminance(half, { x: 0, y: 0, width: 2, height: 1 })).toBeCloseTo(0.5, 10);
    // A mid gray frame is not half light, it is a fifth: the average follows the same curve
    expect(averageLuminance(solid(2, 2, 128), { x: 0, y: 0, width: 2, height: 2 })).toBeCloseTo(0.21586, 4);
  });

  it("snaps a fractional rect outwards to every pixel it touches", () => {
    // Pixel 0 is white, pixel 1 black; the rect starts inside pixel 0 and ends inside pixel 1
    const striped = source(4, 1, (x) => (x === 0 ? [255, 255, 255] : [0, 0, 0]));
    expect(averageLuminance(striped, { x: 0.5, y: 0, width: 1.5, height: 1 })).toBeCloseTo(0.5, 10);
    // The same rect inside pixel 1 only sees black
    const wide = source(4, 1, (x) => (x < 2 ? [255, 255, 255] : [0, 0, 0]));
    expect(averageLuminance(wide, { x: 1.2, y: 0, width: 0.4, height: 1 })).toBeCloseTo(1, 10);
  });

  it("clips a rect that sticks out of the source", () => {
    const white = solid(2, 1, 255);
    expect(averageLuminance(white, { x: -3, y: 0, width: 4, height: 1 })).toBe(1);
    expect(averageLuminance(white, { x: 1, y: 0, width: 10, height: 1 })).toBe(1);
  });

  it("returns null when the rect covers no pixel", () => {
    const white = solid(2, 2, 255);
    expect(averageLuminance(white, { x: -5, y: 0, width: 3, height: 1 })).toBeNull();
    expect(averageLuminance(white, { x: 4, y: 0, width: 3, height: 1 })).toBeNull();
    expect(averageLuminance(white, { x: 0, y: 5, width: 1, height: 1 })).toBeNull();
    expect(averageLuminance(white, { x: 1, y: 0, width: 0, height: 1 })).toBeNull();
    expect(averageLuminance(white, { x: 0, y: 1, width: 1, height: 0 })).toBeNull();
  });

  it("only reads the rect it is asked for", () => {
    // The glyph cell is the right half of the source, the left half is bright
    const split = source(2, 1, (x) => (x === 0 ? [255, 255, 255] : [0, 0, 0]));
    expect(averageLuminance(split, { x: 1, y: 0, width: 1, height: 1 })).toBe(0);
    expect(averageLuminance(split, { x: 0, y: 0, width: 1, height: 1 })).toBeCloseTo(1, 10);
  });
});

describe("TestInkAt", () => {
  it("uses the ink that reads on a dark background and the other one on a bright background", () => {
    expect(inkAt(solid(4, 4, 0), { x: 0, y: 0, width: 4, height: 4 })).toBe("light");
    expect(inkAt(solid(4, 4, 255), { x: 0, y: 0, width: 4, height: 4 })).toBe("dark");
  });

  it("decides per glyph from the pixels of that glyph alone", () => {
    // Left half bright, right half dark: two glyph cells of the same timestamp
    const split = source(20, 4, (x) => (x < 10 ? [245, 245, 245] : [20, 20, 20]));
    expect(inkAt(split, { x: 0, y: 0, width: 10, height: 4 })).toBe("dark");
    expect(inkAt(split, { x: 10, y: 0, width: 10, height: 4 })).toBe("light");
  });

  it("falls back to white without pixels to read", () => {
    expect(inkAt(null, { x: 0, y: 0, width: 8, height: 12 })).toBe("light");
    expect(inkAt(solid(4, 4, 255), { x: 40, y: 0, width: 8, height: 12 })).toBe("light");
  });
});

describe("TestClockMetrics", () => {
  it("sizes the clock by the size the picture is shown at", () => {
    // 720 * 0.042 = 30.24 -> 30, padding 30 * 0.4 = 12, halo 30 * 0.125 = 3.75 -> 4
    expect(clockMetrics(1280, 720)).toEqual({ fontSize: 30, padding: 12, haloWidth: 4 });
  });

  it("follows the short side of a portrait picture", () => {
    // 360 * 0.042 = 15.12 -> 15: the same clock a 640x360 picture shown as tall gets
    expect(clockMetrics(360, 640)).toEqual({ fontSize: 15, padding: 6, haloWidth: 2 });
    expect(clockMetrics(640, 360)).toEqual({ fontSize: 15, padding: 6, haloWidth: 2 });
  });

  it("keeps a small clock legible", () => {
    // 100 * 0.042 = 4.2 -> the 12px floor takes over
    expect(clockMetrics(100, 100)).toEqual({ fontSize: 12, padding: 5, haloWidth: 2 });
  });
});

describe("TestFrameClockMetrics", () => {
  it("sizes the clock by the size on screen, not by the resolution of the frame", () => {
    // The same picture at 640x360 and at 1280x720, shown in a 640x360 card
    const half = frameClockMetrics(360, 640, 360);
    const full = frameClockMetrics(720, 640, 360);
    expect(half).toEqual({ fontSize: 15, padding: 6, haloWidth: 2 });
    // The 2x frame gets a 2x clock, so the same 15px of font end up on screen
    expect(full.fontSize).toBeCloseTo(30, 10);
    expect((full.fontSize * 360) / 720).toBeCloseTo(15, 10);
    expect((full.padding * 360) / 720).toBeCloseTo(6, 10);
    expect((full.haloWidth * 360) / 720).toBeCloseTo(2, 10);
  });

  it("keeps the clock legible on a small card", () => {
    // A 202px tall card: 4.2% of it is 8.5px, the 12px floor takes over
    const metrics = frameClockMetrics(360, 359, 202);
    expect((metrics.fontSize * 202) / 360).toBeCloseTo(12, 10);
    expect((metrics.padding * 202) / 360).toBeCloseTo(5, 10);
  });
});

/**
 * Metrics of a clock shown one to one: a 640x360 frame is 360 CSS pixels tall on a card, so
 * the clock is a 15px font with a 6px padding and a 2px halo.
 */
const METRICS: ClockMetrics = { fontSize: 15, padding: 6, haloWidth: 2 };
/** Metrics of a small clock: a 10px font with a 4px padding and a 1px halo */
const SMALL: ClockMetrics = { fontSize: 10, padding: 4, haloWidth: 1 };

describe("TestLayoutClock", () => {
  /** A 640x360 frame shown one to one */
  const WIDTH = 640;
  const HEIGHT = 360;

  it("anchors the clock to the bottom right corner of the frame", () => {
    const advances = [10, 10, 10];

    const layout = layoutClock("12:", WIDTH, HEIGHT, advances, METRICS);

    expect(layout).toMatchObject({ fontSize: 15, padding: 6, haloWidth: 2, baseline: 354 });
    // The line ends one padding short of the right edge and sits on the advances of the font
    expect(layout.glyphs).toEqual([
      { char: "1", x: 604, ink: "light" },
      { char: "2", x: 614, ink: "light" },
      { char: ":", x: 624, ink: "light" },
    ]);
  });

  it("reads the pixels of the line once and asks for the ink of every glyph", () => {
    const reads: PixelRect[] = [];
    // The line is 20 pixels wide: the left half is bright, the right half is dark
    const line = source(20, 13, (x) => (x < 10 ? [245, 245, 245] : [20, 20, 20]));
    const layout = layoutClock("12", 100, 50, [10, 10], SMALL, (rect) => {
      reads.push(rect);
      return line;
    });

    // One readback for the whole line, covering the text and nothing else
    expect(reads).toEqual([{ x: 76, y: 36, width: 20, height: 13 }]);
    // Every glyph took the ink of its own cell
    expect(layout.glyphs.map((glyph) => glyph.ink)).toEqual(["dark", "light"]);
  });

  it("pins a clock wider than the frame to the left edge", () => {
    const advances = Array.from({ length: 12 }, () => 60);
    const layout = layoutClock("12:34:56.789", 100, 50, advances, SMALL);

    expect(layout.glyphs[0].x).toBe(0);
    // Glyphs that run past the right edge cover no pixel of the frame
    expect(layout.glyphs.every((glyph) => glyph.ink === "light")).toBe(true);
  });

  it("lays the clock out without pixels to read", () => {
    const layout = layoutClock("12", 100, 50, [10, 10], SMALL);
    expect(layout.glyphs.map((glyph) => glyph.x)).toEqual([76, 86]);
    expect(layout.glyphs.every((glyph) => glyph.ink === "light")).toBe(true);
  });

  it("covers a glyph with the advance of its own character", () => {
    // Fractional advances land inside pixels: the first cell covers three bright pixels and
    // one dark, the second covers only dark ones
    const cells: PixelRect[] = [];
    const line = source(7, 13, (x) => (x < 3 ? [250, 250, 250] : [10, 10, 10]));
    const layout = layoutClock("ab", 13, 50, [3.5, 3.5], SMALL, (rect) => {
      cells.push(rect);
      return line;
    });

    // startX = 13 - 4 - 7 = 2, so the line covers pixels 2..9 of the 13x50 frame
    expect(cells).toEqual([{ x: 2, y: 36, width: 7, height: 13 }]);
    expect(layout.glyphs.map((glyph) => glyph.ink)).toEqual(["dark", "light"]);
  });
});

describe("TestClockLineRect", () => {
  it("covers the line of the clock and nothing else", () => {
    // A 640x360 frame shown one to one: 12 glyphs of 10px on a 15px font, 6px padding
    const rect = clockLineRect(
      640,
      360,
      Array.from({ length: 12 }, () => 10),
      METRICS,
    );
    expect(rect).toEqual({ x: 514, y: 339, width: 120, height: 19 });
  });

  it("is the rect the layout reads the pixels of", () => {
    const reads: PixelRect[] = [];
    const advances = [10, 10, 10];
    layoutClock("12:", 100, 50, advances, SMALL, (rect) => {
      reads.push(rect);
      return null;
    });
    expect(reads).toEqual([clockLineRect(100, 50, advances, SMALL)]);
  });

  it("is null when the clock covers no pixel", () => {
    expect(clockLineRect(0, 0, [10], SMALL)).toBeNull();
  });

  it("scales with the metrics of the clock", () => {
    // The same clock on a 2x frame: twice the pixels, twice the font
    const half = clockLineRect(
      640,
      360,
      Array.from({ length: 12 }, () => 9),
      METRICS,
    );
    const full = clockLineRect(
      1280,
      720,
      Array.from({ length: 12 }, () => 18),
      { fontSize: 30, padding: 12, haloWidth: 4 },
    );
    expect(half).toEqual({ x: 526, y: 339, width: 108, height: 19 });
    expect(full).toEqual({ x: 1052, y: 678, width: 216, height: 38 });
  });

  it("anchors the clock to the corner of a portrait frame", () => {
    // A 360x640 frame shown one to one: 12 glyphs of 9px, 6px padding, one text line high
    const rect = clockLineRect(
      360,
      640,
      Array.from({ length: 12 }, () => 9),
      METRICS,
    );
    expect(rect).toEqual({ x: 246, y: 619, width: 108, height: 19 });
    // The full date of an image older than 12h still fits the frame
    const full = clockLineRect(
      360,
      640,
      Array.from({ length: 23 }, () => 9),
      METRICS,
    );
    expect(full).toEqual({ x: 147, y: 619, width: 207, height: 19 });
  });

  it("widens with the text of the clock", () => {
    // An image older than 12h shows the full date: 23 glyphs instead of 12
    const short = clockLineRect(
      640,
      360,
      Array.from({ length: 12 }, () => 10),
      METRICS,
    );
    const full = clockLineRect(
      640,
      360,
      Array.from({ length: 23 }, () => 10),
      METRICS,
    );
    expect(short?.width).toBe(120);
    expect(full).toEqual({ x: 404, y: 339, width: 230, height: 19 });
  });
});
