/**
 * Defines the shape of the state object that this attachment expects.
 * It must be a mutable object with `width` and `height` properties.
 */
type SizeState = {
  width: number;
  height: number;
};

/**
 * An attachment that observes an element's size and directly mutates
 * a provided Svelte 5 state object with the new width and height.
 *
 * @param stateTarget The Svelte 5 state object (e.g., from `$state`) to be updated.
 *
 * example:
 * let size = $state({ width: 0, height: 0 });
 * <div {@attach elementSize(size)}></div>
 */
export function elementSize(stateTarget: SizeState) {
  return (node: HTMLElement) => {
    const observer = new ResizeObserver((entries) => {
      // We are only observing one element.
      if (!entries[0]) return;

      const { width, height } = entries[0].contentRect;

      // The core logic: directly mutate the properties of the provided state object.
      // Svelte 5's reactivity system will automatically detect these mutations
      // and trigger the necessary UI updates.
      stateTarget.width = width;
      stateTarget.height = height;
    });

    observer.observe(node);

    // The attachment is torn down and created again whenever its parameters
    // change, so this cleanup also covers a new state object.
    return () => {
      observer.disconnect();
    };
  };
}

export type ViewportOnChange = (width: number, height: number) => void;

export type ViewportSizeParams = {
  size?: SizeState;
  root?: HTMLElement | null;
  onChange?: ViewportOnChange;
};

/**
 * An attachment that observes an element's visible size in its scroll container
 * (or viewport) and directly mutates a provided Svelte 5 state object or calls a callback.
 *
 * @param params The Svelte 5 state object, a callback, or an options object.
 */
export function elementViewportSize(params: ViewportSizeParams) {
  return (node: HTMLElement) => {
    const { size = null, onChange = null, root = null } = params;

    const observer = new IntersectionObserver(
      (entries) => {
        if (!entries[0]) return;

        const { width, height } = entries[0].intersectionRect;
        if (size) {
          size.width = width;
          size.height = height;
        }
        if (onChange) {
          onChange(width, height);
        }
      },
      {
        root,
        // Use many thresholds to track size changes while scrolling
        threshold: Array.from({ length: 101 }, (_, i) => i / 100),
      },
    );

    observer.observe(node);

    // A new `root` re-runs the attachment, which rebuilds the observer
    return () => {
      observer.disconnect();
    };
  };
}
