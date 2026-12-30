<script lang="ts">
  import Check from "@lucide/svelte/icons/check";
  import CircleDotDashed from "@lucide/svelte/icons/circle-dot-dashed";
  import Clock from "@lucide/svelte/icons/clock";
  import EyeOff from "@lucide/svelte/icons/eye-off";
  import PlayOff from "@lucide/svelte/icons/play-off";
  import TriangleAlert from "@lucide/svelte/icons/triangle-alert";
  import Zap from "@lucide/svelte/icons/zap";
  import type { WORKER_STATE } from "$lib/components/aside/types";
  import Button from "$lib/components/ui/button/button.svelte";
  import * as Popover from "$lib/components/ui/popover";
  import { t } from "$lib/i18n";
  import { fullTime, globalClock, shortTime } from "$lib/use/clock.svelte";
  import { cn } from "$lib/utils";
  import {
    type ClockLayout,
    type ClockMetrics,
    type PixelRect,
    clockLineRect,
    frameClockMetrics,
    layoutClock,
  } from "./timestampClock";
  import type { PreviewMode, PreviewState } from "./types";

  type Props = {
    class?: string;
    config_name: string;
    /** Raw ArrayBuffer from the Preview topic (16-byte header + optional JPG bytes) */
    data: ArrayBuffer | null;
    previewMode: PreviewMode;
    workerState: WORKER_STATE;
    /** Stretch the frame over the whole box instead of letterboxing it (object-fill) */
    stretch?: boolean;
    onPreviewStart: () => void;
    onPreviewStop: () => void;
    onModeChange: (mode: PreviewMode) => void;
  };
  let {
    class: className,
    config_name: _config_name,
    data,
    previewMode,
    workerState,
    stretch = false,
    onModeChange,
  }: Props = $props();

  // Derive whether preview is active (not disabled)
  const isPreviewActive = $derived(previewMode !== "disable");

  // Internal decoded state from data protocol
  let displayState = $state<PreviewState>("preview");
  // Timestamp (ms, from the frame header) of the frame currently on screen; null = nothing
  // drawn. The header timestamp is the frame identity — there is no sequence number on the
  // wire — so this single value answers all three questions about the frame on screen: how
  // old it is (the timestamp overlay), whether there is one at all (`showImage`), and
  // whether an arriving frame is no newer than it (and must be dropped).
  let frameTime = $state<number | null>(null);

  // Frame canvas: the backing store is the frame's own size and the parent box scales it
  // through CSS (h-full/w-full + object-fit: contain), so neither window resize nor
  // devicePixelRatio changes need any JS — the compositor stretches the canvas raster,
  // exactly like it did for the <img> resource before.
  let canvasEl = $state<HTMLCanvasElement | null>(null);

  // Size of the frame on screen, in its own pixels: the clock is laid out in this grid and the
  // frame raster holds the pixels under it, so a glyph cell is the very cell it was measured on.
  let frameSize = $state<{ width: number; height: number } | null>(null);

  // The display canvas renders through a bitmap renderer, which cannot be read back, so the
  // bytes of the frame on screen are kept: they are decoded a second time for the clock only
  // once that frame goes stale, so a live preview copies nothing.
  let frameRaw: ArrayBuffer | null = null;

  // Pixels of the clock line of the stale frame: the display canvas renders through a bitmap
  // renderer, which cannot be read back, so the line the clock lands on is copied aside once
  // that frame goes stale. Only that line is kept, one text line high.
  let copyEl: HTMLCanvasElement | null = null;
  let copyCtx: CanvasRenderingContext2D | null = null;
  /** Where the pixels of the copy sit in the frame, in frame pixels */
  let copyRect: PixelRect | null = null;
  /** Timestamp of the frame the copy belongs to, null while it holds none */
  let copyTime = $state<number | null>(null);

  // Scratch context for the advances of the clock glyphs: text metrics need no pixels
  let measureCtx: CanvasRenderingContext2D | null = null;

  /** Keep the pixels of `bitmap` under `rect` for the clock */
  const copyFrame = (bitmap: ImageBitmap, rect: PixelRect) => {
    if (!copyEl) {
      copyEl = document.createElement("canvas");
      // willReadFrequently: the copy exists to be read back with getImageData
      copyCtx = copyEl.getContext("2d", { willReadFrequently: true });
    }
    if (!copyCtx) return;
    if (copyEl.width !== rect.width || copyEl.height !== rect.height) {
      copyEl.width = rect.width;
      copyEl.height = rect.height;
    }
    copyCtx.drawImage(bitmap, rect.x, rect.y, rect.width, rect.height, 0, 0, rect.width, rect.height);
    copyRect = rect;
  };
  const HEADER_DECODER = new TextDecoder();

  /** True when the frame on screen is the same as or newer than the arriving one */
  const isSuperseded = (timestamp: number) => frameTime !== null && timestamp <= frameTime;
  const clearFrame = (canvas: HTMLCanvasElement | null) => {
    // A null bitmap is the documented way to empty a bitmap renderer canvas; it keeps the
    // backing store size (resetting width/height would empty it too, but resize the store).
    canvas?.getContext("bitmaprenderer")?.transferFromImageBitmap(null);
    // Nothing is on screen any more: the next decoded frame is accepted whatever its age
    frameTime = null;
    frameSize = null;
    frameRaw = null;
    copyRect = null;
    copyTime = null;
  };

  // Decode raw data (16-byte header + optional JPG bytes), extract state/timestamp and draw
  // the frame into the canvas
  $effect(() => {
    const raw = data;
    const canvas = canvasEl;
    if (!raw || !(raw instanceof ArrayBuffer) || raw.byteLength < 16) {
      // No valid data — keep current display state (do not reset)
      return;
    }

    // The data format: 8 bytes header (ASCII) + BigEndian Milliseconds (8 bytes) + optional JPG Bytes
    // Header: b'Preview_' (preview signal) or b'PreviewS' (stop signal)
    const header = HEADER_DECODER.decode(new Uint8Array(raw, 0, 8));
    const timestamp = Number(new DataView(raw).getBigUint64(8));

    if (header === "PreviewS") {
      // Stop signal received: empty the canvas
      displayState = "stopped";
      clearFrame(canvas);
      return;
    }
    if (header !== "Preview_") {
      // Unknown header
      displayState = "error";
      clearFrame(canvas);
      return;
    }

    if (!canvas) {
      // Canvas not mounted yet: this effect re-runs once bind:this assigns it
      return;
    }

    // A Uint8Array view avoids copying the payload (the Blob copies the bytes once anyway).
    // The decode itself runs off the main thread (~1ms for a 640x360 JPEG).
    createImageBitmap(new Blob([new Uint8Array(raw, 16)], { type: "image/jpeg" }))
      .then((bitmap) => {
        if (!canvas.isConnected || isSuperseded(timestamp)) {
          // The component is gone, this decode finished behind a newer frame, or the backend
          // re-sent the frame already on screen: drop the bitmap. Nothing on screen changes,
          // so the clock keeps the ink it measured for that frame.
          bitmap.close();
          return;
        }
        const ctx = canvas.getContext("bitmaprenderer");
        if (!ctx) {
          bitmap.close();
          return;
        }
        if (canvas.width !== bitmap.width || canvas.height !== bitmap.height) {
          // The transferred bitmap becomes the canvas raster by itself, but it does NOT
          // update the width/height attributes — keep them truthful for debugging.
          canvas.width = bitmap.width;
          canvas.height = bitmap.height;
        }
        // The transfer empties the bitmap, so its size is read before
        frameSize = { width: bitmap.width, height: bitmap.height };
        ctx.transferFromImageBitmap(bitmap);
        // The frame is on screen now: keep its bytes and timestamp, and show the canvas
        frameRaw = raw;
        frameTime = timestamp;
        displayState = "preview";
      })
      .catch(() => {
        if (!canvas.isConnected || isSuperseded(timestamp)) {
          // Nothing to report: the frame on screen is at least as new as the one that failed
          return;
        }
        // Undecodable frame: report it instead of keeping a stale one
        displayState = "error";
        clearFrame(canvas);
      });
  });

  // Show the canvas only while it holds a frame and preview is enabled; otherwise the
  // placeholder below takes over (the canvas keeps its last frame in memory meanwhile)
  const showImage = $derived(displayState === "preview" && frameTime !== null && isPreviewActive);

  // Popover open state
  let popoverOpen = $state(false);

  // Preview mode display labels
  let modeOptions: { value: PreviewMode; label: string }[] = $derived([
    { value: "realtime", label: t.Overview.PreviewRealtime() },
    { value: "normal", label: t.Overview.PreviewNormal() },
    { value: "disable", label: t.Overview.PreviewDisable() },
  ]);

  // Timestamp formatting logic
  globalClock.use();
  const diff = $derived(frameTime ? globalClock.now - frameTime : 0);
  // Show timestamp only if the image is older than 10 seconds.
  // Display format: hh:mm:ss.xxx
  const showTime = $derived(diff > 10000); // 10s
  // If the image is older than 12 hours, show the full date.
  // Display format: yy-mm-dd hh:mm:ss.xxx
  const isTooOld = $derived(diff > 12 * 60 * 60 * 1000); // 12h
  const timeStr = $derived(frameTime ? (isTooOld ? fullTime(frameTime) : shortTime(frameTime)) : "");

  /** Monospace font of the burned-in clock; glyph widths are measured, so any fallback works */
  const CLOCK_FONT = "ui-monospace, SFMono-Regular, Menlo, Consolas, monospace";

  /** Glyph ink colors: the body of the glyph and the halo that lifts it off the pixels */
  const CLOCK_COLORS = {
    light: { body: "#ffffff", halo: "rgba(0, 0, 0, 0.75)" },
    dark: { body: "#000000", halo: "rgba(255, 255, 255, 0.75)" },
  } as const;

  /** The capture time of the frame on screen while it is stale, empty while it is fresh */
  const clockText = $derived(showTime && isPreviewActive ? timeStr : "");

  /** Size the card is laid out in, in CSS pixels */
  let rootEl = $state<HTMLDivElement | null>(null);
  let boxSize = $state({ width: 0, height: 0 });

  // The clock is read by a person looking at the card, so its size follows the size the frame
  // is shown at rather than the resolution the frame happens to hold
  $effect(() => {
    const el = rootEl;
    if (!el || typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(([entry]) => {
      boxSize = { width: entry.contentRect.width, height: entry.contentRect.height };
    });
    observer.observe(el);
    return () => observer.disconnect();
  });

  /** Size of the frame on screen, in CSS pixels: the box minus the letterboxing */
  const displaySize = $derived.by(() => {
    const size = frameSize;
    const box = boxSize;
    if (!size || !box.width || !box.height) return null;
    // object-fill stretches the frame over the whole box, object-contain letterboxes it
    if (stretch) return { width: box.width, height: box.height };
    const scale = Math.min(box.width / size.width, box.height / size.height);
    return { width: size.width * scale, height: size.height * scale };
  });

  /** Advances of the clock glyphs, measured on the font the clock is rendered with */
  const measureAdvances = (text: string, fontSize: number): number[] => {
    const chars = [...text];
    if (!measureCtx) {
      const scratch = document.createElement("canvas");
      // Font metrics do not depend on the canvas: keep the scratch one as small as it goes
      scratch.width = 1;
      scratch.height = 1;
      measureCtx = scratch.getContext("2d");
    }
    const ctx = measureCtx;
    if (!ctx) return chars.map(() => 0);
    ctx.font = `${fontSize}px ${CLOCK_FONT}`;
    return chars.map((char) => ctx.measureText(char).width);
  };

  /** The clock of the frame on screen, in the pixels of that frame */
  type ClockShape = {
    text: string;
    metrics: ClockMetrics;
    advances: number[];
    rect: PixelRect | null;
  };

  /**
   * The clock of the frame on screen, or null while there is nothing to burn in.
   *
   * The clock is sized for the reader: its size follows the size the frame is shown at, not the
   * resolution the frame holds, and it shrinks when its text would not fit the frame.
   */
  const shape = $derived.by<ClockShape | null>(() => {
    const text = clockText;
    const size = frameSize;
    const display = displaySize;
    if (!text || !size || !display) return null;
    let metrics = frameClockMetrics(size.height, display.width, display.height);
    let advances = measureAdvances(text, metrics.fontSize);
    const available = size.width - 2 * metrics.padding;
    const textWidth = advances.reduce((total, advance) => total + advance, 0);
    if (available > 0 && textWidth > available) {
      metrics = { ...metrics, fontSize: (metrics.fontSize * available) / textWidth };
      advances = measureAdvances(text, metrics.fontSize);
    }
    return { text, metrics, advances, rect: clockLineRect(size.width, size.height, advances, metrics) };
  });

  /** True when two rects of the frame cover the same pixels */
  const sameRect = (a: PixelRect | null, b: PixelRect | null) =>
    a === b || (a !== null && b !== null && a.x === b.x && a.y === b.y && a.width === b.width && a.height === b.height);

  /**
   * Copy the pixels of the clock line aside once the frame on screen went stale.
   *
   * A fresh frame is never read back, so a live preview copies nothing, and only the line the
   * clock lands on is kept: a strip one text line high instead of the whole frame. The clock
   * waits for the copy.
   */
  $effect(() => {
    const current = shape;
    const timestamp = frameTime;
    const raw = frameRaw;
    const rect = current?.rect ?? null;
    if (!rect || timestamp === null || raw === null) return;
    // The copy of the same frame under the same clock layout is still good
    if (copyTime === timestamp && sameRect(copyRect, rect)) return;
    let cancelled = false;
    createImageBitmap(new Blob([new Uint8Array(raw, 16)], { type: "image/jpeg" }))
      .then((bitmap) => {
        if (cancelled || frameTime !== timestamp) {
          // The image on screen changed while its pixels were being copied
          bitmap.close();
          return;
        }
        copyFrame(bitmap, rect);
        bitmap.close();
        copyTime = timestamp;
      })
      .catch(() => {});
    return () => {
      cancelled = true;
    };
  });

  /**
   * The clock of the frame on screen, laid out and given the ink of its glyphs.
   *
   * Every glyph takes the ink that contrasts with the pixels of its own cell, so one timestamp
   * can mix dark and light digits. Laying the clock out reads the pixels of the stale frame, so
   * it runs once per frame that goes stale: the ink of an image stays fixed for as long as that
   * image is on screen, and the next frame starts without a clock.
   */
  const clock = $derived.by<ClockLayout | null>(() => {
    const current = shape;
    const size = frameSize;
    // The copy of the clock line of the frame on screen. The reactive reads come first: the
    // derived has to depend on the copy even while there is none.
    const pixels = copyTime !== null && copyTime === frameTime ? copyCtx : null;
    const rect = copyRect;
    if (!current?.rect || !size || !pixels || !rect || !sameRect(current.rect, rect)) return null;
    return layoutClock(
      current.text,
      size.width,
      size.height,
      current.advances,
      current.metrics,
      ({ x, y, width, height }) => pixels.getImageData(x - rect.x, y - rect.y, width, height),
    );
  });
</script>

<div
  bind:this={rootEl}
  class={cn(
    "neushadow group relative flex flex-col items-center justify-center overflow-hidden rounded-lg bg-card",
    className,
  )}
>
  <!-- Frame canvas: backing store = the frame's own size, the card box scales it through
       CSS (object-contain, or object-fill when the box was widened to the whole column) -->
  <canvas
    bind:this={canvasEl}
    class={cn("h-full w-full rounded-md", stretch ? "object-fill" : "object-contain", showImage ? "block" : "hidden")}
  ></canvas>

  <!-- Burned-in clock: an SVG over the frame in the frame's own pixel grid (the viewBox is the
       frame raster), so the glyphs scale with the frame exactly as the pixels under them do -->
  {#if showImage && clock && frameSize}
    <svg
      class="pointer-events-none absolute inset-0 h-full w-full"
      viewBox="0 0 {frameSize.width} {frameSize.height}"
      preserveAspectRatio={stretch ? "none" : "xMidYMid meet"}
      aria-hidden="true"
    >
      {#each clock.glyphs as glyph, index (index)}
        <text
          x={glyph.x}
          y={clock.baseline}
          font-family={CLOCK_FONT}
          font-size={clock.fontSize}
          fill={CLOCK_COLORS[glyph.ink].body}
          stroke={CLOCK_COLORS[glyph.ink].halo}
          stroke-width={clock.haloWidth}
          stroke-linejoin="round"
          paint-order="stroke"
        >
          {glyph.char}
        </text>
      {/each}
    </svg>
  {/if}

  {#if !showImage}
    {#if displayState === "error"}
      <div class="flex h-full flex-col items-center justify-center gap-2 text-sm text-destructive italic">
        <TriangleAlert class="h-5 w-5" />
        {t.Overview.PreviewError()}
      </div>
    {:else if displayState === "stopped"}
      <div class="flex h-full flex-col items-center justify-center gap-2 text-sm text-muted-foreground italic">
        <CircleDotDashed class="h-5 w-5" />
        {t.Overview.PreviewStopped()}
      </div>
    {:else if !isPreviewActive}
      <div class="flex h-full flex-col items-center justify-center gap-2 text-sm text-muted-foreground italic">
        <EyeOff class="h-5 w-5" />
        {t.Overview.PreviewDisabled()}
      </div>
    {:else if workerState === "idle" || workerState === "restarting" || workerState === "updating" || workerState === "resuming"}
      <!-- stopped for a graceful backend restart / queued for resume: not running -->
      <div class="flex h-full flex-col items-center justify-center gap-2 text-sm text-muted-foreground italic">
        <PlayOff class="h-5 w-5" />
        {t.Overview.PreviewNotRunning()}
      </div>
    {:else}
      <div class="flex h-full flex-col items-center justify-center gap-2 text-sm text-muted-foreground italic">
        <Clock class="h-5 w-5" />
        {t.Overview.PreviewWaiting()}
      </div>
    {/if}
  {/if}

  <!-- Preview Mode Selector: Top Right as Popover (hidden by default, show on hover) -->
  <Popover.Root bind:open={popoverOpen}>
    <Popover.Trigger
      class={cn(
        "absolute top-3 right-3 z-20 flex h-8 w-8 items-center justify-center rounded-full border backdrop-blur-sm",
        "ring-offset-background focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 focus-visible:outline-none",
        "opacity-0 transition-opacity group-hover:opacity-100 group-focus:opacity-100",
        previewMode === "disable"
          ? "border-muted-foreground text-muted-foreground"
          : previewMode === "realtime"
            ? "border-yellow-500 text-yellow-500"
            : "border-blue-400 text-blue-400",
      )}
      aria-label="Preview Mode"
    >
      <Zap class={cn("h-4 w-4", previewMode === "realtime" && "fill-current")} />
    </Popover.Trigger>

    <Popover.Content class="w-48 p-1" align="end">
      {#each modeOptions as option}
        {const variant = $derived(previewMode === option.value ? "default" : "ghost")}
        <Button
          class="w-full justify-between font-normal"
          {variant}
          onclick={() => {
            onModeChange(option.value);
            popoverOpen = false;
          }}
        >
          {option.label}
          {#if previewMode === option.value}
            <Check class="h-4 w-4" />
          {/if}
        </Button>
      {/each}
    </Popover.Content>
  </Popover.Root>
</div>
