import { render, screen } from "@testing-library/react";
import { App } from "./App";

describe("App", () => {
  it("shows the workbench title", () => {
    render(<App />);
    expect(screen.getByRole("heading", { name: "P2P Control Tower" })).toBeTruthy();
  });
});
