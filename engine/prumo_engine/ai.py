"""Camada opcional de IA. A IA só produz análise textual; nunca libera ordens."""
from __future__ import annotations

import os
from typing import Any


def ai_status() -> dict[str, Any]:
    enabled = os.getenv("PRUMO_AI_ENABLED", "false").lower() == "true"
    configured = bool(os.getenv("PRUMO_AI_MODEL") and os.getenv("PRUMO_AI_API_KEY"))
    return {
        "enabled": enabled and configured,
        "configured": configured,
        "orchestrator": "LangGraph (optional dependency)",
        "provider_gateway": "LiteLLM (optional dependency)",
        "permissions": ["read_market_context", "write_analysis_report"],
        "forbidden": ["change_strategy_parameters", "change_risk_limits", "authorize_orders", "send_orders"],
        "decision_authority": "quantitative_gate_only",
        "entry_permitted": False,
        "orders_enabled": False,
        "fail_closed": True,
        "reason": None if enabled and configured else "IA desativada ou credenciais/modelo ainda não configurados",
    }


def run_read_only_review(context: dict[str, Any]) -> dict[str, Any]:
    """Executa uma revisão de contexto com agentes LangGraph quando configurados."""
    status = ai_status()
    if not status["enabled"]:
        return {
            "status": "disabled",
            "analysis": None,
            "reason": status["reason"],
            "decision": "AGUARDAR",
            "decision_authority": "quantitative_gate_only",
            "entry_permitted": False,
            "orders_enabled": False,
            "fail_closed": True,
        }

    try:
        from typing_extensions import TypedDict
        from langgraph.graph import END, START, StateGraph
        from litellm import completion
    except ImportError as exc:
        return {
            "status": "dependency_missing",
            "analysis": None,
            "reason": str(exc),
            "decision": "AGUARDAR",
            "decision_authority": "quantitative_gate_only",
            "entry_permitted": False,
            "orders_enabled": False,
            "fail_closed": True,
        }

    class ReviewState(TypedDict, total=False):
        context: dict[str, Any]
        market_review: str
        statistics_review: str
        risk_review: str
        final_review: str

    model = os.environ["PRUMO_AI_MODEL"]
    api_key = os.environ["PRUMO_AI_API_KEY"]
    api_base = os.getenv("PRUMO_AI_API_BASE")

    def ask(role: str, payload: dict[str, Any]) -> str:
        response = completion(
            model=model,
            api_key=api_key,
            api_base=api_base,
            temperature=0.1,
            messages=[
                {"role": "system", "content": (
                    "Você é um analista auxiliar do Prumo Quant. Analise apenas os dados fornecidos. "
                    "Não invente preços, probabilidades, estatísticas ou dados ausentes. "
                    "Não recomende execução nem altere parâmetros. Se faltarem evidências, diga AGUARDAR. "
                    f"Sua função: {role}. Responda em português brasileiro, com incertezas explícitas."
                )},
                {"role": "user", "content": str(payload)},
            ],
        )
        return str(response.choices[0].message.content or "Sem análise retornada.")

    def market_node(state: ReviewState) -> dict[str, str]:
        return {"market_review": ask("leitura descritiva de regime e contexto de mercado", state["context"])}

    def statistics_node(state: ReviewState) -> dict[str, str]:
        return {"statistics_review": ask("auditoria de amostra, validação fora da amostra e calibração; não aceite score como probabilidade", {"context": state["context"], "market_review": state.get("market_review", "")})}

    def risk_node(state: ReviewState) -> dict[str, str]:
        return {"risk_review": ask("auditoria independente de custos, exposição, risco e dados faltantes", {"context": state["context"], "market_review": state.get("market_review", ""), "statistics_review": state.get("statistics_review", "")})}

    def final_node(state: ReviewState) -> dict[str, str]:
        return {"final_review": ask("síntese crítica dos três pareceres. Não dê ordem nem sinal; classifique somente evidências e pendências", state)}

    graph = StateGraph(ReviewState)
    graph.add_node("market", market_node)
    graph.add_node("statistics", statistics_node)
    graph.add_node("risk", risk_node)
    graph.add_node("synthesis", final_node)
    graph.add_edge(START, "market")
    graph.add_edge("market", "statistics")
    graph.add_edge("statistics", "risk")
    graph.add_edge("risk", "synthesis")
    graph.add_edge("synthesis", END)
    result = graph.compile().invoke({"context": context})
    return {
        "status": "completed",
        "analysis": {
            "market": result.get("market_review"),
            "statistics": result.get("statistics_review"),
            "risk": result.get("risk_review"),
            "synthesis": result.get("final_review"),
        },
        "decision": "AGUARDAR",
        "decision_authority": "quantitative_gate_only",
        "entry_permitted": False,
        "orders_enabled": False,
        "fail_closed": True,
    }
