import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, render } from "@testing-library/react";
import { api } from "../api/tablo";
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

function hidePage(persisted: boolean) {
  window.dispatchEvent(Object.assign(new Event("pagehide"), { persisted }));
}

describe("VideoPlayer when the page goes away", () => {
  let stop: ReturnType<typeof vi.spyOn>;

  beforeEach(() => {
    vi.spyOn(api, "startStream").mockResolvedValue({ session_id: "s1", proxy_url: "", stream_url: "/x.m3u8" });
    stop = vi.spyOn(api, "stopStream").mockResolvedValue({ ok: true });
  });
  afterEach(() => { cleanup(); vi.restoreAllMocks(); });

  it("stops the stream when the page is closed", async () => {
    await act(async () => { render(<VideoPlayer channel={channel} onClose={() => {}} />); });
    hidePage(false);
    expect(stop).toHaveBeenCalledExactlyOnceWith("s1");
  });

  it("keeps the stream when the page may be shown again", async () => {
    await act(async () => { render(<VideoPlayer channel={channel} onClose={() => {}} />); });
    hidePage(true);
    expect(stop).not.toHaveBeenCalled();
  });

  it("does not stop the stream again after the player has closed", async () => {
    const view = render(<VideoPlayer channel={channel} onClose={() => {}} />);
    await act(async () => {});
    view.unmount();
    hidePage(false);
    expect(stop).toHaveBeenCalledExactlyOnceWith("s1");
  });
});
