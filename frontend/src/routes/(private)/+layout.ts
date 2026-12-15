import { redirect } from "@sveltejs/kit";
import { authApi } from "$lib/api/auth";
import { clearSessionNotice, isSessionEnded, noticeExpired } from "$lib/session-notice.svelte";
import { isElectron, isElectronSession } from "$lib/use/useElectronEnv.svelte";
import { errorText } from "$public/auth/translate";
import type { LayoutLoad } from "./$types";

export const load: LayoutLoad = async () => {
  // A remote browser that already ended its session (explicit logout or a
  // refused renew) skips the renew check: it can only answer 401/403 again.
  // The desktop client has its own authentication channel (injected header
  // token), so a previous logout does not lock it out: it still asks renew,
  // which answers 200 and clears the notice.
  if (!isElectronSession && !isElectron.value && isSessionEnded()) {
    throw redirect(307, `/auth`);
  }
  try {
    // User must have a valid token, otherwise redirect to login page
    const response = await authApi.renew.call();
    if (response.is(401) || response.is(403)) {
      // tell the login page why the session ended before the redirect lands:
      // the navigation itself is silent. A 403 carries the backend reason
      // (e.g. deployment password not set), shown on the login page as is.
      noticeExpired(response.is(403) ? response.data : null);
      throw redirect(307, `/auth`);
    }

    if (response.status === 200) {
      // success
      clearSessionNotice();
      return { success: true, data: null };
    } else {
      // any captured error
      console.error(response.data);
      return { success: false, errorMsg: response.data ? errorText(response.data) : undefined };
    }
  } catch (error: any) {
    // redirect
    if (error.status && error.status >= 300 && error.status < 400) {
      throw error;
    }
    // any uncaptured error
    console.error("Unexpected internal error during auth:", error);
    return { success: false, errorMsg: "Unexpected internal error during auth" };
  }
};
