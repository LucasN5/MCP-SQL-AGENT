import httpx

from src.agent.schemas import ChartSpec
from src.api.schemas import AskResponse
from src.ui.client import ask, chart_frame

OK = {
    "answer": "ok",
    "sql": "SELECT 1",
    "data": [{"status": "Complete", "n": 3}, {"status": "Returned", "n": 1}],
    "chart_spec": {"type": "bar", "x": "status", "y": "n", "title": "t"},
    "tables_used": ["orders"],
}


def _client(status: int, body: object) -> httpx.Client:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/ask"
        return httpx.Response(status, json=body)

    return httpx.Client(transport=httpx.MockTransport(handler))


def test_successful_answer() -> None:
    outcome = ask("q", "http://api/", 5, _client(200, OK))
    assert outcome.error is None and outcome.response is not None
    assert outcome.response.tables_used == ["orders"]


def test_guardrail_error_message_in_portuguese() -> None:
    detail = {"detail": {"code": "guardrail_blocked", "message": "DELETE is not allowed"}}
    outcome = ask("q", "http://api", 5, _client(400, detail))
    assert outcome.response is None
    assert outcome.error is not None and "guardrails" in outcome.error
    assert "DELETE is not allowed" in outcome.error


def test_api_down() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    outcome = ask("q", "http://api", 5, httpx.Client(transport=httpx.MockTransport(handler)))
    assert outcome.error is not None and "http://api" in outcome.error


def test_chart_frame() -> None:
    frame = chart_frame(AskResponse.model_validate(OK))
    assert frame is not None and list(frame.index) == ["Complete", "Returned"]
    no_chart = AskResponse.model_validate(OK | {"chart_spec": None})
    assert chart_frame(no_chart) is None
    bad = AskResponse.model_validate(
        OK | {"chart_spec": ChartSpec(type="bar", x="zzz", y="n", title="t").model_dump()}
    )
    assert chart_frame(bad) is None
