<script lang="ts">
  // !!![svelte-drop-dev-page]!!!
  import type { WORKER_STATE } from "$lib/components/aside/types";
  import { ScrollAreaOnBackground } from "$lib/components/ui/scroll-area";
  import { globalClock } from "$lib/use/clock.svelte";
  import PreviewDisplay from "$private/config/[config_name]/overview/PreviewDisplay.svelte";
  import samplePreviewPortrait from "./sample-preview-portrait.jpg?url";
  // The demo frames live next to this dev-only page: Vite serves them in dev, and the page is
  // dropped from the build by the svelte-drop-dev-page plugin, so they never ship
  import samplePreview from "./sample-preview.jpg?url";

  // Helper to wrap raw JPEG bytes into the Preview_ protocol format
  function wrapPreviewData(jpegBytes: ArrayBuffer, header: string, timestamp: number): ArrayBuffer {
    const encoder = new TextEncoder();
    const headerBytes = encoder.encode(header.padEnd(8, "\0").slice(0, 8));
    const tsBuf = new ArrayBuffer(8);
    new DataView(tsBuf).setBigUint64(0, BigInt(timestamp));

    const combined = new Uint8Array(headerBytes.length + tsBuf.byteLength + jpegBytes.byteLength);
    combined.set(headerBytes, 0);
    combined.set(new Uint8Array(tsBuf), headerBytes.length);
    combined.set(new Uint8Array(jpegBytes), headerBytes.length + tsBuf.byteLength);
    return combined.buffer;
  }

  /** Age of the demo's stale screenshot: past the 10s threshold that burns in the clock */
  const OUTDATED_AGE = 30_000;

  /** Signals that carry no frame: the stop signal and an unknown header */
  const STOP_FRAME = wrapPreviewData(new ArrayBuffer(0), "PreviewS", 0);
  const ERROR_FRAME = wrapPreviewData(new ArrayBuffer(0), "xxxxBad", 0);

  // Load the sample images from the dev server
  let sampleImageBuffer = $state<ArrayBuffer | null>(null);
  let samplePortraitBuffer = $state<ArrayBuffer | null>(null);
  // Capture time of the Outdated cards' screenshots. A screenshot declares the time it was
  // taken, so this is frozen when the images arrive and the cards keep showing that time
  let staleCaptureTime = $state<number | null>(null);

  $effect(() => {
    const load = (url: string) =>
      fetch(url)
        .then((r) => r.arrayBuffer())
        .catch(() => null);
    Promise.all([load(samplePreview), load(samplePreviewPortrait)]).then(([landscape, portrait]) => {
      staleCaptureTime = Date.now() - OUTDATED_AGE;
      sampleImageBuffer = landscape;
      samplePortraitBuffer = portrait;
    });
  });

  // Fall back to empty buffer when image hasn't loaded yet
  const imageBuf = $derived(sampleImageBuffer ?? new ArrayBuffer(0));
  const portraitBuf = $derived(samplePortraitBuffer ?? new ArrayBuffer(0));

  // The live stream keeps handing over frames: every tick of the app clock declares a new
  // capture time, so the frame on screen stays fresh instead of aging
  const liveFrame = $derived(wrapPreviewData(imageBuf, "Preview_", globalClock.now));

  // The stale screenshots of the Outdated cards, stamped with the time they were taken. Their
  // bytes stay the same from one tick to the next, so the clock is laid out once and stays fixed
  const staleFrame = $derived(
    staleCaptureTime === null ? null : wrapPreviewData(imageBuf, "Preview_", staleCaptureTime),
  );
  const stalePortrait = $derived(
    staleCaptureTime === null ? null : wrapPreviewData(portraitBuf, "Preview_", staleCaptureTime),
  );

  type PreviewMode = "realtime" | "normal" | "disable";

  // Per-card interactive preview mode state
  // 0:Image 1:Outdated 2:Outdated(portrait) 3:Waiting 4:Stopped 5:Disabled 6:NotRunning 7:Error
  let cardModes = $state<PreviewMode[]>([
    "normal",
    "normal",
    "normal",
    "normal",
    "normal",
    "disable",
    "normal",
    "normal",
  ]);

  type TestCase = {
    label: string;
    data: ArrayBuffer | null;
    workerState: WORKER_STATE;
    /** Show the frame in a portrait card, the way a portrait screenshot arrives */
    portrait?: boolean;
  };

  const cases: TestCase[] = $derived([
    {
      label: "Image",
      data: liveFrame,
      workerState: "running",
    },
    {
      // A stale screenshot: the card burns the time it was taken into the bottom right corner
      // of the frame, in the ink that contrasts with the pixels under each glyph
      label: "Outdated",
      data: staleFrame,
      workerState: "running",
    },
    {
      // The same, for a portrait screenshot in a portrait card: the clock keeps the size it
      // has on screen instead of growing with the height of the frame
      label: "Outdated (portrait)",
      data: stalePortrait,
      workerState: "running",
      portrait: true,
    },
    {
      label: "Waiting",
      data: null,
      workerState: "running",
    },
    {
      label: "Stopped",
      data: STOP_FRAME,
      workerState: "running",
    },
    {
      label: "Disabled",
      data: liveFrame,
      workerState: "running",
    },
    {
      label: "Not Running",
      data: null,
      workerState: "idle",
    },
    {
      label: "Error",
      data: ERROR_FRAME,
      workerState: "running",
    },
  ]);
</script>

<ScrollAreaOnBackground>
  <div class="flex flex-wrap gap-4 p-4">
    {#each cases as c, i}
      <div class={c.portrait ? "w-[202px]" : "w-[360px]"}>
        <div class={c.portrait ? "h-[360px]" : "h-[202px]"}>
          <PreviewDisplay
            class="h-full w-full"
            config_name={c.label}
            data={c.data}
            previewMode={cardModes[i]}
            workerState={c.workerState}
            onPreviewStart={() => {}}
            onPreviewStop={() => {}}
            onModeChange={(mode) => {
              cardModes[i] = mode;
            }}
          />
        </div>
        <p class="mt-1 text-center text-xs text-muted-foreground">{c.label}</p>
      </div>
    {/each}
  </div>
</ScrollAreaOnBackground>
