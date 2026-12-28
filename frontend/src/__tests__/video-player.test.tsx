import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, render } from "@testing-library/react";
import { api, type StreamStart } from "../api/tablo";
import { VideoPlayer } from "../components/VideoPlayer";

vi.mock("../hooks/usePlayer", () => {
  const load = vi.fn();
  const destroy = vi.fn();
  return { usePlayer: () => ({ load, destroy, error: null }) };
});

const channel = {
  identifier: "c1", call_sign: "WABC", major: 2, minor: 1,
  network: "ABC", kind: "ota", display_name: "ABC",
};
const started: StreamStart = { session_id: "s1", proxy_url: "", stream_url: "/x.m3u8" };

describe("VideoPlayer stream cleanup", () => {
  let finishStarting: (s: StreamStart) => void;
  let stop: ReturnType<typeof vi.spyOn>;

  beforeEach(() => {
    vi.spyOn(api, "startStream").mockReturnValue(new Promise(r => { finishStarting = r; }));
    stop = vi.spyOn(api, "stopStream").mockResolvedValue({ ok: true });
  });
  afterEach(() => { cleanup(); vi.restoreAllMocks(); });

  it("stops a stream that finishes starting after the player closed", async () => {
    const view = render(<VideoPlayer channel={channel} onClose={() => {}} />);
    view.unmount();
    expect(stop).not.toHaveBeenCalled();
    await act(async () => finishStarting(started));
    expect(stop).toHaveBeenCalledExactlyOnceWith("s1");
  });

  it("stops the stream once when the player closes", async () => {
    const view = render(<VideoPlayer channel={channel} onClose={() => {}} />);
    await act(async () => finishStarting(started));
    view.unmount();
    expect(stop).toHaveBeenCalledExactlyOnceWith("s1");
  });

  it("stops the stream when the page is closed", async () => {
    render(<VideoPlayer channel={channel} onClose={() => {}} />);
    await act(async () => finishStarting(started));
    window.dispatchEvent(new Event("pagehide"));
    expect(stop).toHaveBeenCalledWith("s1");
  });
});
