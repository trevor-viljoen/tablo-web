import { StrictMode, useState } from "react";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { VideoPlayer } from "../components/VideoPlayer";
import type { Channel, StreamStart } from "../api/tablo";

const { load, destroy } = vi.hoisted(() => ({
  load: vi.fn(),
  destroy: vi.fn(),
}));

vi.mock("../hooks/usePlayer", () => ({
  usePlayer: () => ({ load, destroy, error: null }),
}));

const channel: Channel = {
  identifier: "channel-a",
  call_sign: "TEST",
  major: 1,
  minor: 1,
  network: "Test",
  kind: "ota",
  display_name: "Test channel",
};

function Host() {
  const [open, setOpen] = useState(true);
  return open ? <VideoPlayer channel={channel} onClose={() => setOpen(false)} /> : null;
}

function response(id: string): StreamStart {
  return {
    session_id: id,
    stream_url: `/api/transcoded/${id}/playlist.m3u8`,
    proxy_url: `/api/hls/${id}/playlist.m3u8`,
  };
}

function deferredResponse() {
  let resolve!: (value: Response) => void;
  const promise = new Promise<Response>((r) => { resolve = r; });
  return { promise, resolve };
}

describe("VideoPlayer stream lifecycle", () => {
  const fetchMock = vi.fn<typeof fetch>();
  const pendingStarts: ReturnType<typeof deferredResponse>[] = [];

  beforeEach(() => {
    vi.clearAllMocks();
    fetchMock.mockReset();
    pendingStarts.length = 0;
    vi.stubGlobal("fetch", fetchMock);
    fetchMock.mockImplementation(async (_input, init) => {
      if (init?.method === "DELETE") return Response.json({ ok: true });
      if (init?.method === "POST") {
        const pending = pendingStarts.shift();
        if (pending) return pending.promise;
      }
      throw new Error("Unexpected request");
    });
  });

  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
  });

  function startPending() {
    const pending = deferredResponse();
    pendingStarts.push(pending);
    return pending;
  }

  function deletes() {
    return fetchMock.mock.calls.filter(([, init]) => init?.method === "DELETE")
      .map(([url]) => url);
  }

  async function finish(pending: ReturnType<typeof deferredResponse>, id: string) {
    await act(async () => pending.resolve(Response.json(response(id))));
  }

  it("stops the session returned after the player was closed during startup", async () => {
    const pending = startPending();
    render(<Host />);
    expect(fetchMock).toHaveBeenCalledWith("/api/stream/channel-a?transcode=true",
      expect.objectContaining({ method: "POST" }));

    fireEvent.click(screen.getByTitle("Close (Esc)"));
    expect(deletes()).toEqual([]);
    expect(destroy).toHaveBeenCalledTimes(1);

    await finish(pending, "late");
    expect(load).not.toHaveBeenCalled();
    expect(deletes()).toEqual(["/api/stream/late"]);
  });

  it("stops a loaded stream exactly once on close", async () => {
    const pending = startPending();
    render(<Host />);
    await finish(pending, "loaded");
    expect(load).toHaveBeenCalledWith(response("loaded").stream_url);
    expect(deletes()).toEqual([]);

    fireEvent.click(screen.getByTitle("Close (Esc)"));
    expect(deletes()).toEqual(["/api/stream/loaded"]);
    expect(destroy).toHaveBeenCalledTimes(1);
  });

  it("releases only the obsolete request when changing channels", async () => {
    const first = startPending();
    const second = startPending();
    const onClose = vi.fn();
    const view = render(<VideoPlayer channel={channel} onClose={onClose} />);
    view.rerender(<VideoPlayer channel={{ ...channel, identifier: "channel-b", kind: "ott" }} onClose={onClose} />);
    expect(fetchMock).toHaveBeenCalledWith("/api/stream/channel-b",
      expect.objectContaining({ method: "POST" }));

    await finish(second, "current");
    await finish(first, "obsolete");
    expect(load).toHaveBeenCalledExactlyOnceWith(response("current").stream_url);
    expect(deletes()).toEqual(["/api/stream/obsolete"]);

    view.unmount();
    expect(deletes()).toEqual(["/api/stream/obsolete", "/api/stream/current"]);
  });

  it("stops a previous loaded session immediately when switching channels", async () => {
    const first = startPending();
    const second = startPending();
    const onClose = vi.fn();
    const view = render(<VideoPlayer channel={channel} onClose={onClose} />);
    await finish(first, "old");
    view.rerender(<VideoPlayer channel={{ ...channel, identifier: "channel-b" }} onClose={onClose} />);

    expect(deletes()).toEqual(["/api/stream/old"]);
    await finish(second, "new");
    view.unmount();
    expect(deletes()).toEqual(["/api/stream/old", "/api/stream/new"]);
  });

  it("cleans up both independent sessions during StrictMode effect replay", async () => {
    const first = startPending();
    const second = startPending();
    const view = render(<StrictMode><VideoPlayer channel={channel} onClose={vi.fn()} /></StrictMode>);
    await finish(first, "replayed");
    expect(deletes()).toEqual(["/api/stream/replayed"]);
    expect(load).not.toHaveBeenCalled();
    await finish(second, "active");
    expect(load).toHaveBeenCalledExactlyOnceWith(response("active").stream_url);
    view.unmount();
    expect(deletes()).toEqual(["/api/stream/replayed", "/api/stream/active"]);
  });

  it("does not stop an unknown session when startup fails after close", async () => {
    const pending = startPending();
    const view = render(<Host />);
    view.unmount();
    await act(async () => pending.resolve(Response.json({ detail: "Unavailable" }, { status: 503 })));
    expect(load).not.toHaveBeenCalled();
    expect(deletes()).toEqual([]);
  });
});
