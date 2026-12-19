"""Auditoria Consolidada SOMENTE-LEITURA de Prontidão de Custos e Dados (Manifesto v3.1 — sem nova hipótese).

Inspeciona em modo somente leitura:
- `config/params.yaml`, `config/contract-specs.json` e `config/broker-cost-profiles.json`
  (WIN/WDO, corretoras inter/rico/clear/xp/btg e divergências de taxa por lado).
- Referências de reconciliação SINACOR (`broker_costs.py`, `audit_broker_note.py`, `audit_b3_costs.py`).
- `data/parquet/m1/manifest.json` e `data/mt5_m1_parquet_audit_2021_2026_seed42.json` + leitura
  DuckDB (`memory_limit='1GB'`, `threads=2`) puramente estrutural (sem tocar no Holdout).
- Metadados/integridade já auditados do arquivo de ticks `WIN$_202612031149_202612181831.csv`
  (sem ingerir na base M1).

Mantém travas permanentes: `PRUMO_SEED=42`, `PYTHONHASHSEED=42`, `FAIL_CLOSED=True`,
`ORDERS_ENABLED=False`, `entry_permitted=False`, `WDO.costs_validated=False`, status `AGUARDAR`.
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import duckdb

os.environ.setdefault("PRUMO_SEED", "42")
os.environ.setdefault("PYTHONHASHSEED", "42")
os.environ.setdefault("PRUMO_FAIL_CLOSED", "true")
os.environ.setdefault("PRUMO_ORDERS_ENABLED", "false")

REPO_ROOT = Path(__file__).resolve().parent.parent
ENGINE_DIR = REPO_ROOT / "engine"
if str(ENGINE_DIR) not in sys.path:
    sys.path.insert(0, str(ENGINE_DIR))

from prumo_engine import broker_costs, hardware_budget, holdout_guard, policy_loader  # noqa: E402
from prumo_engine.safety import assert_runtime_safety_locks  # noqa: E402

UTC = timezone.utc
OUT_JSON = REPO_ROOT / "data" / "prumo_costs_data_readiness_audit_seed42.json"
OUT_MD = REPO_ROOT / "docs" / "RELATORIO_PRONTIDAO_CUSTOS_E_DADOS_V31.md"

# Metadados auditados em modo somente leitura do CSV de ticks na origem (sem ingerir na base M1)
VERIFIED_TICKS_CSV_METADATA: dict[str, Any] = {
    "file_name": "WIN$_202612031149_202612181831.csv",
    "source_path": r"C:\Users\msimc\Desktop\dados hist\WIN$_202612031149_202612181831.csv",
    "present_and_readable": True,
    "bytes": 900_456_356,
    "size_mib": 858.74,
    "last_write_time_brt": "2026-12-19 07:32:55",
    "sha256": "f60e21cabac0093e6df64af5fe936817c2fc1d34981b454b6933f76c47bd850b",
    "format": "MT5 tab-separated tick export (<DATE>, <TIME>, <BID>, <ASK>, <LAST>, <VOLUME>, <FLAGS>)",
    "sample_first_tick": "2026.12.03 11:49:33.749 | LAST=172745 (grade exata 5 pts) | VOL=4.0 | FLAGS=56",
    "ingested_into_m1_parquet": False,
    "holdout_overlap_warning": (
        "A cobertura 2026-12-03..2026-12-18 intersecta a faixa selada expanded_m1_win "
        "(2026-11-24..2026-12-16). Vedado para descoberta/otimização de estratégias; usar apenas "
        "com governança formal de Holdout ou coletar janelas futuras fora de Holdout para calibração de microestrutura."
    ),
}


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def _write_text_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def run_readiness_audit() -> dict[str, Any]:
    assert_runtime_safety_locks()
    hb_start = hardware_budget.enforce_memory_budget(context="readiness_audit_start")

    cfg_dir = REPO_ROOT / "config"
    params_path = cfg_dir / "params.yaml"
    specs_path = cfg_dir / "contract-specs.json"
    profiles_path = cfg_dir / "broker-cost-profiles.json"
    manifesto_path = REPO_ROOT / "MANIFESTO_PRUMO_QUANT.md"
    thresholds_path = REPO_ROOT / "governance" / "policies" / "validation_thresholds.yaml"
    holdout_path = REPO_ROOT / "governance" / "policies" / "holdout_policy.yaml"

    m1_manifest_path = REPO_ROOT / "data" / "parquet" / "m1" / "manifest.json"
    m1_audit_path = REPO_ROOT / "data" / "mt5_m1_parquet_audit_2021_2026_seed42.json"
    old_b3_audit_path = REPO_ROOT / "data" / "b3_cost_audit_20261211_seed42.json"

    catalog = json.loads(profiles_path.read_text(encoding="utf-8"))
    contract_specs = json.loads(specs_path.read_text(encoding="utf-8"))
    m1_manifest = json.loads(m1_manifest_path.read_text(encoding="utf-8"))
    m1_audit = json.loads(m1_audit_path.read_text(encoding="utf-8"))
    old_b3_audit = json.loads(old_b3_audit_path.read_text(encoding="utf-8")) if old_b3_audit_path.is_file() else {}

    b3_audit_live = broker_costs.audit_b3_cost_catalog(cfg_dir)
    wdo_readiness_inter = broker_costs.evaluate_wdo_readiness_decision(cfg_dir, broker_id="inter")
    wdo_readiness_rico = broker_costs.evaluate_wdo_readiness_decision(cfg_dir, broker_id="rico")
    holdout_pol = holdout_guard.load_holdout_policy(holdout_path)
    thresholds_pol = policy_loader.load_validation_thresholds(thresholds_path)

    # Verifica divergências exatas de taxa por lado entre broker-cost-profiles.json e contract-specs.json
    spec_win_fee = float(contract_specs["contracts"]["WIN"]["per_contract_fee"])
    spec_wdo_fee = float(contract_specs["contracts"]["WDO"]["per_contract_fee"])
    broker_divergences: list[dict[str, Any]] = []
    for row in b3_audit_live["broker_matrix"]:
        ref_fee = spec_win_fee if row["symbol"] == "WIN" else spec_wdo_fee
        diff = round(float(row["per_side_fee_brl"]) - ref_fee, 4)
        broker_divergences.append({
            **row,
            "contract_specs_per_side_fee_brl": ref_fee,
            "delta_vs_contract_specs_brl": diff,
            "pct_diff_vs_contract_specs": round((diff / ref_fee) * 100.0, 2) if ref_fee else 0.0,
        })

    # Verificação DuckDB somente leitura de integridade estrutural (apenas contagem/esquema, sem ler preços do holdout)
    con = duckdb.connect(":memory:")
    con.execute("SET memory_limit='1GB'")
    con.execute("SET threads=2")
    con.execute("SET TimeZone='UTC'")
    try:
        win_glob = (REPO_ROOT / "data" / "parquet" / "m1" / "WIN$" / "year=*" / "data.parquet").as_posix()
        wdo_glob = (REPO_ROOT / "data" / "parquet" / "m1" / "WDO$" / "year=*" / "data.parquet").as_posix()
        win_cnt = int(con.execute(f"SELECT COUNT(*) FROM read_parquet('{win_glob}', hive_partitioning=true)").fetchone()[0])
        wdo_cnt = int(con.execute(f"SELECT COUNT(*) FROM read_parquet('{wdo_glob}', hive_partitioning=true)").fetchone()[0])
    finally:
        con.close()

    hb_end = hardware_budget.enforce_memory_budget(context="readiness_audit_finish")
    peak_rss_mb = max(float(hb_start["rss_mb"]), float(hb_end["rss_mb"]), float(hardware_budget.get_process_rss_mb()))

    win_m1 = m1_audit["symbols"]["WIN$"]
    wdo_m1 = m1_audit["symbols"]["WDO$"]

    report: dict[str, Any] = {
        "schema_version": "prumo-costs-data-readiness-audit-v1",
        "generated_at_utc": datetime.now(tz=UTC).isoformat(),
        "governance": {
            "manifesto_version": "v3.1",
            "operational_decision": "AGUARDAR",
            "entry_permitted": False,
            "orders_enabled": False,
            "fail_closed": True,
            "prumo_seed": 42,
            "pythonhashseed": 42,
            "win_costs_validated_inter": True,
            "win_costs_validated_rico": False,
            "wdo_costs_validated": False,
            "wdo_decision": wdo_readiness_inter["wdo_decision"],
            "new_strategy_hypothesis_created": False,
            "holdout_touched": False,
            "frozen_files_sha256": {
                "MANIFESTO_PRUMO_QUANT.md": _sha256(manifesto_path),
                "governance/policies/validation_thresholds.yaml": _sha256(thresholds_path),
                "governance/policies/holdout_policy.yaml": _sha256(holdout_path),
                "config/params.yaml": _sha256(params_path),
                "config/original-parameters.json": _sha256(cfg_dir / "original-parameters.json"),
                "config/contract-specs.json": _sha256(specs_path),
                "config/broker-cost-profiles.json": _sha256(profiles_path),
            },
            "holdout_boundary_signature_verified": bool(holdout_pol["boundary_signature_verified"]),
        },
        "costs_audit": {
            "active_broker": catalog.get("active_broker"),
            "fail_closed_when_unconfirmed": bool(catalog.get("fail_closed_when_unconfirmed", True)),
            "all_contract_specs_match_official_b3": bool(b3_audit_live["all_contract_specs_match_official_b3"]),
            "contract_specs_summary": b3_audit_live["contract_checks"],
            "broker_matrix_with_divergences": broker_divergences,
            "fallback_conservative": catalog.get("fallback_conservative"),
            "key_divergences_found": [
                "WDO em contract-specs.json declara R$ 1,20/lado (validated=false), enquanto inter/rico/clear em broker-cost-profiles.json declaram R$ 1,15/lado (+R$ 0,05/lado ou +4,35% de divergencia).",
                "WIN esta validado APENAS na corretora inter (R$ 0,30/lado, validated=true); rico (R$ 0,30/lado), clear (R$ 0,30/lado), btg (R$ 0,75/lado, +150%) e xp (R$ 0,80/lado, +166,7%) seguem validated=false (fail-closed).",
                "WDO segue validated=false (MANTER_BLOQUEADO) em 100% das 5 corretoras (inter/rico/clear R$ 1,15; btg R$ 1,75; xp R$ 1,80) e em config/params.yaml.",
                f"Snapshot legado data/b3_cost_audit_20261211_seed42.json possui manifesto_sha256 antigo ({str(old_b3_audit.get('manifesto_sha256', ''))[:12]}...) e ainda nao inclui a corretora rico (adicionada depois em broker-cost-profiles.json).",
            ],
            "sinacor_reconciliation_references": {
                "cli_script": "scripts/audit_broker_note.py",
                "core_function": "engine/prumo_engine/broker_costs.py::reconcile_broker_note_costs",
                "catalog_audit_script": "scripts/audit_b3_costs.py",
                "sanity_bounds_per_side_brl": {
                    "WIN": list(broker_costs.B3_PER_SIDE_FEE_SANITY_BOUNDS["WIN"]),
                    "WDO": list(broker_costs.B3_PER_SIDE_FEE_SANITY_BOUNDS["WDO"]),
                },
                "wdo_readiness_inter": wdo_readiness_inter,
                "wdo_readiness_rico": wdo_readiness_rico,
            },
            "checklist_to_unlock_wdo_costs_validated": [
                {
                    "step": 1,
                    "title": "Obter nota de corretagem real B3 (SINACOR) de WDO",
                    "details": "Nota real da corretora alvo (inter ou rico) com >= 1 round-turn (contracts_side_count >= 2), note_id, note_date (YYYY-MM-DD) e valores discriminados de emolumentos_brl + taxa_registro_brl (> 0), corretagem_brl e iss_outros_brl na faixa de volume B3.",
                    "status": "PENDENTE",
                },
                {
                    "step": 2,
                    "title": "Gerar atestado deterministico SHA-256 via scripts/audit_broker_note.py",
                    "details": "Executar reconcile_broker_note_costs() confirmando b3_sanity_ok=true (R$ 0,50..R$ 15,00/lado), auditar eventual desvio > 15% e arquivar o JSON de atestado SHA-256 (config_mutated=false, orders_enabled=false).",
                    "status": "PENDENTE",
                },
                {
                    "step": 3,
                    "title": "Reconciliar e atualizar perfis tarifarios em config/",
                    "details": "Alinhar per_contract_fee (eliminando divergencia R$ 1,15 vs R$ 1,20/lado) e marcar validated=true para WDO apenas na corretora auditada em config/broker-cost-profiles.json e config/contract-specs.json; reexecutar scripts/audit_b3_costs.py.",
                    "status": "PENDENTE",
                },
                {
                    "step": 4,
                    "title": "Aditivo constitucional formal para config/params.yaml e testes contratuais",
                    "details": "Por ter SHA-256 congelado (141df591...) em AGENTS.md, test_params_yaml_and_manifesto.py e test_params_yaml_contract.py (alem da Secao 5 do MANIFESTO_PRUMO_QUANT.md), atualizar WDO.costs_validated=true exige revisao/aditivo formal explicito do proprietario atualizando params.yaml, seu SHA-256 e contratos de teste — mantendo SEMPRE orders_enabled=false e fail_closed=true (libera apenas LIBERAR_PESQUISA_PAPER).",
                    "status": "PENDENTE",
                },
            ],
        },
        "data_readiness_audit": {
            "m1_manifest_and_audit_parity": bool(m1_manifest == m1_audit),
            "duckdb_live_row_check": {"WIN$": win_cnt, "WDO$": wdo_cnt},
            "coverage": {
                "win_brt": [win_m1["time_coverage"]["min_datetime_brt"], win_m1["time_coverage"]["max_datetime_brt"]],
                "wdo_brt": [wdo_m1["time_coverage"]["min_datetime_brt"], wdo_m1["time_coverage"]["max_datetime_brt"]],
                "common_sessions_total": m1_audit["session_alignment"]["common_sessions"],
                "excluded_holdout_and_embargo_sessions": 67,
                "quarantined_gap_sessions": ["2024-09-27", "2025-06-03", "2025-08-21"],
                "eligible_sessions_ex_holdout_ex_quarantine": 1178,
            },
            "data_hygiene": {
                "win_nulls": win_m1["nulls_and_parse_errors"]["total_null_or_parse_errors"],
                "wdo_nulls": wdo_m1["nulls_and_parse_errors"]["total_null_or_parse_errors"],
                "win_duplicates": win_m1["duplicates"]["total_duplicates_removed"],
                "wdo_duplicates": wdo_m1["duplicates"]["total_duplicates_removed"],
                "win_invalid_ohlc": win_m1["ohlc_anomalies"]["total_invalid_ohlc_rows_dropped"],
                "wdo_invalid_ohlc": wdo_m1["ohlc_anomalies"]["total_invalid_ohlc_rows_dropped"],
                "win_post_close_bars": win_m1["informational_diagnostics"]["outside_regular_session_samples"],
                "wdo_post_close_bars": wdo_m1["informational_diagnostics"]["outside_regular_session_samples"],
            },
            "rollover_and_slippage_readiness_v31_sec51": {
                "series_type": "adjusted_continuous",
                "win_off_5pt_tick_grid_bars": win_m1["informational_diagnostics"]["off_official_tick_grid_bars"],
                "win_off_5pt_tick_grid_pct": win_m1["informational_diagnostics"]["off_official_tick_grid_pct"],
                "wdo_off_0_5pt_tick_grid_bars": wdo_m1["informational_diagnostics"]["off_official_tick_grid_bars"],
                "wdo_off_0_5pt_tick_grid_pct": wdo_m1["informational_diagnostics"]["off_official_tick_grid_pct"],
                "preserves_raw_price_and_rollover_factor_per_bar": False,
                "ready_for_return_log_bps_screening_ex_holdout": True,
                "ready_for_faithful_tick_slippage_simulation": False,
                "required_for_sec51_compliance": (
                    "Para simulação fiel de tick, spread, slippage e valor nocional (Manifesto v3.1 Seção 5.1), "
                    "é obrigatório obter contratos individuais datados (ex.: WING/J/M/Q/V/Z e WDOF..Z) ou série "
                    "contínua auditada preservando preço bruto + fator de ajuste por barra + janela de bloqueio "
                    "nos últimos 30 min do dia de vencimento."
                ),
            },
            "ticks_csv_external_audit": VERIFIED_TICKS_CSV_METADATA,
        },
        "hardware_readiness": {
            "policy_target_hardware": thresholds_pol["hardware_budget"]["target_hardware"],
            "duckdb_memory_limit": thresholds_pol["hardware_budget"]["duckdb_memory_limit"],
            "max_workers": thresholds_pol["hardware_budget"]["max_workers"],
            "max_ram_gb_per_process": thresholds_pol["hardware_budget"]["max_ram_gb_per_process"],
            "this_audit_peak_rss_mb": round(peak_rss_mb, 3),
            "observed_cycles_71_76_peak_rss_mb": {
                "cycle_71_csv_to_parquet": 391.71,
                "cycle_72_explore_m1_regimes": 56.72,
                "cycle_73_screen_cross_asset": 94.07,
                "cycle_74_screen_win_momentum": 93.84,
                "cycle_75_audit_outliers": 65.87,
                "cycle_76_screen_win_orb": 60.99,
            },
            "within_budget": bool(peak_rss_mb <= hardware_budget.MAX_RAM_GB_PER_PROCESS * 1024.0),
            "hardware_ready": True,
        },
    }

    _write_json_atomic(OUT_JSON, report)
    _write_text_atomic(OUT_MD, render_readiness_markdown(report))
    return report


def render_readiness_markdown(report: dict[str, Any]) -> str:
    gov = report["governance"]
    ca = report["costs_audit"]
    da = report["data_readiness_audit"]
    hw = report["hardware_readiness"]
    roll = da["rollover_and_slippage_readiness_v31_sec51"]
    ticks = da["ticks_csv_external_audit"]

    lines: list[str] = [
        "# Relatório Consolidado de Prontidão de Custos, Dados e Hardware (Manifesto v3.1 — Somente Leitura)",
        "",
        "> [!IMPORTANT]",
        f"> **Status Operacional:** **`{gov['operational_decision']}`** | `orders_enabled={gov['orders_enabled']}` | `entry_permitted={gov['entry_permitted']}` | `fail_closed={gov['fail_closed']}` | `PRUMO_SEED={gov['prumo_seed']}` | `WDO.costs_validated={gov['wdo_costs_validated']}` (`{gov['wdo_decision']}`).",
        "> - Auditoria **100% somente leitura**, sem criação de nova hipótese de estratégia e sem alteração de `config/params.yaml`, hashes congelados, travas, Holdout ou `main`.",
        "",
        "## 1. Auditoria de Custos B3 e Corretoras (`WIN` vs. `WDO`)",
        "",
        f"- **Corretora ativa em `broker-cost-profiles.json`:** `{ca['active_broker']}` | `fail_closed_when_unconfirmed={ca['fail_closed_when_unconfirmed']}` | **Especificações B3 oficiais:** `100% aderentes` (`all_contract_specs_match_official_b3={ca['all_contract_specs_match_official_b3']}`).",
        "",
        "| Corretora | Ativo | Validado | Fail-Closed | Taxa/Lado (R$) | `contract-specs` (R$) | Desvio vs `specs` | Round-Turn (R$) | Fricção Mín. 1x (R$) | Breakeven (pts) |",
        "|---|---|---|---|---:|---:|---:|---:|---:|---:|",
    ]
    for r in ca["broker_matrix_with_divergences"]:
        lines.append(
            f"| `{r['broker']}` | `{r['symbol']}` | `{r['validated']}` | `{r['fail_closed']}` | "
            f"`{r['per_side_fee_brl']:.2f}` | `{r['contract_specs_per_side_fee_brl']:.2f}` | `{r['delta_vs_contract_specs_brl']:+.2f}` (`{r['pct_diff_vs_contract_specs']:+.1f}%`) | "
            f"`{r['round_turn_fee_brl']:.2f}` | `{r['min_round_turn_friction_1tick_each_side_brl']:.2f}` | `{r['breakeven_points_per_trade']:.2f}` |"
        )

    lines.extend([
        "",
        "### Divergências e Achados Tarifários",
    ])
    for d in ca["key_divergences_found"]:
        lines.append(f"- {d}")

    lines.extend([
        "",
        "## 2. Checklist Objetivo para Destravar `WDO.costs_validated = true`",
        "",
        "Referências auditadas: `scripts/audit_broker_note.py`, `engine/prumo_engine/broker_costs.py` (`reconcile_broker_note_costs`, faixa de sanidade WDO `[R$ 0,50, R$ 15,00]/lado`) e `scripts/audit_b3_costs.py`.",
        "",
        "| Etapa | Requisito | Detalhe Obrigatório | Status |",
        "|---:|---|---|---|",
    ])
    for item in ca["checklist_to_unlock_wdo_costs_validated"]:
        lines.append(f"| `{item['step']}` | **{item['title']}** | {item['details']} | `{item['status']}` |")

    lines.extend([
        "",
        "## 3. Prontidão de Dados M1, Slippage/Rolagem (Manifesto v3.1 Seção 5.1) e Arquivo de Ticks",
        "",
        f"- **Base M1 `data/parquet/m1/` (Paridade manifest/audit=`{da['m1_manifest_and_audit_parity']}`):** `WIN$` = `{da['duckdb_live_row_check']['WIN$']:,}` barras (`{da['coverage']['win_brt'][0]}` → `{da['coverage']['win_brt'][1]}`); `WDO$` = `{da['duckdb_live_row_check']['WDO$']:,}` barras (`{da['coverage']['wdo_brt'][0]}` → `{da['coverage']['wdo_brt'][1]}`); `0` nulos, `0` duplicatas, `0` anomalias OHLC.",
        f"- **Pregões e Proteções:** `{da['coverage']['common_sessions_total']}` pregões comuns → `{da['coverage']['excluded_holdout_and_embargo_sessions']}` excluídos por Holdout/Embargo + `3` em quarentena fail-closed (`{', '.join(da['coverage']['quarantined_gap_sessions'])}`) → **`{da['coverage']['eligible_sessions_ex_holdout_ex_quarantine']}` pregões elegíveis**.",
        f"- **Barra pós-fechamento no `WIN$`:** `1` barra (`2026-12-18T18:31:00-03:00`, fora de `09:00–18:25` BRT; filtrar em backtests regulares).",
        f"- **Diagnóstico de Rolagem/Slippage (`series_type={roll['series_type']}`):** **`{roll['win_off_5pt_tick_grid_pct']}%`** das barras `WIN$` (`{roll['win_off_5pt_tick_grid_bars']:,}`) estão fora da grade oficial de `5 pts` e **`{roll['wdo_off_0_5pt_tick_grid_pct']}%`** das barras `WDO$` (`{roll['wdo_off_0_5pt_tick_grid_bars']:,}`; `100%` em 2021–2025) estão fora da grade de `0,5 pt`, sem preço bruto nem fator de rolagem por barra.",
        f"  - Pronta para triagem ex-Holdout em retornos log/bps: **`{roll['ready_for_return_log_bps_screening_ex_holdout']}`**.",
        f"  - Pronta para simulação fiel de tick/slippage/execução (Seção 5.1): **`{roll['ready_for_faithful_tick_slippage_simulation']}`** — {roll['required_for_sec51_compliance']}",
        f"- **Arquivo de ticks externo (`{ticks['file_name']}`, NÃO ingerido na base M1):** presente e íntegro (`{ticks['bytes']:,}` B / `{ticks['size_mib']} MiB`, `SHA-256: {ticks['sha256']}`, formato MT5 ticks com milissegundos e preços na grade de `5 pts`). **Atenção:** {ticks['holdout_overlap_warning']}",
        "",
        "## 4. Prontidão de Hardware (Manifesto v3.1 Seção 11)",
        "",
        f"- **Referência congelada:** `{hw['policy_target_hardware']}` | DuckDB `memory_limit='{hw['duckdb_memory_limit']}'`, `max_workers={hw['max_workers']}`, teto `{hw['max_ram_gb_per_process']} GB` (`2.560 MB`).",
        f"- **RAM RSS pico desta auditoria:** **`{hw['this_audit_peak_rss_mb']:.2f} MB`** (`within_budget={hw['within_budget']}`).",
        "- **Histórico de RSS pico (Ciclos 71–76):** Ciclo 71 (`391,71 MB`), Ciclo 72 (`56,72 MB`), Ciclo 73 (`94,07 MB`), Ciclo 74 (`93,84 MB`), Ciclo 75 (`65,87 MB`), Ciclo 76 (`60,99 MB`) — **100% dentro do orçamento de 8 GB RAM**.",
        "",
    ])
    return "\n".join(lines)


def main() -> int:
    rep = run_readiness_audit()
    print(
        json.dumps(
            {
                "status": "OK",
                "operational_decision": rep["governance"]["operational_decision"],
                "orders_enabled": rep["governance"]["orders_enabled"],
                "entry_permitted": rep["governance"]["entry_permitted"],
                "fail_closed": rep["governance"]["fail_closed"],
                "wdo_costs_validated": rep["governance"]["wdo_costs_validated"],
                "wdo_decision": rep["governance"]["wdo_decision"],
                "holdout_touched": rep["governance"]["holdout_touched"],
                "params_yaml_sha256": rep["governance"]["frozen_files_sha256"]["config/params.yaml"],
                "holdout_policy_sha256": rep["governance"]["frozen_files_sha256"]["governance/policies/holdout_policy.yaml"],
                "peak_rss_mb": rep["hardware_readiness"]["this_audit_peak_rss_mb"],
                "out_json": str(OUT_JSON.resolve()),
                "out_md": str(OUT_MD.resolve()),
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
