import { useEffect, useState } from "react";
import { Check, Loader2 } from "lucide-react";
import { useActivity } from "@/lib/activity";

/** A thin bar at the top and a small note in the corner: "Working…" while anything is being done, "Done" when a change finished.
 *  Quick requests (under a quarter of a second) show nothing, so reading pages does not flicker. */
export function ActivityBar() {
  const { pending, doneAt } = useActivity();
  const [working, setWorking] = useState(false);
  const [done, setDone] = useState(false);
  useEffect(() => {
    if (!pending) { setWorking(false); return; }
    const t = setTimeout(() => setWorking(true), 250);
    return () => clearTimeout(t);
  }, [pending]);
  useEffect(() => {
    if (!doneAt) return;
    setDone(true);
    const t = setTimeout(() => setDone(false), 2000);
    return () => clearTimeout(t);
  }, [doneAt]);
  return (
    <>
      {working && <div className="fixed inset-x-0 top-0 z-[60] h-0.5 animate-pulse bg-primary" aria-hidden />}
      <div role="status" aria-live="polite" className="pointer-events-none fixed bottom-4 right-4 z-[60]">
        {working
          ? <div className="flex items-center gap-2 rounded-full border bg-card px-3 py-1.5 text-xs shadow-md"><Loader2 className="h-3.5 w-3.5 animate-spin" />Working…</div>
          : done && <div className="flex items-center gap-2 rounded-full border border-emerald-200 bg-emerald-50 px-3 py-1.5 text-xs text-emerald-900 shadow-md"><Check className="h-3.5 w-3.5" />Done</div>}
      </div>
    </>
  );
}
