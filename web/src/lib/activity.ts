import { useSyncExternalStore } from "react";

/** What the app is doing for the user right now: requests in flight, and when the last change (save, delete, start ...) finished.
 *  The activity bar shows it, so every button gives the same feedback: working, then done. */
interface State { pending: number; doneAt: number }
let state: State = { pending: 0, doneAt: 0 };
const subs = new Set<() => void>();
const emit = (s: Partial<State>) => { state = { ...state, ...s }; subs.forEach((f) => f()); };

export const activity = {
  begin: () => emit({ pending: state.pending + 1 }),
  /** `changed`: the request was a change (not a read) and it worked. */
  end: (changed: boolean) => emit({ pending: Math.max(0, state.pending - 1), ...(changed ? { doneAt: Date.now() } : {}) }),
};

export function useActivity(): State {
  return useSyncExternalStore((cb) => { subs.add(cb); return () => { subs.delete(cb); }; }, () => state);
}
