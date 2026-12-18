"""Trava técnica fail-closed de Holdout e Embargo na camada de leitura e validação.

Lê e verifica criptograficamente (`boundary_sha256`) `governance/policies/holdout_policy.yaml`
em runtime, impedindo acesso acidental a intervalos ou partições reservadas para validação
cega fora da amostra (Holdout) e garantindo separação formal por embargo (`embargo_sessions`
e `embargo_bars >= max_horizon_bars`) na fronteira treino/CPCV -> Holdout.

Qualquer leitura sobre faixa selada exige flag explícita (`allow_sealed_holdout_once=True`)
e justificativa auditável (`holdout_audit_reason` com >= 15 caracteres). Sem autorização válida,
falha em modo fail-closed mantendo decisão `AGUARDAR` e `orders_enabled=False`.
"""
from __future__ import annotations

import hashlib
import json
import math
import sys
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

from .policy_loader import _parse_simple_yaml

DEFAULT_SEALED_HOLDOUT_RANGES: tuple[tuple[str, str], ...] = (("2026-01-07", "2026-03-13"),)
SUPPORTED_BOUNDARY_PROFILES: tuple[str, ...] = ("default", "expanded_m1_win")


class HoldoutAccessError(PermissionError):
    """Levantada quando há tentativa não autorizada de leitura/escrita em Holdout ou violação de embargo."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "holdout_partition_violation",
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.details = details or {}


def default_holdout_policy_path() -> Path:
    root = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[2]))
    return root / "governance" / "policies" / "holdout_policy.yaml"


def _parse_iso_day(val: str | date | datetime) -> date:
    if isinstance(val, datetime):
        return val.date()
    if isinstance(val, date):
        return val
    text = str(val or "").strip()
    if len(text) >= 10:
        return date.fromisoformat(text[:10])
    raise ValueError(f"Data ISO inválida para verificação de Holdout/Embargo: {val!r}")


def _validate_boundary_block(
    section: dict[str, Any],
    *,
    profile_name: str,
    require_dataset_fields: bool = False,
) -> dict[str, Any]:
    required_dates = (
        "train_cpcv_end",
        "embargo_start",
        "embargo_end",
        "oos_holdout_start",
        "oos_holdout_end",
    )
    parsed_dates: dict[str, date] = {}
    for key in required_dates:
        raw = section.get(key)
        if not raw:
            raise HoldoutAccessError(
                f"Campo obrigatório '{key}' ausente na fronteira '{profile_name}' de holdout_policy.yaml (fail-closed)",
                code="holdout_policy_invalid",
            )
        parsed_dates[key] = _parse_iso_day(str(raw))

    if not (
        parsed_dates["train_cpcv_end"]
        < parsed_dates["embargo_start"]
        <= parsed_dates["embargo_end"]
        < parsed_dates["oos_holdout_start"]
        <= parsed_dates["oos_holdout_end"]
    ):
        raise HoldoutAccessError(
            f"Ordem temporal inválida na fronteira '{profile_name}': exige "
            f"train_cpcv_end < embargo_start <= embargo_end < oos_holdout_start <= oos_holdout_end",
            code="embargo_boundary_violation",
            details={k: v.isoformat() for k, v in parsed_dates.items()},
        )

    embargo_sessions = section.get("embargo_sessions")
    embargo_bars = section.get("embargo_bars")
    max_horizon_bars = section.get("max_horizon_bars")
    if (
        not isinstance(embargo_sessions, int)
        or isinstance(embargo_sessions, bool)
        or embargo_sessions < 1
    ):
        raise HoldoutAccessError(
            f"Afrouxamento proibido em '{profile_name}': embargo_sessions deve ser inteiro >= 1",
            code="embargo_boundary_violation",
        )
    if (
        not isinstance(max_horizon_bars, int)
        or isinstance(max_horizon_bars, bool)
        or max_horizon_bars < 1
    ):
        raise HoldoutAccessError(
            f"Campo max_horizon_bars inválido em '{profile_name}' (deve ser inteiro >= 1)",
            code="embargo_boundary_violation",
        )
    if (
        not isinstance(embargo_bars, int)
        or isinstance(embargo_bars, bool)
        or embargo_bars < max_horizon_bars
    ):
        raise HoldoutAccessError(
            f"Afrouxamento proibido em '{profile_name}': embargo_bars ({embargo_bars}) "
            f"< max_horizon_bars ({max_horizon_bars})",
            code="embargo_boundary_violation",
        )

    out: dict[str, Any] = {
        "train_cpcv_end": parsed_dates["train_cpcv_end"].isoformat(),
        "embargo_start": parsed_dates["embargo_start"].isoformat(),
        "embargo_end": parsed_dates["embargo_end"].isoformat(),
        "embargo_sessions": int(embargo_sessions),
        "embargo_bars": int(embargo_bars),
        "max_horizon_bars": int(max_horizon_bars),
        "oos_holdout_start": parsed_dates["oos_holdout_start"].isoformat(),
        "oos_holdout_end": parsed_dates["oos_holdout_end"].isoformat(),
    }

    if section.get("train_cpcv_start"):
        d_start = _parse_iso_day(str(section["train_cpcv_start"]))
        if d_start > parsed_dates["train_cpcv_end"]:
            raise HoldoutAccessError(
                f"train_cpcv_start ({d_start.isoformat()}) > train_cpcv_end ({parsed_dates['train_cpcv_end'].isoformat()})",
                code="embargo_boundary_violation",
            )
        out["train_cpcv_start"] = d_start.isoformat()

    if require_dataset_fields:
        ds_path = str(section.get("dataset_path") or "").strip()
        ds_sha = str(section.get("dataset_sha256") or "").strip().lower()
        if not ds_path or len(ds_sha) != 64:
            raise HoldoutAccessError(
                f"Fronteira '{profile_name}' exige dataset_path e dataset_sha256 (64 hex chars)",
                code="holdout_policy_invalid",
            )
        out["dataset_path"] = ds_path
        out["dataset_sha256"] = ds_sha
    return out


def compute_boundary_signature(
    *,
    schema: str,
    sealed_ranges: list[list[str]] | tuple[tuple[str, str], ...],
    default_boundary: dict[str, Any],
    expanded_m1_win: dict[str, Any] | None = None,
) -> str:
    """Calcula assinatura SHA-256 canônica sobre as fronteiras congeladas de Holdout e Embargo."""
    canonical_payload: dict[str, Any] = {
        "schema": str(schema),
        "sealed_ranges": [[str(a), str(b)] for a, b in sealed_ranges],
        "default_boundary": default_boundary,
    }
    if expanded_m1_win is not None:
        canonical_payload["expanded_m1_win"] = expanded_m1_win
    raw = json.dumps(canonical_payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def load_holdout_policy(path: Path | None = None) -> dict[str, Any]:
    """Carrega e valida `governance/policies/holdout_policy.yaml` em runtime (fail-closed)."""
    target = path or default_holdout_policy_path()
    if not target.is_file():
        raise HoldoutAccessError(
            f"Política de Holdout ausente (fail-closed): {target}",
            code="holdout_policy_missing",
            details={"policy_path": str(target)},
        )

    raw_bytes = target.read_bytes()
    sha256_hex = hashlib.sha256(raw_bytes).hexdigest()
    try:
        parsed = _parse_simple_yaml(raw_bytes.decode("utf-8"))
    except Exception as exc:
        raise HoldoutAccessError(
            f"Política de Holdout corrompida (fail-closed): {exc}",
            code="holdout_policy_invalid",
            details={"policy_path": str(target)},
        ) from exc

    meta = parsed.get("meta") if isinstance(parsed.get("meta"), dict) else {}
    schema = str(meta.get("schema") or "prumo-holdout-policy-v1")

    section = parsed.get("holdout")
    if not isinstance(section, dict):
        raise HoldoutAccessError("Seção 'holdout' ausente em holdout_policy.yaml (fail-closed)", code="holdout_policy_invalid")
    if section.get("fail_closed_on_overlap") is not True:
        raise HoldoutAccessError("Afrouxamento proibido: fail_closed_on_overlap deve ser true", code="holdout_policy_invalid")
    if section.get("require_explicit_audit_flag") is not True:
        raise HoldoutAccessError("Afrouxamento proibido: require_explicit_audit_flag deve ser true", code="holdout_policy_invalid")

    raw_ranges = section.get("sealed_ranges")
    if not isinstance(raw_ranges, list) or not raw_ranges:
        raise HoldoutAccessError("sealed_ranges deve conter ao menos uma janela Holdout selada", code="holdout_policy_invalid")

    ranges: list[tuple[str, str]] = []
    for pair in raw_ranges:
        if not isinstance(pair, list) or len(pair) != 2:
            raise HoldoutAccessError(f"Faixa Holdout inválida em holdout_policy.yaml: {pair!r}", code="holdout_policy_invalid")
        d0 = _parse_iso_day(str(pair[0]))
        d1 = _parse_iso_day(str(pair[1]))
        if d0 > d1:
            raise HoldoutAccessError(f"Faixa Holdout invertida: {d0.isoformat()} > {d1.isoformat()}", code="holdout_policy_invalid")
        ranges.append((d0.isoformat(), d1.isoformat()))

    min_reason = int(section.get("min_audit_reason_len", 15))
    if min_reason < 10:
        raise HoldoutAccessError("Afrouxamento proibido: min_audit_reason_len deve ser >= 10", code="holdout_policy_invalid")

    tokens = section.get("protected_path_tokens") or ["holdout", "holdouts"]

    boundaries: dict[str, dict[str, Any]] = {}
    has_formal_default = all(
        k in section for k in ("train_cpcv_end", "embargo_start", "embargo_end", "oos_holdout_start", "oos_holdout_end")
    )
    if has_formal_default:
        default_boundary = _validate_boundary_block(section, profile_name="default", require_dataset_fields=False)
        if (default_boundary["oos_holdout_start"], default_boundary["oos_holdout_end"]) not in ranges:
            raise HoldoutAccessError(
                "Inconsistência em holdout_policy.yaml: oos_holdout_start..oos_holdout_end deve constar em sealed_ranges",
                code="holdout_policy_invalid",
            )
        boundaries["default"] = default_boundary

    exp_section = parsed.get("expanded_m1_win")
    expanded_boundary: dict[str, Any] | None = None
    if isinstance(exp_section, dict):
        expanded_boundary = _validate_boundary_block(
            exp_section, profile_name="expanded_m1_win", require_dataset_fields=True
        )
        boundaries["expanded_m1_win"] = expanded_boundary

    sig_section = parsed.get("signature") if isinstance(parsed.get("signature"), dict) else {}
    declared_boundary_sha = str(sig_section.get("boundary_sha256") or "").strip().lower()
    computed_boundary_sha: str | None = None
    signature_verified = False

    if has_formal_default:
        computed_boundary_sha = compute_boundary_signature(
            schema=schema,
            sealed_ranges=ranges,
            default_boundary=boundaries["default"],
            expanded_m1_win=expanded_boundary,
        )
        if schema != "prumo-holdout-policy-v1":
            if len(declared_boundary_sha) != 64:
                raise HoldoutAccessError(
                    "Assinatura signature.boundary_sha256 ausente ou malformada em holdout_policy.yaml (fail-closed)",
                    code="holdout_signature_mismatch",
                    details={"policy_path": str(target)},
                )
            if declared_boundary_sha != computed_boundary_sha:
                raise HoldoutAccessError(
                    f"Violação de integridade (fail-closed): boundary_sha256 divergente em holdout_policy.yaml "
                    f"(declarado={declared_boundary_sha[:16]}..., calculado={computed_boundary_sha[:16]}...)",
                    code="holdout_signature_mismatch",
                    details={
                        "policy_path": str(target),
                        "declared_boundary_sha256": declared_boundary_sha,
                        "computed_boundary_sha256": computed_boundary_sha,
                    },
                )
            signature_verified = True

    return {
        "schema": schema,
        "policy_path": str(target),
        "policy_sha256": sha256_hex,
        "boundary_sha256": computed_boundary_sha or sha256_hex,
        "boundary_signature_verified": signature_verified,
        "fail_closed_on_overlap": True,
        "require_explicit_audit_flag": True,
        "min_audit_reason_len": min_reason,
        "sealed_ranges": tuple(ranges),
        "protected_path_tokens": tuple(str(t).lower() for t in tokens),
        "boundaries": boundaries,
    }


def get_boundary_spec(
    boundary_profile: str = "default",
    *,
    policy_path: Path | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Retorna `(boundary_spec, policy)` para o perfil congelado solicitado (`default` ou `expanded_m1_win`)."""
    policy = load_holdout_policy(policy_path)
    key = str(boundary_profile or "default").strip()
    boundaries = policy.get("boundaries") or {}
    if key not in boundaries:
        raise HoldoutAccessError(
            f"Perfil de fronteira Holdout/Embargo desconhecido ou não congelado: {key!r}",
            code="holdout_policy_invalid",
            details={"available_profiles": sorted(boundaries.keys())},
        )
    return dict(boundaries[key]), policy


def detect_boundary_profile_for_path(path: Path | str | None) -> str:
    """Seleciona automaticamente `expanded_m1_win` quando o caminho aponta para o store M1 particionado expandido."""
    if path is None:
        return "default"
    norm = Path(path).as_posix().lower()
    if "win_m1_partitioned" in norm:
        return "expanded_m1_win"
    return "default"


def find_holdout_overlaps(
    start_date: str | date | datetime,
    end_date: str | date | datetime,
    *,
    sealed_ranges: tuple[tuple[str, str], ...] | list[tuple[str, str]] | None = None,
    boundary_profile: str = "default",
    policy_path: Path | None = None,
) -> tuple[list[list[str]], dict[str, Any]]:
    """Retorna as faixas Holdout sobrepostas por `[start_date, end_date]` e a política aplicada."""
    policy = load_holdout_policy(policy_path)
    if sealed_ranges is not None:
        eff_ranges: list[tuple[str, str]] = list(sealed_ranges)
    else:
        eff_ranges = list(policy["sealed_ranges"])
        boundaries = policy.get("boundaries") or {}
        if boundary_profile != "default" and boundary_profile in boundaries:
            b = boundaries[boundary_profile]
            pair = (str(b["oos_holdout_start"]), str(b["oos_holdout_end"]))
            if pair not in eff_ranges:
                eff_ranges.append(pair)
    w0 = _parse_iso_day(start_date)
    w1 = _parse_iso_day(end_date)
    if w0 > w1:
        raise ValueError(f"Intervalo de datas inválido: {w0.isoformat()} > {w1.isoformat()}")
    overlaps: list[list[str]] = []
    for h0_s, h1_s in eff_ranges:
        h0 = _parse_iso_day(h0_s)
        h1 = _parse_iso_day(h1_s)
        if w0 <= h1 and w1 >= h0:
            overlaps.append([h0.isoformat(), h1.isoformat()])
    return overlaps, policy


def find_embargo_overlaps(
    start_date: str | date | datetime,
    end_date: str | date | datetime,
    *,
    boundary_profile: str = "default",
    policy_path: Path | None = None,
) -> tuple[list[list[str]], dict[str, Any]]:
    """Verifica se `[start_date, end_date]` invade a zona de embargo congelada do perfil."""
    policy = load_holdout_policy(policy_path)
    boundaries = policy.get("boundaries") or {}
    w0 = _parse_iso_day(start_date)
    w1 = _parse_iso_day(end_date)
    if w0 > w1:
        raise ValueError(f"Intervalo de datas inválido: {w0.isoformat()} > {w1.isoformat()}")

    profiles_to_check = ["default"]
    if boundary_profile != "default":
        if boundary_profile not in boundaries:
            raise HoldoutAccessError(
                f"Perfil de fronteira desconhecido: {boundary_profile!r}",
                code="holdout_policy_invalid",
            )
        profiles_to_check.append(boundary_profile)

    overlaps: list[list[str]] = []
    for prof in profiles_to_check:
        b = boundaries.get(prof)
        if not b:
            continue
        e0 = _parse_iso_day(b["embargo_start"])
        e1 = _parse_iso_day(b["embargo_end"])
        if w0 <= e1 and w1 >= e0:
            pair = [e0.isoformat(), e1.isoformat()]
            if pair not in overlaps:
                overlaps.append(pair)
    return overlaps, policy


def enforce_holdout_read_guard(
    start_date: str | date | datetime,
    end_date: str | date | datetime,
    *,
    context: str = "data_read",
    allow_sealed_holdout_once: bool = False,
    holdout_audit_reason: str | None = None,
    sealed_ranges: tuple[tuple[str, str], ...] | list[tuple[str, str]] | None = None,
    boundary_profile: str = "default",
    enforce_embargo: bool = True,
    max_horizon_bars: int | None = None,
    policy_path: Path | None = None,
    audit_log_path: Path | None = None,
) -> dict[str, Any]:
    """Bloqueia acesso acidental ao Holdout selado e zona de embargo; exige flag + motivo auditado."""
    overlaps, policy = find_holdout_overlaps(
        start_date,
        end_date,
        sealed_ranges=sealed_ranges,
        boundary_profile=boundary_profile,
        policy_path=policy_path,
    )
    embargo_overlaps: list[list[str]] = []
    if enforce_embargo and sealed_ranges is None:
        embargo_overlaps, _ = find_embargo_overlaps(
            start_date,
            end_date,
            boundary_profile=boundary_profile,
            policy_path=policy_path,
        )

    boundaries = policy.get("boundaries") or {}
    active_boundary = boundaries.get(boundary_profile) or boundaries.get("default")
    if max_horizon_bars is not None and active_boundary is not None:
        if int(max_horizon_bars) > int(active_boundary["embargo_bars"]):
            raise HoldoutAccessError(
                f"Embargo insuficiente em '{context}': max_horizon_bars ({max_horizon_bars}) "
                f"> embargo_bars congelado ({active_boundary['embargo_bars']}); bloqueado fail-closed.",
                code="embargo_boundary_violation",
                details={
                    "context": context,
                    "boundary_profile": boundary_profile,
                    "max_horizon_bars": int(max_horizon_bars),
                    "embargo_bars": int(active_boundary["embargo_bars"]),
                    "boundary_sha256": policy["boundary_sha256"],
                    "decision": "AGUARDAR",
                },
            )

    w0 = _parse_iso_day(start_date).isoformat()
    w1 = _parse_iso_day(end_date).isoformat()
    if not overlaps and not embargo_overlaps:
        return {
            "holdout_overlap_detected": False,
            "embargo_overlap_detected": False,
            "authorized_single_evaluation": False,
            "context": context,
            "boundary_profile": boundary_profile,
            "window": [w0, w1],
            "policy_sha256": policy["policy_sha256"],
            "boundary_sha256": policy["boundary_sha256"],
            "decision": "AGUARDAR",
            "orders_enabled": False,
            "fail_closed": True,
        }

    reason_clean = str(holdout_audit_reason or "").strip()
    min_len = int(policy["min_audit_reason_len"])
    # Zona de embargo NUNCA pode ser misturada com leitura de treino ou avaliação sem justificativa auditada
    if embargo_overlaps and not overlaps:
        raise HoldoutAccessError(
            f"Leitura bloqueada (fail-closed) em '{context}': intervalo {w0}..{w1} invade zona de "
            f"embargo congelada {embargo_overlaps} (perfil={boundary_profile}). Mantenha treino/CPCV "
            f"estritamente <= train_cpcv_end para evitar vazamento de rótulos/autocorrelação.",
            code="embargo_boundary_violation",
            details={
                "context": context,
                "boundary_profile": boundary_profile,
                "requested_window": [w0, w1],
                "overlapped_embargo_ranges": embargo_overlaps,
                "policy_sha256": policy["policy_sha256"],
                "boundary_sha256": policy["boundary_sha256"],
                "decision": "AGUARDAR",
            },
        )

    if allow_sealed_holdout_once is not True or len(reason_clean) < min_len:
        raise HoldoutAccessError(
            f"Leitura bloqueada (fail-closed) em '{context}': intervalo {w0}..{w1} sobrepõe "
            f"partição Holdout selada {overlaps}. Para avaliação cega única, informe "
            f"allow_sealed_holdout_once=True e holdout_audit_reason (>= {min_len} caracteres).",
            code="holdout_partition_violation",
            details={
                "context": context,
                "boundary_profile": boundary_profile,
                "requested_window": [w0, w1],
                "overlapped_holdout_ranges": overlaps,
                "overlapped_embargo_ranges": embargo_overlaps,
                "policy_sha256": policy["policy_sha256"],
                "boundary_sha256": policy["boundary_sha256"],
                "decision": "AGUARDAR",
            },
        )

    # Mesmo com autorização única de Holdout, proíbe misturar zona de embargo + Holdout em uma mesma leitura
    if embargo_overlaps:
        raise HoldoutAccessError(
            f"Leitura bloqueada (fail-closed) em '{context}': avaliação única de Holdout não pode "
            f"incluir a zona de embargo {embargo_overlaps} ({w0}..{w1}); restrinja à janela OOS Holdout.",
            code="embargo_boundary_violation",
            details={
                "context": context,
                "boundary_profile": boundary_profile,
                "requested_window": [w0, w1],
                "overlapped_embargo_ranges": embargo_overlaps,
                "overlapped_holdout_ranges": overlaps,
                "boundary_sha256": policy["boundary_sha256"],
                "decision": "AGUARDAR",
            },
        )

    audit_record = {
        "event": "sealed_holdout_single_evaluation_read",
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "context": context,
        "boundary_profile": boundary_profile,
        "window": [w0, w1],
        "overlapped_holdout_ranges": overlaps,
        "embargo_overlap_detected": False,
        "audit_reason": reason_clean,
        "policy_sha256": policy["policy_sha256"],
        "boundary_sha256": policy["boundary_sha256"],
        "holdout_overlap_detected": True,
        "authorized_single_evaluation": True,
        "decision": "AGUARDAR",
        "orders_enabled": False,
        "fail_closed": True,
    }
    if audit_log_path is not None:
        audit_log_path.parent.mkdir(parents=True, exist_ok=True)
        with audit_log_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(audit_record, ensure_ascii=False) + "\n")
    return audit_record


def validate_train_holdout_embargo_boundary(
    *,
    train_end_date: str | date | datetime,
    eval_start_date: str | date | datetime,
    eval_end_date: str | date | datetime | None = None,
    max_horizon_bars: int = 1,
    bar_minutes: int = 1,
    observed_embargo_bars: int | None = None,
    observed_embargo_sessions: int | None = None,
    boundary_profile: str = "default",
    allow_sealed_holdout_once: bool = False,
    holdout_audit_reason: str | None = None,
    policy_path: Path | None = None,
    audit_log_path: Path | None = None,
    fail_closed_raise: bool = False,
) -> dict[str, Any]:
    """Valida formalmente a separação treino/CPCV -> Embargo -> Holdout OOS contra a política assinada."""
    boundary, policy = get_boundary_spec(boundary_profile, policy_path=policy_path)
    t_end = _parse_iso_day(train_end_date)
    e_start = _parse_iso_day(eval_start_date)
    e_end = _parse_iso_day(eval_end_date) if eval_end_date is not None else e_start

    b_train_end = _parse_iso_day(boundary["train_cpcv_end"])
    b_emb_start = _parse_iso_day(boundary["embargo_start"])
    b_emb_end = _parse_iso_day(boundary["embargo_end"])
    b_oos_start = _parse_iso_day(boundary["oos_holdout_start"])
    b_oos_end = _parse_iso_day(boundary["oos_holdout_end"])

    blockers: list[str] = []
    if e_start > e_end:
        blockers.append(f"Janela de avaliação invertida: eval_start ({e_start.isoformat()}) > eval_end ({e_end.isoformat()})")
    if t_end >= e_start:
        blockers.append(
            f"Sobreposição temporal treino/avaliação: train_end ({t_end.isoformat()}) >= eval_start ({e_start.isoformat()})"
        )

    # Verifica que o treino/CPCV respeita train_cpcv_end e não entra no embargo/Holdout
    if t_end > b_train_end and t_end <= b_oos_end:
        blockers.append(
            f"Treino/CPCV ultrapassa train_cpcv_end congelado ({t_end.isoformat()} > {b_train_end.isoformat()}, "
            f"perfil={boundary_profile})"
        )

    # Verifica sobreposição da zona de embargo na fronteira treino/CPCV -> Holdout
    if b_emb_start <= t_end <= b_emb_end:
        blockers.append(
            f"Treino/CPCV invade zona de embargo ({b_emb_start.isoformat()}..{b_emb_end.isoformat()})"
        )
    if e_start <= b_emb_end and e_end >= b_emb_start:
        blockers.append(
            f"Avaliação invade zona de embargo ({b_emb_start.isoformat()}..{b_emb_end.isoformat()})"
        )

    # Verifica que embargo em barras/pregões cobre o horizonte mais longo e o piso congelado
    eff_bar_min = max(1, int(bar_minutes))
    required_embargo_bars = max(
        max(1, int(max_horizon_bars)),
        int(math.ceil(int(boundary["embargo_bars"]) / eff_bar_min)),
    )
    if int(max_horizon_bars) * eff_bar_min > int(boundary["embargo_bars"]):
        blockers.append(
            f"Horizonte máximo da estratégia ({int(max_horizon_bars) * eff_bar_min} min) excede "
            f"embargo congelado ({boundary['embargo_bars']} barras M1)"
        )
    if observed_embargo_bars is not None and int(observed_embargo_bars) < required_embargo_bars:
        blockers.append(
            f"Embargo observado insuficiente em barras ({observed_embargo_bars} < {required_embargo_bars})"
        )
    if observed_embargo_sessions is not None and int(observed_embargo_sessions) < int(boundary["embargo_sessions"]):
        blockers.append(
            f"Embargo observado insuficiente em pregões ({observed_embargo_sessions} < {boundary['embargo_sessions']})"
        )

    # Verifica acesso à janela OOS Holdout selada (exige flag explícita + motivo auditado)
    holdout_guard_res: dict[str, Any] | None = None
    touches_holdout = (e_start <= b_oos_end) and (e_end >= b_oos_start)
    if touches_holdout:
        try:
            holdout_guard_res = enforce_holdout_read_guard(
                e_start,
                e_end,
                context=f"validation.boundary:{boundary_profile}",
                allow_sealed_holdout_once=allow_sealed_holdout_once,
                holdout_audit_reason=holdout_audit_reason,
                boundary_profile=boundary_profile,
                enforce_embargo=True,
                policy_path=policy_path,
                audit_log_path=audit_log_path,
            )
        except HoldoutAccessError as exc:
            blockers.append(str(exc))

    valid = len(blockers) == 0
    result = {
        "valid": valid,
        "boundary_profile": boundary_profile,
        "boundary_spec": boundary,
        "boundary_sha256": policy["boundary_sha256"],
        "policy_sha256": policy["policy_sha256"],
        "boundary_signature_verified": policy["boundary_signature_verified"],
        "train_end_date": t_end.isoformat(),
        "eval_window": [e_start.isoformat(), e_end.isoformat()],
        "required_embargo_bars": required_embargo_bars,
        "observed_embargo_bars": observed_embargo_bars,
        "required_embargo_sessions": int(boundary["embargo_sessions"]),
        "observed_embargo_sessions": observed_embargo_sessions,
        "touches_sealed_holdout": touches_holdout,
        "holdout_guard": holdout_guard_res,
        "blockers": blockers,
        "decision": "AGUARDAR",
        "orders_enabled": False,
        "fail_closed": True,
    }
    if not valid and fail_closed_raise:
        code = "holdout_partition_violation" if touches_holdout else "embargo_boundary_violation"
        raise HoldoutAccessError("; ".join(blockers), code=code, details=result)
    return result


def split_bars_by_frozen_boundary(
    bars: list[dict[str, Any]],
    *,
    boundary_profile: str = "expanded_m1_win",
    max_horizon_bars: int = 1,
    bar_minutes: int = 1,
    allow_sealed_holdout_once: bool = False,
    holdout_audit_reason: str | None = None,
    require_holdout_access: bool = False,
    policy_path: Path | None = None,
    audit_log_path: Path | None = None,
) -> dict[str, Any]:
    """Separa barras cronológicas em `train_cpcv_bars`, zona de embargo descartada e `oos_holdout_bars`."""
    boundary, policy = get_boundary_spec(boundary_profile, policy_path=policy_path)
    b_train_end = boundary["train_cpcv_end"]
    b_emb_start = boundary["embargo_start"]
    b_emb_end = boundary["embargo_end"]
    b_oos_start = boundary["oos_holdout_start"]
    b_oos_end = boundary["oos_holdout_end"]

    train_bars: list[dict[str, Any]] = []
    embargo_bars_list: list[dict[str, Any]] = []
    holdout_bars_raw: list[dict[str, Any]] = []

    for bar in bars:
        day = str(bar.get("session_date") or str(bar.get("timestamp") or bar.get("timestamp_brt") or "")[:10])[:10]
        if not day:
            continue
        if day <= b_train_end:
            train_bars.append(bar)
        elif b_emb_start <= day <= b_emb_end:
            embargo_bars_list.append(bar)
        elif b_oos_start <= day <= b_oos_end:
            holdout_bars_raw.append(bar)

    embargo_sessions_obs = len({
        str(b.get("session_date") or str(b.get("timestamp") or b.get("timestamp_brt") or "")[:10])[:10]
        for b in embargo_bars_list
    })

    oos_holdout_bars: list[dict[str, Any]] = []
    holdout_audit: dict[str, Any] | None = None
    if holdout_bars_raw and (require_holdout_access or allow_sealed_holdout_once):
        holdout_audit = enforce_holdout_read_guard(
            b_oos_start,
            b_oos_end,
            context=f"split_bars:{boundary_profile}",
            allow_sealed_holdout_once=allow_sealed_holdout_once,
            holdout_audit_reason=holdout_audit_reason,
            boundary_profile=boundary_profile,
            enforce_embargo=True,
            max_horizon_bars=int(max_horizon_bars) * max(1, int(bar_minutes)),
            policy_path=policy_path,
            audit_log_path=audit_log_path,
        )
        oos_holdout_bars = holdout_bars_raw

    return {
        "boundary_profile": boundary_profile,
        "boundary_sha256": policy["boundary_sha256"],
        "policy_sha256": policy["policy_sha256"],
        "train_cpcv_bars": train_bars,
        "train_cpcv_count": len(train_bars),
        "embargo_dropped_bars_count": len(embargo_bars_list),
        "embargo_dropped_sessions_count": embargo_sessions_obs,
        "oos_holdout_bars": oos_holdout_bars,
        "oos_holdout_available_count": len(holdout_bars_raw),
        "oos_holdout_released": len(oos_holdout_bars) > 0,
        "holdout_audit": holdout_audit,
        "decision": "AGUARDAR",
        "orders_enabled": False,
        "fail_closed": True,
    }
