<script lang="ts">
	import { ScrollArea as ScrollAreaPrimitive } from "bits-ui";
	import { cn, type WithoutChild } from "$lib/utils.js";
	import ScrollArea from "./scroll-area.svelte";

	/**
	 * The scroll port of a whole page, filling the box the layout gives it.
	 *
	 * A page port draws its bar straight on the page background, where the
	 * default `bg-border` thumb all but disappears next to a card edge, so the
	 * thumb takes a stronger tone here. It is also shown without hovering: a
	 * page that scrolls has to say so before the pointer reaches it, and the
	 * hover variant only mounts the bar once the pointer enters the port.
	 *
	 * Ports inside a card, a nav column or a dialog use the plain `ScrollArea`
	 * and keep the default thumb.
	 */
	let {
		ref = $bindable(null),
		viewportRef = $bindable(null),
		class: className,
		viewportClasses = "",
		thumbClasses = "",
		orientation = "vertical",
		children,
		...restProps
	}: WithoutChild<ScrollAreaPrimitive.RootProps> & {
		orientation?: "vertical" | "horizontal" | "both" | undefined;
		/** Classes of the scroll port, on top of the `size-full` default */
		viewportClasses?: string | undefined;
		/** Classes of the thumb, on top of the page tone */
		thumbClasses?: string | undefined;
		viewportRef?: HTMLElement | null;
	} = $props();
</script>

<ScrollArea
	bind:ref
	bind:viewportRef
	class={cn("h-full w-full", className)}
	type="always"
	{viewportClasses}
	thumbClasses={cn("bg-foreground/30 transition-colors hover:bg-foreground/45", thumbClasses)}
	{orientation}
	{...restProps}
>
	{@render children?.()}
</ScrollArea>
