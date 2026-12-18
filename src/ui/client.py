"""HTTP side of the demo UI: calls POST /ask and turns errors into messages in Portuguese."""

from __future__ import annotations

import contextlib
from typing import Any

import httpx
import pandas as pd
from pydantic import BaseModel

from src.api.schemas import AskResponse

ERROR_MESSAGES: dict[int, str] = {
    400: "A pergunta foi bloqueada pelos guardrails de segurança.",
    422: "O agente não conseguiu responder a essa pergunta.",
    429: "O limite de orçamento foi atingido.",
    503: "Serviço indisponível no momento. Tente de novo em instantes.",
    504: "A consulta demorou demais e foi cancelada.",
}


class AskOutcome(BaseModel):
    response: AskResponse | None = None
    error: str | None = None


def ask(
    question: str, api_url: str, timeout_s: float, client: httpx.Client | None = None
) -> AskOutcome:
    http = client or httpx.Client(timeout=timeout_s)
    try:
        reply = http.post(f"{api_url.rstrip('/')}/ask", json={"question": question})
    except httpx.HTTPError:
        return AskOutcome(error=f"Não foi possível falar com a API em {api_url}.")
    if reply.status_code == 200:
        return AskOutcome(response=AskResponse.model_validate(reply.json()))
    return AskOutcome(error=_error_message(reply))


def _error_message(reply: httpx.Response) -> str:
    base = ERROR_MESSAGES.get(reply.status_code, f"Erro inesperado ({reply.status_code}).")
    detail: Any = None
    with contextlib.suppress(ValueError):  # body that is not JSON: generic message
        detail = reply.json().get("detail")
    if isinstance(detail, dict) and detail.get("message"):
        return f"{base} Detalhe: {detail['message']}"
    return base


def chart_frame(response: AskResponse) -> pd.DataFrame | None:
    """Data for the chart, indexed by x, or None if there is no usable chart."""
    spec = response.chart_spec
    if spec is None or not response.data:
        return None
    frame = pd.DataFrame(response.data)
    if spec.x not in frame or spec.y not in frame:
        return None
    return frame[[spec.x, spec.y]].set_index(spec.x)
