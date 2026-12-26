<script lang="ts">
  import Check from "@lucide/svelte/icons/check";
  import Languages from "@lucide/svelte/icons/languages";
  import Button from "$lib/components/ui/button/button.svelte";
  import * as Popover from "$lib/components/ui/popover";
  import { i18nState, setLang, t } from "$lib/i18n";
  import type { ConfigLang, Lang } from "$lib/i18n/state.svelte";
  import { cn } from "$lib/utils";
  import { useTopic } from "$lib/ws";
  import { routeState } from "$lib/ws/route-state.svelte";
  import { SUPPORTED_LANGS } from "$src/i18ngen/constants";

  type Props = {
    disabled?: boolean;
    class?: string;
    // Optional callback when value changed
    handleEdit?: (value: ConfigLang) => void;
  };
  let { disabled = false, class: className, handleEdit }: Props = $props();

  const topicClient = useTopic("ConnState");
  const rpc = topicClient.resilientRpc();
  const languageNames: Record<string, string> = {
    "en-US": "English",
    "zh-CN": "简体中文",
    "ja-JP": "日本語",
    "zh-TW": "繁體中文",
    "es-ES": "Español",
  };

  // Options shown in the popover. "Follow system" is always offered: in
  // an embedded session the host derives the display language from its
  // system locale; in a remote session it is derived locally from the
  // browser languages. Its value is the config semantic ('system'), while
  // the display language always stays concrete.
  const options = $derived<{ value: ConfigLang; name: string }[]>([
    { value: "system" as const, name: t.Language.FollowSystem() },
    ...SUPPORTED_LANGS.map((lang) => ({ value: lang as Lang, name: languageNames[lang] })),
  ]);

  let open = $state(false);
  $effect(() => {
    // Public pages have no websocket connection: calling set_lang there
    // would queue forever and surface an RPC timeout toast. The language
    // choice is already persisted in the alasio_lang cookie, and the
    // private session's own LangSelector instance syncs it on mount.
    if (routeState.public) return;
    rpc.call("set_lang", { lang: i18nState.l });
  });
  function selectLanguage(lang: ConfigLang) {
    if (lang === i18nState.configLang) return;
    setLang(lang);
    open = false;
    handleEdit?.(lang);
  }
</script>

<Popover.Root bind:open>
  <Popover.Trigger
    class={cn(
      "ring-offset-background hover:bg-accent hover:text-accent-foreground focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 focus-visible:outline-none",
      "inline-flex h-9 w-9 items-center justify-center rounded-md text-sm font-medium transition-colors",
      "disabled:pointer-events-none disabled:opacity-50",
      className,
    )}
    aria-label={t.Language.SelectLanguage()}
    {disabled}
  >
    <Languages class="h-4 w-4" strokeWidth={1.5} />
  </Popover.Trigger>

  <Popover.Content class="z-70 w-48 p-1" align="end">
    {#each options as opt (opt.value)}
      {const variant = $derived(i18nState.configLang === opt.value ? "default" : "ghost")}
      <Button class="w-full justify-between font-normal" {variant} onclick={() => selectLanguage(opt.value)}>
        {opt.name}
        {#if i18nState.configLang === opt.value}
          <Check class="h-4 w-4" />
        {/if}
      </Button>
    {/each}
  </Popover.Content>
</Popover.Root>
