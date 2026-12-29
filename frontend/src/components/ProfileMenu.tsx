import { useState, useRef, useEffect, useCallback } from "react";
import { api, type AuthStatus } from "../api/tablo";
import { THEMES, getTheme, setTheme, type Theme } from "../theme";
import { QUALITIES, getQuality, setQuality, type Quality } from "../api/quality";

interface Props {
  email: string | null;
  devices: AuthStatus["devices"];
  activeSid: string | null;
  onLogout: () => void;
}

export function ProfileMenu({ email, devices, activeSid, onLogout }: Props) {
  const [open, setOpen] = useState(false);
  const [quality, setQualityState] = useState(getQuality);
  const [theme, setThemeState] = useState(getTheme);
  const [generating, setGenerating] = useState(false);
  const ref = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!open) return;
    const handler = (e: MouseEvent) => {
      if (ref.current && !ref.current.contains(e.target as Node)) setOpen(false);
    };
    document.addEventListener("mousedown", handler);
    return () => document.removeEventListener("mousedown", handler);
  }, [open]);

  const generateDebugReport = useCallback(async () => {
    setGenerating(true);
    try {
      const serverReport = await api.debugReport().catch((e) => ({ error: String(e) }));
      const report = {
        generated_at: new Date().toISOString(),
        browser: {
          user_agent: navigator.userAgent,
          platform: navigator.platform,
          language: navigator.language,
          screen: `${screen.width}x${screen.height}`,
          viewport: `${window.innerWidth}x${window.innerHeight}`,
          online: navigator.onLine,
        },
        server: serverReport,
      };
      const blob = new Blob([JSON.stringify(report, null, 2)], { type: "application/json" });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `tablo-debug-${Date.now()}.json`;
      a.click();
      URL.revokeObjectURL(url);
    } finally {
      setGenerating(false);
      setOpen(false);
    }
  }, []);

  const changeQuality = (value: Quality) => {
    setQuality(value);
    setQualityState(value);
  };

  const changeTheme = (value: Theme) => {
    setTheme(value);
    setThemeState(value);
  };

  const switchDevice = async (sid: string) => {
    await api.selectDevice(sid);
    // Channels, guide and recordings all belong to one Tablo, so start afresh
    window.location.reload();
  };

  const initials = email
    ? email.slice(0, 2).toUpperCase()
    : "?";

  return (
    <div className="relative" ref={ref}>
      <button
        onClick={() => setOpen(v => !v)}
        aria-expanded={open}
        className="w-11 h-11 rounded-full flex items-center justify-center text-xs font-black text-content-secondary hover:text-content transition border border-line-strong hover:border-line-control bg-fill hover:bg-fill-strong"
        title="Account"
      >
        {initials}
      </button>

      {open && (
        <div className="absolute right-0 top-12 w-64 rounded-2xl bg-surface-raised border border-line-strong shadow-2xl shadow-shade z-50 overflow-hidden">
          {email && (
            <div className="px-4 py-3 border-b border-line">
              <p className="text-xs font-black text-content-muted uppercase tracking-widest mb-0.5">Signed in as</p>
              <p className="text-sm font-semibold text-content truncate">{email}</p>
            </div>
          )}

          <div className="p-2">
            {devices.length > 1 && (
              <label className="block px-3 pt-1 pb-3 text-xs text-content-secondary">
                Tablo
                <select
                  value={activeSid ?? ""}
                  onChange={e => void switchDevice(e.target.value)}
                  className="mt-1 w-full h-11 px-3 rounded-xl bg-surface-overlay border border-line-control text-sm text-content"
                >
                  {devices.map(d => <option key={d.sid} value={d.sid}>{d.name}</option>)}
                </select>
              </label>
            )}
            <label className="block px-3 pt-1 pb-3 text-xs text-content-secondary">
              Video quality
              <select
                value={quality}
                onChange={e => changeQuality(e.target.value as Quality)}
                className="mt-1 w-full h-11 px-3 rounded-xl bg-surface-overlay border border-line-control text-sm text-content"
              >
                {QUALITIES.map(q => <option key={q.value} value={q.value}>{q.label}</option>)}
              </select>
            </label>
            <label className="block px-3 pt-1 pb-3 text-xs text-content-secondary">
              Theme
              <select
                value={theme}
                onChange={e => changeTheme(e.target.value as Theme)}
                className="mt-1 w-full h-11 px-3 rounded-xl bg-surface-overlay border border-line-control text-sm text-content"
              >
                {THEMES.map(t => <option key={t.value} value={t.value}>{t.label}</option>)}
              </select>
            </label>
            <button
              onClick={generateDebugReport}
              disabled={generating}
              className="w-full flex items-center gap-3 px-3 min-h-11 rounded-xl text-sm text-content-secondary hover:text-content hover:bg-fill transition text-left disabled:opacity-50 disabled:cursor-wait"
            >
              <svg className="w-4 h-4 shrink-0" fill="none" viewBox="0 0 24 24" stroke="currentColor" strokeWidth={2}>
                <path strokeLinecap="round" strokeLinejoin="round" d="M9 12h6m-6 4h6m2 5H7a2 2 0 01-2-2V5a2 2 0 012-2h5.586a1 1 0 01.707.293l5.414 5.414a1 1 0 01.293.707V19a2 2 0 01-2 2z" />
              </svg>
              {generating ? "Generating…" : "Download Debug Report"}
            </button>

            <div className="my-1 border-t border-line" />

            <button
              onClick={() => { setOpen(false); onLogout(); }}
              className="w-full flex items-center gap-3 px-3 min-h-11 rounded-xl text-sm text-danger hover:bg-danger/10 transition text-left"
            >
              <svg className="w-4 h-4 shrink-0" fill="none" viewBox="0 0 24 24" stroke="currentColor" strokeWidth={2}>
                <path strokeLinecap="round" strokeLinejoin="round" d="M17 16l4-4m0 0l-4-4m4 4H7m6 4v1a3 3 0 01-3 3H6a3 3 0 01-3-3V7a3 3 0 013-3h4a3 3 0 013 3v1" />
              </svg>
              Sign Out
            </button>
          </div>
        </div>
      )}
    </div>
  );
}
