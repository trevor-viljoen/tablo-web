import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, renderHook } from "@testing-library/react";
import { usePlayer } from "../hooks/usePlayer";

type Handler = (event: string, data?: unknown) => void;

const { hls } = vi.hoisted(() => ({
  hls: {
    handlers: {} as Record<string, Handler>,
    levels: [{}] as object[],
    startLoad: vi.fn(),
    recoverMediaError: vi.fn(),
    destroy: vi.fn(),
  },
}));

vi.mock("hls.js", () => {
  class FakeHls {
    static isSupported = () => true;
    static Events = { ERROR: "error", FRAG_BUFFERED: "buffered", MANIFEST_PARSED: "parsed" };
    static ErrorTypes = { NETWORK_ERROR: "network", MEDIA_ERROR: "media" };
    get levels() { return hls.levels; }
    startLoad = hls.startLoad;
    recoverMediaError = hls.recoverMediaError;
    destroy = hls.destroy;
    loadSource() {}
    attachMedia() {}
    on(event: string, handler: Handler) { hls.handlers[event] = handler; }
  }
  return { default: FakeHls };
});

const fail = (type: string) =>
  act(() => hls.handlers.error("error", { fatal: true, type, details: "x" }));

function start() {
  const video = document.createElement("video");
  video.canPlayType = () => "";
  const view = renderHook(() => usePlayer({ current: video }));
  act(() => view.result.current.load("/x.m3u8"));
  return view;
}

describe("usePlayer recovery", () => {
  beforeEach(() => { vi.useFakeTimers(); hls.levels = [{}]; });
  afterEach(() => { cleanup(); vi.useRealTimers(); vi.clearAllMocks(); });

  it("reloads after a network error and gives up after five in a row", () => {
    const { result } = start();
    for (let i = 0; i < 5; i++) {
      fail("network");
      act(() => { vi.runAllTimers(); });
    }
    expect(hls.startLoad).toHaveBeenCalledTimes(5);
    expect(result.current.error).toBeNull();
    fail("network");
    expect(result.current.error).toContain("network");
  });

  it("starts counting again once video flows", () => {
    const { result } = start();
    for (let i = 0; i < 8; i++) {
      fail("media");
      act(() => hls.handlers.buffered("buffered"));
    }
    expect(hls.recoverMediaError).toHaveBeenCalledTimes(8);
    expect(result.current.error).toBeNull();
  });

  it("reports a stream that never loaded straight away", () => {
    hls.levels = [];
    const { result } = start();
    fail("network");
    expect(result.current.error).toContain("network");
  });

  it("does not reload after the player closed", () => {
    const { unmount } = start();
    fail("network");
    unmount();
    act(() => { vi.runAllTimers(); });
    expect(hls.startLoad).not.toHaveBeenCalled();
  });
});
