import type { BacktestTrade } from "./types.ts";

export type TaxEstimate = {
  total: number;
  swingTax: number;
  dayTradeTax: number;
  note: string;
};

function monthOf(time: string): string {
  return /^\d{4}-\d{2}/.test(time) ? time.slice(0, 7) : "n/d";
}
function dayOf(time: string): string {
  return /^\d{4}-\d{2}-\d{2}/.test(time) ? time.slice(0, 10) : time;
}

function taxWithCarry(byMonth: Map<string, number>, ratePct: number): number {
  const months = [...byMonth.keys()].sort();
  let carry = 0;
  let tax = 0;
  for (const m of months) {
    const net = byMonth.get(m) ?? 0;
    if (net < 0) {
      carry += -net;
    } else {
      const used = Math.min(carry, net);
      carry -= used;
      tax += (net - used) * (ratePct / 100);
    }
  }
  return tax;
}

/**
 * Estimativa aproximada de IR sobre renda variável (ações BR): 15% swing, 20% day trade,
 * apuração mensal com compensação de prejuízo por categoria. Ignora isenção de R$ 20 mil,
 * IRRF "dedo-duro", custos dedutíveis e regras de outros ativos. Não é aconselhamento fiscal.
 */
export function estimateSwingTax(trades: BacktestTrade[]): TaxEstimate {
  const swing = new Map<string, number>();
  const day = new Map<string, number>();
  for (const t of trades) {
    const isDay = dayOf(t.entryTime) === dayOf(t.exitTime);
    const bucket = isDay ? day : swing;
    const key = monthOf(t.exitTime);
    bucket.set(key, (bucket.get(key) ?? 0) + t.netPnl);
  }
  const swingTax = taxWithCarry(swing, 15);
  const dayTradeTax = taxWithCarry(day, 20);
  return {
    total: swingTax + dayTradeTax,
    swingTax,
    dayTradeTax,
    note: "Estimativa simplificada (15% swing / 20% day trade, compensação mensal de prejuízo); ignora isenção de R$ 20 mil/mês e IRRF.",
  };
}
