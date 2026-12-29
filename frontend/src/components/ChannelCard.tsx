import { useMemo } from "react";
import type { GuideChannel } from "../api/tablo";

interface Props {
  channel: GuideChannel;
  now: number;
  onClick: () => void;
}

export function ChannelCard({ channel, now, onClick }: Props) {
  const program = channel.current_program;
  
  // Calculate progress
  const progress = useMemo(() => {
    if (!program) return 0;
    const start = new Date(program.start).getTime();
    return Math.max(0, Math.min(100, ((now - start) / (program.duration * 1000)) * 100));
  }, [program, now]);

  return (
    <button
      onClick={onClick}
      className="group relative flex flex-col rounded-xl overflow-hidden
                 bg-surface-raised border border-line-card
                 hover:border-accent/40 hover:channel-glow
                 transition-all duration-200 text-left focus:outline-none focus:ring-2 focus:ring-accent"
    >
      <div className="flex p-4 gap-4 items-start">
        {/* Logo/Badge container */}
        <div className="flex flex-col items-center gap-2 shrink-0">
          <div className="w-16 h-12 flex items-center justify-center theme-dark bg-surface rounded-lg p-1.5 border border-line">
            {channel.logo_url ? (
              <img src={channel.logo_url} alt={channel.call_sign} className="max-w-full max-h-full object-contain" />
            ) : (
              <span className="text-xs font-bold text-content-muted">{channel.call_sign}</span>
            )}
          </div>
          <span className="text-xs font-black tracking-tighter text-content-muted uppercase">
            {channel.major > 0 ? `${channel.major}.${channel.minor}` : "OTT"}
          </span>
        </div>

        {/* Content */}
        <div className="flex-1 min-w-0">
          <p className="text-sm font-bold text-content truncate mb-0.5">
            {program?.title || "No Information"}
          </p>
          <p className="text-xs text-content-muted line-clamp-2 leading-5 h-10">
            {program?.description || `Watching ${channel.display_name}`}
          </p>
          
          {/* Progress bar */}
          {program && (
            <div className="mt-3">
              <div className="h-1 w-full bg-fill rounded-full overflow-hidden">
                <div 
                  className="h-full bg-accent transition-all duration-1000" 
                  style={{ width: `${progress}%` }} 
                />
              </div>
              <div className="flex justify-between mt-1 text-xs font-medium text-content-muted uppercase tracking-widest">
                <span>{new Date(program.start).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' })}</span>
                <span>{Math.round(program.duration / 60)}m</span>
              </div>
            </div>
          )}
        </div>
      </div>

      {/* Overlay play button on hover */}
      <div className="absolute inset-0 bg-accent/10 opacity-0 group-hover:opacity-100 transition-opacity flex items-center justify-center">
         <div className="w-12 h-12 rounded-full bg-accent-fill flex items-center justify-center shadow-lg transform scale-90 group-hover:scale-100 transition-transform">
            <svg className="w-6 h-6 text-accent-content translate-x-0.5" fill="currentColor" viewBox="0 0 24 24">
              <path d="M8 5v14l11-7z" />
            </svg>
         </div>
      </div>
    </button>
  );
}
