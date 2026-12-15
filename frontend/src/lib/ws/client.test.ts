import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { goto, invalidateAll } from "$app/navigation";
import { FakeWebSocket } from "$lib/test-utils/fake-websocket";
import { clearSessionNotice, sessionNotice } from "$lib/session-notice.svelte";
import { WebsocketManager } from "./client.svelte";
import { routeState } from "./route-state.svelte";

// The product code uses the global WebSocket constructor; tests drive
// the "server" side through the FakeWebSocket helpers.
vi.stubGlobal("WebSocket", FakeWebSocket);

const decodeText = (payload: string | ArrayBuffer): string =>
  typeof payload === "string" ? payload : new TextDecoder().decode(payload);

const parseSent = (payload: string | ArrayBuffer): any => JSON.parse(decodeText(payload));

/** Returns the JSON of the last message the client sent. */
function lastSent(ws: FakeWebSocket): any {
  return parseSent(ws.sent[ws.sent.length - 1]);
}

/** Exposes the protected members for assertions. */
class TestClient extends WebsocketManager {
  getUrl(): string {
    return this.getWsUrl();
  }
  handleMessage(event: MessageEvent): void {
    this.onMessage(event);
  }
}

/**
 * Simulates the server dropping the current connection and the client
 * reconnecting after `delayMs` of backoff. Returns the new socket.
 */
function dropAndReconnect(delayMs: number): FakeWebSocket {
  FakeWebSocket.last!.serverClose(1006);
  vi.advanceTimersByTime(delayMs);
  return FakeWebSocket.last!;
}

describe("TestGetWsUrl", () => {
  it("converts http to ws and appends /api/ws", () => {
    const client = new TestClient();
    expect(client.getUrl()).toBe("ws://localhost:3000/api/ws");
  });

  it("derives the ws protocol from the current page protocol", () => {
    const url = new TestClient().getUrl();
    expect(url.startsWith("ws://")).toBe(true);
    expect(url).not.toContain("http://");
  });
});

describe("TestConnect", () => {
  it("creates a websocket and transitions to open", () => {
    const client = new WebsocketManager();
    expect(client.connectionState).toBe("closed");

    client.connect();
    expect(FakeWebSocket.instances).toHaveLength(1);
    expect(FakeWebSocket.last!.url).toBe("ws://localhost:3000/api/ws");
    expect(FakeWebSocket.last!.binaryType).toBe("arraybuffer");
    expect(client.connectionState).toBe("connecting");

    FakeWebSocket.last!.serverOpen();
    expect(client.connectionState).toBe("open");
    expect(client.connectionGeneration).toBe(1);
  });

  it("is a no-op while connecting", () => {
    const client = new WebsocketManager();
    client.connect();
    client.connect();
    expect(FakeWebSocket.instances).toHaveLength(1);
  });

  it("is a no-op while open", () => {
    const client = new WebsocketManager();
    client.connect();
    FakeWebSocket.last!.serverOpen();
    client.connect();
    expect(FakeWebSocket.instances).toHaveLength(1);
  });

  it("uses the reconnecting state after a previous failed attempt", () => {
    const client = new WebsocketManager();
    client.connect();
    FakeWebSocket.last!.serverOpen();
    FakeWebSocket.last!.serverClose(1006);
    vi.advanceTimersByTime(1000);

    expect(FakeWebSocket.instances).toHaveLength(2);
    expect(client.connectionState).toBe("reconnecting");

    FakeWebSocket.last!.serverOpen();
    expect(client.connectionState).toBe("open");
  });
});

describe("TestConnectWhenPublicRoute", () => {
  it("does not create a websocket while a public route is mounted", () => {
    routeState.public = true;
    const client = new WebsocketManager();
    client.connect();
    expect(FakeWebSocket.instances).toHaveLength(0);
    expect(client.connectionState).toBe("closed");
  });

  it("connects on a later call once the public route is gone", () => {
    routeState.public = true;
    const client = new WebsocketManager();
    client.connect();
    expect(FakeWebSocket.instances).toHaveLength(0);

    routeState.public = false;
    client.connect();
    expect(FakeWebSocket.instances).toHaveLength(1);
    FakeWebSocket.last!.serverOpen();
    expect(client.connectionState).toBe("open");
  });

  it("subscribing while a public route is mounted stays disconnected", () => {
    routeState.public = true;
    const client = new WebsocketManager();
    client.sub("ConfigScan");
    expect(FakeWebSocket.instances).toHaveLength(0);
    expect(client.subscriptions).toEqual({ ConfigScan: 1 });
  });

  it("cancels a scheduled reconnect while a public route is mounted", () => {
    const client = new WebsocketManager();
    client.connect();
    FakeWebSocket.last!.serverOpen();
    // A dropped connection schedules a reconnect in 1s.
    FakeWebSocket.last!.serverClose(1006);

    routeState.public = true;
    vi.advanceTimersByTime(1000);
    expect(FakeWebSocket.instances).toHaveLength(1);

    // No further reconnect is scheduled, so nothing connects later either.
    vi.advanceTimersByTime(30_000);
    expect(FakeWebSocket.instances).toHaveLength(1);
  });

  it("clears the retry budget while a public route is mounted so the next private session gets a fresh budget", () => {
    const client = new WebsocketManager();
    client.connect();
    FakeWebSocket.last!.serverOpen();
    // Burn through the reconnect budget with consecutive failures.
    for (const delay of [1000, 2000, 4000, 8000, 16000]) {
      FakeWebSocket.last!.serverClose(1006);
      vi.advanceTimersByTime(delay);
    }
    // The 6th failure hits the budget cap and invalidates all data.
    FakeWebSocket.last!.serverClose(1006);
    expect(invalidateAll).toHaveBeenCalledTimes(1);
    expect(FakeWebSocket.instances).toHaveLength(6);

    // Connecting on a public route resets the budget; once the private
    // session mounts, a logged-in connect succeeds.
    routeState.public = true;
    client.connect();
    routeState.public = false;
    client.connect();
    expect(FakeWebSocket.instances).toHaveLength(7);
    FakeWebSocket.last!.serverOpen();
    expect(client.connectionState).toBe("open");
  });
});

describe("TestDisconnect", () => {
  it("closes the live connection and clears all state", () => {
    const client = new WebsocketManager();
    client.connect();
    const ws = FakeWebSocket.last!;
    ws.serverOpen();
    client.sub("ConfigScan");
    FakeWebSocket.last!.serverMessage(JSON.stringify({ t: "ConfigScan", o: "full", v: ["a"] }));

    client.disconnect();

    expect(client.connectionState).toBe("closed");
    expect(client.topics).toEqual({});
    expect(client.topicReady).toEqual({});
    expect(client.subscriptions).toEqual({});
    // All callbacks are detached so the teardown cannot fire reconnect
    // or error handling.
    expect(ws.onopen).toBeNull();
    expect(ws.onmessage).toBeNull();
    expect(ws.onerror).toBeNull();
    expect(ws.onclose).toBeNull();
    // The intentional close must not fire the onclose reconnect path.
    vi.advanceTimersByTime(30_000);
    expect(FakeWebSocket.instances).toHaveLength(1);
  });

  it("detaches callbacks when closing a pending connection", () => {
    const client = new WebsocketManager();
    client.connect();
    const ws = FakeWebSocket.last!;
    const onErrorSpy = vi.fn();
    ws.onerror = onErrorSpy;

    // The handshake never completed (still CONNECTING): the teardown
    // must detach the error handler before closing, mirroring the real
    // browser behavior where closing a pending socket fires onerror.
    client.disconnect();

    expect(ws.onerror).toBeNull();
    expect(ws.onclose).toBeNull();
    expect(onErrorSpy).not.toHaveBeenCalled();
  });

  it("is a no-op when nothing is connected", () => {
    const client = new WebsocketManager();
    client.disconnect();
    expect(client.connectionState).toBe("closed");
    expect(FakeWebSocket.instances).toHaveLength(0);
  });

  it("drops queued messages on disconnect", () => {
    const client = new WebsocketManager();
    // On a public page messages queue up without a connection.
    routeState.public = true;
    client.sendRaw({ t: "ConfigScan" });
    expect(FakeWebSocket.instances).toHaveLength(0);

    client.disconnect();

    // Leaving the public route: the next connection must not replay the
    // stale queued message.
    routeState.public = false;
    client.connect();
    FakeWebSocket.last!.serverOpen();
    expect(FakeWebSocket.last!.sent).toHaveLength(0);
  });

  it("drops pending rpc callbacks on disconnect", () => {
    const client = new WebsocketManager();
    client.connect();
    FakeWebSocket.last!.serverOpen();
    client.sendRaw({ t: "ConnState", o: "rpc", f: "set_lang", v: { lang: "en-US" }, i: "rpc-1" });
    client.registerRpcCall("rpc-1", { onSuccess: vi.fn(), onError: vi.fn() });

    client.disconnect();

    expect(client.hasRpcCall("rpc-1")).toBe(false);
  });

  it("clears buffered scroll updates and cancels their flush", () => {
    const client = new WebsocketManager();
    client.connect();
    FakeWebSocket.last!.serverOpen();
    client.sub("Log");
    // Buffer an add event (scroll topics flush on the next frame).
    FakeWebSocket.last!.serverMessage(JSON.stringify({ t: "Log", o: "add", v: { line: 1 } }));

    client.disconnect();

    // The buffer is dropped and the scheduled flush never applies it.
    expect(client.topics.Log).toBeUndefined();
    vi.advanceTimersByTime(100);
    expect(client.topics.Log).toBeUndefined();
  });
});

describe("TestConnectionGeneration", () => {
  it("increments on every successful open", () => {
    const client = new WebsocketManager();
    client.connect();
    FakeWebSocket.last!.serverOpen();
    expect(client.connectionGeneration).toBe(1);

    dropAndReconnect(1000).serverOpen();
    expect(client.connectionGeneration).toBe(2);

    dropAndReconnect(1000).serverOpen();
    expect(client.connectionGeneration).toBe(3);
  });
});

describe("TestTopicReady", () => {
  it("marks default subscriptions ready on open and clears them on close", () => {
    const client = new WebsocketManager();
    expect(client.topicReady).toEqual({});

    client.connect();
    FakeWebSocket.last!.serverOpen();
    expect(client.topicReady).toEqual({ ConnState: true });

    FakeWebSocket.last!.serverClose(1006);
    expect(client.topicReady).toEqual({});
  });

  it("marks a topic ready once its subscribe is on the wire", () => {
    // A topic is usable for rpcs as soon as its subscribe message has been
    // sent: both travel in order over one socket, so the server registers the
    // subscription before it reads the rpc. Data is a separate matter (Preview
    // pushes none at all).
    const client = new WebsocketManager();
    client.connect();
    FakeWebSocket.last!.serverOpen();

    client.sub("ConfigScan");
    expect(client.topicReady).toEqual({ ConnState: true, ConfigScan: true });
    expect(client.isTopicReady("ConfigScan")).toBe(true);
    expect(client.isTopicReady("Preview")).toBe(false);

    client.unsub("ConfigScan");
    expect(client.topicReady).toEqual({ ConnState: true });
    expect(client.topics).not.toHaveProperty("ConfigScan");
  });

  it("marks the re-subscribed topics ready on the new connection", () => {
    const client = new WebsocketManager();
    client.connect();
    FakeWebSocket.last!.serverOpen();
    client.sub("Preview");

    const ws = dropAndReconnect(1000);
    expect(client.isTopicReady("Preview")).toBe(false);

    ws.serverOpen();
    expect(lastSent(ws)).toEqual({ t: "Preview" });
    expect(client.isTopicReady("Preview")).toBe(true);
  });
});

describe("TestSubscriptionCount", () => {
  it("counts reference increments on repeated sub", () => {
    const client = new WebsocketManager();
    client.sub("ConfigScan");
    client.sub("ConfigScan");
    expect(client.subscriptions).toEqual({ ConfigScan: 2 });
  });

  it("does not send the sub message before the connection opens, but resubscribes on open", () => {
    const client = new WebsocketManager();
    client.sub("ConfigScan");
    expect(FakeWebSocket.last!.sent).toHaveLength(0);

    FakeWebSocket.last!.serverOpen();
    expect(FakeWebSocket.last!.sent).toHaveLength(1);
    expect(lastSent(FakeWebSocket.last!)).toEqual({ t: "ConfigScan" });
  });

  it("sends the sub message immediately when the connection is already open", () => {
    const client = new WebsocketManager();
    client.connect();
    FakeWebSocket.last!.serverOpen();

    client.sub("ConfigScan");
    expect(lastSent(FakeWebSocket.last!)).toEqual({ t: "ConfigScan" });
  });

  it("does not send sub for default subscriptions (already subscribed server-side)", () => {
    const client = new WebsocketManager();
    client.connect();
    FakeWebSocket.last!.serverOpen();

    client.sub("ConnState");
    expect(FakeWebSocket.last!.sent).toHaveLength(0);
    expect(client.subscriptions).toEqual({ ConnState: 1 });
  });

  it("decrements on unsub and sends unsub only when the count reaches zero", () => {
    const client = new WebsocketManager();
    client.connect();
    FakeWebSocket.last!.serverOpen();
    client.sub("ConfigScan");
    client.sub("ConfigScan");
    FakeWebSocket.last!.sent.length = 0;

    client.unsub("ConfigScan");
    expect(client.subscriptions).toEqual({ ConfigScan: 1 });
    expect(FakeWebSocket.last!.sent).toHaveLength(0);

    client.unsub("ConfigScan");
    expect(client.subscriptions).not.toHaveProperty("ConfigScan");
    expect(FakeWebSocket.last!.sent).toHaveLength(1);
    expect(lastSent(FakeWebSocket.last!)).toEqual({ t: "ConfigScan", o: "unsub" });
  });

  it("cleans up topic data when the last reference unsubscribes", () => {
    const client = new WebsocketManager();
    client.connect();
    FakeWebSocket.last!.serverOpen();
    client.sub("ConfigScan");
    FakeWebSocket.last!.serverMessage(JSON.stringify({ t: "ConfigScan", o: "full", v: ["a"] }));
    expect(client.topics.ConfigScan).toEqual(["a"]);

    client.unsub("ConfigScan");
    expect(client.topics).not.toHaveProperty("ConfigScan");
  });

  it("ignores unsub for default subscriptions", () => {
    const client = new WebsocketManager();
    client.connect();
    FakeWebSocket.last!.serverOpen();
    client.sub("ConnState");
    FakeWebSocket.last!.sent.length = 0;

    client.unsub("ConnState");
    expect(client.subscriptions).toEqual({ ConnState: 1 });
    expect(FakeWebSocket.last!.sent).toHaveLength(0);
  });

  it("sends unsub with forceSend even when other references remain", () => {
    const client = new WebsocketManager();
    client.connect();
    FakeWebSocket.last!.serverOpen();
    client.sub("ConfigScan");
    client.sub("ConfigScan");
    FakeWebSocket.last!.sent.length = 0;

    client.unsub("ConfigScan", true);
    expect(FakeWebSocket.last!.sent).toHaveLength(1);
    expect(lastSent(FakeWebSocket.last!)).toEqual({ t: "ConfigScan", o: "unsub" });
    // count kept, data kept: only the message was forced
    expect(client.subscriptions).toEqual({ ConfigScan: 1 });
  });

  it("unsubAll unsubscribes every topic", () => {
    const client = new WebsocketManager();
    client.connect();
    FakeWebSocket.last!.serverOpen();
    client.sub("ConfigScan");
    client.sub("Worker");

    FakeWebSocket.last!.sent.length = 0;
    client.unsubAll();
    expect(client.subscriptions).toEqual({});
    expect(FakeWebSocket.last!.sent).toHaveLength(2);
  });
});

describe("TestMessageDispatch", () => {
  it("answers server ping with a binary pong", () => {
    const client = new WebsocketManager();
    client.connect();
    FakeWebSocket.last!.serverOpen();

    FakeWebSocket.last!.serverMessage("ping");
    const pong = FakeWebSocket.last!.sent[FakeWebSocket.last!.sent.length - 1];
    expect(pong).toBeInstanceOf(ArrayBuffer);
    expect(decodeText(pong)).toBe("pong");
  });

  it("dispatches a successful rpc response to the registered callback", () => {
    const client = new WebsocketManager();
    client.connect();
    FakeWebSocket.last!.serverOpen();
    const onSuccess = vi.fn();
    const onError = vi.fn();
    client.registerRpcCall("id-1", { onSuccess, onError });

    FakeWebSocket.last!.serverMessage(JSON.stringify({ t: "ConnState", i: "id-1" }));
    expect(onSuccess).toHaveBeenCalledWith("id-1");
    expect(onError).not.toHaveBeenCalled();
  });

  it("dispatches an rpc error response to onError with the value as string", () => {
    const client = new WebsocketManager();
    client.connect();
    FakeWebSocket.last!.serverOpen();
    const onSuccess = vi.fn();
    const onError = vi.fn();
    client.registerRpcCall("id-2", { onSuccess, onError });

    FakeWebSocket.last!.serverMessage(JSON.stringify({ t: "ConnState", i: "id-2", v: "boom" }));
    expect(onError).toHaveBeenCalledWith("boom");
    expect(onSuccess).not.toHaveBeenCalled();
  });

  it("discards rpc responses without a registered callback", () => {
    const client = new WebsocketManager();
    client.connect();
    FakeWebSocket.last!.serverOpen();
    expect(() => {
      FakeWebSocket.last!.serverMessage(JSON.stringify({ t: "ConnState", i: "unknown-id" }));
    }).not.toThrow();
  });

  it("handles a batch of events in one message", () => {
    const client = new WebsocketManager();
    client.connect();
    FakeWebSocket.last!.serverOpen();

    FakeWebSocket.last!.serverMessage(
      JSON.stringify([
        { t: "ConnState", o: "full", v: { lang: "en-US" } },
        { t: "ConnState", o: "set", k: ["lang"], v: "zh-CN" },
      ]),
    );
    expect(client.topics.ConnState).toEqual({ lang: "zh-CN" });
  });

  it("does not throw on invalid json, logs it instead", () => {
    const client = new WebsocketManager();
    client.connect();
    FakeWebSocket.last!.serverOpen();
    const error = vi.spyOn(console, "error").mockImplementation(() => {});
    expect(() => {
      FakeWebSocket.last!.serverMessage("this is not json");
    }).not.toThrow();
    expect(error).toHaveBeenCalled();
    error.mockRestore();
  });

  it("logs non-binary text messages instead of throwing", () => {
    // Regression test: decode used to run outside the try
    // block, so a text frame (non-ArrayBuffer) reached TextDecoder.decode
    // and threw TypeError out of the event callback. Decode is now inside
    // the try block: the error is logged and the callback stays alive.
    const client = new TestClient();
    client.connect();
    FakeWebSocket.last!.serverOpen();
    const error = vi.spyOn(console, "error").mockImplementation(() => {});

    expect(() => {
      client.handleMessage({ data: "ping" } as MessageEvent);
    }).not.toThrow();
    expect(error).toHaveBeenCalled();
    error.mockRestore();
  });
});

describe("TestTopicDataEvents", () => {
  it("replaces the whole topic on full", () => {
    const client = new WebsocketManager();
    client.connect();
    FakeWebSocket.last!.serverOpen();

    const value = { lang: "en-US", config_name: "", mod_name: "", nav_name: "" };
    FakeWebSocket.last!.serverMessage(JSON.stringify({ t: "ConnState", o: "full", v: value }));
    expect(client.topics.ConnState).toEqual(value);
  });

  it("applies set with a key path via deepSet", () => {
    const client = new WebsocketManager();
    client.connect();
    FakeWebSocket.last!.serverOpen();
    FakeWebSocket.last!.serverMessage(JSON.stringify({ t: "ConnState", o: "full", v: { lang: "en-US" } }));

    FakeWebSocket.last!.serverMessage(JSON.stringify({ t: "ConnState", o: "set", k: ["lang"], v: "zh-CN" }));
    expect(client.topics.ConnState.lang).toBe("zh-CN");
  });

  it("creates intermediate objects when the topic data is undefined", () => {
    const client = new WebsocketManager();
    client.connect();
    FakeWebSocket.last!.serverOpen();

    FakeWebSocket.last!.serverMessage(JSON.stringify({ t: "ConnState", o: "set", k: ["a", "b"], v: 1 }));
    expect(client.topics.ConnState).toEqual({ a: { b: 1 } });
  });

  it("applies del with a key path via deepDel", () => {
    const client = new WebsocketManager();
    client.connect();
    FakeWebSocket.last!.serverOpen();
    FakeWebSocket.last!.serverMessage(
      JSON.stringify({ t: "ConnState", o: "full", v: { lang: "en-US", nav_name: "overview" } }),
    );

    FakeWebSocket.last!.serverMessage(JSON.stringify({ t: "ConnState", o: "del", k: ["nav_name"] }));
    expect(client.topics.ConnState).toEqual({ lang: "en-US" });
  });

  it("defaults the operation to add and replaces the topic when keys are empty", () => {
    const client = new WebsocketManager();
    client.connect();
    FakeWebSocket.last!.serverOpen();

    FakeWebSocket.last!.serverMessage(JSON.stringify({ t: "ConnState", v: { lang: "ja-JP" } }));
    expect(client.topics.ConnState).toEqual({ lang: "ja-JP" });
  });

  it("drops the topic data on a root del", () => {
    // The server states the topic has no data: a rebind that yields no
    // snapshot (e.g. a config switched to a mod without navigation data)
    // must not leave the previous source's view on screen, and nothing
    // else would replace it until the next rebind. The client returns to
    // its state before the first full event.
    const client = new WebsocketManager();
    client.connect();
    FakeWebSocket.last!.serverOpen();
    client.sub("ConfigNav");

    FakeWebSocket.last!.serverMessage(JSON.stringify({ t: "ConfigNav", o: "full", v: { main: { card: {} } } }));
    expect(client.topics.ConfigNav).toEqual({ main: { card: {} } });

    FakeWebSocket.last!.serverMessage(JSON.stringify({ t: "ConfigNav", o: "del" }));
    expect(client.topics.ConfigNav).toBeUndefined();
  });

  it("discards events for topics the client is not subscribed to", () => {
    const client = new WebsocketManager();
    client.connect();
    FakeWebSocket.last!.serverOpen();

    FakeWebSocket.last!.serverMessage(JSON.stringify({ t: "NoSuchTopic", o: "full", v: 1 }));
    expect(client.topics).not.toHaveProperty("NoSuchTopic");
  });

  it("recovers from null topic data when a path event arrives", () => {
    // Regression test: a root set to null used to make
    // every later path set/add silently fail — deepSet(null, ...) threw
    // TypeError which onMessage caught and logged. Path events now reset
    // non-object topic data to an empty container before applying.
    const client = new WebsocketManager();
    client.connect();
    FakeWebSocket.last!.serverOpen();
    const error = vi.spyOn(console, "error").mockImplementation(() => {});

    FakeWebSocket.last!.serverMessage(JSON.stringify({ t: "ConnState", o: "set", k: [], v: null }));
    expect(client.topics.ConnState).toBeNull();

    FakeWebSocket.last!.serverMessage(JSON.stringify({ t: "ConnState", o: "set", k: ["lang"], v: "zh-CN" }));
    expect(client.topics.ConnState).toEqual({ lang: "zh-CN" });
    expect(error).not.toHaveBeenCalled();
    error.mockRestore();
  });

  it("recovers from scalar topic data when a path event arrives", () => {
    const client = new WebsocketManager();
    client.connect();
    FakeWebSocket.last!.serverOpen();
    const error = vi.spyOn(console, "error").mockImplementation(() => {});

    FakeWebSocket.last!.serverMessage(JSON.stringify({ t: "ConnState", o: "set", k: [], v: 42 }));
    expect(client.topics.ConnState).toBe(42);

    FakeWebSocket.last!.serverMessage(JSON.stringify({ t: "ConnState", o: "add", k: ["x"], v: 1 }));
    expect(client.topics.ConnState).toEqual({ x: 1 });
    expect(error).not.toHaveBeenCalled();
    error.mockRestore();
  });

  it("ignores del path events when the topic data is not an object", () => {
    const client = new WebsocketManager();
    client.connect();
    FakeWebSocket.last!.serverOpen();
    const error = vi.spyOn(console, "error").mockImplementation(() => {});

    FakeWebSocket.last!.serverMessage(JSON.stringify({ t: "ConnState", o: "set", k: [], v: null }));
    FakeWebSocket.last!.serverMessage(JSON.stringify({ t: "ConnState", o: "del", k: ["a", "b"] }));
    expect(client.topics.ConnState).toBeNull();
    expect(error).not.toHaveBeenCalled();
    error.mockRestore();
  });
});

describe("TestScrollTopic", () => {
  it("initializes the scroll topic cache on sub", () => {
    const client = new WebsocketManager();
    expect(client.topics).not.toHaveProperty("Log");
    client.sub("Log");
    expect(client.topics.Log).toEqual([]);
  });

  it("buffers add events and flushes them", () => {
    const client = new WebsocketManager();
    client.connect();
    FakeWebSocket.last!.serverOpen();
    client.sub("Log");

    FakeWebSocket.last!.serverMessage(JSON.stringify({ t: "Log", o: "add", v: { line: 1 } }));
    // buffered, not yet applied
    expect(client.topics.Log).toEqual([]);

    vi.advanceTimersByTime(0);
    expect(client.topics.Log).toEqual([{ line: 1 }]);
  });

  it("flushes immediately when the buffer exceeds 50 events", () => {
    const client = new WebsocketManager();
    client.connect();
    FakeWebSocket.last!.serverOpen();
    client.sub("Log");

    const events = Array.from({ length: 51 }, (_, i) => ({ t: "Log", o: "add", v: { line: i } }));
    FakeWebSocket.last!.serverMessage(JSON.stringify(events));
    expect(client.topics.Log).toHaveLength(51);
  });

  it("truncates to the max length of 500, keeping the newest lines", () => {
    const client = new WebsocketManager();
    client.connect();
    FakeWebSocket.last!.serverOpen();
    client.sub("Log");

    const full = Array.from({ length: 500 }, (_, i) => ({ t: "Log", o: "add", v: { line: i } }));
    FakeWebSocket.last!.serverMessage(JSON.stringify(full));
    expect(client.topics.Log).toHaveLength(500);

    const tail = Array.from({ length: 10 }, (_, i) => ({ t: "Log", o: "add", v: { line: 500 + i } }));
    FakeWebSocket.last!.serverMessage(JSON.stringify(tail));
    vi.advanceTimersByTime(0);

    expect(client.topics.Log).toHaveLength(500);
    expect(client.topics.Log[0]).toEqual({ line: 10 });
    expect(client.topics.Log[499]).toEqual({ line: 509 });
  });

  it("replaces the whole log on full", () => {
    const client = new WebsocketManager();
    client.connect();
    FakeWebSocket.last!.serverOpen();
    client.sub("Log");

    FakeWebSocket.last!.serverMessage(
      JSON.stringify({ t: "Log", o: "full", v: [{ line: "fresh" }, { line: "history" }] }),
    );
    vi.advanceTimersByTime(0);
    expect(client.topics.Log).toEqual([{ line: "fresh" }, { line: "history" }]);
  });

  it("resets to an empty array when full carries a non-array value", () => {
    const client = new WebsocketManager();
    client.connect();
    FakeWebSocket.last!.serverOpen();
    client.sub("Log");
    FakeWebSocket.last!.serverMessage(JSON.stringify({ t: "Log", o: "add", v: { line: 1 } }));
    vi.advanceTimersByTime(0);
    expect(client.topics.Log).toHaveLength(1);

    FakeWebSocket.last!.serverMessage(JSON.stringify({ t: "Log", o: "full", v: null }));
    vi.advanceTimersByTime(0);
    expect(client.topics.Log).toEqual([]);
  });

  it("clears the log on a root del", () => {
    const client = new WebsocketManager();
    client.connect();
    FakeWebSocket.last!.serverOpen();
    client.sub("Log");
    FakeWebSocket.last!.serverMessage(JSON.stringify({ t: "Log", o: "add", v: { line: 1 } }));
    vi.advanceTimersByTime(0);
    expect(client.topics.Log).toHaveLength(1);

    FakeWebSocket.last!.serverMessage(JSON.stringify({ t: "Log", o: "del" }));
    vi.advanceTimersByTime(0);
    expect(client.topics.Log).toEqual([]);

    // A keyed del is not a clear: it must not touch the buffered log
    FakeWebSocket.last!.serverMessage(JSON.stringify({ t: "Log", o: "add", v: { line: 2 } }));
    vi.advanceTimersByTime(0);
    FakeWebSocket.last!.serverMessage(JSON.stringify({ t: "Log", o: "del", k: ["line"] }));
    vi.advanceTimersByTime(0);
    expect(client.topics.Log).toEqual([{ line: 2 }]);
  });
});

describe("TestReconnect", () => {
  it("backs off exponentially on consecutive failures: 1s, 2s, 4s, 8s, 16s", () => {
    const client = new WebsocketManager();
    client.connect();
    FakeWebSocket.last!.serverOpen();

    // Each reconnect attempt is created but never opens, so the backoff
    // counter keeps growing across the five attempts.
    let expectedInstances = 1;
    for (const delay of [1000, 2000, 4000, 8000, 16000]) {
      FakeWebSocket.last!.serverClose(1006);
      vi.advanceTimersByTime(delay - 1);
      expect(FakeWebSocket.instances).toHaveLength(expectedInstances); // not reconnected yet
      vi.advanceTimersByTime(1);
      expectedInstances += 1;
      expect(FakeWebSocket.instances).toHaveLength(expectedInstances);
    }
  });

  it("stops after 5 failed attempts and invalidates all data", () => {
    const client = new WebsocketManager();
    client.connect();
    FakeWebSocket.last!.serverOpen();

    // 5 consecutive failures without a successful open: each reconnect
    // is created but never opens, so the backoff counter keeps growing.
    for (const [index, delay] of [1000, 2000, 4000, 8000, 16000].entries()) {
      FakeWebSocket.last!.serverClose(1006);
      vi.advanceTimersByTime(delay);
      expect(FakeWebSocket.instances).toHaveLength(index + 2);
    }

    expect(invalidateAll).not.toHaveBeenCalled();
    const count = FakeWebSocket.instances.length;
    // The 6th failure hits the attempt cap: no new socket, data invalidated.
    FakeWebSocket.last!.serverClose(1006);
    vi.advanceTimersByTime(60000);

    expect(FakeWebSocket.instances).toHaveLength(count);
    expect(invalidateAll).toHaveBeenCalledTimes(1);
  });

  it("resets the backoff sequence after a successful reconnect", () => {
    const client = new WebsocketManager();
    client.connect();
    FakeWebSocket.last!.serverOpen();

    FakeWebSocket.last!.serverClose(1006);
    vi.advanceTimersByTime(1000);
    FakeWebSocket.last!.serverOpen();

    // The next backoff restarts at 1s instead of continuing at 2s.
    FakeWebSocket.last!.serverClose(1006);
    vi.advanceTimersByTime(1000);
    expect(FakeWebSocket.instances).toHaveLength(3);
  });

  it("keeps topic data on a normal close and clears topicReady", () => {
    const client = new WebsocketManager();
    client.connect();
    FakeWebSocket.last!.serverOpen();
    FakeWebSocket.last!.serverMessage(JSON.stringify({ t: "ConnState", o: "full", v: { lang: "en-US" } }));

    FakeWebSocket.last!.serverClose(1000);
    expect(client.topics.ConnState).toEqual({ lang: "en-US" });
    expect(client.topicReady).toEqual({});
  });

  it("drops the previous session's topic data when the reconnect opens", () => {
    // A reconnect may land on a NEW backend session (a graceful restart or a
    // crash recovery rebuilds the backend process): its topics only push a
    // full snapshot when they HAVE data, so the stale value of the old
    // session would otherwise stay forever (e.g. a restart phase stuck at
    // 'shutting-down', workers stuck at 'restarting').
    const client = new WebsocketManager();
    client.connect();
    FakeWebSocket.last!.serverOpen();
    client.sub("Restart");
    FakeWebSocket.last!.serverMessage(JSON.stringify({ t: "Restart", o: "full", v: { phase: "shutting-down" } }));
    expect(client.topics.Restart).toEqual({ phase: "shutting-down" });

    const ws = dropAndReconnect(1000);
    // kept while the connection is down: the page shows its state instead of
    // flashing empty for the whole outage
    expect(client.topics.Restart).toEqual({ phase: "shutting-down" });

    ws.serverOpen();
    // dropped once the connection is back, then refilled by the new session
    expect(client.topics.Restart).toBeUndefined();
    expect(lastSent(ws)).toEqual({ t: "Restart" });
    ws.serverMessage(JSON.stringify({ t: "Restart", o: "full", v: { phase: "resuming" } }));
    expect(client.topics.Restart).toEqual({ phase: "resuming" });
  });

  it("redirects to login and clears data when the session really ended (probe 401)", async () => {
    const client = new WebsocketManager();
    client.connect();
    FakeWebSocket.last!.serverOpen();
    FakeWebSocket.last!.serverMessage(JSON.stringify({ t: "ConnState", o: "full", v: { lang: "en-US" } }));

    FakeWebSocket.last!.serverClose(4001);
    await vi.advanceTimersByTimeAsync(0);
    expect(goto).toHaveBeenCalledWith("/auth", { replaceState: true });
    expect(sessionNotice.value).toEqual({ kind: "expired", error: null });
    expect(client.topics).toEqual({});
    expect(client.topicReady).toEqual({});
  });

  it("leaves for the login page at once on the explicit auth-failure signal", async () => {
    // The backend closes with WS_CLOSE_AUTH_FAILED + WS_CLOSE_AUTH_FAILED_REASON
    // when it refuses the credentials. That message is a verdict, not a hint:
    // no probe, no retry, the session goes to the login page right away.
    const client = new WebsocketManager();
    client.connect();
    FakeWebSocket.last!.serverOpen();
    FakeWebSocket.last!.serverMessage(JSON.stringify({ t: "ConnState", o: "full", v: { lang: "en-US" } }));

    FakeWebSocket.last!.serverClose(4001, "alasio:auth-failed");
    await vi.advanceTimersByTimeAsync(0);

    expect(goto).toHaveBeenCalledWith("/auth", { replaceState: true });
    expect(routeState.public).toBe(true);
    expect(sessionNotice.value).toEqual({ kind: "expired", error: null });
    expect(client.topics).toEqual({});
    // The backend already said why: nothing was asked over HTTP.
    expect(vi.mocked(globalThis.fetch)).not.toHaveBeenCalled();
  });

  it("probes the session when the refusal carries another reason", async () => {
    // An older backend (or any intermediary that drops the close reason)
    // keeps working: a refusal without the explicit signal only ends the
    // session when the login layer confirms it over HTTP.
    probeStatus = 401;
    const client = new WebsocketManager();
    client.connect();
    FakeWebSocket.last!.serverOpen();

    FakeWebSocket.last!.serverClose(4001, "Login required");
    await vi.advanceTimersByTimeAsync(0);

    expect(vi.mocked(globalThis.fetch)).toHaveBeenCalled();
    expect(goto).toHaveBeenCalledWith("/auth", { replaceState: true });
  });

  it("keeps the page and reconnects when the session is still valid (probe 200)", async () => {
    // A refused handshake is not a verdict on the session: the login layer
    // is asked over HTTP, and a 200 means the refusal was transient (the
    // backend was still starting after a restart, an old process refused
    // the connection while it was shutting down...). The page must survive
    // it: route, topic data and queued messages all stay.
    probeStatus = 200;
    const client = new WebsocketManager();
    client.connect();
    FakeWebSocket.last!.serverOpen();
    client.sub("ConfigScan");
    FakeWebSocket.last!.serverMessage(JSON.stringify({ t: "ConfigScan", o: "full", v: { a: 1 } }));

    const created = FakeWebSocket.instances.length;
    FakeWebSocket.last!.serverClose(4001);
    await vi.advanceTimersByTimeAsync(0);

    expect(goto).not.toHaveBeenCalled();
    expect(routeState.public).toBe(false);
    // The session's data is kept (the next open replaces it, as on any
    // dropped connection).
    expect(client.topics.ConfigScan).toEqual({ a: 1 });

    // The connection is taken back with the regular backoff, and the
    // subscription is re-established on the new connection.
    vi.advanceTimersByTime(1000);
    expect(FakeWebSocket.instances).toHaveLength(created + 1);
    FakeWebSocket.last!.serverOpen();
    expect(client.connectionState).toBe("open");
    expect(lastSent(FakeWebSocket.last!)).toEqual({ t: "ConfigScan" });
    client.disconnect();
  });

  it("keeps the page while the backend cannot be reached, then reconnects", async () => {
    // The restart window: the probe cannot reach a backend at all
    // (inconclusive), so nothing is thrown away and the question is asked
    // again later. The first conclusive answer takes the connection back —
    // however long the outage lasted.
    probeStatus = 0;
    const client = new WebsocketManager();
    client.connect();
    FakeWebSocket.last!.serverOpen();

    const created = FakeWebSocket.instances.length;
    FakeWebSocket.last!.serverClose(4001);
    await vi.advanceTimersByTimeAsync(0);

    expect(goto).not.toHaveBeenCalled();
    expect(routeState.public).toBe(false);
    expect(FakeWebSocket.instances).toHaveLength(created);

    // The probe retries with a backoff...
    const probes = vi.mocked(globalThis.fetch).mock.calls.length;
    await vi.advanceTimersByTimeAsync(3000);
    expect(vi.mocked(globalThis.fetch).mock.calls.length).toBeGreaterThan(probes);
    expect(goto).not.toHaveBeenCalled();

    // ... and a valid session reconnects the client.
    probeStatus = 200;
    await vi.advanceTimersByTimeAsync(30000);
    expect(goto).not.toHaveBeenCalled();
    expect(FakeWebSocket.instances.length).toBeGreaterThan(created);
    expect(routeState.public).toBe(false);
    client.disconnect();
  });

  it("abandons a handshake that never answers and retries", () => {
    // A backend restart can leave a connection stranded in the backlog of
    // the process that is exiting: the browser never times a handshake out
    // on its own, so the client would wait in "connecting" forever and
    // never schedule a retry.
    const client = new WebsocketManager();
    client.connect();
    const stuck = FakeWebSocket.last!;
    expect(client.connectionState).toBe("connecting");

    vi.advanceTimersByTime(15_000);
    expect(stuck.readyState).toBe(FakeWebSocket.CLOSED);
    expect(client.connectionState).toBe("closed");

    // The regular retry path takes over.
    vi.advanceTimersByTime(1000);
    expect(FakeWebSocket.instances).toHaveLength(2);
    FakeWebSocket.last!.serverOpen();
    expect(client.connectionState).toBe("open");
    client.disconnect();
  });

  it("does not open a new connection after an auth failure", async () => {
    // The session was rejected (4001): reconnecting with the same invalid
    // credentials can only be rejected again, and a page that keeps
    // replaying its rpcs would revive the connection on every open (the
    // default subscription is marked ready on open, which is the exact
    // signal resilient rpcs wait for). That loop makes the auth-failure
    // navigation unreachable: connect -> 4001 -> goto -> replay -> connect.
    const client = new WebsocketManager();
    client.connect();
    FakeWebSocket.last!.serverOpen();
    client.sub("ConnState");
    client.registerRpcCall("rpc-1", { onSuccess: vi.fn(), onError: vi.fn() });

    FakeWebSocket.last!.serverClose(4001);
    await vi.advanceTimersByTimeAsync(0);

    expect(goto).toHaveBeenCalledWith("/auth", { replaceState: true });
    // The session is rejected: the client refuses to connect until the
    // login page has taken over.
    expect(routeState.public).toBe(true);
    // The pending rpc is dropped right away: its timeout callback only
    // toasts while the call is still registered, so the login page is not
    // buried under a pile of stale error toasts.
    expect(client.hasRpcCall("rpc-1")).toBe(false);

    const created = FakeWebSocket.instances.length;
    // A resilient rpc replays its last call (LangSelector and the config
    // layout do this on every reconnect).
    client.sendRaw({ t: "ConnState", o: "rpc", f: "set_lang", v: { lang: "en-US" }, i: "rpc-2" });
    // A component that mounts during the navigation subscribes too.
    client.sub("ConfigScan");
    // And no timer resurrects the connection later on.
    vi.advanceTimersByTime(60_000);
    expect(FakeWebSocket.instances).toHaveLength(created);

    // The rejected session is over: once the login page tears the client
    // down and a new private session connects, no stale message from the
    // dead session may be replayed.
    client.disconnect();
    routeState.public = false;
    client.connect();
    FakeWebSocket.last!.serverOpen();
    // The next session connects normally and carries nothing over from the
    // dead one.
    expect(client.connectionState).toBe("open");
    expect(FakeWebSocket.last!.sent).toHaveLength(0);
  });

  it("invalidates all data on other 4xxx close codes", () => {
    const client = new WebsocketManager();
    client.connect();
    FakeWebSocket.last!.serverOpen();
    FakeWebSocket.last!.serverMessage(JSON.stringify({ t: "ConnState", o: "full", v: { lang: "en-US" } }));

    FakeWebSocket.last!.serverClose(4003);
    expect(invalidateAll).toHaveBeenCalledTimes(1);
    expect(client.topics).toEqual({});
  });

  it("reconnects on close code 4002 without goto or invalidateAll", () => {
    // 4002 = electron token rotated and evicted: standard reconnect only
    // (red line: 4002 never refreshes the page).
    const client = new WebsocketManager();
    client.connect();
    FakeWebSocket.last!.serverOpen();
    FakeWebSocket.last!.serverMessage(JSON.stringify({ t: "ConnState", o: "full", v: { lang: "en-US" } }));

    FakeWebSocket.last!.serverClose(4002);
    expect(goto).not.toHaveBeenCalled();
    expect(invalidateAll).not.toHaveBeenCalled();
    // topic data kept (only readiness cleared), reconnect scheduled
    expect(client.topics.ConnState).toEqual({ lang: "en-US" });
    expect(client.topicReady).toEqual({});
    vi.advanceTimersByTime(1000);
    expect(FakeWebSocket.instances).toHaveLength(2);
  });

  it("renews the electron token when the server sends the renew control message", async () => {
    // The control message { t: "auth", o: "full", v: "renew" } must
    // trigger a renewal and never touch topic state.
    const { renewalCoordinator } = await import("./client.svelte");
    const renewSpy = vi.spyOn(renewalCoordinator, "renew").mockReturnValue(Promise.resolve(true));

    const client = new WebsocketManager();
    client.connect();
    FakeWebSocket.last!.serverOpen();
    FakeWebSocket.last!.serverMessage(JSON.stringify({ t: "auth", o: "full", v: "renew" }));

    expect(renewSpy).toHaveBeenCalledTimes(1);
    // no topic state was created for the control topic
    expect(client.topics).toEqual({});
    renewSpy.mockRestore();
  });
});

describe("TestMessageQueue", () => {
  it("queues messages sent while disconnected and replays them on open", () => {
    const client = new WebsocketManager();
    client.sendRaw({ t: "ConfigScan" });
    expect(FakeWebSocket.last!.sent).toHaveLength(0);

    FakeWebSocket.last!.serverOpen();
    expect(FakeWebSocket.last!.sent).toHaveLength(1);
    expect(lastSent(FakeWebSocket.last!)).toEqual({ t: "ConfigScan" });
  });

  it("resubscribes active subscriptions after reconnect", () => {
    const client = new WebsocketManager();
    client.connect();
    FakeWebSocket.last!.serverOpen();
    client.sub("ConfigScan");
    expect(lastSent(FakeWebSocket.last!)).toEqual({ t: "ConfigScan" });

    dropAndReconnect(1000).serverOpen();
    expect(lastSent(FakeWebSocket.last!)).toEqual({ t: "ConfigScan" });
  });

  it("sends the subscription before the messages that waited for the connection", () => {
    // An rpc of a topic whose subscribe is still on its way would be rejected
    // with "Cannot do RPC before subscribing topic".
    const client = new WebsocketManager();
    client.sub("Preview");
    client.sendRaw({ t: "Preview", o: "rpc", f: "preview_start", v: {}, i: "rpc-1" });

    FakeWebSocket.last!.serverOpen();
    expect(FakeWebSocket.last!.sent.map(parseSent)).toEqual([
      { t: "Preview" },
      { t: "Preview", o: "rpc", f: "preview_start", v: {}, i: "rpc-1" },
    ]);
  });

  it("serializes the payload with the exact protocol shape", () => {
    const client = new WebsocketManager();
    client.sendRaw({ t: "ConfigScan", o: "rpc", f: "config_add", v: { name: "a" }, i: "rpc-1" });
    FakeWebSocket.last!.serverOpen();
    expect(decodeText(FakeWebSocket.last!.sent[0] as ArrayBuffer)).toBe(
      '{"t":"ConfigScan","o":"rpc","f":"config_add","v":{"name":"a"},"i":"rpc-1"}',
    );
  });
});

describe("TestDisconnectedPageRecovery", () => {
  /** Drives the client through a full outage: the retries run out. */
  function exhaustRetries() {
    for (const delay of [1000, 2000, 4000, 8000, 16000]) {
      FakeWebSocket.last!.serverClose(1006);
      vi.advanceTimersByTime(delay);
    }
    // The sixth failure hits the attempt cap: the page is invalidated and the
    // client stops trying on its own.
    FakeWebSocket.last!.serverClose(1006);
    expect(invalidateAll).toHaveBeenCalled();
    expect(FakeWebSocket.last!.readyState).toBe(FakeWebSocket.CLOSED);
  }

  it("does not let the last page's unsub kill the subscription of the page the retry re-mounts", () => {
    // The disconnected page unmounts its topic subscribers while the client
    // is still offline. The unsub has nothing to cancel on a connection that
    // is not open, and queuing it made it arrive after the subscribe of the
    // page the retry button re-mounts: the fresh subscription was dropped
    // server-side, and the next rpc failed with "Cannot do RPC before
    // subscribing topic".
    const client = new WebsocketManager();
    client.connect();
    FakeWebSocket.last!.serverOpen();
    client.sub("Preview");
    expect(lastSent(FakeWebSocket.last!)).toEqual({ t: "Preview" });

    exhaustRetries();
    const created = FakeWebSocket.instances.length;

    client.unsub("Preview");
    // Leaving the page does not start a connection attempt on its own.
    expect(FakeWebSocket.instances).toHaveLength(created);
    expect(client.subscriptions).toEqual({});

    // The user clicks retry before the connection is back: the page mounts
    // and subscribes again, then the connection opens.
    client.sub("Preview");
    FakeWebSocket.last!.serverOpen();

    expect(FakeWebSocket.last!.sent.map(parseSent)).toEqual([{ t: "Preview" }]);
  });
});

// Answer of the default session probe (it asks 'GET /api/auth/renew') for
// the tests below: refused unless a test says otherwise, so no test ever
// reaches the network.
let probeStatus = 401;

beforeEach(() => {
  vi.useFakeTimers();
  // Route the animation-frame flush of scroll topics through a fake
  // timer so vi.advanceTimersByTime controls it.
  vi.stubGlobal("requestAnimationFrame", (cb: FrameRequestCallback) => {
    setTimeout(() => cb(0), 0);
    return 0;
  });
  probeStatus = 401;
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => {
      if (probeStatus === 0) {
        // Unreachable backend (the restart window).
        throw new TypeError("Failed to fetch");
      }
      return new Response(null, { status: probeStatus });
    }),
  );
  FakeWebSocket.reset();
  vi.clearAllMocks();
  clearSessionNotice();
  // Most tests drive the connection machinery directly; default to a
  // private (non-public) route, tests for the public-route guard
  // override it.
  routeState.public = false;
});

afterEach(() => {
  vi.useRealTimers();
});
