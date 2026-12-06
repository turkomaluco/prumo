import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";
import { fileURLToPath, URL } from "node:url";

export default defineConfig({
  plugins: [react(), tailwindcss()],
  resolve: {
    alias: { "@": fileURLToPath(new URL("./src", import.meta.url)) },
  },
  server: {
    host: "127.0.0.1",
    strictPort: true,
    port: 1420,
    // O Vite vigiava todos os arquivos do projeto, inclusive as DLLs que o
    // cargo escreve em src-tauri/target durante a compilação. No Windows o
    // arquivo fica travado (EBUSY) e o Vite caía, derrubando o dev.ps1.
    // Ignorar a pasta target (e outras pastas geradas) resolve isso sem
    // afetar o hot reload do frontend em src/.
    watch: {
      ignored: [
        "**/src-tauri/target/**",
        "**/target/**",
        "**/node_modules/**",
        "**/.git/**",
      ],
    },
  },
  clearScreen: false,
  envPrefix: ["VITE_", "TAURI_ENV_*"],
  build: { target: "es2022", sourcemap: true },
});
