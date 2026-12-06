// Funções puras do rodapé de notícias (testáveis sem navegador).
export type NewsImpact = "ALTA" | "MEDIA" | "BAIXA";

export type NewsItem = {
  id: string;
  source: string;
  region: string;
  title: string;
  url: string;
  published_at: string;
  tags: string[];
  relevance: number;
  impact: NewsImpact | string;
};

export type NewsResponse = {
  items: NewsItem[];
  count: number;
  stale: boolean;
  warning: string | null;
  last_success_at: string | null;
  last_success_age_seconds?: number | null;
  refreshing?: boolean;
};

/** Idade legível e independente de fuso horário: "agora", "5 min", "2 h", "1 d". */
export function formatAge(iso: string, now: number = Date.now()): string {
  const ms = now - new Date(iso).getTime();
  if (!Number.isFinite(ms)) return "";
  const minutes = Math.floor(ms / 60_000);
  if (minutes < 1) return "agora";
  if (minutes < 60) return `${minutes} min`;
  const hours = Math.floor(minutes / 60);
  return hours < 24 ? `${hours} h` : `${Math.floor(hours / 24)} d`;
}

/** Duração de uma volta completa do rodapé: velocidade de leitura constante (~14 caracteres/s), entre 40 s e 600 s. */
export function tickerDurationSeconds(items: Pick<NewsItem, "title" | "source">[]): number {
  const chars = items.reduce((total, item) => total + item.title.length + item.source.length + 14, 0);
  return Math.min(600, Math.max(40, Math.round(chars / 14)));
}

/** Só http(s) abre fora do app: o motor já filtra, mas a interface não confia em ninguém. */
export function isSafeExternalUrl(url: string): boolean {
  try {
    const parsed = new URL(url);
    return (parsed.protocol === "https:" || parsed.protocol === "http:") && !parsed.username && !parsed.password;
  } catch {
    return false;
  }
}

/** Mensagem de status do rodapé quando não há notícias para rolar. */
export function emptyTickerMessage(state: { loading: boolean; offline: boolean; stale: boolean; refreshing: boolean }): string {
  if (state.offline) return "Motor Prumo offline — notícias indisponíveis";
  if (state.loading) return "Carregando notícias…";
  if (state.refreshing) return "Buscando notícias nas fontes…";
  return state.stale ? "Sem notícias recentes: as fontes não responderam" : "Nenhuma notícia relevante no momento";
}
