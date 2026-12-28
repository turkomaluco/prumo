import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Pause, Play, RefreshCw } from "lucide-react";
import { engineRequest, EngineError } from "@/lib/engine/client";
import { openExternal } from "@/lib/engine/external";
import { emptyTickerMessage, formatAge, isSafeExternalUrl, tickerDurationSeconds } from "@/lib/prumo/news-format";
import type { NewsItem, NewsResponse } from "@/lib/prumo/news-format";

const POLL_MS = 60_000;

/** Rodapé fixo com manchetes mundiais em looping. Contexto de atenção — nunca sinal de compra/venda. */
export function NewsTicker() {
  const [data, setData] = useState<NewsResponse | null>(null);
  const [offline, setOffline] = useState(false);
  const [loading, setLoading] = useState(true);
  const [paused, setPaused] = useState(false);
  const [now, setNow] = useState(() => Date.now());
  const refreshTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  const load = useCallback(async () => {
    try {
      const response = await engineRequest<NewsResponse>("/api/v1/intelligence/news?limit=40&min_relevance=15");
      setData(response);
      setOffline(false);
    } catch (err) {
      setOffline(err instanceof EngineError ? err.code === "unreachable" || err.code === "timeout" : true);
    } finally {
      setLoading(false);
      setNow(Date.now());
    }
  }, []);

  useEffect(() => {
    void load();
    const timer = setInterval(() => void load(), POLL_MS);
    return () => {
      clearInterval(timer);
      if (refreshTimerRef.current !== null) {
        clearTimeout(refreshTimerRef.current);
        refreshTimerRef.current = null;
      }
    };
  }, [load]);

  const refresh = useCallback(async () => {
    try {
      await engineRequest("/api/v1/intelligence/news/refresh", { method: "POST", body: "{}" });
      if (refreshTimerRef.current !== null) clearTimeout(refreshTimerRef.current);
      refreshTimerRef.current = setTimeout(() => {
        refreshTimerRef.current = null;
        void load();
      }, 8_000);
    } catch (err) {
      console.warn("[NewsTicker] Falha ao atualizar notícias:", err);
      setOffline(err instanceof EngineError ? err.code === "unreachable" || err.code === "timeout" : true);
    }
  }, [load]);

  const items: NewsItem[] = data?.items ?? [];
  const duration = useMemo(() => tickerDurationSeconds(items), [items]);
  const stale = offline || (data?.stale ?? true);
  const lastUpdateAge = data?.last_success_at ? formatAge(data.last_success_at, now) : "sem coleta";

  const renderItems = (hidden: boolean) =>
    items.map((item) => (
      <li key={`${hidden ? "b" : "a"}-${item.id}`} aria-hidden={hidden || undefined} className="inline-flex shrink-0 items-center gap-2 pr-10">
        {item.impact === "ALTA" && (
          <span className="rounded bg-oxide px-1.5 py-0.5 text-[10px] font-semibold tracking-wide text-bg">ALTA</span>
        )}
        <span className="text-[11px] text-bg/60 tabular-nums">{formatAge(item.published_at, now)}</span>
        <span className="text-[11px] font-medium text-bg/80">{item.source}</span>
        {isSafeExternalUrl(item.url) ? (
          <a
            href={item.url}
            rel="noopener noreferrer"
            tabIndex={hidden ? -1 : 0}
            onClick={(event) => {
              event.preventDefault();
              void openExternal(item.url);
            }}
            className="text-sm text-bg underline-offset-2 hover:underline focus-visible:underline"
          >
            {item.title}
          </a>
        ) : (
          <span className="text-sm text-bg/85" title="Link externo bloqueado por política de segurança">
            {item.title}
          </span>
        )}
      </li>
    ));

  return (
    <>
      <div aria-hidden="true" className="h-10" />
      <footer
        role="region"
        aria-label="Notícias do mercado (contexto, não sinal de operação)"
        className="fixed inset-x-0 bottom-0 z-40 flex h-10 items-center gap-3 border-t border-ink bg-ink px-3 text-bg"
      >
        <span className="flex shrink-0 items-center gap-2 text-[11px] font-semibold tracking-widest uppercase">
          <span
            className={`size-2 rounded-full ${stale ? "bg-oxide" : "bg-pine"}`}
            title={stale ? (data?.warning ?? "DADOS DE NOTÍCIAS DESATUALIZADOS") : `Notícias atualizadas (${lastUpdateAge})`}
          />
          Notícias
          <span className="text-[10px] font-normal tracking-normal normal-case text-bg/65 tabular-nums">
            ({lastUpdateAge})
          </span>
          {stale && (
            <span className="rounded bg-oxide px-1.5 py-0.5 text-[10px] font-semibold tracking-wide text-bg">
              DADOS DE NOTÍCIAS DESATUALIZADOS
            </span>
          )}
        </span>

        <div className="prumo-ticker-viewport relative min-w-0 flex-1 overflow-hidden">
          {items.length > 0 ? (
            <ul
              role="list"
              className="prumo-ticker-track flex w-max items-center"
              style={{ animationDuration: `${duration}s`, animationPlayState: paused ? "paused" : undefined }}
            >
              {renderItems(false)}
              {renderItems(true)}
            </ul>
          ) : (
            <p className="truncate text-sm text-bg/70">
              {emptyTickerMessage({ loading, offline, stale: data?.stale ?? true, refreshing: data?.refreshing ?? false })}
            </p>
          )}
        </div>

        <button
          type="button"
          onClick={() => setPaused((value) => !value)}
          aria-pressed={paused}
          aria-label={paused ? "Retomar rolagem das notícias" : "Pausar rolagem das notícias"}
          className="shrink-0 rounded p-1.5 hover:bg-bg/10 focus-visible:outline focus-visible:outline-2 focus-visible:outline-bg"
        >
          {paused ? <Play className="size-4" aria-hidden="true" /> : <Pause className="size-4" aria-hidden="true" />}
        </button>
        <button
          type="button"
          onClick={() => void refresh()}
          aria-label="Atualizar notícias agora"
          className="shrink-0 rounded p-1.5 hover:bg-bg/10 focus-visible:outline focus-visible:outline-2 focus-visible:outline-bg"
        >
          <RefreshCw className="size-4" aria-hidden="true" />
        </button>
      </footer>
    </>
  );
}
