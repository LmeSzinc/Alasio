/**
 * The clock burned into the preview card while its image goes stale.
 *
 * The clock is drawn on top of a live game frame, so its background is not a
 * design constant: it differs between the digits of one timestamp and changes
 * with every frame. Every glyph therefore reads the pixels under its own cell
 * and picks the ink that contrasts with them, the way the clock of a CCTV
 * monitor stays legible over dark and bright footage alike.
 *
 * The layout is in frame pixels: the glyphs are rendered over the frame in its
 * own pixel grid, so the cell of a glyph is the very cell of the pixels it was
 * measured on.
 */

/** Ink of a glyph: `light` paints white, `dark` paints black */
export type Ink = "light" | "dark";

/** Rectangle in pixels */
export interface PixelRect {
  x: number;
  y: number;
  width: number;
  height: number;
}

/** Read-only RGBA pixel source, the shape of ImageData */
export interface PixelSource {
  readonly data: ArrayLike<number>;
  readonly width: number;
  readonly height: number;
}

/** Reads a rectangle of the frame pixels, or null when there is nothing to read */
export type PixelReader = (rect: PixelRect) => PixelSource | null;

/** Size of the clock, in the pixels of the space it is laid out in */
export interface ClockMetrics {
  /** Font size of the glyphs */
  fontSize: number;
  /** Distance from the text baseline to the bottom edge of the area */
  padding: number;
  /** Width of the halo stroked around a glyph */
  haloWidth: number;
}

/** A glyph of the clock: its character, its left edge and the ink chosen for it */
export interface ClockGlyph {
  char: string;
  /** Left edge of the glyph cell, in frame pixels */
  x: number;
  ink: Ink;
}

/** The clock of one frame, laid out in frame pixels */
export interface ClockLayout extends ClockMetrics {
  /** Text baseline, measured from the top edge of the frame */
  baseline: number;
  glyphs: ClockGlyph[];
}

/** Font size as a fraction of the height the picture is shown at */
const FONT_RATIO = 0.042;
/** Smallest font size in CSS pixels, so the clock stays legible on a small card */
const MIN_FONT_SIZE = 12;
/** Gap between the clock and the frame corner, as a fraction of the font size */
const PAD_RATIO = 0.4;
/** Halo width around a glyph, as a fraction of the font size */
const HALO_RATIO = 0.125;
/** How far the clock reaches below its baseline, as a fraction of the font size */
const DESCENT_RATIO = 0.25;

const clamp = (value: number, low: number, high: number): number => Math.min(high, Math.max(low, value));

/** sRGB channel (0..255) to linear light (0..1) */
function linearize(channel: number): number {
  const srgb = clamp(channel, 0, 255) / 255;
  return srgb <= 0.04045 ? srgb / 12.92 : ((srgb + 0.055) / 1.055) ** 2.4;
}

/** `linearize` over the 256 values of an 8 bit channel: the per pixel loop is hot */
const LINEAR_CHANNEL = Float64Array.from({ length: 256 }, (_, channel) => linearize(channel));

/** WCAG relative luminance of an sRGB color: 0 is black, 1 is white */
export function relativeLuminance(red: number, green: number, blue: number): number {
  return 0.2126 * linearize(red) + 0.7152 * linearize(green) + 0.0722 * linearize(blue);
}

/**
 * Ink with the higher WCAG contrast against a background of the given luminance.
 *
 * White has luminance 1 and black 0, so the two contrast ratios
 * `1.05 / (L + 0.05)` and `(L + 0.05) / 0.05` cross at L = sqrt(0.0525) - 0.05,
 * about 0.179: below it white reads better, above it black does.
 */
export function pickInk(backgroundLuminance: number): Ink {
  const contrastWithWhite = 1.05 / (backgroundLuminance + 0.05);
  const contrastWithBlack = (backgroundLuminance + 0.05) / 0.05;
  return contrastWithWhite > contrastWithBlack ? "light" : "dark";
}

/**
 * Average relative luminance of the pixels covered by `rect`, or null when the
 * rect covers no pixel of the source (the glyph sits outside the frame).
 *
 * The rect need not be integral: it is snapped outwards, so a glyph that
 * straddles a pixel boundary takes every pixel it touches. Pixels are averaged
 * in linear light, which is what the eye averages too.
 */
export function averageLuminance(source: PixelSource, rect: PixelRect): number | null {
  const left = Math.max(0, Math.floor(rect.x));
  const top = Math.max(0, Math.floor(rect.y));
  const right = Math.min(source.width, Math.ceil(rect.x + rect.width));
  const bottom = Math.min(source.height, Math.ceil(rect.y + rect.height));
  if (right <= left || bottom <= top) return null;

  let luminance = 0;
  let pixels = 0;
  for (let y = top; y < bottom; y++) {
    let offset = (y * source.width + left) * 4;
    for (let x = left; x < right; x++, offset += 4) {
      luminance +=
        0.2126 * LINEAR_CHANNEL[source.data[offset]] +
        0.7152 * LINEAR_CHANNEL[source.data[offset + 1]] +
        0.0722 * LINEAR_CHANNEL[source.data[offset + 2]];
      pixels++;
    }
  }
  return luminance / pixels;
}

/**
 * Ink for a glyph covering `rect` of the pixels.
 *
 * Without pixels to read (no frame copy yet, or a glyph outside the frame)
 * the ink is white, the default of an overlay clock.
 */
export function inkAt(source: PixelSource | null, rect: PixelRect): Ink {
  const luminance = source === null ? null : averageLuminance(source, rect);
  return luminance === null ? "light" : pickInk(luminance);
}

/**
 * Size of the clock on a picture shown `displayWidth` x `displayHeight` CSS pixels.
 *
 * The clock is read by a person looking at the preview, so it is sized for the screen: what
 * matters is the size the picture is shown at, not how many pixels it holds. It follows the
 * short side of the picture, so a portrait frame does not get a clock wider than itself.
 */
export function clockMetrics(displayWidth: number, displayHeight: number): ClockMetrics {
  const fontSize = Math.max(MIN_FONT_SIZE, Math.round(Math.min(displayWidth, displayHeight) * FONT_RATIO));
  return {
    fontSize,
    padding: Math.round(fontSize * PAD_RATIO),
    haloWidth: Math.max(1, Math.round(fontSize * HALO_RATIO)),
  };
}

/**
 * The same clock in the pixels of a frame of `frameHeight` pixels, shown `displayWidth` x
 * `displayHeight` CSS pixels.
 *
 * A 720p and a 1080p picture of the same scene on the same card get the same clock on screen:
 * the metrics grow with the pixels of the frame exactly as far as the frame is scaled down to
 * be shown.
 */
export function frameClockMetrics(frameHeight: number, displayWidth: number, displayHeight: number): ClockMetrics {
  const display = clockMetrics(displayWidth, displayHeight);
  const scale = frameHeight > 0 && displayHeight > 0 ? displayHeight / frameHeight : 1;
  return {
    fontSize: display.fontSize / scale,
    padding: display.padding / scale,
    haloWidth: display.haloWidth / scale,
  };
}

/**
 * Placement of the clock on a frame of `width` x `height` pixels, with `metrics` in those
 * pixels.
 *
 * The clock is anchored to the bottom right corner of the frame and its glyphs sit on the
 * advances of the font. `rect` is the part of the frame the clock covers, snapped outwards to
 * pixel boundaries: the only pixels the clock ever reads.
 */
function clockLine(width: number, height: number, advances: readonly number[], metrics: ClockMetrics) {
  const textWidth = advances.reduce((total, advance) => total + advance, 0);
  // Anchored to the bottom right corner of the frame
  const startX = Math.max(0, width - metrics.padding - textWidth);
  const baseline = height - metrics.padding;
  const left = Math.floor(startX);
  const top = Math.max(0, baseline - metrics.fontSize);
  const boxWidth = Math.min(width, Math.ceil(startX + textWidth)) - left;
  const boxHeight = Math.min(height, baseline + Math.round(metrics.fontSize * DESCENT_RATIO)) - top;
  const rect = boxWidth > 0 && boxHeight > 0 ? { x: left, y: top, width: boxWidth, height: boxHeight } : null;
  return { startX, baseline, rect };
}

/**
 * The part of the frame the clock covers, in frame pixels, or null when it covers no pixel.
 *
 * Only this rectangle is ever read back, so a caller that keeps the pixels of a frame around
 * only keeps a strip one line of text high.
 */
export function clockLineRect(
  width: number,
  height: number,
  advances: readonly number[],
  metrics: ClockMetrics,
): PixelRect | null {
  return clockLine(width, height, advances, metrics).rect;
}

/**
 * Lay the clock out over a frame of `width` x `height` pixels, with `metrics` in those pixels.
 *
 * The clock is anchored to the bottom right corner of the frame and its glyphs
 * sit on the advances of the font, so a glyph covers the very pixels of the cell
 * it was measured on. The pixels under the whole line are read back once, then
 * every glyph asks for its own cell. A glyph that covers no pixel (a clock wider
 * than the frame) keeps the default ink.
 *
 * Args:
 *     text (str): The clock text
 *     width (int): Frame width in pixels
 *     height (int): Frame height in pixels
 *     advances (list[float]): Advance of every character of `text`, in frame pixels
 *     metrics (ClockMetrics): Size of the clock, in frame pixels
 *     read (PixelReader | None): Reads a rectangle of the frame pixels
 *
 * Returns:
 *     ClockLayout: Position, size and ink of every glyph
 */
export function layoutClock(
  text: string,
  width: number,
  height: number,
  advances: readonly number[],
  metrics: ClockMetrics,
  read: PixelReader | null = null,
): ClockLayout {
  const { startX, baseline, rect } = clockLine(width, height, advances, metrics);
  const line = rect && read ? read(rect) : null;
  const lineLeft = rect?.x ?? Math.floor(startX);

  let x = startX;
  const glyphs = [...text].map((char, index) => {
    const advance = advances[index] ?? 0;
    const glyph: ClockGlyph = {
      char,
      x,
      ink: inkAt(line, { x: x - lineLeft, y: 0, width: advance, height: line?.height ?? 0 }),
    };
    x += advance;
    return glyph;
  });
  return { ...metrics, baseline, glyphs };
}
