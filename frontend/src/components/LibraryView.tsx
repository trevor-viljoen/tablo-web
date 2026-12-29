import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { api, type Recording } from "../api/tablo";
import { StatusMessage } from "./StatusMessage";
import { VideoPlayer } from "./VideoPlayer";

export function LibraryView() {
  const [playing, setPlaying] = useState<Recording | null>(null);
  const { data: recordings = [], isLoading, isError, refetch } = useQuery({
    queryKey: ["library"],
    queryFn: () => api.library(),
    staleTime: 5 * 60_000,
  });

  if (isLoading) {
    return (
      <div className="flex flex-col items-center justify-center py-48 gap-4">
        <div className="w-12 h-12 rounded-full border-4 border-accent border-t-transparent animate-spin" />
        <p className="text-content-muted text-sm font-medium uppercase tracking-widest">Accessing Library...</p>
      </div>
    );
  }

  if (isError) {
    return (
      <StatusMessage
        title="Your recordings couldn't be loaded"
        detail="Check that your Tablo is on and connected to the network."
        onRetry={() => void refetch()}
      />
    );
  }

  return (
    <>
    {playing && <VideoPlayer key={playing.path} recording={playing} onClose={() => setPlaying(null)} />}
    <div className="grid gap-6" style={{ gridTemplateColumns: "repeat(auto-fill, minmax(min(280px, 100%), 1fr))" }}>
      {recordings.length === 0 ? (
        <StatusMessage title="No recordings yet" detail="Shows you record on your Tablo appear here." />
      ) : (
        recordings.map((rec) => (
          <div key={rec.identifier} className="group flex flex-col bg-surface-raised border border-line-card rounded-2xl overflow-hidden hover:border-accent/40 transition shadow-lg">
            <div className="aspect-video theme-dark bg-surface relative">
               {rec.thumbnail ? (
                 <img src={rec.thumbnail} alt={rec.title || ""} className="w-full h-full object-cover" />
               ) : (
                 <div className="w-full h-full flex items-center justify-center text-content-muted uppercase font-black text-xl italic">
                   Tablo
                 </div>
               )}
               <div className="absolute bottom-3 right-3 px-2 py-1 rounded bg-scrim/80 text-xs font-bold text-scrim-content tabular-nums">
                 {Math.round(rec.duration / 60)} MIN
               </div>
            </div>
            <div className="p-5 flex flex-col gap-1">
              <h3 className="font-bold text-content truncate leading-tight">{rec.title || "Untitled Recording"}</h3>
              <p className="text-xs text-content-muted line-clamp-2 leading-relaxed min-h-[2.5rem]">
                {rec.description || "No description available"}
              </p>
              <div className="mt-4 flex items-center justify-between">
                <span className="text-xs font-black text-content-muted uppercase tracking-widest">
                   {new Date(rec.start).toLocaleDateString()}
                </span>
                <button
                  onClick={() => setPlaying(rec)}
                  aria-label={`Play ${rec.title || "recording"}`}
                  className="w-11 h-11 rounded-full bg-fill flex items-center justify-center hover:bg-accent-fill hover:text-accent-content transition text-content-secondary">
                  <svg className="w-4 h-4" fill="currentColor" viewBox="0 0 24 24">
                    <path d="M8 5v14l11-7z" />
                  </svg>
                </button>
              </div>
            </div>
          </div>
        ))
      )}
    </div>
    </>
  );
}
