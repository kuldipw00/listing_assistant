"""LangGraph orchestration for the request lifecycle."""
from typing import Literal, TypedDict
import re

from langgraph.graph import END, START, StateGraph

from app.ai import citations_for, plan_query
from app.models import Citation, ConversationTurn, Listing
from app.safety import screen_message


class ChatState(TypedDict, total=False):
    message: str
    source: str
    history: list[ConversationTurn]
    blocked: bool
    block_reason: str
    intent: str
    matches: list[Listing]
    answer: str
    citations: list[Citation]
    grounded: bool


def build_chat_graph(repository, settings):
    async def safety_gate(state: ChatState) -> dict:
        result = screen_message(state["message"])
        if result.allowed:
            for turn in state.get("history", []):
                result = screen_message(turn.content)
                if not result.allowed:
                    return {"blocked": True, "block_reason": f"{result.reason} in conversation context", "intent": "blocked"}
        greeting = bool(re.fullmatch(r"\s*(?:hi|hello|hey|good\s+(?:morning|afternoon|evening))[!. ]*\s*", state["message"], flags=re.IGNORECASE))
        return {"blocked": not result.allowed, "block_reason": result.reason or "", "intent": "greeting" if greeting else "property_search"}

    def route_after_safety(state: ChatState) -> Literal["refuse", "greeting", "retrieve"]:
        if state["blocked"]:
            return "refuse"
        return "greeting" if state["intent"] == "greeting" else "retrieve"

    async def refuse(state: ChatState) -> dict:
        return {"answer": f"I can't process messages containing {state['block_reason']}. Please remove that information or language and ask a property-listing question.", "citations": [], "grounded": False}

    async def greeting(_: ChatState) -> dict:
        return {"answer": "Hello! I can help you explore the collected DarGlobal and Wasalt property listings. Try asking for apartments, villas, a city, or a number of bedrooms.", "citations": [], "grounded": False}

    async def retrieve(state: ChatState) -> dict:
        # The LLM interprets arbitrary wording, but the database applies every
        # filter and sort so the selected listings remain deterministic.
        plan = None
        if settings.openrouter_api_key:
            plan = await plan_query(state["message"], settings.openrouter_api_key, settings.openrouter_model, state.get("history", []))
        matches = repository.search_plan(plan, state["source"]) if plan else repository.search(state["message"], state["source"])
        # Short constraint follow-ups (for example, "under 10k") depend on the
        # preceding property search. Reuse only the latest user query, never an
        # assistant response, so retrieval remains grounded in catalogue data.
        is_constraint_follow_up = bool(re.match(
            r"\s*(?:under|below|over|above|between|cheaper|less|more|within|at\s+most|at\s+least)\b",
            state["message"], flags=re.IGNORECASE,
        ))
        if not matches and is_constraint_follow_up:
            previous_user = next((turn.content for turn in reversed(state.get("history", [])) if turn.role == "user"), None)
            if previous_user:
                matches = repository.search(previous_user, state["source"])
        return {"matches": matches}

    def route_after_retrieval(state: ChatState) -> Literal["no_match", "answer"]:
        return "answer" if state.get("matches") else "no_match"

    async def no_match(_: ChatState) -> dict:
        if repository.count() == 0:
            return {"answer": "The listing catalogue has not been populated yet. Run the approved scraper, then try again. I will not invent property data when no source records are available.", "citations": [], "grounded": False}
        return {"answer": "I couldn't find a matching listing in the current public catalogue. Try a location, property type, or source, or check the original sites directly.", "citations": [], "grounded": False}

    async def answer(state: ChatState) -> dict:
        matches = state["matches"]
        citations = citations_for(matches)
        if not settings.openrouter_api_key:
            return {"answer": "I found relevant listings, but AI responses are not configured yet. Add OPENROUTER_API_KEY on the server, then retry.", "citations": citations, "grounded": True}
        # The API chooses a normal or streaming OpenRouter response after this graph.
        # Keeping generation outside this node allows the same guarded graph for both paths.
        return {"answer": "", "citations": citations, "grounded": True}

    graph = StateGraph(ChatState)
    graph.add_node("safety_gate", safety_gate)
    graph.add_node("refuse", refuse)
    graph.add_node("greeting", greeting)
    graph.add_node("retrieve", retrieve)
    graph.add_node("no_match", no_match)
    graph.add_node("answer", answer)
    graph.add_edge(START, "safety_gate")
    graph.add_conditional_edges("safety_gate", route_after_safety, {"refuse": "refuse", "greeting": "greeting", "retrieve": "retrieve"})
    graph.add_conditional_edges("retrieve", route_after_retrieval, {"no_match": "no_match", "answer": "answer"})
    graph.add_edge("refuse", END)
    graph.add_edge("greeting", END)
    graph.add_edge("no_match", END)
    graph.add_edge("answer", END)
    return graph.compile()
