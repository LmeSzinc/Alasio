<script lang="ts">
  import { Button, type ButtonProps } from "$lib/components/ui/button";
  import { cn } from "$lib/utils.js";

  // An icon entry of a sidebar: a ghost icon button that stands beside a row
  // instead of inside it (never a nested button) and marks the page it opens
  // the way a row does, with an indicator bar painted with the theme color.
  //
  // The indicator is the bar of SidebarRowIndicator turned horizontal: 4px
  // thick, fully rounded, 2px narrower than the button on each side and
  // centered under the icon, so the icon and the bar share one vertical axis.
  // It keeps its box while inactive and only becomes transparent, so
  // switching pages moves nothing.
  //
  // The button keeps the height of a row of the family (see row.ts): the
  // min-h-8 wins over the 24px height of the icon-xs size, so the whole height
  // of the line answers clicks instead of leaving dead strips above and below
  // the icon. The icon is the caller's children: the component owns the box,
  // the color state and the indicator only.
  let {
    active = false,
    class: className,
    children,
    ...restProps
  }: ButtonProps & {
    active?: boolean;
  } = $props();
</script>

<Button
  variant="ghost"
  size="icon-xs"
  aria-current={active ? "page" : undefined}
  class={cn(
    "relative min-h-8 shrink-0",
    // The ghost variant of Button paints its own hover colors (muted
    // background, foreground text), so every state names the hover it wants.
    // Both states hover on the accent, the same gray the rows of the family
    // hover on; the current page keeps its theme color icon there, while the
    // other pages turn the icon into the theme color like a row does. The dark
    // hover reproduces the light one instead of falling back to the muted
    // background of the variant.
    active
      ? "text-primary hover:bg-accent hover:text-primary dark:hover:bg-accent"
      : "text-muted-foreground hover:bg-accent hover:text-primary dark:hover:bg-accent",
    className,
  )}
  {...restProps}
>
  {@render children?.()}
  <span
    data-slot="sidebar-icon-button-indicator"
    class={cn(
      "absolute bottom-0.5 left-1/2 h-1 w-5 -translate-x-1/2 rounded-full",
      active ? "bg-primary" : "bg-transparent",
    )}
    aria-hidden="true"
  ></span>
</Button>
