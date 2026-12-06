import { create } from "zustand";
import { SCENES, noiseScene } from "./scenes.ts";
import type { JournalEntry, Mindset, Scene } from "./types.ts";

const KEY = "prumo-mesa-v2";
const LEGACY_KEY = "prumo-mesa-v1";
const MAX_JOURNAL_ENTRIES = 5000;

function isJournalEntry(value: unknown): value is JournalEntry {
  if (!value || typeof value !== "object") return false;
  const item = value as Partial<JournalEntry>;
  return typeof item.id === "string" && typeof item.sceneId === "string"
    && typeof item.sceneTitle === "string"
    && ["compra", "venda", "fora"].includes(item.side ?? "")
    && typeof item.at === "number" && Number.isFinite(item.at)
    && typeof item.riskPct === "number" && Number.isFinite(item.riskPct)
    && (item.r == null || (typeof item.r === "number" && Number.isFinite(item.r)));
}

export type Overlays = {
  swings: boolean;
  zones: boolean;
  volume: boolean;
  patterns: boolean;
  candles: boolean;
  sma: boolean;
  trendline: boolean;
  rsi: boolean;
};

type Saved = {
  capital: number;
  riskPct: number;
  journal: JournalEntry[];
};

type Desk = {
  sceneId: string;
  noise: Scene | null;
  cursor: number | null;
  playing: boolean;
  overlays: Overlays;
  capital: number;
  riskPct: number;
  payoffR: number;
  winRate: number;
  trades: number;
  journal: JournalEntry[];
  mindset: Mindset | null;
  ready: boolean;
  scene: () => Scene;
  hydrate: () => void;
  pickScene: (id: string) => void;
  shuffleNoise: () => void;
  setCursor: (cursor: number | null) => void;
  togglePlay: () => void;
  tick: () => void;
  toggleOverlay: (key: keyof Overlays) => void;
  setCapital: (n: number) => void;
  setRiskPct: (n: number) => void;
  setPayoffR: (n: number) => void;
  setWinRate: (n: number) => void;
  setTrades: (n: number) => void;
  setMindset: (m: Mindset | null) => void;
  pushJournal: (entry: JournalEntry) => void;
  clearJournal: () => void;
};

function persist(partial: Saved) {
  try {
    localStorage.setItem(KEY, JSON.stringify(partial));
  } catch {
    /* ignore quota */
  }
}

export const useDesk = create<Desk>((set, get) => ({
  sceneId: SCENES[0].id,
  noise: null,
  cursor: null,
  playing: false,
  overlays: {
    swings: true,
    zones: true,
    volume: true,
    patterns: true,
    candles: true,
    sma: false,
    trendline: true,
    rsi: true,
  },
  capital: 2000,
  riskPct: 1,
  payoffR: 2,
  winRate: 48,
  trades: 200,
  journal: [],
  mindset: null,
  ready: false,
  scene: () => get().noise ?? SCENES.find((s) => s.id === get().sceneId) ?? SCENES[0],
  hydrate: () => {
    if (get().ready) return;
    try {
      const raw = localStorage.getItem(KEY) ?? localStorage.getItem(LEGACY_KEY);
      if (!raw) {
        set({ ready: true });
        return;
      }
      const saved = JSON.parse(raw) as Partial<Saved>;
      const capital = typeof saved.capital === "number" && Number.isFinite(saved.capital) && saved.capital > 0
        ? saved.capital : 2000;
      const riskPct = typeof saved.riskPct === "number" && Number.isFinite(saved.riskPct)
        ? Math.min(5, Math.max(0.1, saved.riskPct)) : 1;
      const journal = Array.isArray(saved.journal)
        ? saved.journal.filter(isJournalEntry).slice(0, MAX_JOURNAL_ENTRIES)
        : [];
      set({ ready: true, capital, riskPct, journal });
      persist({ capital, riskPct, journal });
    } catch {
      set({ ready: true });
    }
  },
  pickScene: (id) => set({ sceneId: id, noise: null, cursor: null, playing: false, mindset: null }),
  shuffleNoise: () =>
    set({
      noise: noiseScene((Date.now() % 100000) + 1),
      cursor: null,
      playing: false,
      mindset: null,
    }),
  setCursor: (cursor) => set({ cursor, playing: false }),
  togglePlay: () => {
    const sc = get().scene();
    const cursor = get().cursor;
    if (cursor == null) {
      set({ cursor: Math.min(sc.decisionAt, sc.bars.length - 1), playing: true });
      return;
    }
    if (cursor >= sc.bars.length - 1) {
      set({ cursor: Math.min(sc.decisionAt, sc.bars.length - 1), playing: true });
      return;
    }
    set({ playing: !get().playing });
  },
  tick: () => {
    const sc = get().scene();
    const cursor = get().cursor ?? 0;
    if (cursor >= sc.bars.length - 1) set({ playing: false });
    else set({ cursor: cursor + 1 });
  },
  toggleOverlay: (key) =>
    set({ overlays: { ...get().overlays, [key]: !get().overlays[key] } }),
  setCapital: (capital) => {
    if (!Number.isFinite(capital) || capital <= 0) return;
    const next = { capital, riskPct: get().riskPct, journal: get().journal };
    set({ capital });
    persist(next);
  },
  setRiskPct: (riskPct) => {
    if (!Number.isFinite(riskPct)) return;
    riskPct = Math.min(5, Math.max(0.1, riskPct));
    const next = { capital: get().capital, riskPct, journal: get().journal };
    set({ riskPct });
    persist(next);
  },
  setPayoffR: (payoffR) => {
    if (Number.isFinite(payoffR)) set({ payoffR: Math.min(20, Math.max(0.1, payoffR)) });
  },
  setWinRate: (winRate) => {
    if (Number.isFinite(winRate)) set({ winRate: Math.min(100, Math.max(0, winRate)) });
  },
  setTrades: (trades) => {
    if (Number.isFinite(trades)) set({ trades: Math.min(100_000, Math.max(1, Math.floor(trades))) });
  },
  setMindset: (mindset) => set({ mindset }),
  pushJournal: (entry) => {
    if (!isJournalEntry(entry)) return;
    const journal = [entry, ...get().journal].slice(0, MAX_JOURNAL_ENTRIES);
    const next = { capital: get().capital, riskPct: get().riskPct, journal };
    set({ journal, mindset: null });
    persist(next);
  },
  clearJournal: () => {
    const next = { capital: get().capital, riskPct: get().riskPct, journal: [] };
    set({ journal: [] });
    persist(next);
  },
}));
