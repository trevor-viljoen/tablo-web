import { useState, useEffect, useRef, useMemo, useId } from "react";
import { api, type GridChannel, type Program } from "../api/tablo";
import { StatusMessage } from "./StatusMessage";

interface Props {
  onPlay: (channel: GridChannel) => void;
}

type ContentFilter = "all" | "movies" | "sports" | "news" | "reality" | "documentary" | "ota" | "fast";

const CONTENT_FILTERS: { id: ContentFilter; label: string; icon: string }[] = [
  { id: "all",          label: "All",          icon: "⊞" },
  { id: "movies",       label: "Movies",        icon: "🎬" },
  { id: "sports",       label: "Sports",        icon: "🏆" },
  { id: "news",         label: "News",          icon: "📰" },
  { id: "reality",      label: "Reality",       icon: "📺" },
  { id: "documentary",  label: "Documentary",   icon: "🎞" },
  { id: "ota",          label: "Broadcast",     icon: "📡" },
  { id: "fast",         label: "Streaming",     icon: "⚡" },
];

function airingMatchesFilter(air: Program, f: ContentFilter): boolean {
  if (f === "all") return true;
  const genres = air.genres ?? [];
  if (f === "movies")       return air.kind === "movieAiring";
  if (f === "sports")       return air.kind === "sportEvent" || genres.some(g => /sport/i.test(g));
  if (f === "news")         return genres.some(g => /news/i.test(g));
  if (f === "reality")      return genres.some(g => /reality/i.test(g));
  if (f === "documentary")  return genres.some(g => /documentary/i.test(g));
  return false; // ota/fast handled at channel level
}

function channelMatchesFilter(ch: GridChannel, f: ContentFilter): boolean {
  if (f === "all")  return true;
  if (f === "ota")  return ch.kind === "ota";
  if (f === "fast") return ch.kind === "ott";
  return ch.airings.some(a => airingMatchesFilter(a, f));
}

/** A guide tile is live only during its half-open time interval. */
function airingState(air: Program, instant: number): "live" | "future" | "past" | "unknown" {
  const start = Date.parse(air.start);
  const end = start + air.duration * 1000;
  if (!Number.isFinite(start) || !Number.isFinite(end) || air.duration <= 0) return "unknown";
  if (instant < start) return "future";
  if (instant >= end) return "past";
  return "live";
}

type Selection = { channel: GridChannel; airing: Program; state: "future" | "past" | "unknown"; trigger: HTMLButtonElement };

function AiringDetails({ selection, onClose, onPlay }: {
  selection: Selection;
  onClose: () => void;
  onPlay: (channel: GridChannel) => void;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  const closeRef = useRef<HTMLButtonElement>(null);
  const titleId = useId();
  const { channel, airing, state, trigger } = selection;

  useEffect(() => {
    const dialog = ref.current;
    dialog?.showModal();
    closeRef.current?.focus();
    return () => { if (dialog?.open) dialog.close(); };
  }, []);

  const close = () => ref.current?.close();

  // Runs however the dialog was closed, including by the browser itself
  const closed = () => {
    // React's development mode closes and reopens it while mounting
    if (ref.current?.open) return;
    onClose();
    if (trigger.isConnected) trigger.focus();
  };

  const start = new Date(airing.start);
  const time = Number.isFinite(start.getTime())
    ? start.toLocaleString([], { weekday: "short", hour: "numeric", minute: "2-digit" })
    : "Time unavailable";

  return (
    <dialog ref={ref} aria-labelledby={titleId}
      onClose={closed}
      className="m-auto w-11/12 max-w-md rounded-2xl border border-line bg-surface-raised p-5 text-content shadow-xl backdrop:bg-scrim/60">
      <p className="text-xs font-semibold text-content-secondary">
        {state === "future" ? "Upcoming" : state === "past" ? "Already ended" : "Schedule unavailable"}
      </p>
      <h2 id={titleId} className="mt-1 text-lg font-bold">{airing.title || "Program details"}</h2>
      <p className="mt-1 text-sm text-content-secondary">{channel.display_name || channel.call_sign} · {time}</p>
      {airing.description && <p className="mt-3 text-sm">{airing.description}</p>}
      <p className="mt-3 text-sm text-content-secondary">
        This selection is not airing now. Watching the channel plays its current live program.
      </p>
      <div className="mt-5 flex flex-wrap justify-end gap-2">
        <button ref={closeRef} type="button" onClick={close}
          className="min-h-11 rounded-lg border border-line px-4 text-sm font-semibold hover:bg-fill">
          Close
        </button>
        <button type="button" onClick={() => { close(); onPlay(channel); }}
          className="min-h-11 rounded-lg bg-accent-fill px-4 text-sm font-semibold text-accent-content">
          Watch channel now
        </button>
      </div>
    </dialog>
  );
}

function useGridStream() {
  const [grid, setGrid] = useState<GridChannel[]>([]);
  const [loading, setLoading] = useState(true);
  const [failed, setFailed] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const abortRef = useRef<AbortController | null>(null);

  useEffect(() => {
    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;
    const map = new Map<string, GridChannel>();

    async function run() {
      setLoading(true);
      setFailed(false);
      try {
        for await (const ch of api.guideGridStream(controller.signal)) {
          if (controller.signal.aborted) break;
          map.set(ch.identifier, ch);
          setGrid([...map.values()]);
          setLoading(false);
        }
      } catch (e) {
        if (!controller.signal.aborted) {
          console.error("Grid stream error:", e);
          setFailed(true);
        }
      } finally {
        if (!controller.signal.aborted) setLoading(false);
      }
    }

    run();
    return () => controller.abort();
  }, [attempt]);

  return { grid, loading, failed, retry: () => setAttempt(n => n + 1) };
}

export function GuideGridView({ onPlay }: Props) {
  const { grid, loading: isLoading, failed, retry } = useGridStream();
  const [now, setNow] = useState(() => Date.now());
  const [contentFilter, setContentFilter] = useState<ContentFilter>("all");
  const [selection, setSelection] = useState<Selection | null>(null);

  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 60_000);
    return () => clearInterval(timer);
  }, []);

  // Stable grid start: current hour, zeroed minutes/seconds
  const startTime = useMemo(() => {
    const d = new Date();
    d.setMinutes(0, 0, 0);
    return d.getTime();
  }, []);

  const HOUR_WIDTH = 400; // px per hour
  const TOTAL_HOURS = 6;
  const TIMELINE_WIDTH = HOUR_WIDTH * TOTAL_HOURS;

  const hours = Array.from({ length: TOTAL_HOURS }, (_, i) => {
    const d = new Date(startTime + i * 3600 * 1000);
    return d.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' });
  });

  // Pixel offset of "now" from the left edge of the timeline
  const nowLeft = ((now - startTime) / 1000 / 3600) * HOUR_WIDTH;
  const nowVisible = nowLeft >= 0 && nowLeft <= HOUR_WIDTH * TOTAL_HOURS;

  const filteredGrid = contentFilter === "all" ? grid : grid.filter(ch => channelMatchesFilter(ch, contentFilter));

  if (isLoading) {
    return (
      <div className="flex flex-col items-center justify-center py-48 gap-4">
        <div className="w-12 h-12 rounded-full border-4 border-accent border-t-transparent animate-spin" />
        <p className="text-content-muted text-sm font-medium uppercase tracking-widest">Generating Grid...</p>
      </div>
    );
  }

  if (grid.length === 0) {
    return failed
      ? <StatusMessage
          title="The guide couldn't be loaded"
          detail="Check that your Tablo is on and connected to the network."
          onRetry={retry}
        />
      : <StatusMessage title="No channels yet" detail="Scan for channels in the Tablo app, then try again." onRetry={retry} />;
  }

  return (
    <div className="flex flex-col gap-4">
    {/* Content type filter chips */}
    <div className="flex gap-2 overflow-x-auto pb-1 no-scrollbar">
      {CONTENT_FILTERS.map(f => (
        <button
          key={f.id}
          onClick={() => setContentFilter(f.id)}
          className={`shrink-0 flex items-center gap-1.5 px-4 min-h-11 rounded-full text-xs font-bold tracking-wide transition
            ${contentFilter === f.id
              ? "bg-accent-fill text-accent-content shadow-lg shadow-accent/30"
              : "bg-fill text-content-secondary hover:bg-fill-strong hover:text-content border border-line"
            }`}
        >
          <span>{f.icon}</span>
          <span>{f.label}</span>
        </button>
      ))}
    </div>

    {filteredGrid.length === 0 ? (
      <StatusMessage title="Nothing matches this filter" detail="Try another filter." />
    ) : (
    /* One scroller for both directions keeps times, channels and shows aligned */
    <div
      role="region"
      aria-label="TV guide"
      tabIndex={0}
      className="max-h-[70vh] overflow-auto border border-line rounded-3xl bg-surface-raised shadow-2xl"
    >
      <div className="relative w-max">
        {/* Time Header */}
        <div className="flex sticky top-0 z-30 bg-surface-overlay border-b border-line">
          <div className="w-20 sm:w-32 shrink-0 sticky left-0 z-10 bg-surface-overlay border-r border-line flex items-center justify-center">
            <span className="text-xs font-semibold text-content-secondary">Channel</span>
          </div>
          <div className="flex relative" style={{ width: TIMELINE_WIDTH }}>
            {hours.map((h, i) => (
              <div key={i} className="shrink-0 font-mono text-xs font-bold text-content-secondary flex items-center px-4 border-r border-line h-10"
                   style={{ width: HOUR_WIDTH }}>
                {/* Stays beside the channel column while its hour is in view */}
                <span className="sticky left-24 sm:left-36">{h}</span>
              </div>
            ))}
            {nowVisible && (
              <div className="absolute bottom-0 w-2.5 h-2.5 -ml-1 rounded-full bg-live pointer-events-none" style={{ left: nowLeft }} />
            )}
          </div>
        </div>

        {/* Grid Rows */}
        {filteredGrid.map((ch) => (
          <div key={ch.identifier} className="flex border-b border-line">
            {/* Channel Info */}
            <div className="w-20 sm:w-32 shrink-0 sticky left-0 z-20 p-2 sm:p-4 border-r border-line flex flex-col items-center justify-center gap-1 bg-surface-raised">
              <div className="w-12 h-10 flex items-center justify-center theme-dark bg-surface rounded border border-line p-1">
                {ch.logo_url ? (
                  <img src={ch.logo_url} alt={ch.call_sign} className="max-w-full max-h-full object-contain" />
                ) : (
                  <span className="text-xs font-bold text-content-secondary truncate">{ch.call_sign}</span>
                )}
              </div>
              <span className="text-xs font-bold text-content-secondary tabular-nums">
                {ch.major > 0 ? `${ch.major}.${ch.minor}` : "FAST"}
              </span>
            </div>

            {/* Programs Timeline */}
            <div className="relative h-24" style={{ width: TIMELINE_WIDTH }}>
              {ch.airings.map((air, i) => {
                const airStart = new Date(air.start).getTime();
                const offsetSecs = (airStart - startTime) / 1000;
                let left = (offsetSecs / 3600) * HOUR_WIDTH;
                let width = (air.duration / 3600) * HOUR_WIDTH;

                if (left + width < 0 || left >= TIMELINE_WIDTH) return null;

                // Clip programs that started before the grid start so the
                // title text stays visible at the left edge of the visible area.
                if (left < 0) {
                  width += left;
                  left = 0;
                }
                width = Math.min(width, TIMELINE_WIDTH - left);
                if (width < 20) return null;

                // Progress through this airing (0–100)
                const progress = air.duration > 0
                  ? Math.max(0, Math.min(100, ((now - airStart) / (air.duration * 1000)) * 100))
                  : 0;
                const isOnNow = airingState(air, now) === "live";

                return (
                  <button
                    key={i}
                    onClick={event => {
                      // The displayed minute tick may be stale at an airing boundary.
                      const state = airingState(air, Date.now());
                      if (state === "live") onPlay(ch);
                      else setSelection({ channel: ch, airing: air, state, trigger: event.currentTarget });
                    }}
                    className="absolute top-2 bottom-2 bg-fill hover:bg-fill-strong border-l border-line-strong p-3 flex flex-col text-left group transition-colors rounded-sm overflow-hidden"
                    style={{ left, width: width - 4 }}
                  >
                    <p className="text-xs font-bold text-content truncate group-hover:text-accent transition-colors">
                      {air.title}
                    </p>
                    <p className="text-xs text-content-secondary line-clamp-1 mt-0.5">
                      {air.description || "Live TV Event"}
                    </p>
                    {/* Per-airing progress bar */}
                    {isOnNow && (
                      <div className="absolute bottom-0 left-0 right-0 h-0.5 bg-fill">
                        <div className="h-full bg-accent" style={{ width: `${progress}%` }} />
                      </div>
                    )}
                  </button>
                );
              })}

              {/* Vertical "now" line across the row */}
              {nowVisible && (
                <div
                  className="absolute top-0 bottom-0 w-0.5 bg-live pointer-events-none z-10"
                  style={{ left: nowLeft }}
                />
              )}
            </div>
          </div>
        ))}
      </div>
    </div>
    )}
    {selection && (
      <AiringDetails selection={selection} onClose={() => setSelection(null)} onPlay={onPlay} />
    )}
    </div>
  );
}
