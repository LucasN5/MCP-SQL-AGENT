"""Demo UI. Run: uv run streamlit run src/ui/app.py (needs the API on API_URL)."""

from __future__ import annotations

import pandas as pd
import streamlit as st

from src.config import get_settings
from src.ui.client import ask, chart_frame

EXAMPLES = [
    "Qual a receita por categoria de produto?",
    "Quantos pedidos foram feitos por mês em 2025?",
    "Qual a taxa de devolução por departamento?",
    "Quais os 5 estados com mais clientes?",
]


def main() -> None:
    settings = get_settings()
    st.set_page_config(page_title="Agente SQL", page_icon="📊", layout="wide")
    st.title("Agente SQL sobre o data warehouse")
    st.caption(
        "Perguntas de negócio em português sobre o e-commerce thelook. O agente gera SQL "
        "somente leitura, executa pelo servidor MCP e mostra o resultado."
    )
    with st.sidebar:
        st.subheader("Exemplos")
        for example in EXAMPLES:
            if st.button(example, use_container_width=True):
                st.session_state["question"] = example

    question = st.text_input("Pergunta", key="question")
    if not st.button("Perguntar", type="primary") or not question.strip():
        return
    with st.spinner("Consultando..."):
        outcome = ask(question, settings.api_url, settings.api_timeout_s)
    if outcome.error or outcome.response is None:
        st.error(outcome.error or "Sem resposta.")
        return
    response = outcome.response
    st.markdown(response.answer)
    frame = chart_frame(response)
    if frame is not None and response.chart_spec is not None:
        st.subheader(response.chart_spec.title)
        if response.chart_spec.type == "line":
            st.line_chart(frame)
        else:
            st.bar_chart(frame)
    if response.data:
        st.dataframe(pd.DataFrame(response.data), use_container_width=True)
    if response.sql:
        with st.expander(f"SQL (tabelas: {', '.join(response.tables_used)})"):
            st.code(response.sql, language="sql")


main()
