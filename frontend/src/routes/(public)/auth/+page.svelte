<script lang="ts">
  import { beforeNavigate, goto } from "$app/navigation";
  import { authApi, type jwtError } from "$lib/api/auth";
  import { Button } from "$lib/components/ui/button/index.js";
  import { Card, CardContent, CardFooter, CardHeader, CardTitle } from "$lib/components/ui/card/index.js";
  import { Help } from "$lib/components/ui/help/index.js";
  import { Input } from "$lib/components/ui/input/index.js";
  import { Label } from "$lib/components/ui/label/index.js";
  import { t } from "$lib/i18n";
  import { clearSessionNotice, isSessionEnded, sessionNotice } from "$lib/session-notice.svelte";
  import { isElectron, isElectronSession } from "$lib/use/useElectronEnv.svelte";
  import { errorText } from "./translate";

  // Why the user was sent back to the login page (logout or an expired
  // session), shown above the password field until the next successful login.
  const notice = $derived(sessionNotice.value);

  // After a logout (or a refused session) the browser history still holds the
  // private pages visited before. A Back/Forward in a remote browser would
  // replay that navigation and trigger a renew request that can only fail;
  // SvelteKit cancels it and restores the login entry, so the URL only flashes
  // the old path. The desktop client is left alone: its own token still makes
  // renew succeed.
  beforeNavigate((navigation) => {
    if (navigation.type !== "popstate") return;
    if (isElectronSession || isElectron.value) return;
    if (!isSessionEnded()) return;
    if (navigation.to?.url.pathname === "/auth") return;
    navigation.cancel();
  });

  let showTip = $state(false);
  let error = $state<jwtError | null>(null);
  let password = $state("");
  // An in-flight login blocks a second submission: one click used to reach
  // the endpoint twice (the button's own click handler plus the form submit),
  // and the backend counts every failed call against fail2ban, so one mistake
  // could spend two of the five attempts
  let loading = $state(false);
  // Plaintext warning for remote http sessions (lan mode): the password
  // and the JWT cookie travel in clear text on the network. Loopback is
  // trustworthy, remote http is only suggested on trusted networks.
  let insecure = $state(false);
  {
    const hostname = window.location.hostname;
    const loopback = hostname === "127.0.0.1" || hostname === "::1" || hostname === "localhost";
    insecure = window.location.protocol === "http:" && !loopback;
  }

  async function login() {
    // The form is the single entry point (the submit button and the Enter key
    // both land here), so this guard is what keeps a double press from
    // consuming two login attempts
    if (loading) return;
    loading = true;
    // close tip
    showTip = false;
    try {
      let response = await authApi.login.call(password);

      // Success cases: 200 or 204 redirect to home. The busy state stays on:
      // a resubmitted form would mint a second token while the navigation is
      // still in flight
      if (response.is(200) || response.is(204)) {
        // the old session notice is moot once a new session is established
        clearSessionNotice();
        try {
          await goto("/", { replaceState: true });
        } catch (err) {
          // A failed or superseded navigation leaves the form usable again: the
          // cookie is already set, so a retry logs in at once instead of
          // leaving a button that can never be pressed again
          console.error("Navigation after login failed:", err);
          loading = false;
        }
        return;
      }

      // Error cases: 429, 403, 500 show error messages
      if (response.is(401) || response.is(403) || response.is(429)) {
        error = response.data;
      }
    } catch (err) {
      // Handle network errors or other exceptions
      error = { err: "NETWORK_ERROR" };
    }
    loading = false;
  }

  // Handle form submission
  function handleSubmit(event: Event) {
    event.preventDefault();
    login();
  }
</script>

<Card class="neushadow mx-auto mt-6 w-full max-w-sm gap-4 border-none">
  <CardHeader>
    <CardTitle class="mx-auto text-xl">{t.Auth.LoginToAlasio()}</CardTitle>
  </CardHeader>
  <CardContent>
    <form id="login-form" onsubmit={handleSubmit}>
      <div class="flex flex-col">
        <div class="grid gap-2">
          {#if notice?.kind === "logged-out"}
            <Help>{t.Auth.NoticeLoggedOut()}</Help>
          {:else if notice?.kind === "expired"}
            {#if notice.error}
              <Help variant="error">{errorText(notice.error)}</Help>
            {:else}
              <Help>{t.Auth.NoticeExpired()}</Help>
            {/if}
          {/if}
          <div class="flex items-center">
            <Label for="password" class="text-sm">{t.Auth.Password()}</Label>
            <Button
              variant="link"
              class="ml-auto h-auto p-0 text-xs text-muted-foreground"
              onclick={() => (showTip = !showTip)}
            >
              {t.Auth.ForgotPassword()}
            </Button>
          </div>
          <Input id="password" type="password" bind:value={password} />
          {#if isElectron.value}
            <Help>{t.Auth.ElectronHint()}</Help>
          {/if}
          {#if insecure}
            <Help>{t.Auth.PlaintextWarning()}</Help>
          {/if}
          {#if showTip}
            <Help>{t.Auth.PasswordTip()}</Help>
          {/if}
          {#if error}
            <Help variant="error">{errorText(error)}</Help>
          {/if}
        </div>
      </div>
    </form>
  </CardContent>
  <CardFooter class="flex-col gap-2">
    <Button type="submit" form="login-form" class="w-full" disabled={loading}>{t.Auth.Login()}</Button>
  </CardFooter>
</Card>
