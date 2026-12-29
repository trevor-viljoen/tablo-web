import { useState, useEffect, useRef, useCallback } from "react";
import { api, type AuthStatus, type GuideChannel, type GridChannel } from "../api/tablo";
import { ChannelCard } from "./ChannelCard";
import { VideoPlayer } from "./VideoPlayer";
import { LibraryView } from "./LibraryView";
import { GuideGridView } from "./GuideGridView";
import { ProfileMenu } from "./ProfileMenu";
import { StatusMessage } from "./StatusMessage";

function useGuideStream(enabled: boolean) {
  const [channels, setChannels] = useState<GuideChannel[]>([]);
  const [loading, setLoading] = useState(false);
  const [failed, setFailed] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const abortRef = useRef<AbortController | null>(null);
  const channelsRef = useRef<GuideChannel[]>([]);

  useEffect(() => { channelsRef.current = channels; }, [channels]);

  const startStream = useCallback(async () => {
    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;

    // Seed from existing data so cards stay visible during refresh
    const map = new Map<string, GuideChannel>(channelsRef.current.map(c => [c.identifier, c]));
    if (map.size === 0) setLoading(true);

    let ok = false;
    try {
      for await (const ch of api.guideStream(controller.signal)) {
        if (controller.signal.aborted) break;
        // Preserve existing logo/program when incoming row is a bare stub (Phase 1)
        const existing = map.get(ch.identifier);
        map.set(ch.identifier, {
          ...ch,
          logo_url: ch.logo_url ?? existing?.logo_url ?? null,
          current_program: ch.current_program ?? existing?.current_program ?? null,
        });
        setChannels([...map.values()]);
        setLoading(false);
      }
      ok = true;
    } catch (e) {
      if (!controller.signal.aborted) console.error("Guide stream error:", e);
    } finally {
      if (!controller.signal.aborted) {
        setLoading(false);
        setFailed(!ok);
      }
    }
  }, []);

  useEffect(() => {
    if (!enabled) return;

    void startStream();
    // 5 min — aligns with backend 10-min cache; programs are at minimum 30 min
    const interval = setInterval(() => void startStream(), 300_000);

    return () => {
      abortRef.current?.abort();
      clearInterval(interval);
    };
  }, [enabled, attempt, startStream]);

  return { channels, loading, failed, retry: () => setAttempt(n => n + 1) };
}

interface Props {
  onLogout: () => void;
}

type Tab = "live" | "grid" | "library";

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

function matchesContentFilter(ch: GuideChannel, f: ContentFilter): boolean {
  if (f === "all") return true;
  if (f === "ota")  return ch.kind === "ota";
  if (f === "fast") return ch.kind === "ott";
  const prog = ch.current_program;
  if (!prog) return false;
  const genres = prog.genres ?? [];
  if (f === "movies")       return prog.kind === "movieAiring";
  if (f === "sports")       return prog.kind === "sportEvent" || genres.some(g => /sport/i.test(g));
  if (f === "news")         return genres.some(g => /news/i.test(g));
  if (f === "reality")      return genres.some(g => /reality/i.test(g));
  if (f === "documentary")  return genres.some(g => /documentary/i.test(g));
  return true;
}

export function ChannelGrid({ onLogout }: Props) {
  const [playing, setPlaying] = useState<GuideChannel | null>(null);
  const [filter, setFilter] = useState("");
  const [contentFilter, setContentFilter] = useState<ContentFilter>("all");
  const [activeTab, setTab] = useState<Tab>("live");
  const [now, setNow] = useState(() => Date.now());
  const [account, setAccount] = useState<AuthStatus | null>(null);

  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 60_000);
    return () => clearInterval(timer);
  }, []);

  useEffect(() => {
    api.status().then(setAccount).catch(() => {});
  }, []);

  const { channels, loading: isLoading, failed, retry } = useGuideStream(activeTab === "live");

  const filtered = channels.filter(ch => {
    if (!matchesContentFilter(ch, contentFilter)) return false;
    if (!filter) return true;
    const q = filter.toLowerCase();
    return (
      ch.call_sign.toLowerCase().includes(q) ||
      ch.network.toLowerCase().includes(q) ||
      ch.display_name.toLowerCase().includes(q) ||
      (ch.current_program?.title?.toLowerCase().includes(q) ?? false)
    );
  });

  const handlePlay = (ch: GuideChannel | GridChannel) => {
    const isGrid = 'airings' in ch;
    const guideCh: GuideChannel = {
      identifier: ch.identifier,
      call_sign: ch.call_sign,
      major: ch.major,
      minor: ch.minor,
      network: ch.network,
      kind: ch.kind,
      display_name: ch.display_name,
      logo_url: ch.logo_url,
      current_program: isGrid ? (ch as GridChannel).airings[0] : (ch as GuideChannel).current_program
    };
    setPlaying(guideCh);
  };

  return (
    <>
      {playing && (
        <VideoPlayer 
          key={playing.identifier}
          channel={{
            identifier: playing.identifier,
            call_sign: playing.call_sign,
            major: playing.major,
            minor: playing.minor,
            network: playing.network,
            kind: playing.kind,
            display_name: playing.display_name
          }} 
          onClose={() => setPlaying(null)} 
        />
      )}

      <div className="min-h-screen flex flex-col bg-surface">
        {/* Header */}
        <header className="sticky top-0 z-10 glass border-b border-line-card">
          <div className="max-w-7xl mx-auto px-4 sm:px-6 py-2 sm:py-4 flex flex-wrap items-center gap-x-2 gap-y-2 sm:gap-4">
            {/* Logo */}
            <div className="flex items-center gap-2 sm:mr-4">
              <div className="accent-gradient w-8 h-8 rounded-lg flex items-center justify-center shrink-0 shadow-lg shadow-accent/20">
                <svg className="w-4 h-4 text-accent-content" fill="none" viewBox="0 0 24 24" stroke="currentColor" strokeWidth={3}>
                  <path strokeLinecap="round" strokeLinejoin="round" d="M6 20.25h12m-7.5-3v3m3-3v3m-10.125-3h17.25c.621 0 1.125-.504 1.125-1.125V4.875C21 4.254 20.496 3.75 19.875 3.75H4.125C3.504 3.75 3 4.254 3 4.875v11.25c0 .621.504 1.125 1.125 1.125z" />
                </svg>
              </div>
              <span className="hidden sm:inline font-black text-lg tracking-tight uppercase italic italic-accent">Tablo</span>
            </div>

            {/* Navigation Tabs */}
            <nav className="flex items-center gap-1 mr-auto">
              <button 
                onClick={() => setTab("live")}
                className={`px-2 sm:px-4 min-h-11 rounded-full text-sm font-bold tracking-wide transition
                           ${activeTab === "live" ? "bg-accent/15 text-accent" : "text-content-secondary hover:text-content"}`}
              >
                Live TV
              </button>
              <button 
                onClick={() => setTab("grid")}
                className={`px-2 sm:px-4 min-h-11 rounded-full text-sm font-bold tracking-wide transition
                           ${activeTab === "grid" ? "bg-accent/15 text-accent" : "text-content-secondary hover:text-content"}`}
              >
                Guide
              </button>
              <button 
                onClick={() => setTab("library")}
                className={`px-2 sm:px-4 min-h-11 rounded-full text-sm font-bold tracking-wide transition
                           ${activeTab === "library" ? "bg-accent/15 text-accent" : "text-content-secondary hover:text-content"}`}
              >
                Library
              </button>
            </nav>

            {/* Search */}
            {activeTab === "live" && (
              <div className="relative order-last w-full sm:order-none sm:w-auto sm:flex-1 sm:max-w-sm">
                <svg className="absolute left-3 top-1/2 -translate-y-1/2 w-4 h-4 text-content-muted"
                     fill="none" viewBox="0 0 24 24" stroke="currentColor" strokeWidth={2}>
                  <path strokeLinecap="round" strokeLinejoin="round" d="M21 21l-6-6m2-5a7 7 0 11-14 0 7 7 0 0114 0z" />
                </svg>
                <input
                  type="search"
                  aria-label="Search programs and channels"
                  value={filter}
                  onChange={e => setFilter(e.target.value)}
                  placeholder="Search programs, channels..."
                  className="w-full pl-10 pr-4 h-11 rounded-xl bg-fill border border-line-control
                             text-sm placeholder-content-muted focus:outline-none focus:ring-1 focus:ring-accent
                             focus:bg-fill-strong transition shadow-inner"
                />
              </div>
            )}

            <div className="flex items-center sm:ml-4">
              <ProfileMenu
                email={account?.email ?? null}
                devices={account?.devices ?? []}
                activeSid={account?.active_sid ?? null}
                onLogout={onLogout}
              />
            </div>
          </div>
        </header>

        {/* Main content */}
        <main className="flex-1 max-w-7xl mx-auto w-full px-4 sm:px-6 py-6 sm:py-10">
          {activeTab === "live" && (
            <>
              <div className="mb-8 flex items-baseline justify-between">
                <div>
                  <h1 className="text-3xl font-black tracking-tight text-content mb-2 uppercase italic">ON AIR NOW</h1>
                  <p className="text-content-muted text-sm font-medium tracking-wide uppercase">Browse your local guide and start watching instantly</p>
                </div>
                <div className="text-right">
                  <p className="text-2xl font-mono text-accent font-bold whitespace-nowrap">
                    {new Date(now).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}
                  </p>
                  <p className="text-xs text-content-muted font-black tracking-widest uppercase whitespace-nowrap">Live Guide</p>
                </div>
              </div>

              {/* Content type filter chips */}
              <div className="flex gap-2 mb-6 overflow-x-auto pb-1 no-scrollbar">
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

              {isLoading && !channels.length ? (
                <div className="flex flex-col items-center justify-center py-48 gap-6 bg-fill rounded-3xl border border-line shadow-2xl">
                  <div className="w-12 h-12 rounded-full border-4 border-accent border-t-transparent animate-spin" />
                  <p className="text-content font-black tracking-tighter text-xl uppercase mb-1">Building Your Guide</p>
                </div>
              ) : (
                <div className="grid gap-4" style={{ gridTemplateColumns: "repeat(auto-fill, minmax(min(320px, 100%), 1fr))" }}>
                  {filtered.map(ch => (
                    <ChannelCard key={ch.identifier} channel={ch} now={now} onClick={() => setPlaying(ch)} />
                  ))}
                  {channels.length === 0 && (failed
                    ? <StatusMessage
                        title="The guide couldn't be loaded"
                        detail="Check that your Tablo is on and connected to the network."
                        onRetry={retry}
                      />
                    : <StatusMessage title="No channels yet" detail="Scan for channels in the Tablo app, then try again." onRetry={retry} />
                  )}
                  {filtered.length === 0 && channels.length > 0 && (
                    <StatusMessage title="Nothing matches right now" detail="Try another filter or search." />
                  )}
                </div>
              )}
            </>
          )}

          {activeTab === "grid" && (
            <div className="flex flex-col gap-6">
               <div className="mb-4">
                 <h1 className="text-3xl font-black tracking-tight text-content mb-2 uppercase italic">TV GUIDE</h1>
                 <p className="text-content-muted text-sm font-medium tracking-wide uppercase">Traditional timeline view of all upcoming airings</p>
               </div>
               <GuideGridView onPlay={handlePlay} />
            </div>
          )}

          {activeTab === "library" && (
            <div className="flex flex-col gap-6">
              <div className="mb-4">
                 <h1 className="text-3xl font-black tracking-tight text-content mb-2 uppercase italic">RECORDINGS</h1>
                 <p className="text-content-muted text-sm font-medium tracking-wide uppercase">Watch and manage your saved content</p>
              </div>
              <LibraryView />
            </div>
          )}
        </main>
      </div>
    </>
  );
}
