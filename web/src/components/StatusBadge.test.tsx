import { describe, expect, it } from "vitest";
import { render, screen } from "@testing-library/react";
import { StatusBadge, bandTone, severityTone } from "./StatusBadge";
import { LiveRegionProvider, useAnnounce } from "./LiveRegion";
import { fireEvent } from "@testing-library/react";

describe("StatusBadge", () => {
  it("always shows the text, with the tone as a class", () => {
    render(<StatusBadge label="Severity HIGH" tone="danger" />);

    const badge = screen.getByText("Severity HIGH");
    expect(badge.className).toContain("badge-danger");
  });

  it("maps severities and risk bands to tones", () => {
    expect(severityTone("CRITICAL")).toBe("danger");
    expect(severityTone("medium")).toBe("warning");
    expect(severityTone("LOW")).toBe("info");
    expect(severityTone("unknown")).toBe("neutral");
    expect(bandTone("RED")).toBe("danger");
    expect(bandTone("GREEN")).toBe("success");
    expect(bandTone(null)).toBe("neutral");
  });
});

function Announcer({ message }: { message: string }) {
  const announce = useAnnounce();
  return (
    <button type="button" onClick={() => { announce(message); }}>
      Announce
    </button>
  );
}

describe("LiveRegion", () => {
  it("puts announcements into one polite live region", () => {
    render(
      <LiveRegionProvider>
        <Announcer message="Inbox updated." />
      </LiveRegionProvider>,
    );

    fireEvent.click(screen.getByRole("button", { name: "Announce" }));

    const region = screen.getByTestId("live-region");
    expect(region.getAttribute("aria-live")).toBe("polite");
    expect(region.textContent).toBe("Inbox updated.");
  });
});
