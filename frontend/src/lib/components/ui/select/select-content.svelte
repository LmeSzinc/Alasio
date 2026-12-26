<script lang="ts">
	import { Select as SelectPrimitive } from "bits-ui";
	import { cn, type WithoutChild } from "$lib/utils.js";
	import type { WithoutChildrenOrChild } from "$lib/utils.js";
	import SelectPortal from "./select-portal.svelte";
	import SelectScrollDownButton from "./select-scroll-down-button.svelte";
	import SelectScrollUpButton from "./select-scroll-up-button.svelte";
	import type { ComponentProps } from "svelte";

	let {
		ref = $bindable(null),
		class: className,
		sideOffset = 4,
		portalProps,
		children,
		preventScroll = true,
		...restProps
	}: WithoutChild<SelectPrimitive.ContentProps> & {
		portalProps?: WithoutChildrenOrChild<ComponentProps<typeof SelectPortal>>;
	} = $props();
	// MODIFIED: reserve the app header area (48px, AppHeader h-12 in Alasio) on top of
	// the collision boundary, keeping the default 8px padding on all sides.
	const collisionPadding = { top: 56, right: 8, bottom: 8, left: 8 };

	// MODIFIED: read the available height bits-ui computed for the floating layer
	// (wrapperProps carries --bits-floating-available-height; mergeProps turns its
	// style into a string) and apply it as a quantized (0.001px) inline max-height
	// instead of letting the content follow --bits-select-content-available-height
	// directly. Following the variable makes the floating element size itself, which
	// loops the size middleware reset (50x) while the select is open; the 1e-6
	// epsilon keeps a value sitting on a decimal boundary from flipping between
	// adjacent floats.
	function availableHeightFrom(wrapperProps: Record<string, unknown>): number | null {
		const style = wrapperProps.style;
		let raw: string | null = null;
		if (typeof style === "string") {
			raw = /--bits-floating-available-height:\s*([^;]+)/.exec(style)?.[1] ?? null;
		} else if (style && typeof style === "object") {
			const value = (style as Record<string, unknown>)["--bits-floating-available-height"];
			raw = typeof value === "string" ? value : null;
		}
		if (raw === null) return null;
		const value = Math.floor((Number.parseFloat(raw) + 1e-6) * 1000) / 1000;
		return Number.isFinite(value) ? Math.max(0, value) : null;
	}
</script>

<SelectPortal {...portalProps}>
	<SelectPrimitive.Content
		bind:ref
		{sideOffset}
		{preventScroll}
		{collisionPadding}
		data-slot="select-content"
		class={cn(
			"bg-popover text-popover-foreground data-open:animate-in data-closed:animate-out data-closed:fade-out-0 data-open:fade-in-0 data-closed:zoom-out-95 data-open:zoom-in-95 data-[side=bottom]:slide-in-from-top-2 data-[side=left]:slide-in-from-right-2 data-[side=right]:slide-in-from-left-2 data-[side=top]:slide-in-from-bottom-2 ring-foreground/10 min-w-36 max-h-(--bits-select-content-available-height) rounded-md shadow-md ring-1 duration-100 relative z-50 max-h-(--bits-select-content-available-height) origin-(--bits-select-content-transform-origin) overflow-x-hidden overflow-y-auto",
			className
		)}
		{...restProps}
	>
		{#snippet child({ wrapperProps, props })}
			{const availableHeight = $derived(availableHeightFrom(wrapperProps))}
			<div {...wrapperProps}>
				<div
					{...props}
					style={`${String(props.style ?? "")}${
						availableHeight === null
							? ""
							: `;max-height: ${availableHeight}px;--bits-select-content-available-height: ${availableHeight}px`
					}`}
				>
					<SelectScrollUpButton />
					<SelectPrimitive.Viewport
						class={cn(
							"h-(--bits-select-anchor-height) w-full min-w-(--bits-select-anchor-width) scroll-my-1"
						)}
					>
						{@render children?.()}
					</SelectPrimitive.Viewport>
					<SelectScrollDownButton />
				</div>
			</div>
		{/snippet}
	</SelectPrimitive.Content>
</SelectPortal>
