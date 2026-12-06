import { isSafeExternalUrl } from "@/lib/prumo/news-format";

/** Abre um link no navegador padrão do sistema (Tauri) ou em nova aba (desenvolvimento no navegador). */
export async function openExternal(url: string): Promise<void> {
  if (!isSafeExternalUrl(url)) return;
  try {
    const { open } = await import("@tauri-apps/plugin-shell");
    await open(url);
  } catch {
    window.open(url, "_blank", "noopener,noreferrer");
  }
}
