import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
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

  it("leaves out programs beyond the timeline", async () => {
    vi.spyOn(api, "guideGridStream").mockImplementation(() => rows(channel));
    render(<GuideGridView onPlay={() => {}} />);
    await screen.findByText("On now");
    expect(screen.queryByText("Much later")).toBeNull();
  });
});

describe("guide playback selection (#12)", () => {
  const now = new Date("2026-12-31T12:30:00");
  const airing = (title: string, start: number, duration: number) => ({
    title, description: `Description of ${title}`,
    start: new Date(now.getTime() + start * 60_000).toISOString(), duration,
  });
  const first: GridChannel = {
    ...channel,
    airings: [
      airing("Earlier", -30, 1800),
      airing("Live", 0, 1800),
      airing("Later", 30, 3600),
    ],
  };
  const second: GridChannel = {
    ...channel, identifier: "c2", call_sign: "WXYZ", display_name: "XYZ",
    airings: [airing("Tomorrow preview", 60, 1800)],
  };

  // jsdom does not implement the native dialog methods. The browser smoke
  // verifies actual modality, keyboard containment and focus restoration.
  const dialogMethods = {
    showModal: Object.getOwnPropertyDescriptor(HTMLDialogElement.prototype, "showModal"),
    close: Object.getOwnPropertyDescriptor(HTMLDialogElement.prototype, "close"),
  };
  beforeEach(() => {
    Object.defineProperty(HTMLDialogElement.prototype, "showModal", {
      configurable: true, value(this: HTMLDialogElement) { this.setAttribute("open", ""); },
    });
    Object.defineProperty(HTMLDialogElement.prototype, "close", {
      configurable: true, value(this: HTMLDialogElement) {
        this.removeAttribute("open");
        fireEvent(this, new Event("close"));
      },
    });
  });
  afterEach(() => {
    cleanup(); vi.restoreAllMocks(); vi.useRealTimers();
    for (const [name, descriptor] of Object.entries(dialogMethods)) {
      if (descriptor) Object.defineProperty(HTMLDialogElement.prototype, name, descriptor);
      else Reflect.deleteProperty(HTMLDialogElement.prototype, name);
    }
  });

  async function setup() {
    vi.useFakeTimers({ toFake: ["Date"] });
    vi.setSystemTime(now);
    vi.spyOn(api, "guideGridStream").mockImplementation(() => rows(first, second));
    const play = vi.fn();
    render(<GuideGridView onPlay={play} />);
    await screen.findByRole("button", { name: /Later/ });
    return play;
  }

  it("opens future details instead of playing; cancel and explicit live playback preserve channel identity", async () => {
    const play = await setup();
    const future = screen.getByRole("button", { name: /Later/ });
    future.focus();
    fireEvent.click(future);
    expect(play).not.toHaveBeenCalled();
    const dialog = screen.getByRole("dialog", { name: "Later" });
    expect(dialog.textContent).toContain("Description of Later");
    fireEvent.click(screen.getByRole("button", { name: "Close" }));
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(document.activeElement).toBe(future);
    expect(play).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: /Tomorrow preview/ }));
    fireEvent.click(screen.getByRole("button", { name: "Watch channel now" }));
    expect(play).toHaveBeenCalledExactlyOnceWith(second);
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("can open details again after the browser closes them itself", async () => {
    await setup();
    fireEvent.click(screen.getByRole("button", { name: /Later/ }));
    screen.getByRole<HTMLDialogElement>("dialog").close();
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    fireEvent.click(screen.getByRole("button", { name: /Tomorrow preview/ }));
    expect(screen.getByRole("dialog", { name: "Tomorrow preview" }).hasAttribute("open")).toBe(true);
  });

  it("plays only from the exact start through strictly before the end, using click time", async () => {
    const play = await setup();
    fireEvent.click(screen.getByRole("button", { name: /Live/ }));
    expect(play).toHaveBeenCalledExactlyOnceWith(first);
    play.mockClear();
    fireEvent.click(screen.getByRole("button", { name: /Earlier/ }));
    expect(play).not.toHaveBeenCalled();
    expect(screen.getByRole("dialog", { name: "Earlier" }).textContent).toContain("Already ended");
    fireEvent.click(screen.getByRole("button", { name: "Close" }));
    // Date changes but the minute refresh hasn't fired: click-time still wins.
    vi.setSystemTime(now.getTime() + 30 * 60_000);
    fireEvent.click(screen.getByRole("button", { name: /Later/ }));
    expect(play).toHaveBeenCalledExactlyOnceWith(first);
  });
});
