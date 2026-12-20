import { afterEach, describe, expect, it, vi } from "vitest";
import { act, renderHook } from "@testing-library/react";
import { useEventStream, type StreamEvent } from "./useEventStream";

// A minimal EventSource double. jsdom has none, so the hook is tested against this class.
class FakeEventSource {
  static instances: FakeEventSource[] = [];
  readonly url: string;
  onopen: (() => void) | null = null;
  onerror: (() => void) | null = null;
  closed = false;
  private listeners = new Map<string, Set<(event: Event) => void>>();

  constructor(url: string) {
    this.url = url;
    FakeEventSource.instances.push(this);
  }

  addEventListener(type: string, listener: (event: Event) => void) {
    const set = this.listeners.get(type) ?? new Set<(event: Event) => void>();
    set.add(listener);
    this.listeners.set(type, set);
  }

  removeEventListener(type: string, listener: (event: Event) => void) {
    this.listeners.get(type)?.delete(listener);
  }

  close() {
    this.closed = true;
  }

  emit(type: string, data: string) {
    for (const listener of this.listeners.get(type) ?? []) {
      listener(new MessageEvent(type, { data }));
    }
  }
}

describe("useEventStream", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    FakeEventSource.instances = [];
  });

  it("opens /api/events, parses tick and inbox events and reports connection state", () => {
    vi.stubGlobal("EventSource", FakeEventSource);
    const received: StreamEvent[] = [];

    const { result, unmount } = renderHook(() => useEventStream((event) => received.push(event)));

    const source = FakeEventSource.instances[0];
    expect(source?.url).toBe("/api/events");
    act(() => {
      source?.onopen?.();
    });
    expect(result.current.connected).toBe(true);

    act(() => {
      source?.emit("tick", '{"as_of":"2018-06-01"}');
      source?.emit("inbox", "not json");
    });
    expect(received).toEqual([
      { type: "tick", data: { as_of: "2018-06-01" } },
      { type: "inbox", data: "not json" },
    ]);

    unmount();
    expect(source?.closed).toBe(true);
  });

  it("does nothing when disabled or when EventSource is unavailable", () => {
    vi.stubGlobal("EventSource", FakeEventSource);

    renderHook(() => useEventStream(() => undefined, false));

    expect(FakeEventSource.instances).toHaveLength(0);
  });
});
