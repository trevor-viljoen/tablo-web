interface Props {
  title: string;
  detail?: string;
  onRetry?: () => void;
}

/** Shown in place of content that is empty or failed to load. */
export function StatusMessage({ title, detail, onRetry }: Props) {
  return (
    <div role="status" className="col-span-full flex flex-col items-center gap-2 px-4 py-24 text-center">
      <p className="text-base font-semibold text-white">{title}</p>
      {detail && <p className="text-sm text-white/70">{detail}</p>}
      {onRetry && (
        <button onClick={onRetry} className="mt-2 min-h-11 px-6 rounded-xl glass text-sm hover:bg-white/5 transition">
          Try again
        </button>
      )}
    </div>
  );
}
