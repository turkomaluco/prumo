# PRUMO QUANT — Timer Pós-Fechamento B3 na VM `prumo-oci` (systemd)

> **Governança Inviolável (`MANIFESTO_PRUMO_QUANT.md` v3.1):**
> - Travas permanentes obrigatórias: `PRUMO_SEED=42`, `PYTHONHASHSEED=42`, `PRUMO_FAIL_CLOSED=true`, `PRUMO_ORDERS_ENABLED=false`, `entry_permitted=false`, decisão operacional **`AGUARDAR`**.
> - `WDO/SINACOR` permanece **bloqueado (`validated: false`)** e excluído de toda ingestão automática.
> - **Não ative o timer em produção sem revisão humana explícita.** Este documento fornece os templates auditáveis e o procedimento controlado de ativação/desativação.

---

## 1. Pré-requisitos na VM `prumo-oci` (Oracle Linux 9.8)

1. Ambiente `~/prumo_env.sh` configurado com:
   - `PRUMO_REPO="/home/opc/projetos/prumo"` (branch `dev/quant-autonomo-v081`)
   - `PRUMO_PYTHON="$HOME/.venv312/bin/python"` (`Python 3.12.16` com `duckdb` e `pyarrow`)
   - `PRUMO_DATA_ROOT="/home/opc/prumo_dados"`
   - `PRUMO_SEED=42`, `PYTHONHASHSEED=42`, `PRUMO_FAIL_CLOSED=true`, `PRUMO_ORDERS_ENABLED=false`
   - `PRUMO_DUCKDB_MEMORY_LIMIT="1GB"` (teto constitucional `<= 2.5GB`), `PRUMO_DUCKDB_THREADS=2`
2. Permissão de execução no script:
   ```bash
   chmod +x /home/opc/projetos/prumo/scripts/oci_post_close_timer.sh
   bash -n /home/opc/projetos/prumo/scripts/oci_post_close_timer.sh
   ```
3. Teste `--dry-run` (sem escrita de índice nem ativação de serviço):
   ```bash
   /home/opc/projetos/prumo/scripts/oci_post_close_timer.sh --dry-run
   ```

---

## 2. Unidades `systemd` de Usuário (`~/.config/systemd/user/`)

### 2.1. Serviço oneshot — `prumo-post-close.service`
Salve em `~/.config/systemd/user/prumo-post-close.service`:

```ini
[Unit]
Description=PRUMO QUANT — Indexacao Pos-Fechamento B3 (somente leitura / fail-closed)
After=network-online.target

[Service]
Type=oneshot
Nice=10
MemoryMax=2560M
CPUQuota=150%
Environment=PRUMO_SEED=42
Environment=PYTHONHASHSEED=42
Environment=PRUMO_FAIL_CLOSED=true
Environment=PRUMO_ORDERS_ENABLED=false
Environment=PRUMO_DUCKDB_MEMORY_LIMIT=1GB
Environment=PRUMO_DUCKDB_THREADS=2
ExecStart=/usr/bin/bash /home/opc/projetos/prumo/scripts/oci_post_close_timer.sh
StandardOutput=append:/home/opc/prumo_dados/logs/post_close_systemd.log
StandardError=append:/home/opc/prumo_dados/logs/post_close_systemd.err.log

[Install]
WantedBy=default.target
```

> `MemoryMax=2560M` impõe no nível do kernel (`cgroup`) o teto constitucional de `2,5 GB` por processo quantitativo (Manifesto v3.1 Seção 11).

### 2.2. Timer Pós-Fechamento B3 — `prumo-post-close.timer`
O pregão regular do `WIN` encerra às `18:25` BRT (leilão de fechamento até ~`18:32` BRT). Agendar às **`19:15` BRT (`22:15` UTC, seg–sex)** garante margem após o fechamento e transferência do coletor diário.

Salve em `~/.config/systemd/user/prumo-post-close.timer`:

```ini
[Unit]
Description=PRUMO QUANT — Agenda Pos-Fechamento B3 (19:15 BRT / 22:15 UTC, Seg-Sex)

[Timer]
OnCalendar=Mon..Fri *-*-* 22:15:00 UTC
Persistent=false
RandomizedDelaySec=60
Unit=prumo-post-close.service

[Install]
WantedBy=timers.target
```

---

## 3. Índice por Pregão e Verificação `SHA-256`

Cada execução grava atomicamente:
- Relatório detalhado do pregão: `/home/opc/prumo_dados/post_close_index/session_YYYYMMDD_audit_seed42.json`
- Índice cumulativo append-only: `/home/opc/prumo_dados/post_close_index/sessions_sha256_index.jsonl` (contendo `session_date_brt`, `session_report_sha256`, contagem de arquivos `WIN` indexados e contagem de arquivos `WDO` bloqueados)
- Catálogo SQLite atualizado: `/home/opc/prumo_dados/catalog/parquet_catalog_oci_seed42.sqlite3`

Verificação manual de integridade:
```bash
tail -n 5 /home/opc/prumo_dados/post_close_index/sessions_sha256_index.jsonl
```

---

## 4. Ativação e Desativação Controlada (Apenas após Aprovação Explícita)

```bash
# Recarregar definicoes (sem ativar)
systemctl --user daemon-reload

# Ativar somente quando autorizado explicitamente:
# systemctl --user enable --now prumo-post-close.timer
# loginctl enable-linger "$USER"

# Conferir proximos disparos e logs:
systemctl --user list-timers --all | grep prumo-post-close || true
journalctl --user -u prumo-post-close.service -n 50 --no-pager

# Desativar imediatamente (rollback seguro):
systemctl --user disable --now prumo-post-close.timer
```
