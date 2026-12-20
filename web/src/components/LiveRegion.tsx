import { createContext, useCallback, useContext, useState, type ReactNode } from "react";

// One polite live region for the whole app. SSE changes are announced here, so screen readers hear
// "Inbox updated" without the focus moving. The region is visually hidden, not display:none.

type Announce = (message: string) => void;

const AnnounceContext = createContext<Announce>(() => undefined);

interface Announcement {
  text: string;
  seq: number;
}

export function LiveRegionProvider({ children }: { children: ReactNode }) {
  const [announcement, setAnnouncement] = useState<Announcement>({ text: "", seq: 0 });

  const announce = useCallback<Announce>((message) => {
    setAnnouncement((previous) => ({ text: message, seq: previous.seq + 1 }));
  }, []);

  return (
    <AnnounceContext.Provider value={announce}>
      {children}
      <div aria-live="polite" aria-atomic="true" className="sr-only" data-testid="live-region">
        {announcement.text}
      </div>
    </AnnounceContext.Provider>
  );
}

export function useAnnounce(): Announce {
  return useContext(AnnounceContext);
}
