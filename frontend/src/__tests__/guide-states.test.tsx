import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { api, type GridChannel } from "../api/tablo";
import { GuideGridView } from "../components/GuideGridView";

async function* rows(...channels: GridChannel[]) { yield* channels; }

const hour = 3600_000;
const channel: GridChannel = {
  identifier: "c1", call_sign: "WABC", major: 2, minor: 1, network: "ABC", kind: "ota",
  display_name: "ABC", logo_url: null,
  airings: [
    { title: "On now", description: null, start: new Date(Date.now() - 60_000).toISOString(), duration: 7200 },
    { title: "Much later", description: null, start: new Date(Date.now() + 9 * hour).toISOString(), duration: 3600 },
  ],
};

describe("GuideGridView", () => {
  afterEach(() => { cleanup(); vi.restoreAllMocks(); });

  it("offers a retry when loading fails, and recovers", async () => {
    vi.spyOn(console, "error").mockImplementation(() => {});
    const stream = vi.spyOn(api, "guideGridStream")
      .mockImplementationOnce(() => { throw new Error("502"); })
      .mockImplementation(() => rows(channel));
    render(<GuideGridView onPlay={() => {}} />);
    await screen.findByText("The guide couldn't be loaded");
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    await screen.findByText("On now");
    expect(stream).toHaveBeenCalledTimes(2);
  });

  it("says when there are no channels, and when a filter matches none", async () => {
    const stream = vi.spyOn(api, "guideGridStream").mockImplementation(() => rows());
    const view = render(<GuideGridView onPlay={() => {}} />);
    await screen.findByText("No channels yet");
    view.unmount();

    stream.mockImplementation(() => rows(channel));
    render(<GuideGridView onPlay={() => {}} />);
    fireEvent.click(await screen.findByRole("button", { name: /Movies/ }));
    screen.getByText("Nothing matches this filter");
  });

  it("leaves out programmes beyond the timeline", async () => {
    vi.spyOn(api, "guideGridStream").mockImplementation(() => rows(channel));
    render(<GuideGridView onPlay={() => {}} />);
    await screen.findByText("On now");
    expect(screen.queryByText("Much later")).toBeNull();
  });
});
