from __future__ import annotations

import argparse
import os
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any

OPENROUTER_URL = "https://openrouter.ai/api/v1"
NVIDIA_URL = "https://integrate.api.nvidia.com/v1"
DEFAULT_MODEL = "nvidia/nemotron-3-ultra-550b-a55b:free"
DEFAULT_MAX_TOKENS_PER_BATCH = 15_000
REPO_ROOT = Path(r"C:\Projetos\prumo")

TARGET_PATTERNS = [
    "MANIFESTO_PRUMO_QUANT.md",
    "config*.yaml",
    "config*.json",
    "**/engine*.py",
    "**/quant*.py",
    "**/validation*.py",
    "**/cpcv*.py",
    "**/dsr*.py",
    "**/pbo*.py",
    "**/gate*.py",
    "**/risk*.py",
    "**/news*.py",
    "**/intelligence_calendar*.py",
]

IGNORE_DIRS = {".git", ".venv", "venv", "node_modules", "target", "__pycache__", ".pytest_cache"}
MAX_FILE_BYTES = 200_000


def estimate_tokens(text: str) -> int:
    return max(1, len(text) // 4) if text else 0


def discover_files(root: Path, max_files: int | None = None) -> list[Path]:
    if not root.exists():
        raise FileNotFoundError(f"Diretorio nao encontrado: {root}")

    collected = set()
    for pat in TARGET_PATTERNS:
        for path in root.glob(pat):
            if (
                path.is_file()
                and not any(d in IGNORE_DIRS for d in path.parts)
                and path.stat().st_size <= MAX_FILE_BYTES
            ):
                collected.add(path)

    ordered = sorted(collected)
    if max_files is not None:
        ordered = ordered[:max_files]

    if not ordered:
        raise RuntimeError("Nenhum arquivo correspondente encontrado.")

    return ordered


def build_batches(
    root: Path,
    files: list[Path],
    max_tokens_per_batch: int,
) -> list[dict]:
    if max_tokens_per_batch <= 0:
        raise ValueError("--max-tokens deve ser maior que zero.")

    batches: list[dict] = []
    current_files: list[str] = []
    current_blocks: list[str] = []
    current_tokens = 0

    for fp in files:
        rel = str(fp.relative_to(root))
        txt = fp.read_text(encoding="utf-8", errors="replace")
        block = f"=== ARQUIVO: {rel} ===\n```python\n{txt}\n```\n\n"
        block_tokens = estimate_tokens(block)

        if block_tokens > max_tokens_per_batch:
            if current_blocks:
                batches.append(
                    {
                        "index": len(batches) + 1,
                        "files": list(current_files),
                        "payload": "".join(current_blocks),
                        "tokens": current_tokens,
                        "oversized_single_file": False,
                    }
                )
                current_files = []
                current_blocks = []
                current_tokens = 0

            batches.append(
                {
                    "index": len(batches) + 1,
                    "files": [rel],
                    "payload": block,
                    "tokens": block_tokens,
                    "oversized_single_file": True,
                }
            )
            continue

        if current_blocks and (current_tokens + block_tokens) > max_tokens_per_batch:
            batches.append(
                {
                    "index": len(batches) + 1,
                    "files": list(current_files),
                    "payload": "".join(current_blocks),
                    "tokens": current_tokens,
                    "oversized_single_file": False,
                }
            )
            current_files = [rel]
            current_blocks = [block]
            current_tokens = block_tokens
        else:
            current_files.append(rel)
            current_blocks.append(block)
            current_tokens += block_tokens

    if current_blocks:
        batches.append(
            {
                "index": len(batches) + 1,
                "files": list(current_files),
                "payload": "".join(current_blocks),
                "tokens": current_tokens,
                "oversized_single_file": False,
            }
        )

    return batches


def import_openai_sdk() -> Any:
    """Importa o SDK `openai` sob demanda apenas em execucao real (nao dry-run)."""
    try:
        import openai
    except ModuleNotFoundError:
        print(
            "ERRO: Dependencia opcional 'openai' nao instalada neste ambiente Python. "
            "Instale o pacote `openai` para execucao real ou utilize `--dry-run` "
            "(fail-closed: nenhuma chamada externa realizada; travas inalteradas).",
            file=sys.stderr,
        )
        sys.exit(1)
    return openai


def resolve_client_and_model() -> tuple[Any, str]:
    openai_mod = import_openai_sdk()

    or_key = os.environ.get("OPENROUTER_API_KEY", "").strip()
    if or_key:
        model = os.environ.get("PRUMO_AUDIT_MODEL", DEFAULT_MODEL).strip()
        return openai_mod.OpenAI(base_url=OPENROUTER_URL, api_key=or_key), model

    nv_key = os.environ.get("NVIDIA_API_KEY", "").strip()
    if nv_key:
        model = os.environ.get("PRUMO_AUDIT_MODEL", "nvidia/nemotron-3-ultra-550b-a55b").strip()
        return openai_mod.OpenAI(base_url=NVIDIA_URL, api_key=nv_key), model

    print("ERRO: Defina OPENROUTER_API_KEY ou NVIDIA_API_KEY antes de executar.", file=sys.stderr)
    sys.exit(1)


def format_api_error(exc: Exception, model_id: str, openai_mod: Any | None = None) -> str:
    if openai_mod is None:
        try:
            import openai as openai_mod
        except ModuleNotFoundError:
            openai_mod = None

    if openai_mod is not None:
        if isinstance(exc, openai_mod.AuthenticationError):
            return (
                f"[ERRO 401 - AUTENTICACAO] Chave de API invalida, ausente ou sem conta ativa no provedor "
                f"(modelo: {model_id}). Verifique se a chave real foi exportada sem espacos extras."
            )
        if isinstance(exc, openai_mod.RateLimitError):
            return (
                f"[ERRO 429 - LIMITE DE REQUISICOES / COTA] Limite de RPM/TPM, cota gratuita ou saldo atingido "
                f"(modelo: {model_id}). Aumente --sleep-seconds ou aguarde o reset."
            )
        if isinstance(exc, openai_mod.APIStatusError):
            status = exc.status_code
            if status == 502:
                return (
                    f"[ERRO 502 - BAD GATEWAY] Gateway sem resposta valida do provedor upstream "
                    f"(modelo: {model_id})."
                )
            if status == 503:
                return (
                    f"[ERRO 503 - SERVICE UNAVAILABLE] Modelo ou provedor temporariamente indisponivel "
                    f"(modelo: {model_id})."
                )
            return f"[ERRO HTTP {status}] Falha na API para o modelo {model_id}: {exc.message}"
        if isinstance(exc, openai_mod.APITimeoutError):
            return f"[TIMEOUT] Requisicao para {model_id} excedeu o tempo limite."
        if isinstance(exc, openai_mod.APIConnectionError):
            return f"[ERRO DE CONEXAO] Nao foi possivel conectar ao endpoint da API ({model_id})."
    return f"[ERRO INESPERADO] {type(exc).__name__}: {exc}"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Auditoria em lotes com Nemotron 3 Ultra e consolidacao em Markdown unico"
    )
    parser.add_argument(
        "--max-files",
        type=int,
        default=int(os.environ["PRUMO_MAX_FILES"]) if os.environ.get("PRUMO_MAX_FILES") else None,
        help="Quantidade maxima total de arquivos considerados antes de dividir em lotes",
    )
    parser.add_argument(
        "--max-tokens",
        type=int,
        default=int(os.environ["PRUMO_MAX_TOKENS"])
        if os.environ.get("PRUMO_MAX_TOKENS")
        else DEFAULT_MAX_TOKENS_PER_BATCH,
        help=f"Limite aproximado de tokens de entrada por lote (padrao: {DEFAULT_MAX_TOKENS_PER_BATCH})",
    )
    parser.add_argument(
        "--sleep-seconds",
        type=float,
        default=4.0,
        help="Pausa em segundos entre lotes (padrao: 4.0)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Exibe a divisao em lotes e tokens estimados sem chamar a API",
    )
    return parser.parse_args()


def build_consolidated_markdown(
    model_id: str,
    max_tokens_per_batch: int,
    total_files: int,
    batch_results: list[dict],
) -> str:
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    ok_count = sum(1 for r in batch_results if r["ok"])
    err_count = len(batch_results) - ok_count
    total_tokens = sum(r["tokens"] for r in batch_results)

    lines: list[str] = [
        "# Relatorio Consolidado de Auditoria — Prumo Quant (Nemotron 3 Ultra)",
        "",
        f"- **Data/Hora:** {now_str}",
        f"- **Modelo:** `{model_id}`",
        f"- **Limite por lote (`--max-tokens`):** ~{max_tokens_per_batch:,} tokens",
        f"- **Arquivos auditados:** {total_files}",
        f"- **Lotes processados:** {len(batch_results)} ({ok_count} com sucesso, {err_count} com erro)",
        f"- **Tokens estimados totais:** ~{total_tokens:,}",
        "",
        "## Resumo dos Lotes",
        "",
        "| Lote | Arquivos | Tokens Est. | Status |",
        "| --- | --- | --- | --- |",
    ]

    for r in batch_results:
        status_label = "OK" if r["ok"] else "ERRO"
        lines.append(
            f"| Lote {r['index']} | {len(r['files'])} | ~{r['tokens']:,} | {status_label} |"
        )

    lines.extend(["", "---", ""])

    for r in batch_results:
        lines.append(f"## Lote {r['index']} — ~{r['tokens']:,} tokens")
        lines.append("")
        lines.append("**Arquivos incluídos:**")
        for f_rel in r["files"]:
            lines.append(f"- `{f_rel}`")
        lines.append("")

        if r["ok"]:
            lines.append(r["content"].strip())
        else:
            lines.append(f"> {r['error']}")

        lines.extend(["", "---", ""])

    return "\n".join(lines).strip() + "\n"


def run_audit() -> None:
    args = parse_args()

    print(f"[1/3] Descobrindo arquivos em {REPO_ROOT}...")
    try:
        files = discover_files(REPO_ROOT, max_files=args.max_files)
        batches = build_batches(REPO_ROOT, files, max_tokens_per_batch=args.max_tokens)
    except Exception as exc:
        print(f"[ERRO NA PREPARACAO] {exc}", file=sys.stderr)
        sys.exit(1)

    total_est_tokens = sum(b["tokens"] for b in batches)
    print(
        f"      Arquivos: {len(files)} | Lotes: {len(batches)} "
        f"(limite ~{args.max_tokens:,} tokens/lote) | Total estimado: ~{total_est_tokens:,} tokens"
    )
    for b in batches:
        tag = " [ARQUIVO UNICO ACIMA DO LIMITE]" if b["oversized_single_file"] else ""
        print(f"       - Lote {b['index']}: {len(b['files'])} arquivo(s), ~{b['tokens']:,} tokens{tag}")

    if args.dry_run:
        print("[DRY-RUN] Simulacao concluida sem chamadas a API.")
        return

    client, model_id = resolve_client_and_model()
    sys_prompt = (
        "Voce e um auditor senior de sistemas quantitativos na B3 (WIN/WDO). Audite sob politica fail-closed.\n"
        "1. LOOK-AHEAD BIAS: barras intraday, indicadores, scaling antes do CPCV, rolagem, timestamps point-in-time.\n"
        "2. FAIL-CLOSED: excecoes, dado ausente/stale ou falha no Gate (DSR, PBO, MinTRL) -> AGUARDAR e orders_enabled=false.\n"
        "3. DETERMINISMO: seed=42, ordenacao deterministica, sem efeitos colaterais ocultos.\n"
        "4. B3 WIN/WDO: tick size, valor por ponto, custos e horarios de pregao.\n"
        "Formato: achados com [Arquivo : Linha/Funcao] e classificacao [CRITICO], [ALTO], [MEDIO] ou [OK]."
    )

    batch_results: list[dict] = []
    for idx, b in enumerate(batches):
        if idx > 0 and args.sleep_seconds > 0:
            time.sleep(args.sleep_seconds)

        print(f"[2/3] Auditando Lote {b['index']}/{len(batches)} (~{b['tokens']:,} tokens) em {model_id}...")
        try:
            resp = client.chat.completions.create(
                model=model_id,
                messages=[
                    {"role": "system", "content": sys_prompt},
                    {"role": "user", "content": b["payload"]},
                ],
                temperature=0.2,
                max_tokens=8192,
                extra_body={"reasoning_effort": "high"},
            )
            content = resp.choices[0].message.content or "Resposta vazia."
            batch_results.append(
                {
                    "index": b["index"],
                    "files": b["files"],
                    "tokens": b["tokens"],
                    "ok": True,
                    "content": content,
                    "error": "",
                }
            )
        except Exception as exc:
            err_msg = format_api_error(exc, model_id)
            print(f"      {err_msg}", file=sys.stderr)
            batch_results.append(
                {
                    "index": b["index"],
                    "files": b["files"],
                    "tokens": b["tokens"],
                    "ok": False,
                    "content": "",
                    "error": err_msg,
                }
            )

    consolidated_md = build_consolidated_markdown(
        model_id=model_id,
        max_tokens_per_batch=args.max_tokens,
        total_files=len(files),
        batch_results=batch_results,
    )

    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    out_dir = REPO_ROOT / "tools" / "audit_reports"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_file = out_dir / f"nemotron_audit_consolidado_{ts}.md"
    out_file.write_text(consolidated_md, encoding="utf-8")
    print(f"[3/3] Relatorio consolidado salvo em: {out_file}")


if __name__ == "__main__":
    run_audit()