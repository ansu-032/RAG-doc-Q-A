from functools import lru_cache
from typing import Literal

from langchain_core.prompts import ChatPromptTemplate
from langchain_groq import ChatGroq
from pydantic import BaseModel, Field

from src.config import settings
from src.logging_config import logger
from src.schemas.query import ChatTurn
from src.services.generation import is_reasoning_model

MAX_ROUTER_TOKENS = 400

prompt = ChatPromptTemplate.from_messages(
    [
        (
            "system",
            "Route questions in a document Q&A app. Uploaded document(s): {filename}\n\n"
            "Choose one route (default: document_specific):\n"
            "- document_specific: a specific fact, detail, or section in the document(s).\n"
            "- document_broad: whole-document requests—summaries, overviews, key points, comparisons, "
            "cross-file connections, evaluations, or 'explain this'.\n"
            "- general: clearly unrelated to the document(s) (other topics, news, current events).\n"
            "Words like 'this', 'these', 'both', 'between them', 'here', 'it', 'the project', 'the paper', "
            "or 'the reports' refer to the document(s).\n\n"
            "Recent conversation (oldest first):\n{history}\n\n"
            "Rewrite the question as one self-contained English question: resolve references from history, "
            "fix typos/abbreviations (e.g. 'imp' -> 'important'), keep user-provided names/terms exact, and add no new facts.\n\n"
            "Set needs_web=true ONLY for time-sensitive current info (news, latest releases, prices, weather, "
            "scores, current officeholders); false for greetings, definitions, explanations, history, opinions, and established facts.",
        ),
        ("human", "{question}"),
    ]
)

# Only the router sees the history, so this caps the only extra prompt size it adds.
HISTORY_MAX_MESSAGES = 6  # 3 question/answer turns
HISTORY_MAX_CHARS = 300


def format_history(history: list[ChatTurn]) -> str:
    lines = []
    for turn in history[-HISTORY_MAX_MESSAGES:]:
        text = " ".join(turn.content.split())
        if len(text) > HISTORY_MAX_CHARS:
            text = text[:HISTORY_MAX_CHARS] + "…"
        lines.append(f"{turn.role}: {text}")
    return "\n".join(lines) or "(none)"


class RouteDecision(BaseModel):
    route: Literal["document_specific", "document_broad", "general"]
    rewritten_question: str = Field(description="The question, rewritten clearly")
    needs_web: bool = Field(description="True only if answering requires recent or current information")


@lru_cache
def get_router():
    kwargs = {
        "model": settings.router_model,
        "api_key": settings.groq_api_key,
        "temperature": 0,
        "max_tokens": MAX_ROUTER_TOKENS,
    }
    if is_reasoning_model(settings.router_model):
        kwargs["reasoning_effort"] = "low"
    llm = ChatGroq(**kwargs)
    # Strict json_schema: Groq guarantees the output matches (GPT-OSS models); tool calling often broke it.
    # include_raw also returns the API response, which holds the token usage.
    return prompt | llm.with_structured_output(
        RouteDecision, method="json_schema", strict=True, include_raw=True
    )


async def route(question: str, filename: str, history: list[ChatTurn]) -> RouteDecision:
    """Decide where the question goes, and rewrite it clearly for retrieval and answering."""
    try:
        result = await get_router().ainvoke(
            {"question": question, "filename": filename, "history": format_history(history)}
        )
        usage = result["raw"].usage_metadata or {}
        logger.info(
            "Router LLM usage: model=%s %s input, %s output tokens",
            settings.router_model,
            usage.get("input_tokens"),
            usage.get("output_tokens"),
        )
        if result["parsed"] is None:
            raise ValueError(f"Router output could not be parsed: {result['parsing_error']}")
        return result["parsed"]
    except Exception:
        # Any failure (API error, bad output): the document is the safest default.
        logger.exception("Router failed, using document_specific")
        return RouteDecision(route="document_specific", rewritten_question=question, needs_web=False)
