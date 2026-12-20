import { useEffect, useRef, useState } from "react";

// Server-sent events from GET /api/events (W8). The browser opens one EventSource; the browser
// reconnects on its own after a drop. Event names are `tick` (clock or logic run finished),
// `inbox` (triage or group change) and a heartbeat comment that needs no handler.

export type StreamEventType = "tick" | "inbox";

export interface StreamEvent {
  type: StreamEventType;
  data: unknown;
}

export interface EventStreamState {
  connected: boolean;
}

const EVENT_NAMES: readonly StreamEventType[] = ["tick", "inbox"];

function parseData(raw: string): unknown {
  try {
    return JSON.parse(raw) as unknown;
  } catch {
    return raw;
  }
}

export function useEventStream(
  onEvent: (event: StreamEvent) => void,
  enabled = true,
  url = "/api/events",
): EventStreamState {
  const [connected, setConnected] = useState(false);

  // Keep the latest handler in a ref so a re-render does not reopen the stream.
  const handlerRef = useRef(onEvent);
  useEffect(() => {
    handlerRef.current = onEvent;
  });

  useEffect(() => {
    if (!enabled || typeof EventSource === "undefined") {
      return undefined;
    }
    const source = new EventSource(url);

    source.onopen = () => {
      setConnected(true);
    };
    source.onerror = () => {
      setConnected(false);
    };

    const listeners = EVENT_NAMES.map((type) => {
      const listener = (message: Event) => {
        const data = message instanceof MessageEvent ? parseData(String(message.data)) : undefined;
        handlerRef.current({ type, data });
      };
      source.addEventListener(type, listener);
      return { type, listener };
    });

    return () => {
      for (const { type, listener } of listeners) {
        source.removeEventListener(type, listener);
      }
      source.close();
      setConnected(false);
    };
  }, [enabled, url]);

  return { connected };
}
