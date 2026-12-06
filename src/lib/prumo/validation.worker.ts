// Executa o walk-forward (otimização + teste de permutação aninhado) fora da thread da interface.
import { runWalkForwardValidation } from "./validation.ts";
import type { WalkForwardOptions } from "./validation.ts";
import type { MarketDataset, StrategyId } from "./types.ts";

type Request = { dataset: MarketDataset; strategyId: StrategyId; opts: WalkForwardOptions };
const ctx = self as unknown as {
  onmessage: ((event: { data: Request }) => void) | null;
  postMessage: (message: unknown) => void;
};

ctx.onmessage = (event) => {
  try {
    const { dataset, strategyId, opts } = event.data;
    ctx.postMessage({ ok: true, report: runWalkForwardValidation(dataset, strategyId, opts) });
  } catch (err) {
    ctx.postMessage({ ok: false, error: err instanceof Error ? err.message : "Falha na validação Walk-Forward." });
  }
};
