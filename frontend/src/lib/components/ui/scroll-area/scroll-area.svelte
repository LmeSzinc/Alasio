<script lang="ts">
	import { ScrollArea as ScrollAreaPrimitive } from "bits-ui";
	import { cn, type WithoutChild } from "$lib/utils.js";
	import Scrollbar from "./scroll-area-scrollbar.svelte";

	let {
		ref = $bindable(null),
		viewportRef = $bindable(null),
		class: className,
		viewportClasses = "",
		viewportStyle = undefined,
		orientation = "vertical",
		scrollbarXClasses = "",
		scrollbarYClasses = "",
		thumbClasses = "",
		children,
		...restProps
	}: WithoutChild<ScrollAreaPrimitive.RootProps> & {
		orientation?: "vertical" | "horizontal" | "both" | undefined;
		scrollbarXClasses?: string | undefined;
		scrollbarYClasses?: string | undefined;
		/**
		 * Classes of the thumb of both bars, on top of the default `bg-border`.
		 * A page port takes the stronger tone of `ScrollAreaOnBackground`; ports
		 * inside a card keep the default.
		 */
		thumbClasses?: string | undefined;
		viewportRef?: HTMLElement | null;
		/**
		 * Classes of the scroll port (the viewport). The port is `size-full`, which
		 * needs the root to have a definite height. A box that only caps its height
		 * (`max-h-*`) gives the port nothing to resolve against, so the cap has to
		 * sit on the port itself: the port then sizes to its content and scrolls
		 * once the cap is reached.
		 */
		viewportClasses?: string | undefined;
		/** Inline style of the scroll port (the viewport), e.g. a max-height. */
		viewportStyle?: string | undefined;
	} = $props();
</script>

<ScrollAreaPrimitive.Root
	bind:ref
	data-slot="scroll-area"
	class={cn("relative", className)}
	{...restProps}
>
	<ScrollAreaPrimitive.Viewport
		bind:ref={viewportRef}
		data-slot="scroll-area-viewport"
		class={cn(
			"cn-scroll-area-viewport size-full rounded-[inherit] transition-[color,box-shadow] outline-none focus-visible:ring-[3px] focus-visible:ring-ring/50 focus-visible:outline-1",
			viewportClasses
		)}
		style={viewportStyle}
	>
		{@render children?.()}
	</ScrollAreaPrimitive.Viewport>
	{#if orientation === "vertical" || orientation === "both"}
		<Scrollbar orientation="vertical" class={scrollbarYClasses} thumbClass={thumbClasses} />
	{/if}
	{#if orientation === "horizontal" || orientation === "both"}
		<Scrollbar orientation="horizontal" class={scrollbarXClasses} thumbClass={thumbClasses} />
	{/if}
	<ScrollAreaPrimitive.Corner />
</ScrollAreaPrimitive.Root>
