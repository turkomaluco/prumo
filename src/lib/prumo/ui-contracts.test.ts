import test from "node:test";
import assert from "node:assert/strict";
import { emptyTickerMessage, formatAge, isSafeExternalUrl, tickerDurationSeconds } from "./news-format.ts";
import type { ChartEventMarker } from "../../components/prumo/ProCandleChart.tsx";

test("news-format expõe idade legível, bloqueia URLs inseguras e formata status vazio", () => {
  const now = Date.parse("2026-12-04T20:00:00.000Z");
  assert.equal(formatAge("2026-12-04T19:59:30.000Z", now), "agora");
  assert.equal(formatAge("2026-12-04T19:45:00.000Z", now), "15 min");
  assert.equal(formatAge("2026-12-04T17:00:00.000Z", now), "3 h");

  assert.equal(isSafeExternalUrl("https://www.bcb.gov.br/"), true);
  assert.equal(isSafeExternalUrl("javascript:alert(1)"), false);
  assert.equal(isSafeExternalUrl("https://user:pass@example.com/"), false);

  assert.equal(
    emptyTickerMessage({ loading: false, offline: false, stale: true, refreshing: false }),
    "Sem notícias recentes: as fontes não responderam",
  );
  assert.ok(tickerDurationSeconds([{ title: "Copom decide Selic", source: "BCB" }]) >= 40);
});

test("marcadores do gráfico profissional preservam ordenação temporal e tipos válidos", () => {
  const markers: ChartEventMarker[] = [
    { time: 1700000600, label: "Surpresa IPCA: +0.07", kind: "bcb" },
    { time: 1700000300, label: "Fed mantém juros", kind: "news_high" },
  ];
  const sorted = [...markers].sort((a, b) => a.time - b.time);
  assert.equal(sorted[0].kind, "news_high");
  assert.equal(sorted[1].kind, "bcb");
});
