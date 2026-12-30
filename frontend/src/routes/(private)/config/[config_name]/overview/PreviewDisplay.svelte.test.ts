/**
 * Tests for the frame ordering rules of PreviewDisplay.svelte.
 *
 * The 16 byte header carries the capture timestamp, and that timestamp is the frame
 * identity — the wire format has no sequence number. So "which frame is newer" is answered
 * by comparing timestamps:
 *   - a decoded frame whose timestamp is older than the frame on screen is dropped (its
 *     bitmap is closed instead of drawn over the newer one),
 *   - a decode that fails after a newer frame was received must neither clear the canvas
 *     nor report an error,
 *   - the display state follows the frame that actually reaches the canvas.
 *
 * The debug page hands every card a single frame, so these orderings cannot be produced
 * there; they are covered here. jsdom has neither ImageBitmap nor a bitmap renderer
 * context, so `createImageBitmap` and `canvas.getContext("bitmaprenderer")` are stubbed:
 * the tests decide when each decode resolves (out of order on purpose) and record which
 * bitmaps were transferred to the canvas (drawn), closed (dropped) or replaced by null
 * (cleared).
 *
 * A frame that went stale is decoded a second time: the display canvas cannot be read back,
 * so the pixels the clock takes its ink from are decoded from the bytes of that frame. A
 * fresh frame is never read back.
 */
import { mount, unmount } from "svelte";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { WORKER_STATE } from "$lib/components/aside/types";
import { flushEffects } from "$lib/test-utils/flush-effects";
import { globalClock } from "$lib/use/clock.svelte";
import PreviewDisplay from "./PreviewDisplay.svelte";
import type { PreviewMode } from "./types";

/** A frame in the wire format: 8 byte ASCII header + big-endian ms timestamp + payload. */
function frame(header: string, timestamp: number, payloadBytes = 8): ArrayBuffer {
  const bytes = new Uint8Array(16 + payloadBytes);
  bytes.set(new TextEncoder().encode(header.padEnd(8, "\0").slice(0, 8)), 0);
  new DataView(bytes.buffer).setBigUint64(8, BigInt(timestamp));
  bytes.fill(0xab, 16);
  return bytes.buffer;
}

/** A frame carrying a preview image. */
function previewFrame(timestamp: number): ArrayBuffer {
  return frame("Preview_", timestamp);
}

/** The stop signal: header only, no image bytes. */
function stopFrame(timestamp: number): ArrayBuffer {
  return frame("PreviewS", timestamp, 0);
}

interface FakeBitmap {
  tag: string;
  width: number;
  height: number;
  close: ReturnType<typeof vi.fn>;
}

/** What `createImageBitmap` resolves to: only size and close() are used by the component. */
function makeBitmap(tag: string, width = 640, height = 360): FakeBitmap {
  return { tag, width, height, close: vi.fn() };
}

/**
 * A canvas 2D context: the component copies the line of the clock into one, reads the pixels of
 * that copy back, and measures the clock glyphs on it.
 */
class FakeCanvas2D {
  font = "";
  /** Frame coordinate of the pixel at (0, 0) of this canvas */
  originX = 0;
  originY = 0;

  /** The canvas holds the sub-rectangle of the frame that was copied into it */
  drawImage(_bitmap: unknown, sourceX = 0, sourceY = 0, sourceWidth = 0, sourceHeight = 0): void {
    this.originX = sourceX;
    this.originY = sourceY;
    copies.push({ x: sourceX, y: sourceY, width: sourceWidth, height: sourceHeight });
  }

  /** Monospace metrics: every glyph advances 0.6 of the font size */
  measureText(text: string): TextMetrics {
    const fontSize = Number.parseFloat(this.font) || 16;
    return { width: text.length * fontSize * 0.6 } as TextMetrics;
  }

  /** Read back a window of the frame, filled from the test's synthetic pixel source */
  getImageData(x: number, y: number, width: number, height: number): ImageData {
    imageReads++;
    const data = new Uint8ClampedArray(width * height * 4);
    for (let row = 0; row < height; row++) {
      for (let column = 0; column < width; column++) {
        const offset = (row * width + column) * 4;
        const value = framePixel(this.originX + x + column, this.originY + y + row);
        data[offset] = value;
        data[offset + 1] = value;
        data[offset + 2] = value;
        data[offset + 3] = 255;
      }
    }
    return { data, width, height } as ImageData;
  }
}

/** Grey level (0..255) of a frame pixel; black by default, so the clock renders white */
let framePixel: (x: number, y: number) => number = () => 0;

/** Frame pixels read back for the ink of the clock so far */
let imageReads = 0;

/** Rectangles of the frame copied into a 2D canvas so far, in frame pixels */
let copies: { x: number; y: number; width: number; height: number }[] = [];

/** Size of the card the preview is laid out in; jsdom lays nothing out, so the tests set it */
let box = { width: 640, height: 360 };

/** ResizeObserver of jsdom's dreams: reports the box as soon as it is asked for a card */
class FakeResizeObserver implements ResizeObserver {
  constructor(private readonly callback: ResizeObserverCallback) {}

  observe(): void {
    this.callback([{ contentRect: box } as unknown as ResizeObserverEntry], this);
  }

  unobserve(): void {}

  disconnect(): void {}
}

/** The 2D context of a canvas; the component and the tests share one instance per canvas */
const contexts = new WeakMap<HTMLCanvasElement, FakeCanvas2D>();

/** Pending decodes in call order; the tests resolve/reject them in any order they want. */
let decodes: { size: number; resolve: (bitmap: FakeBitmap) => void; reject: (error: unknown) => void }[] = [];
/** Bitmaps handed to the canvas in order; `null` is the clear call. */
let transfers: (FakeBitmap | null)[] = [];
let decoder: ReturnType<typeof vi.fn>;
/** Mounted component handles, unmounted after every test (a leak keeps effects alive). */
let mounted: unknown[] = [];

/** Mounts the component over a `$state` props object, which the test then mutates. */
function mountPreview() {
  const props = $state({
    config_name: "test",
    data: null as ArrayBuffer | null,
    previewMode: "normal" as PreviewMode,
    workerState: "running" as WORKER_STATE,
    onPreviewStart: () => {},
    onPreviewStop: () => {},
    onModeChange: (_mode: PreviewMode) => {},
  });
  const target = document.createElement("div");
  document.body.appendChild(target);
  mounted.push(mount(PreviewDisplay, { target, props }));
  const root = target.firstElementChild as HTMLElement;
  return { props, root, canvas: root.querySelector("canvas") as HTMLCanvasElement };
}

/** The canvas is shown only while it holds a frame and preview is enabled. */
function isCanvasVisible(canvas: HTMLCanvasElement): boolean {
  return canvas.classList.contains("block");
}

/** Every placeholder (error / stopped / disabled / not running / waiting) is an italic line. */
function hasPlaceholder(root: HTMLElement): boolean {
  return root.querySelector("div.italic") !== null;
}

/** The clock over the frame: the only SVG laid out in the frame's own pixel grid */
function clockSvg(root: HTMLElement): SVGSVGElement | null {
  return root.querySelector("svg.pointer-events-none");
}

/** Glyphs of the clock currently rendered, in document order, with the fill each one got */
function clockGlyphs(root: HTMLElement): { text: string; fill: string }[] {
  return [...root.querySelectorAll("svg.pointer-events-none text")].map((glyph) => ({
    text: glyph.textContent ?? "",
    fill: glyph.getAttribute("fill") ?? "",
  }));
}

/** The decode the component asked for last: a frame, or the read back of a stale frame */
function lastDecode() {
  const decode = decodes.at(-1);
  if (!decode) throw new Error("no frame decode in flight");
  return decode;
}

/** A frame from a few seconds ago: fresh, so the clock never reads its pixels */
function freshFrame(offset: number): ArrayBuffer {
  return previewFrame(Date.now() - 5_000 + offset);
}

beforeEach(() => {
  decodes = [];
  transfers = [];
  framePixel = () => 0;
  imageReads = 0;
  copies = [];
  box = { width: 640, height: 360 };
  decoder = vi.fn(
    (blob: Blob) =>
      new Promise<FakeBitmap>((resolve, reject) => {
        decodes.push({ size: blob.size, resolve, reject });
      }),
  );
  vi.stubGlobal("createImageBitmap", decoder);
  vi.stubGlobal("ResizeObserver", FakeResizeObserver);
  const context = {
    transferFromImageBitmap: (bitmap: FakeBitmap | null) => {
      transfers.push(bitmap);
      // The real transfer takes ownership of the bitmap and empties it
      if (bitmap) {
        bitmap.width = 0;
        bitmap.height = 0;
      }
    },
  };
  vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockImplementation(function (
    this: HTMLCanvasElement,
    contextId: string,
  ) {
    if (contextId === "bitmaprenderer") return context;
    if (contextId !== "2d") return null;
    let ctx = contexts.get(this);
    if (!ctx) contexts.set(this, (ctx = new FakeCanvas2D()));
    return ctx;
  } as unknown as typeof HTMLCanvasElement.prototype.getContext);
});

afterEach(() => {
  for (const component of mounted) {
    unmount(component as never);
  }
  mounted = [];
  document.body.innerHTML = "";
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("TestPreviewDisplayFrameOrder", () => {
  it("draws a frame and shows the canvas", async () => {
    const { props, root, canvas } = mountPreview();
    props.data = freshFrame(1000);
    await flushEffects();

    // The payload reaches the decoder without the 16 byte header
    expect(decoder).toHaveBeenCalledTimes(1);
    expect(decodes).toHaveLength(1);
    expect(decodes[0].size).toBe(8);

    const first = makeBitmap("1000");
    decodes[0].resolve(first);
    await flushEffects();

    expect(transfers).toEqual([first]);
    // The backing store follows the frame size
    expect(canvas.width).toBe(640);
    expect(canvas.height).toBe(360);
    expect(isCanvasVisible(canvas)).toBe(true);
    expect(hasPlaceholder(root)).toBe(false);
    expect(first.close).not.toHaveBeenCalled();
  });

  it("draws every frame whose decode finishes in order", async () => {
    const { props, root, canvas } = mountPreview();
    props.data = freshFrame(1000);
    await flushEffects();
    props.data = freshFrame(2000);
    await flushEffects();
    expect(decodes).toHaveLength(2);

    const first = makeBitmap("1000");
    decodes[0].resolve(first);
    await flushEffects();
    const second = makeBitmap("2000");
    decodes[1].resolve(second);
    await flushEffects();

    expect(transfers).toEqual([first, second]);
    expect(isCanvasVisible(canvas)).toBe(true);
    expect(hasPlaceholder(root)).toBe(false);
  });

  it("drops a decode that finishes after a newer frame was drawn", async () => {
    const { props, canvas } = mountPreview();
    // Frame 2000 arrives, then 3000: both decodes are in flight
    props.data = freshFrame(2000);
    await flushEffects();
    props.data = freshFrame(3000);
    await flushEffects();
    expect(decodes).toHaveLength(2);

    // The newer frame finishes first and is drawn
    const newer = makeBitmap("3000");
    decodes[1].resolve(newer);
    await flushEffects();
    expect(transfers).toEqual([newer]);
    expect(isCanvasVisible(canvas)).toBe(true);

    // The older frame finishes afterwards: older than the frame on screen, so it is
    // dropped instead of drawn over it
    const older = makeBitmap("2000");
    decodes[0].resolve(older);
    await flushEffects();
    expect(transfers).toEqual([newer]);
    expect(older.close).toHaveBeenCalledTimes(1);
    expect(isCanvasVisible(canvas)).toBe(true);
  });

  it("drops a frame that arrives after an older one is on screen", async () => {
    const { props, canvas } = mountPreview();
    props.data = freshFrame(2000);
    await flushEffects();
    const drawn = makeBitmap("2000");
    decodes[0].resolve(drawn);
    await flushEffects();
    expect(isCanvasVisible(canvas)).toBe(true);

    // A frame with an older timestamp (a re-sent cached frame) is not drawn
    props.data = freshFrame(1000);
    await flushEffects();
    const cached = makeBitmap("1000");
    decodes[1].resolve(cached);
    await flushEffects();

    expect(transfers).toEqual([drawn]);
    expect(cached.close).toHaveBeenCalledTimes(1);
    expect(isCanvasVisible(canvas)).toBe(true);
  });

  it("ignores a superseded frame that fails after the newer one was drawn", async () => {
    const { props, root, canvas } = mountPreview();
    props.data = freshFrame(2000);
    await flushEffects();
    props.data = freshFrame(3000);
    await flushEffects();

    const newer = makeBitmap("3000");
    decodes[1].resolve(newer);
    await flushEffects();

    decodes[0].reject(new Error("undecodable"));
    await flushEffects();

    expect(transfers).toEqual([newer]);
    expect(isCanvasVisible(canvas)).toBe(true);
    expect(hasPlaceholder(root)).toBe(false);
  });

  it("shows the newer frame when a superseded frame fails first", async () => {
    const { props, root, canvas } = mountPreview();
    props.data = freshFrame(1000);
    await flushEffects();
    props.data = freshFrame(2000);
    await flushEffects();

    // The older frame fails while nothing is on screen yet: its failure is reported (the
    // canvas is empty, so clearing it is invisible), and the newer frame takes over right
    // after — the card must end up showing it, not the error placeholder
    decodes[0].reject(new Error("undecodable"));
    await flushEffects();
    const newer = makeBitmap("2000");
    decodes[1].resolve(newer);
    await flushEffects();

    expect(transfers).toEqual([null, newer]);
    expect(isCanvasVisible(canvas)).toBe(true);
    expect(hasPlaceholder(root)).toBe(false);
  });

  it("reports an error when the newest frame cannot be decoded", async () => {
    const { props, root, canvas } = mountPreview();
    props.data = freshFrame(1000);
    await flushEffects();

    decodes[0].reject(new Error("undecodable"));
    await flushEffects();

    expect(transfers).toEqual([null]);
    expect(isCanvasVisible(canvas)).toBe(false);
    expect(hasPlaceholder(root)).toBe(true);
  });

  it("clears the canvas on the stop signal", async () => {
    const { props, root, canvas } = mountPreview();
    props.data = freshFrame(1000);
    await flushEffects();
    const drawn = makeBitmap("1000");
    decodes[0].resolve(drawn);
    await flushEffects();
    expect(isCanvasVisible(canvas)).toBe(true);

    props.data = stopFrame(1500);
    await flushEffects();

    // A stop signal carries no image, so nothing is decoded
    expect(decoder).toHaveBeenCalledTimes(1);
    expect(transfers).toEqual([drawn, null]);
    expect(isCanvasVisible(canvas)).toBe(false);
    expect(hasPlaceholder(root)).toBe(true);
  });

  it("accepts a frame that arrives after the canvas was cleared", async () => {
    const { props, canvas } = mountPreview();
    props.data = freshFrame(1000);
    await flushEffects();
    decodes[0].reject(new Error("undecodable"));
    await flushEffects();
    expect(isCanvasVisible(canvas)).toBe(false);

    // Nothing is on screen any more, so an older-than-the-failed-frame image is still drawn
    props.data = freshFrame(900);
    await flushEffects();
    const recovered = makeBitmap("900");
    decodes[1].resolve(recovered);
    await flushEffects();

    expect(transfers).toEqual([null, recovered]);
    expect(isCanvasVisible(canvas)).toBe(true);
  });

  it("burns the age of the frame into the clock when the image goes stale", async () => {
    const { props, root } = mountPreview();
    // Older than 10 seconds, so the clock renders the age of the image
    props.data = previewFrame(Date.now() - 30_000);
    await flushEffects();
    lastDecode().resolve(makeBitmap("stale"));
    await flushEffects();
    // The pixels of a stale frame are decoded a second time for the ink of the clock
    lastDecode().resolve(makeBitmap("pixels"));
    await flushEffects();

    // One glyph per character of hh:mm:ss.xxx, white on the black test frame
    const glyphs = clockGlyphs(root);
    expect(glyphs.map((glyph) => glyph.text).join("")).toMatch(/^\d{2}:\d{2}:\d{2}\.\d{3}$/);
    expect(glyphs.every((glyph) => glyph.fill === "#ffffff")).toBe(true);

    // The stop signal empties the canvas: there is no image left to age
    props.data = stopFrame(Date.now());
    await flushEffects();
    expect(clockGlyphs(root)).toEqual([]);
  });

  it("keeps a fresh frame unlabelled and never reads its pixels", async () => {
    const { props, root } = mountPreview();
    props.data = previewFrame(Date.now());
    await flushEffects();
    lastDecode().resolve(makeBitmap("fresh"));
    await flushEffects();

    expect(clockGlyphs(root)).toEqual([]);
    // Only the frame itself was decoded and nothing was copied aside
    expect(decoder).toHaveBeenCalledTimes(1);
    expect(copies).toEqual([]);
  });

  it("reads the pixels of the frame on screen once it goes stale", async () => {
    vi.useFakeTimers();
    try {
      const { props, root } = mountPreview();
      props.data = previewFrame(Date.now());
      await flushEffects();
      lastDecode().resolve(makeBitmap("fresh"));
      await flushEffects();
      expect(clockGlyphs(root)).toEqual([]);
      expect(decoder).toHaveBeenCalledTimes(1);

      // Past the 10s threshold the frame on screen is stale, so its pixels are read back
      vi.advanceTimersByTime(11_000);
      await flushEffects();
      expect(decoder).toHaveBeenCalledTimes(2);
      lastDecode().resolve(makeBitmap("pixels"));
      await flushEffects();

      const glyphs = clockGlyphs(root);
      expect(glyphs.map((glyph) => glyph.text).join("")).toMatch(/^\d{2}:\d{2}:\d{2}\.\d{3}$/);
    } finally {
      vi.useRealTimers();
    }
  });

  it("clears the clock once a new frame replaces the stale image", async () => {
    const { props, root } = mountPreview();
    props.data = previewFrame(Date.now() - 30_000);
    await flushEffects();
    lastDecode().resolve(makeBitmap("stale"));
    await flushEffects();
    lastDecode().resolve(makeBitmap("pixels"));
    await flushEffects();
    expect(clockGlyphs(root).length).toBeGreaterThan(0);

    // The image is replaced by a fresh frame: it is no longer outdated, so the clock goes away
    props.data = previewFrame(Date.now());
    await flushEffects();
    lastDecode().resolve(makeBitmap("fresh"));
    await flushEffects();

    expect(clockGlyphs(root)).toEqual([]);
    // The fresh frame was decoded once and its pixels were not read back
    expect(decoder).toHaveBeenCalledTimes(3);
  });

  it("picks the ink of every glyph from the pixels of its own cell", async () => {
    // Bands of 20 bright and 20 dark pixels: neighbouring glyph cells land on both
    framePixel = (x) => (x % 40 < 20 ? 255 : 0);
    const { props, root } = mountPreview();
    props.data = previewFrame(Date.now() - 30_000);
    await flushEffects();
    lastDecode().resolve(makeBitmap("stale"));
    await flushEffects();
    lastDecode().resolve(makeBitmap("pixels"));
    await flushEffects();

    const glyphs = clockGlyphs(root);
    expect(glyphs.map((glyph) => glyph.text).join("")).toMatch(/^\d{2}:\d{2}:\d{2}\.\d{3}$/);
    // Glyphs over a bright cell turned black, the ones over a dark cell stayed white: the
    // ink is decided per glyph, not once for the whole timestamp
    expect(glyphs.some((glyph) => glyph.fill === "#000000")).toBe(true);
    expect(glyphs.some((glyph) => glyph.fill === "#ffffff")).toBe(true);
  });

  it("lays the clock out in the frame's own pixel grid", async () => {
    const { props, root } = mountPreview();
    props.data = previewFrame(Date.now() - 30_000);
    await flushEffects();
    lastDecode().resolve(makeBitmap("stale"));
    await flushEffects();
    lastDecode().resolve(makeBitmap("pixels"));
    await flushEffects();

    // The viewBox is the frame raster, so the glyph cells are the measured frame pixels
    const svg = clockSvg(root)!;
    expect(svg.getAttribute("viewBox")).toBe("0 0 640 360");
    expect(svg.getAttribute("preserveAspectRatio")).toBe("xMidYMid meet");
    const glyphs = [...svg.querySelectorAll("text")];
    expect(glyphs).toHaveLength(12);
    // A 15px font on a card as tall as the frame: hh:mm:ss.xxx on 9px advances, 6px padding
    expect(glyphs.map((glyph) => glyph.getAttribute("x"))).toEqual(
      Array.from({ length: 12 }, (_, index) => String(640 - 6 - 108 + index * 9)),
    );
    expect(glyphs.every((glyph) => glyph.getAttribute("y") === "354")).toBe(true);
    expect(glyphs.every((glyph) => glyph.getAttribute("font-size") === "15")).toBe(true);
    expect(glyphs.every((glyph) => glyph.getAttribute("stroke-width") === "2")).toBe(true);
    expect(glyphs.every((glyph) => glyph.getAttribute("stroke-linejoin") === "round")).toBe(true);
  });

  it("copies only the line of the clock aside", async () => {
    const { props, root } = mountPreview();
    props.data = previewFrame(Date.now() - 30_000);
    await flushEffects();
    lastDecode().resolve(makeBitmap("stale"));
    await flushEffects();
    // The frame on screen was never copied for the clock
    expect(copies).toEqual([]);
    lastDecode().resolve(makeBitmap("pixels"));
    await flushEffects();

    // 12 glyphs of 9px on a 15px font: the strip the clock reads, not the whole 640x360 frame
    expect(copies).toEqual([{ x: 526, y: 339, width: 108, height: 19 }]);
    expect(clockGlyphs(root).length).toBeGreaterThan(0);
  });

  it("sizes the clock by the card, not by the resolution of the frame", async () => {
    const { props, root } = mountPreview();
    props.data = previewFrame(Date.now() - 30_000);
    await flushEffects();
    lastDecode().resolve(makeBitmap("stale", 1280, 720));
    await flushEffects();
    lastDecode().resolve(makeBitmap("pixels", 1280, 720));
    await flushEffects();

    // The frame is shown at 640x360 in the card, so the clock is the same 15px on screen: it is
    // laid out in the 1280x720 pixels of the frame, twice as large there
    expect(copies).toEqual([{ x: 1052, y: 678, width: 216, height: 38 }]);
    const svg = clockSvg(root)!;
    expect(svg.getAttribute("viewBox")).toBe("0 0 1280 720");
    expect(svg.querySelector("text")?.getAttribute("font-size")).toBe("30");
  });

  it("sizes the clock by the size the frame is shown at", async () => {
    // A small card: 320x180 CSS pixels for the same 640x360 frame
    box = { width: 320, height: 180 };
    const { props, root } = mountPreview();
    props.data = previewFrame(Date.now() - 30_000);
    await flushEffects();
    lastDecode().resolve(makeBitmap("stale"));
    await flushEffects();
    lastDecode().resolve(makeBitmap("pixels"));
    await flushEffects();

    // 4.2% of the 180px the frame is shown at is 8px, the 12px floor takes over: 24px in the
    // pixels of the frame, which is 12 CSS pixels on screen
    const svg = clockSvg(root)!;
    const fontSize = Number(svg.querySelector("text")?.getAttribute("font-size"));
    expect(fontSize).toBeCloseTo(24, 10);
    expect((fontSize * 180) / 360).toBeCloseTo(12, 10);
    expect(copies).toEqual([{ x: 457, y: 326, width: 173, height: 30 }]);
  });

  it("anchors the clock to the corner of a portrait frame", async () => {
    // A portrait card showing a portrait frame one to one
    box = { width: 360, height: 640 };
    const { props, root } = mountPreview();
    props.data = previewFrame(Date.now() - 30_000);
    await flushEffects();
    lastDecode().resolve(makeBitmap("stale", 360, 640));
    await flushEffects();
    lastDecode().resolve(makeBitmap("pixels", 360, 640));
    await flushEffects();

    // The strip sits in the bottom right corner of the portrait frame
    expect(copies).toEqual([{ x: 246, y: 619, width: 108, height: 19 }]);
    const svg = clockSvg(root)!;
    expect(svg.getAttribute("viewBox")).toBe("0 0 360 640");
    expect(svg.querySelector("text")?.getAttribute("font-size")).toBe("15");
  });

  it("hides the clock with the frame when there is no frame to label", async () => {
    const { props, root } = mountPreview();
    props.data = previewFrame(Date.now() - 30_000);
    await flushEffects();
    lastDecode().resolve(makeBitmap("stale"));
    await flushEffects();
    lastDecode().resolve(makeBitmap("pixels"));
    await flushEffects();
    expect(clockSvg(root)).not.toBeNull();

    // The error placeholder replaces the frame, so the clock has nothing to sit on
    props.data = previewFrame(Date.now());
    await flushEffects();
    lastDecode().reject(new Error("undecodable"));
    await flushEffects();
    expect(clockSvg(root)).toBeNull();
    expect(clockGlyphs(root)).toEqual([]);
  });

  it("ignores a frame whose timestamp is already on screen", async () => {
    const { props, root } = mountPreview();
    const stale = Date.now() - 30_000;
    props.data = previewFrame(stale);
    await flushEffects();
    lastDecode().resolve(makeBitmap("stale"));
    await flushEffects();
    lastDecode().resolve(makeBitmap("pixels"));
    await flushEffects();
    const painted = clockGlyphs(root);
    expect(painted.length).toBeGreaterThan(0);
    const reads = imageReads;
    expect(reads).toBeGreaterThan(0);

    // The backend re-sends the cached frame it already showed (worker idle, resubscribe)
    props.data = previewFrame(stale);
    await flushEffects();
    const resent = makeBitmap("resent");
    lastDecode().resolve(resent);
    await flushEffects();

    // The same image is still on screen: the bitmap is dropped before it reaches the canvas,
    // so its pixels are neither copied nor measured again and the clock stays as painted
    expect(transfers).toHaveLength(1);
    expect(resent.close).toHaveBeenCalledTimes(1);
    expect(imageReads).toBe(reads);
    expect(clockGlyphs(root)).toEqual(painted);
  });

  it("measures the ink once while the same image stays on screen", async () => {
    vi.useFakeTimers();
    try {
      const { props, root } = mountPreview();
      props.data = previewFrame(Date.now() - 30_000);
      await flushEffects();
      lastDecode().resolve(makeBitmap("stale"));
      await flushEffects();
      lastDecode().resolve(makeBitmap("pixels"));
      await flushEffects();
      const painted = clockGlyphs(root);
      expect(painted.length).toBeGreaterThan(0);
      const reads = imageReads;
      expect(reads).toBeGreaterThan(0);

      // Two seconds pass on the wall clock: the image keeps aging, but it is the same image
      const ticked = globalClock.now;
      vi.advanceTimersByTime(2000);
      await flushEffects();
      expect(globalClock.now).toBeGreaterThan(ticked);
      expect(imageReads).toBe(reads);
      expect(clockGlyphs(root)).toEqual(painted);

      // A new image arrives: its pixels are read back on their own and its text replaces the
      // old one
      props.data = previewFrame(Date.now() - 20_000);
      await flushEffects();
      lastDecode().resolve(makeBitmap("newer"));
      await flushEffects();
      lastDecode().resolve(makeBitmap("pixels"));
      await flushEffects();
      expect(imageReads).toBe(reads + 1);
      expect(
        clockGlyphs(root)
          .map((glyph) => glyph.text)
          .join(""),
      ).not.toBe(painted.map((glyph) => glyph.text).join(""));
    } finally {
      vi.useRealTimers();
    }
  });
});
