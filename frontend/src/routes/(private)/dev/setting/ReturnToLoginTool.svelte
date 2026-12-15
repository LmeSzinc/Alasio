<script lang="ts">
  import { toast } from "svelte-sonner";
  import LogOut from "@lucide/svelte/icons/log-out";
  import { goto } from "$app/navigation";
  import { authApi } from "$lib/api/auth";
  import LayoutHorizontalLike from "$lib/components/arg/LayoutHorizontalLike.svelte";
  import type { ArgData } from "$lib/components/arg/utils.svelte";
  import { Button } from "$lib/components/ui/button";
  import { t } from "$lib/i18n";
  import { noticeLoggedOut } from "$lib/session-notice.svelte";
  import { errorText } from "$public/auth/translate";

  // Display this tool as an arg row
  // $derived so name/help follow the current display language
  const data = $derived.by<ArgData>(() => ({
    task: "SystemTool",
    group: "SystemTool",
    arg: "ReturnToLogin",
    dt: "static",
    value: null,
    name: t.DevTool.ReturnToLogin(),
    help: t.DevTool.ReturnToLoginHelp(),
  }));

  // In-flight logout: a second click would send a second request whose cookie
  // deletion arrives after the navigation it already made pointless
  let loading = $state(false);

  async function returnToLogin() {
    if (loading) return;
    loading = true;
    try {
      const response = await authApi.logout.call();
      // 204: the backend cleared the login cookie, so the login page is the
      // only page this browser may still open
      if (response.is(204)) {
        // the login page tells the user why they are there: record the
        // explicit logout before navigating
        noticeLoggedOut();
        // the logout already happened: a navigation that fails (a superseded
        // one) is only logged, a reload still reaches the login page
        try {
          await goto("/auth", { replaceState: true });
        } catch (err) {
          console.error("Navigation to the login page failed:", err);
        }
        return;
      }
      // The cookie is still there, so the session is NOT over: staying on the
      // page with an error is the honest outcome, navigating would only show
      // a login form the browser would skip on the next private page load
      if (response.is(403)) {
        toast.error(errorText(response.data));
        return;
      }
      // a network failure (status 0) or a server error
      toast.error(t.Auth.NetworkError());
    } finally {
      loading = false;
    }
  }
</script>

<hr />
<div class="flex flex-col gap-y-1.5">
  <LayoutHorizontalLike {data}>
    {#snippet InputSnippet()}
      <Button onclick={returnToLogin} disabled={loading} variant="outline" class="w-full">
        <LogOut class="mr-2 h-4 w-4" />
        {t.DevTool.ReturnToLogin()}
      </Button>
    {/snippet}
  </LayoutHorizontalLike>
</div>
