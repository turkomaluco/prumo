import test from "node:test";
import assert from "node:assert/strict";
import { emptyTickerMessage, formatAge, isSafeExternalUrl, tickerDurationSeconds } from "./news-format.ts";

const NOW = Date.parse("2026-12-01T15:00:00Z");

test("formatAge independe do fuso horário", () => {
  assert.equal(formatAge("2026-12-01T14:59:45Z", NOW), "agora");
  assert.equal(formatAge("2026-12-01T14:55:00Z", NOW), "5 min");
  assert.equal(formatAge("2026-12-01T12:00:00Z", NOW), "3 h");
  assert.equal(formatAge("2026-11-29T15:00:00Z", NOW), "2 d");
  assert.equal(formatAge("lixo", NOW), "");
});

test("duração do looping cresce com o texto e fica entre 40 s e 600 s", () => {
  const one = [{ title: "Fed mantém juros", source: "CNN" }];
  const many = Array.from({ length: 40 }, (_, i) => ({ title: `Manchete longa número ${i} sobre inflação e juros nos EUA`, source: "Bloomberg" }));
  assert.equal(tickerDurationSeconds(one), 40);
  assert.ok(tickerDurationSeconds(many) > tickerDurationSeconds(one));
  assert.equal(tickerDurationSeconds(Array.from({ length: 5000 }, () => many[0])), 600);
});

test("só links http(s) sem credenciais abrem fora do app", () => {
  assert.equal(isSafeExternalUrl("https://www.cnn.com/a"), true);
  assert.equal(isSafeExternalUrl("javascript:alert(1)"), false);
  assert.equal(isSafeExternalUrl("file:///c:/windows/system32"), false);
  assert.equal(isSafeExternalUrl("https://user:pw@a.com/"), false);
  assert.equal(isSafeExternalUrl("não é url"), false);
});

test("mensagens de estado do rodapé vazio", () => {
  const base = { loading: false, offline: false, stale: false, refreshing: false };
  assert.match(emptyTickerMessage({ ...base, offline: true }), /offline/);
  assert.match(emptyTickerMessage({ ...base, loading: true }), /Carregando/);
  assert.match(emptyTickerMessage({ ...base, refreshing: true }), /Buscando/);
  assert.match(emptyTickerMessage({ ...base, stale: true }), /não responderam/);
  assert.match(emptyTickerMessage(base), /Nenhuma notícia/);
});
