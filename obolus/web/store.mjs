// Progress and settings live in this browser only (localStorage). No accounts yet.
import { emptyProgress } from "/engine/skillmap.mjs";

const KEY = "obolus.v1";

export const DEFAULT_SETTINGS = {
  order: "lab-first", // or "reading-first"
  hintLimit: 4, // highest hint rung shown: 2 nudges only, 3 up to the command pattern, 4 full answer
  challenge: false, // challenge mode: no hints at all
  strategy: "fastest", // or "keep-open"
};

export function load() {
  try {
    const saved = JSON.parse(localStorage.getItem(KEY));
    if (saved?.progress?.version === 1) {
      return { progress: saved.progress, settings: { ...DEFAULT_SETTINGS, ...saved.settings } };
    }
  } catch {
    // Unreadable data starts fresh rather than breaking the app.
  }
  return { progress: emptyProgress(), settings: { ...DEFAULT_SETTINGS } };
}

export function save(state) {
  localStorage.setItem(KEY, JSON.stringify({ progress: state.progress, settings: state.settings }));
}

export function reset() {
  localStorage.removeItem(KEY);
}
