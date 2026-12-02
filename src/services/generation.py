import re
from functools import lru_cache

from langchain_core.prompts import ChatPromptTemplate
from langchain_groq import ChatGroq

from src.config import settings
from src.logging_config import logger

NOT_FOUND = "Not found in the documents."
MAX_COMPLETION_TOKENS = 1200

FORMAT_RULES = (
    "Format in clean, scannable Markdown:\n"
    "- Use `##`/`###` headings with blank lines between sections and short paragraphs.\n"
    "- Use numbered lists (`1.`) for steps/guides, bullets (`-`) for points, code blocks for code, "
    "and Markdown tables ONLY for side-by-side comparisons or scores (never for steps or single-topic lists).\n"
    "- Use **bold** sparingly for key terms/conclusions; skip filler intros and repetitive conclusions.\n"
    "- Preserve exact facts, names, numbers, and context; never invent details."
)


def normalize_citations(text: str) -> str:
    """Convert fullwidth CJK citation brackets like 【1】 into ASCII [1]."""
    return re.sub(r"【(\d+)】", r"[\1]", text)


def is_reasoning_model(model_name: str) -> bool:
    """True for Groq models that accept the reasoning_effort parameter."""
    m = model_name.lower()
    return "gpt-oss" in m or "deepseek-r1" in m or "qwen" in m


prompt = ChatPromptTemplate.from_messages(
    [
        (
            "system",
            "Answer using ONLY the numbered document passages below.\n"
            "- Synthesize and compare across documents when multiple files appear.\n"
            "- Cite inline with ASCII brackets like [1] or [2][3] (never a citation column); never guess or use outside knowledge.\n"
            f"- If the passages lack the answer, reply with this exact text only (no heading or formatting): {NOT_FOUND}\n\n"
            f"{FORMAT_RULES}\n\n"
            "Context:\n{context}",
        ),
        ("human", "{question}"),
    ]
)


@lru_cache
def get_llm() -> ChatGroq:
    kwargs = {
        "model": settings.llm_model,
        "api_key": settings.groq_api_key,
        "temperature": settings.llm_temperature,
        "max_tokens": MAX_COMPLETION_TOKENS,
    }
    if is_reasoning_model(settings.llm_model):
        kwargs["reasoning_effort"] = "low"
    return ChatGroq(**kwargs)


async def answer(question: str, passages: list[str]) -> str:
    """Answer from the given passages; passage i is cited as [i+1]."""
    if not passages:
        return NOT_FOUND
    context = "\n\n".join(f"[{i}] {text}" for i, text in enumerate(passages, start=1))
    message = await (prompt | get_llm()).ainvoke({"context": context, "question": question})
    usage = message.usage_metadata or {}
    logger.info(
        "Answer LLM usage: model=%s %s input, %s output tokens",
        settings.llm_model,
        usage.get("input_tokens"),
        usage.get("output_tokens"),
    )
    return normalize_citations(message.content.strip())