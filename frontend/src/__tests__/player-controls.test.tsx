import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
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
const onClose = vi.fn();

beforeEach(async () => {
  vi.useFakeTimers();
  vi.spyOn(api, "startStream").mockResolvedValue({ session_id: "s1", proxy_url: "", stream_url: "/x.m3u8" });
  vi.spyOn(api, "stopStream").mockResolvedValue({ ok: true });
  render(<VideoPlayer channel={channel} onClose={onClose} />);
  await act(async () => {});
});
afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.useRealTimers(); onClose.mockClear(); });

const closeButton = () => screen.getByTitle("Close (Esc)");
const wait = () => act(async () => { vi.advanceTimersByTime(4000); });

function tap(target: Element) {
  fireEvent.pointerDown(target, { pointerType: "touch" });
  fireEvent.pointerUp(target, { pointerType: "touch" });
  fireEvent.click(target, { detail: 1 });
}

it("is a labeled modal that starts with focus on itself, not on a control", () => {
  const dialog = screen.getByRole("dialog", { name: "Playing ABC" });
  expect(dialog.hasAttribute("open")).toBe(true);
  expect(document.activeElement).toBe(dialog);
});

it("closes when the browser closes the dialog, as it does for Escape", () => {
  const dialog = screen.getByRole<HTMLDialogElement>("dialog");
  dialog.close();
  fireEvent(dialog, new Event("close"));
  expect(onClose).toHaveBeenCalledOnce();
});

it("a tap on hidden controls only reveals them, and the next tap presses", async () => {
  await wait();
  // As if the browser aimed the click again after the controls appeared
  tap(closeButton());
  expect(onClose).not.toHaveBeenCalled();
  tap(closeButton());
  expect(onClose).toHaveBeenCalledOnce();
});

it("a keyboard press counts even after a tap whose click never arrived", async () => {
  await wait();
  fireEvent.pointerDown(screen.getByRole("dialog"), { pointerType: "touch" });
  fireEvent.click(closeButton(), { detail: 0 });
  expect(onClose).toHaveBeenCalledOnce();
});

it("hidden controls can't be pressed, but still work from the keyboard", async () => {
  const bar = closeButton().parentElement!;
  expect(bar.className).toContain("pointer-events-auto");
  await wait();
  expect(bar.className).not.toContain("pointer-events-auto");
  fireEvent.focus(closeButton());
  expect(bar.className).toContain("pointer-events-auto");
  fireEvent.click(closeButton());
  expect(onClose).toHaveBeenCalledOnce();
});
