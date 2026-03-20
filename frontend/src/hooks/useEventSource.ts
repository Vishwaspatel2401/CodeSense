import { useCallback, useEffect, useRef, useState } from "react";
import type { StreamEventPayload } from "@/types";

/**
 * Subscribe to backend SSE. requestId null = all jobs (dashboard).
 */
export function useJobEventStream(requestId: string | null) {
  const [events, setEvents] = useState<StreamEventPayload[]>([]);
  const [connected, setConnected] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const esRef = useRef<EventSource | null>(null);

  const clear = useCallback(() => setEvents([]), []);

  useEffect(() => {
    const qs =
      requestId && requestId.length > 0
        ? `?request_id=${encodeURIComponent(requestId)}`
        : "";
    const url = `/events/stream${qs}`;
    const es = new EventSource(url);
    esRef.current = es;
    setError(null);
    setConnected(false);

    es.onopen = () => setConnected(true);
    es.onerror = () => {
      setConnected(false);
      setError("SSE connection error (is the API running on :8000?)");
    };
    es.onmessage = (e) => {
      try {
        const payload = JSON.parse(e.data) as StreamEventPayload;
        setEvents((prev) => {
          const next = [...prev, payload];
          const cap = 400;
          return next.length > cap ? next.slice(-cap) : next;
        });
      } catch {
        /* ignore */
      }
    };

    return () => {
      es.close();
      esRef.current = null;
    };
  }, [requestId]);

  return { events, connected, error, clear };
}
