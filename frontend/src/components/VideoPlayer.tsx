import { useEffect, useLayoutEffect, useRef, useState, useCallback } from "react";
import { usePlayer } from "../hooks/usePlayer";
import { api } from "../api/tablo";
import type { Channel, Recording } from "../api/tablo";

type Props = { onClose: () => void } & (
  | { channel: Channel; recording?: undefined }
  | { recording: Recording; channel?: undefined }
);

// Tells the server this player is still open, even while it is paused
const KEEPALIVE_MS = 60_000;

export function VideoPlayer({ channel, recording, onClose }: Props) {
  const videoRef = useRef<HTMLVideoElement>(null);
  const { load, destroy, error: playerError } = usePlayer(videoRef);
  const [loading, setLoading] = useState(true);
  const [apiError, setApiError] = useState<string | null>(null);
  const [showControls, setShowControls] = useState(true);
  const [muted, setMuted] = useState(!recording);
  const [volume, setVolume] = useState(1);
  const hideTimer = useRef<ReturnType<typeof setTimeout>>(null);
  const dialogRef = useRef<HTMLDialogElement>(null);
  const controlsRef = useRef<HTMLDivElement>(null);
  const pressedWhileHidden = useRef(false);

  const combinedError = apiError || playerError;

  const channelId = channel?.identifier;
  const channelKind = channel?.kind;
  const recordingPath = recording?.path;

  // As a modal, the browser keeps focus in here, and gives it back to the channel
  // afterward. A layout effect, because that only works before it's removed.
  useLayoutEffect(() => {
    const dialog = dialogRef.current!;
    dialog.showModal();
    // Not a button: a focused control would stay on screen over the video
    dialog.focus();
    return () => dialog.close();
  }, []);

  // Start stream on mount
  useEffect(() => {
    let cancelled = false;
    let sessionId: string | null = null;

    // Broadcasts are encoded as MPEG-2 video, which no browser can decode: hls.js
    // would play only the audio. Recordings hold the same video. Always transcode both.
    const starting = recordingPath
      ? api.startRecording(recordingPath)
      : api.startStream(channelId!, channelKind === "ota" ? true : undefined);
    starting
      .then(({ session_id, stream_url }) => {
        if (cancelled) {
          // The server may have created a session while the request was pending.
          api.stopStream(session_id).catch(() => {});
          return;
        }
        sessionId = session_id;
        load(stream_url);
        setLoading(false);
      })
      .catch((e) => {
        if (!cancelled) {
          setApiError(e instanceof Error ? e.message : String(e));
          setLoading(false);
        }
      });

    // Closing a tab doesn't unmount React, so it needs its own handler. A
    // persisted page may be shown again, and would still need its stream.
    const onPageHide = (e: PageTransitionEvent) => {
      if (sessionId && !e.persisted) api.stopStream(sessionId).catch(() => {});
    };
    window.addEventListener("pagehide", onPageHide);
    const keepalive = setInterval(() => {
      if (sessionId) api.keepStream(sessionId).catch(() => {});
    }, KEEPALIVE_MS);

    return () => {
      cancelled = true;
      clearInterval(keepalive);
      window.removeEventListener("pagehide", onPageHide);
      destroy();
      if (sessionId) api.stopStream(sessionId).catch(() => {});
    };
  }, [channelId, channelKind, recordingPath, load, destroy]);

  const toggleMute = useCallback(() => {
    const video = videoRef.current;
    if (!video) return;
    video.muted = !video.muted;
    // Unmuting at zero volume would still be silent
    if (!video.muted && video.volume === 0) video.volume = 1;
    setMuted(video.muted);
    setVolume(video.volume);
  }, []);

  const changeVolume = (value: number) => {
    const video = videoRef.current;
    if (!video) return;
    video.volume = value;
    video.muted = value === 0;
    setVolume(value);
    setMuted(video.muted);
  };

  // iOS Safari uses webkitEnterFullscreen on the video element itself;
  // standard requestFullscreen() is not supported on iOS.
  const enterFullscreen = useCallback(() => {
    const video = videoRef.current as (HTMLVideoElement & { webkitEnterFullscreen?: () => void }) | null;
    if (!video) return;
    if (video.webkitEnterFullscreen) {
      video.webkitEnterFullscreen();
    } else {
      video.requestFullscreen?.();
    }
  }, []);

  // Auto-hide controls
  const startHideTimer = useCallback(() => {
    if (hideTimer.current) clearTimeout(hideTimer.current);
    hideTimer.current = setTimeout(() => {
      // Someone using the keyboard needs to see where they are
      if (!controlsRef.current?.querySelector(":focus-visible")) setShowControls(false);
    }, 3500);
  }, []);

  const resetHideTimer = useCallback(() => {
    setShowControls(true);
    startHideTimer();
  }, [startHideTimer]);

  useEffect(() => {
    startHideTimer();
    return () => { if (hideTimer.current) clearTimeout(hideTimer.current); };
  }, [startHideTimer]);

  // A tap that reveals the controls must not also press one. Hidden controls
  // ignore taps, but a browser may aim the click again once they have appeared.
  const ignoreRevealingTap = (e: React.MouseEvent) => {
    const revealing = pressedWhileHidden.current;
    pressedWhileHidden.current = false;
    // A click from the keyboard or a screen reader has no detail, and always counts
    if (revealing && e.detail > 0 && controlsRef.current?.contains(e.target as Node)) {
      e.stopPropagation();
      e.preventDefault();
      resetHideTimer();
    }
  };

  // Keyboard shortcuts
  useEffect(() => {
    const handler = (e: KeyboardEvent) => {
      // Escape closes the dialog by itself
      if (e.key === "q") onClose();
      if (e.key === "f") enterFullscreen();
      if (e.key === "m") toggleMute();
      resetHideTimer();
    };
    window.addEventListener("keydown", handler);
    return () => window.removeEventListener("keydown", handler);
  }, [onClose, enterFullscreen, toggleMute, resetHideTimer]);

  return (
    <dialog
      ref={dialogRef}
      tabIndex={-1}
      aria-label={`Playing ${recording ? recording.title || "a recording" : channel.display_name}`}
      // React's development mode closes and reopens it while mounting
      onClose={() => { if (!dialogRef.current?.open) onClose(); }}
      className="theme-dark fixed inset-0 z-50 m-0 h-full w-full max-h-none max-w-none overflow-hidden bg-black text-content flex items-center justify-center focus:outline-none"
      // Touches wait for the click, when the tap is over
      onPointerMove={e => { if (e.pointerType !== "touch") resetHideTimer(); }}
      onPointerDownCapture={() => { pressedWhileHidden.current = !showControls; }}
      // The browser's own controls, on recordings, may keep the click to themselves
      onPointerUp={recording && resetHideTimer}
      onClickCapture={ignoreRevealingTap}
      onClick={resetHideTimer}
    >
      {/* Live video starts muted so browsers allow autoplay; the user can unmute.
          Recordings use the browser's own controls, which can seek. */}
      <video
        ref={videoRef}
        className="w-full h-full object-contain"
        playsInline
        autoPlay
        muted={!recording}
        controls={!!recording}
      />

      {/* Loading / error overlay */}
      {(loading || combinedError) && (
        <div className="absolute inset-0 flex flex-col items-center justify-center gap-4 bg-black/70">
          {loading && (
            <>
              <div className="w-10 h-10 rounded-full border-2 border-accent border-t-transparent animate-spin" />
              <p className="text-white/60 text-sm">Starting stream…</p>
            </>
          )}
          {combinedError && (
            <>
              <p className="text-red-400 text-sm max-w-xs text-center">{combinedError}</p>
              <button onClick={onClose} className="px-4 min-h-11 rounded-lg glass text-sm hover:bg-white/10 transition">
                Close
              </button>
            </>
          )}
        </div>
      )}

      {/* Controls overlay */}
      <div
        ref={controlsRef}
        onFocus={resetHideTimer}
        onBlur={resetHideTimer}
        className={`absolute inset-0 flex flex-col justify-between p-6 transition-opacity duration-300 pointer-events-none
          ${showControls ? "opacity-100" : "opacity-0"}`}
        style={{ background: `linear-gradient(to bottom, rgba(0,0,0,0.7) 0%, transparent 30%${recording ? "" : ", transparent 70%, rgba(0,0,0,0.8) 100%"})` }}
      >
        {/* Top bar */}
        <div className={`flex items-center justify-between ${showControls ? "pointer-events-auto" : ""}`}>
          <div>
            <p className="text-xs font-semibold tracking-widest text-white/50 uppercase mb-0.5">{recording ? "Recording" : channel.network || channel.kind.toUpperCase()}</p>
            <p className="text-2xl font-bold">{recording ? recording.title || "Untitled Recording" : channel.display_name}</p>
          </div>
          <button
            onClick={onClose}
            className="w-11 h-11 shrink-0 rounded-full glass flex items-center justify-center hover:bg-white/10 transition"
            title="Close (Esc)"
          >
            <svg className="w-5 h-5" fill="none" viewBox="0 0 24 24" stroke="currentColor" strokeWidth={2}>
              <path strokeLinecap="round" strokeLinejoin="round" d="M6 18L18 6M6 6l12 12" />
            </svg>
          </button>
        </div>

        {/* Bottom bar */}
        {!recording && <div className={`flex items-center justify-between ${showControls ? "pointer-events-auto" : ""}`}>
          <div className="flex items-center gap-3">
            <div className="w-2 h-2 rounded-full bg-red-500 animate-pulse" />
            <span className="text-sm font-medium text-white/80">LIVE</span>
          </div>

          <div className="flex items-center gap-2">
            {/* Mute/unmute */}
            <button
              onClick={(e) => { e.stopPropagation(); toggleMute(); }}
              className="w-11 h-11 rounded-lg glass flex items-center justify-center hover:bg-white/10 transition"
              title={muted ? "Unmute (M)" : "Mute (M)"}
            >
              {muted ? (
                /* Speaker with X — muted */
                <svg className="w-4 h-4" fill="none" viewBox="0 0 24 24" stroke="currentColor" strokeWidth={2}>
                  <path strokeLinecap="round" strokeLinejoin="round" d="M5.586 15H4a1 1 0 01-1-1v-4a1 1 0 011-1h1.586l4.707-4.707C10.923 3.663 12 4.109 12 5v14c0 .891-1.077 1.337-1.707.707L5.586 15z" />
                  <path strokeLinecap="round" strokeLinejoin="round" d="M17 14l2-2m0 0l2-2m-2 2l-2-2m2 2l2 2" />
                </svg>
              ) : (
                /* Speaker with waves — unmuted */
                <svg className="w-4 h-4" fill="none" viewBox="0 0 24 24" stroke="currentColor" strokeWidth={2}>
                  <path strokeLinecap="round" strokeLinejoin="round" d="M5.586 15H4a1 1 0 01-1-1v-4a1 1 0 011-1h1.586l4.707-4.707C10.923 3.663 12 4.109 12 5v14c0 .891-1.077 1.337-1.707.707L5.586 15z" />
                  <path strokeLinecap="round" strokeLinejoin="round" d="M15.536 8.464a5 5 0 010 7.072" />
                  <path strokeLinecap="round" strokeLinejoin="round" d="M17.95 6.05a8 8 0 010 11.9" />
                </svg>
              )}
            </button>

            {/* Volume — phones use their own buttons, and iOS ignores this setting */}
            <input
              type="range"
              min={0}
              max={1}
              step={0.05}
              value={muted ? 0 : volume}
              onChange={e => changeVolume(Number(e.target.value))}
              aria-label="Volume"
              className="hidden sm:block w-24 h-11 accent-accent cursor-pointer"
            />

            {/* Fullscreen */}
            <button
              onClick={(e) => { e.stopPropagation(); enterFullscreen(); }}
              className="w-11 h-11 rounded-lg glass flex items-center justify-center hover:bg-white/10 transition"
              title="Fullscreen (F)"
            >
              <svg className="w-4 h-4" fill="none" viewBox="0 0 24 24" stroke="currentColor" strokeWidth={2}>
                <path strokeLinecap="round" strokeLinejoin="round" d="M4 8V4m0 0h4M4 4l5 5m11-5h-4m4 0v4m0-4l-5 5M4 16v4m0 0h4m-4 0l5-5m11 5l-5-5m5 5v-4m0 4h-4" />
              </svg>
            </button>
          </div>
        </div>}
      </div>
    </dialog>
  );
}
