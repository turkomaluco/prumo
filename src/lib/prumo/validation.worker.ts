// Desativado permanentemente pelo Manifesto Prumo Quant v3.1 (Seções 3 e 13).
// Toda validação estatística (DSR, PBO, MinTRL, CPCV, IC 95%, estresse +25%) pertence
// exclusivamente ao núcleo soberano em Python (`engine/prumo_engine/validation.py`).
const ctx = self as unknown as {
  onmessage: ((event: MessageEvent) => void) | null;
  postMessage: (message: unknown) => void;
};

ctx.onmessage = () => {
  ctx.postMessage({
    ok: false,
    decision: "BLOQUEADO",
    orders_enabled: false,
    error:
      "BLOQUEADO pelo Manifesto v3.1: validação estatística paralela em WebWorker foi desativada; utilize exclusivamente o núcleo Python.",
  });
};
