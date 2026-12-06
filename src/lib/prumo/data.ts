import { sha256Hex } from "./hash.ts";
import type { Bar, DataSourceKind, DatasetMeta, MarketDataset, MarketVenue } from "./types.ts";

function parseLocaleNumber(raw: string): number {
  const cleaned = raw.trim().replace(/^["']|["']$/g, "").replace(/\s+/g, "");
  if (!cleaned || cleaned === "-" || cleaned.toLowerCase() === "null" || cleaned.toLowerCase() === "nan") {
    return Number.NaN;
  }
  if (cleaned.includes(",") && cleaned.includes(".")) {
    if (cleaned.lastIndexOf(",") > cleaned.lastIndexOf(".")) {
      return Number(cleaned.replace(/\./g, "").replace(",", "."));
    }
    return Number(cleaned.replace(/,/g, ""));
  }
  if (cleaned.includes(",")) {
    return Number(cleaned.replace(",", "."));
  }
  return Number(cleaned);
}

/** Divide uma linha CSV respeitando campos entre aspas. */
function splitCsvLine(line: string, sep: string): string[] {
  const out: string[] = [];
  let cur = "";
  let inQuotes = false;
  for (let i = 0; i < line.length; i++) {
    const ch = line[i];
    if (ch === '"') {
      if (inQuotes && line[i + 1] === '"') {
        cur += '"';
        i++;
      } else {
        inQuotes = !inQuotes;
      }
    } else if (ch === sep && !inQuotes) {
      out.push(cur);
      cur = "";
    } else {
      cur += ch;
    }
  }
  out.push(cur);
  return out;
}

const pad2 = (n: number | string) => String(n).padStart(2, "0");

type ParsedDate = { label: string; sortKey: number; hasTime: boolean; hasSeconds: boolean };

function fromComponents(y: number, mo: number, d: number, hh: number, mi: number, ss: number): ParsedDate | null {
  if (mo < 1 || mo > 12 || d < 1 || d > 31 || hh > 23 || mi > 59 || ss > 59) return null;
  const ts = Date.UTC(y, mo - 1, d, hh, mi, ss);
  if (!Number.isFinite(ts)) return null;
  return {
    label: `${y}-${pad2(mo)}-${pad2(d)}${hh || mi || ss ? ` ${pad2(hh)}:${pad2(mi)}${ss ? `:${pad2(ss)}` : ""}` : ""}`,
    sortKey: ts,
    hasTime: hh !== 0 || mi !== 0 || ss !== 0,
    hasSeconds: ss !== 0,
  };
}

function normalizeDate(raw: string, fallbackIndex: number): ParsedDate {
  const s = raw.trim().replace(/^["']|["']$/g, "");
  const br = s.match(/^(\d{2})\/(\d{2})\/(\d{4})(?:[ T](\d{2}):(\d{2})(?::(\d{2}))?)?$/);
  if (br) {
    const r = fromComponents(+br[3], +br[2], +br[1], +(br[4] ?? 0), +(br[5] ?? 0), +(br[6] ?? 0));
    if (r) return r;
  }
  // ISO (com ou sem hora). A hora é tratada como "relógio da bolsa" (sem conversão de fuso).
  const iso = s.match(/^(\d{4})-(\d{2})-(\d{2})(?:[ T](\d{2}):(\d{2})(?::(\d{2}))?(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?$/);
  if (iso) {
    const r = fromComponents(+iso[1], +iso[2], +iso[3], +(iso[4] ?? 0), +(iso[5] ?? 0), +(iso[6] ?? 0));
    if (r) return r;
  }
  const num = Number(s);
  if (Number.isFinite(num) && num > 1e8) {
    const ms = num < 1e12 ? num * 1000 : num;
    const d = new Date(ms);
    const r = fromComponents(d.getUTCFullYear(), d.getUTCMonth() + 1, d.getUTCDate(), d.getUTCHours(), d.getUTCMinutes(), d.getUTCSeconds());
    if (r) return { ...r, sortKey: ms };
  }
  const parsed = Date.parse(s);
  if (Number.isFinite(parsed)) {
    const d = new Date(parsed);
    const r = fromComponents(d.getFullYear(), d.getMonth() + 1, d.getDate(), d.getHours(), d.getMinutes(), d.getSeconds());
    if (r) return { ...r, sortKey: r.sortKey };
  }
  return { label: `barra-${fallbackIndex + 1}`, sortKey: fallbackIndex, hasTime: false, hasSeconds: false };
}

function inferTimeframe(sortKeys: number[]): { tf: string; intraday: boolean } | null {
  if (sortKeys.length < 6) return null;
  const deltas: number[] = [];
  for (let i = 1; i < sortKeys.length; i++) deltas.push(sortKeys[i] - sortKeys[i - 1]);
  deltas.sort((a, b) => a - b);
  const median = deltas[Math.floor(deltas.length / 2)];
  const minutes = median / 60_000;
  if (!(minutes > 0)) return null;
  if (minutes < 1300) {
    if (minutes >= 60 && Math.abs(minutes / 60 - Math.round(minutes / 60)) < 0.01) return { tf: `${Math.round(minutes / 60)}h`, intraday: true };
    return { tf: `${Math.max(1, Math.round(minutes))}m`, intraday: true };
  }
  if (minutes < 60 * 24 * 4) return { tf: "1D", intraday: false };
  if (minutes < 60 * 24 * 20) return { tf: "1W", intraday: false };
  return { tf: "1MO", intraday: false };
}

const DAILY_ALIASES = /^(1?d|d1|diario|diário|daily)$/i;

export type ParseCsvOptions = {
  symbol: string;
  market?: MarketVenue;
  /** Se omitido (ou "auto"), é inferido da mediana dos intervalos entre barras. */
  timeframe?: string;
  source?: DataSourceKind;
  provider?: string;
  currency?: string;
};

export function parseOhlcvCsv(csvText: string, opts: ParseCsvOptions): MarketDataset {
  const lines = csvText
    .replace(/\r\n/g, "\n")
    .split("\n")
    .map((l) => l.trim())
    .filter((l) => l.length > 0 && !l.startsWith("#"));

  if (lines.length < 3) {
    throw new Error("Arquivo histórico precisa ter cabeçalho e pelo menos 2 barras válidas.");
  }

  const headerLine = lines[0];
  const sep = headerLine.includes(";") ? ";" : headerLine.includes("\t") ? "\t" : ",";
  const headers = splitCsvLine(headerLine, sep).map((h) =>
    h
      .trim()
      .toLowerCase()
      .replace(/^["']|["']$/g, "")
      .normalize("NFD")
      .replace(/[\u0300-\u036f]/g, ""),
  );

  const used: number[] = [];
  const findCol = (candidates: string[]) => {
    let idx = headers.findIndex((h, i) => !used.includes(i) && candidates.includes(h));
    if (idx < 0) idx = headers.findIndex((h, i) => !used.includes(i) && candidates.some((c) => h.includes(c)));
    if (idx >= 0) used.push(idx);
    return idx;
  };

  const dateCol = findCol(["date", "data", "datetime", "time", "timestamp", "pregao"]);
  const adjCloseCol = findCol(["adj close", "adj_close", "adjclose", "fechamento ajustado", "close ajustado"]);
  const openCol = findCol(["open", "abertura", "aberto"]);
  const highCol = findCol(["high", "maxima", "max"]);
  const lowCol = findCol(["low", "minima", "min"]);
  const closeCol = findCol(["close", "fechamento", "ultimo", "preco"]);
  const volCol = findCol(["volume", "vol", "quantidade", "negocios"]);

  const effectiveCloseCol = adjCloseCol >= 0 ? adjCloseCol : closeCol;
  if (openCol < 0 || highCol < 0 || lowCol < 0 || effectiveCloseCol < 0) {
    throw new Error(`Colunas OHLC obrigatórias não encontradas. Cabeçalho lido: [${headers.join(", ")}]`);
  }

  type Row = { sortKey: number; label: string; hasTime: boolean; hasSeconds: boolean; o: number; h: number; l: number; c: number; v: number };
  const rawRows: Row[] = [];
  const warnings: string[] = [];
  let skipped = 0;
  let unsortedInput = false;

  for (let i = 1; i < lines.length; i++) {
    const cols = splitCsvLine(lines[i], sep);
    if (cols.length < 4) {
      skipped++;
      continue;
    }
    const parsedDate =
      dateCol >= 0
        ? normalizeDate(cols[dateCol] ?? "", i)
        : { label: `barra-${i}`, sortKey: i, hasTime: false, hasSeconds: false };
    let o = parseLocaleNumber(cols[openCol] ?? "");
    let h = parseLocaleNumber(cols[highCol] ?? "");
    let l = parseLocaleNumber(cols[lowCol] ?? "");
    const c = parseLocaleNumber(cols[effectiveCloseCol] ?? "");
    const v = volCol >= 0 ? parseLocaleNumber(cols[volCol] ?? "0") : 0;

    if (![o, h, l, c].every(Number.isFinite) || o <= 0 || h <= 0 || l <= 0 || c <= 0) {
      skipped++;
      continue;
    }

    if (adjCloseCol >= 0 && closeCol >= 0 && adjCloseCol !== closeCol) {
      const rawC = parseLocaleNumber(cols[closeCol] ?? "");
      if (Number.isFinite(rawC) && rawC > 0) {
        const factor = c / rawC;
        o *= factor;
        h *= factor;
        l *= factor;
      }
    }

    if (h < Math.max(o, c) || l > Math.min(o, c) || l > h) {
      skipped++;
      continue;
    }

    if (rawRows.length > 0 && parsedDate.sortKey < rawRows[rawRows.length - 1].sortKey) unsortedInput = true;
    rawRows.push({ ...parsedDate, o, h, l, c, v: Number.isFinite(v) && v >= 0 ? v : 0 });
  }

  if (skipped > 0) warnings.push(`${skipped} linha(s) descartada(s) por valores ausentes ou OHLC incoerente.`);
  if (rawRows.length < 30) {
    throw new Error(`Série insuficiente após limpeza: apenas ${rawRows.length} barras válidas (mínimo 30).`);
  }
  if (unsortedInput) warnings.push("Linhas fora de ordem cronológica foram reordenadas.");

  rawRows.sort((a, b) => a.sortKey - b.sortKey);
  const deduped: Row[] = [];
  let duplicates = 0;
  for (const row of rawRows) {
    const prev = deduped[deduped.length - 1];
    // Deduplica pelo timestamp COMPLETO (nunca colapsa barras intradiárias de um mesmo dia).
    if (prev && dateCol >= 0 && prev.sortKey === row.sortKey) {
      deduped[deduped.length - 1] = row;
      duplicates++;
    } else {
      deduped.push(row);
    }
  }
  if (duplicates > 0) warnings.push(`${duplicates} barra(s) com timestamp duplicado consolidada(s).`);

  const intradayData = deduped.some((r) => r.hasTime);
  const anySeconds = deduped.some((r) => r.hasSeconds);
  const fmt = (r: Row) => {
    if (!intradayData || dateCol < 0) return r.label;
    const base = r.label.slice(0, 10);
    const d = new Date(r.sortKey);
    const time = `${pad2(d.getUTCHours())}:${pad2(d.getUTCMinutes())}${anySeconds ? `:${pad2(d.getUTCSeconds())}` : ""}`;
    return /^\d{4}-\d{2}-\d{2}/.test(base) ? `${base} ${time}` : r.label;
  };

  const bars: Bar[] = deduped.map((r, idx) => ({ t: idx, time: fmt(r), o: r.o, h: r.h, l: r.l, c: r.c, v: r.v }));

  // Timeframe: informado pelo usuário, salvo quando contradiz o espaçamento real das datas.
  const inferred = dateCol >= 0 ? inferTimeframe(deduped.map((r) => r.sortKey)) : null;
  const provided = opts.timeframe && opts.timeframe.trim().toLowerCase() !== "auto" ? opts.timeframe.trim() : undefined;
  let timeframe = provided ?? inferred?.tf ?? "1D";
  if (provided && inferred) {
    const providedDaily = DAILY_ALIASES.test(provided);
    if (inferred.intraday && providedDaily) {
      warnings.push(`Timeframe informado (${provided}) contradiz as datas intradiárias; usando ${inferred.tf}.`);
      timeframe = inferred.tf;
    } else if (!inferred.intraday && !providedDaily && /^\d+\s*(m|min|h)$/i.test(provided)) {
      warnings.push(`Timeframe informado (${provided}) contradiz o espaçamento diário das datas; usando ${inferred.tf}.`);
      timeframe = inferred.tf;
    }
  }

  // Qualidade dos dados.
  const spikes: string[] = [];
  for (let i = 1; i < bars.length; i++) {
    const ret = Math.abs(bars[i].c / bars[i - 1].c - 1);
    if (ret > 0.25 && spikes.length < 3) spikes.push(`${bars[i].time} (${(ret * 100).toFixed(0)}%)`);
  }
  if (spikes.length > 0) {
    warnings.push(`Variações > 25% entre fechamentos (possível desdobramento/grupamento não ajustado): ${spikes.join(", ")}.`);
  }
  const zeroVol = bars.filter((b) => b.v <= 0).length;
  if (zeroVol / bars.length > 0.2) {
    warnings.push(`${((zeroVol / bars.length) * 100).toFixed(0)}% das barras sem volume: filtros de volume e limite de participação ficam inativos.`);
  }
  if (!intradayData && dateCol >= 0 && timeframe === "1D") {
    let longGaps = 0;
    for (let i = 1; i < deduped.length; i++) if (deduped[i].sortKey - deduped[i - 1].sortKey > 10 * 86_400_000) longGaps++;
    if (longGaps > 0) warnings.push(`${longGaps} intervalo(s) > 10 dias corridos entre barras diárias (dados faltantes?).`);
  }

  const canonical = bars
    .map((b) => `${b.time}|${b.o.toFixed(4)}|${b.h.toFixed(4)}|${b.l.toFixed(4)}|${b.c.toFixed(4)}|${b.v}`)
    .join("\n");
  const sha256 = sha256Hex(canonical);
  const hash = sha256.slice(0, 16);
  const market = opts.market ?? "B3";

  const meta: DatasetMeta = {
    id: `${opts.symbol.trim().toUpperCase()}-${hash}`,
    symbol: opts.symbol.trim().toUpperCase(),
    market,
    timeframe,
    source: opts.source ?? "real",
    provider: opts.provider ?? "CSV Importado",
    currency: opts.currency ?? (market === "US" || market === "CRYPTO" ? "USD" : "BRL"),
    hash,
    sha256,
    fromDate: bars[0].time ?? "0",
    toDate: bars[bars.length - 1].time ?? String(bars.length - 1),
    barCount: bars.length,
    warnings,
  };

  return { meta, bars };
}

/**
 * Série SINTÉTICA (senoide determinística em formato B3) para testes rápidos da interface.
 * Nunca é dado de mercado: fica marcada como `synthetic` em todo o pipeline e relatórios.
 */
export function buildSampleB3Dataset(symbol = "AMOSTRA_SINTETICA", rows = 520): MarketDataset {
  const header = "Data;Abertura;Maxima;Minima;Fechamento;Volume";
  const lines = [header];
  let price = 126500;
  for (let i = 0; i < rows; i++) {
    const dt = new Date(Date.UTC(2024, 0, 2 + i));
    const iso = dt.toISOString().slice(0, 10);
    const regime = Math.sin(i / 28) * 650;
    const micro = Math.cos(i / 4) * 320 + Math.sin(i * 1.7) * 190;
    const drift = 42;
    const o = price;
    const c = Math.max(50000, o + drift + (regime + micro) * 0.14);
    const h = Math.max(o, c) + Math.abs(Math.sin(i / 3)) * 520 + 180;
    const l = Math.min(o, c) - Math.abs(Math.cos(i / 5)) * 510 - 170;
    const v = Math.round(12_000_000 * (0.8 + 0.5 * Math.abs(Math.sin(i / 6))));
    price = c;
    // Escala para um preço "de ação" (~R$ 30), negociável com capital de varejo.
    const sc = 1 / 4000;
    lines.push(
      `${iso};${(o * sc).toFixed(2).replace(".", ",")};${(h * sc).toFixed(2).replace(".", ",")};${(l * sc).toFixed(2).replace(".", ",")};${(c * sc).toFixed(2).replace(".", ",")};${v}`,
    );
  }
  const ds = parseOhlcvCsv(lines.join("\n"), {
    symbol,
    market: "B3",
    timeframe: "1D",
    source: "synthetic",
    provider: "Amostra sintética local (senoide) — NÃO é dado de mercado",
    currency: "BRL",
  });
  ds.meta.warnings.push(
    "Série sintética gerada por fórmula: serve apenas para testar a interface. Importe o CSV oficial da B3/corretora para qualquer análise.",
  );
  return ds;
}

export function datasetFromSyntheticBars(
  bars: Bar[],
  opts: { symbol: string; market?: MarketVenue; timeframe?: string; provider?: string },
): MarketDataset {
  const normalized: Bar[] = bars.map((b, idx) => ({
    t: idx,
    time: b.time ?? `barra-${idx + 1}`,
    o: b.o,
    h: b.h,
    l: b.l,
    c: b.c,
    v: b.v,
  }));
  const canonical = normalized
    .map((b) => `${b.time}|${b.o.toFixed(4)}|${b.h.toFixed(4)}|${b.l.toFixed(4)}|${b.c.toFixed(4)}|${b.v}`)
    .join("\n");
  const sha256 = sha256Hex(canonical);
  const hash = sha256.slice(0, 16);
  const market = opts.market ?? "SINTETICO";
  return {
    meta: {
      id: `${opts.symbol.toUpperCase()}-${hash}`,
      symbol: opts.symbol.toUpperCase(),
      market,
      timeframe: opts.timeframe ?? "1D",
      source: "synthetic",
      provider: opts.provider ?? "Gerador Sintético Prumo",
      currency: "BRL",
      hash,
      sha256,
      fromDate: normalized[0]?.time ?? "0",
      toDate: normalized[normalized.length - 1]?.time ?? String(normalized.length - 1),
      barCount: normalized.length,
      warnings: ["Série sintética: não representa cotações reais de mercado."],
    },
    bars: normalized,
  };
}
