import { afterEach, expect, it, vi } from "vitest";
import { act, cleanup, render } from "@testing-library/react";
import { api } from "../api/tablo";
import { VideoPlayer } from "../components/VideoPlayer";

vi.mock("../hooks/usePlayer", () => {
  const load = vi.fn();
  const destroy = vi.fn();
  return { usePlayer: () => ({ load, destroy, error: null }) };
});

afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.useRealTimers(); });

it("plays a recording and tells the server while it stays open", async () => {
  vi.useFakeTimers();
  const stop = vi.spyOn(api, "stopStream").mockResolvedValue({ ok: true });
  const keep = vi.spyOn(api, "keepStream").mockResolvedValue({ ok: true });
  const play = vi.spyOn(api, "startRecording")
    .mockResolvedValue({ session_id: "s1", proxy_url: "", stream_url: "/x.m3u8" });
  const recording = {
    identifier: 1, path: "/recordings/series/episodes/1", title: "Pilot",
    description: null, start: "", duration: 60, thumbnail: null,
  };
  const view = render(<VideoPlayer recording={recording} onClose={() => {}} />);
  await act(async () => {});
  expect(play).toHaveBeenCalledExactlyOnceWith(recording.path);
  expect(view.container.querySelector("video")!.controls).toBe(true);
  vi.advanceTimersByTime(120_000);
  expect(keep).toHaveBeenCalledTimes(2);
  view.unmount();
  vi.advanceTimersByTime(120_000);
  expect(keep).toHaveBeenCalledTimes(2);
  expect(stop).toHaveBeenCalledExactlyOnceWith("s1");
});
