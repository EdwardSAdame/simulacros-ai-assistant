# FILE: src/services/semantic_router.py
import logging
from typing import List, Literal, Optional
from pydantic import BaseModel, Field
from src.config.settings import settings, get_openai_client
from src.config.router_instructions import build_router_instructions
from src.services.token_usage_service import TokenUsageService

logger = logging.getLogger(__name__)


class RouterResponse(BaseModel):
    intent: Literal["chat", "quiz", "creative_image", "mentalMap", "flashcards"] = Field(
        description="The primary intent of the user. Evaluate this first. Use 'mentalMap' if the user asks for a mind map, conceptual map, or structural diagram. Use 'flashcards' for studying, memorizing, or reviewing facts."
    )
    category: str = Field(
        description="The academic category or subject of the query in snake_case without accents."
    )
    display_name: str = Field(
        description="The perfectly capitalized and accented name of the subject."
    )
    exam_type: Literal["icfes", "unal", "unknown"] = Field(
        default="unknown",
        description="The target examination framework. Select 'unal' if the user explicitly mentions UNAL, Universidad Nacional, Nacho, or UN. Select 'icfes' if the user explicitly mentions ICFES, Saber 11, or Saber. Select 'unknown' if no specific examination framework is explicitly mentioned in the current user message."
    )
    visual_rationale: str = Field(
        default="",
        description="One brief sentence (max 15 words) evaluating whether comprehension and UX genuinely benefit from a real-world photo, a computed quantitative plot, or text alone."
    )
    requires_web_images: bool = Field(
        default=False,
        description="True for 'chat' queries where an authentic real-world photograph, portrait, or archival image meaningfully helps the student recognize the central subject (even without an explicit photo request). False when abstract, procedural, comparative, administrative, already shown in recent turns, or better served by a computed plot or text alone."
    )
    image_query: str = Field(
        default="",
        description="Canonical 2 to 5 word encyclopedia subject name for image retrieval when requires_web_images is true, stripped of conversational phrasing and question words. Empty string when requires_web_images is false."
    )
    requires_visuals: bool = Field(
        description="True ONLY for programmatic quantitative plots, mathematical function graphs, geometric constructions, physics vector diagrams, or statistical charts that require Python plotting."
    )
    requires_web_search: bool = Field(
        description="True strictly if the text answer itself requires up-to-date real-time data, fact-verification, dates, schedules, costs, or university stats/cutoffs. Independent of requires_web_images."
    )
    num_questions: int = Field(
        description="The number of questions requested if the intent is 'quiz', or the number of cards if the intent is 'flashcards'. Return 0 if the user does not specify a number."
    )
    loading_phrases: List[str] = Field(
        description="2 to 3 engaging loading phrases in Spanish relevant to the query."
    )
    custom_topic: str = Field(
        default="",
        description="The specific custom subject, topic, or document focus requested by the user (e.g., 'Ingles', 'Historia', 'Relaciones'). Leave empty if no specific custom topic is mentioned."
    )


class SemanticRouter:
    """
    Determines the intent, category, and exam type of a user message dynamically based on Exam Context.
    """

    def __init__(self):
        self.client = get_openai_client()

        # Unified validation list containing all possible dynamic categories
        self.valid_categories = [
            "matematicas", "ciencias_naturales", "analisis_textual",
            "ciencias_sociales", "analisis_imagen", "lectura_critica",
            "sociales_ciudadanas", "ingles", "identity_protection", "general"
        ]

        self.visual_categories = [
            "matematicas", "ciencias_naturales", "analisis_imagen", "general"
        ]

        self.humanities_categories = [
            "ciencias_sociales", "sociales_ciudadanas", "sociales",
            "lectura_critica", "analisis_textual", "ingles"
        ]

    def determine_category(
        self,
        text: str,
        user_id: str = "system_router",
        conversation_id: str = "intent_resolution",
        exam_context: str = "GENERAL",
        history: Optional[List[dict]] = None,
        current_activity: str = "chat",
        has_attachments: bool = False
    ) -> dict:
        if not text and not has_attachments:
            return {
                "category": "general",
                "display_name": "General",
                "custom_topic": "",
                "intent": "chat",
                "exam_type": "unknown",
                "requires_visuals": False,
                "requires_web_search": False,
                "requires_web_images": False,
                "image_query": "",
                "num_questions": 0,
                "loading_phrases": ["Procesando...", "Esperando datos..."],
                "source": "fallback",
                "is_document_grounded": False
            }

        try:
            result = self._classify_with_llm(text, user_id, conversation_id, exam_context, history, current_activity)
            return {
                "category": result.get("category", "general"),
                "display_name": result.get("display_name", "General"),
                "custom_topic": result.get("custom_topic", ""),
                "intent": result.get("intent", "chat"),
                "exam_type": result.get("exam_type", "unknown"),
                "requires_visuals": result.get("requires_visuals", False),
                "requires_web_search": result.get("requires_web_search", False),
                "requires_web_images": result.get("requires_web_images", False),
                "image_query": result.get("image_query", ""),
                "num_questions": result.get("num_questions", 0),
                "loading_phrases": result.get("loading_phrases", ["Analizando...", "Pensando..."]),
                "source": "ai",
                "is_document_grounded": has_attachments
            }
        except Exception as e:
            logger.error(f"Router: LLM classification failed: {e}")
            return {
                "category": "general",
                "display_name": "General",
                "custom_topic": "",
                "intent": "chat",
                "exam_type": "unknown",
                "requires_visuals": False,
                "requires_web_search": False,
                "requires_web_images": False,
                "image_query": "",
                "num_questions": 0,
                "loading_phrases": ["Analizando solicitud...", "Procesando informacion..."],
                "source": "error_fallback",
                "is_document_grounded": has_attachments
            }

    def _classify_with_llm(
        self,
        text: str,
        user_id: str,
        conversation_id: str,
        exam_context: str,
        history: Optional[List[dict]] = None,
        current_activity: str = "chat"
    ) -> dict:
        router_model = settings.OPENAI_ROUTER_MODEL.lower()

        system_instruction = build_router_instructions(exam_context, current_activity)

        api_input = [
            {"role": "system", "content": system_instruction.strip()}
        ]

        if history:
            recent_history = history[-6:]
            for msg in recent_history:
                role = msg.get("role")
                content = msg.get("content")
                if role in ["user", "assistant"] and content:
                    content_str = str(content)
                    if role == "assistant" and len(content_str) > 300:
                        content_str = content_str[:300] + "... [truncated]"
                    api_input.append({"role": role, "content": content_str})

        api_input.append({"role": "user", "content": text})

        is_reasoning_model = (
            router_model.startswith("o") and not router_model.startswith("gpt")
            or "reasoning" in router_model
        )

        request_kwargs = {
            "model": router_model,
            "input": api_input,
            "text_format": RouterResponse,
        }

        if is_reasoning_model:
            if settings.OPENAI_ROUTER_EFFORT:
                request_kwargs["reasoning"] = {"effort": settings.OPENAI_ROUTER_EFFORT}
        else:
            request_kwargs["temperature"] = settings.OPENAI_ROUTER_TEMP
            request_kwargs["top_p"] = settings.OPENAI_ROUTER_TOP_P

        try:
            response = self.client.responses.parse(**request_kwargs)

            parsed_data = None
            if hasattr(response, "output_parsed") and response.output_parsed:
                parsed_data = response.output_parsed
            else:
                for out in getattr(response, "output", []):
                    if getattr(out, "type", "") == "message":
                        for item in getattr(out, "content", []):
                            if getattr(item, "parsed", None):
                                parsed_data = item.parsed
                                break

            if not parsed_data:
                raise ValueError("Failed to parse structured output from Responses API.")

            usage = getattr(response, "usage", None)
            if usage:
                try:
                    if isinstance(usage, dict):
                        input_val = usage.get("input_tokens", 0)
                        output_val = usage.get("output_tokens", 0)
                        total_val = usage.get("total_tokens", 0)
                        reasoning_val = usage.get("output_tokens_details", {}).get("reasoning_tokens", 0)
                        cached_val = usage.get("input_tokens_details", {}).get("cached_tokens", 0)
                    else:
                        input_val = getattr(usage, "input_tokens", 0)
                        output_val = getattr(usage, "output_tokens", 0)
                        total_val = getattr(usage, "total_tokens", 0)
                        out_details = getattr(usage, "output_tokens_details", None)
                        reasoning_val = getattr(out_details, "reasoning_tokens", 0) if out_details else 0
                        in_details = getattr(usage, "input_tokens_details", None)
                        cached_val = getattr(in_details, "cached_tokens", 0) if in_details else 0

                    TokenUsageService().log_token_usage(
                        user_id=user_id,
                        conversation_id=conversation_id,
                        source="router",
                        tier="router",
                        engine=router_model,
                        input_tokens=input_val,
                        output_tokens=output_val,
                        total_tokens=total_val,
                        reasoning_tokens=reasoning_val,
                        cached_tokens=cached_val
                    )
                except Exception as e:
                    logger.error(f"Failed to log router tokens: {e}")

            data = parsed_data.model_dump() if hasattr(parsed_data, "model_dump") else parsed_data.dict()

            category = data.get("category", "general").lower()

            raw_intent = data.get("intent", "chat").strip()
            intent_lower = raw_intent.lower()

            if intent_lower in ["mentalmap", "mental_map"]:
                intent = "mentalMap"
            elif intent_lower in ["quiz", "chat", "creative_image", "flashcards"]:
                intent = intent_lower
            else:
                intent = "chat"

            raw_exam_type = str(data.get("exam_type", "unknown")).strip().lower()
            if raw_exam_type in ["unal", "universidad_nacional", "nacho", "un"]:
                exam_type = "unal"
            elif raw_exam_type in ["icfes", "saber_11", "saber11", "saber"]:
                exam_type = "icfes"
            else:
                exam_type = "unknown"

            visual_rationale = (data.get("visual_rationale") or "").strip()
            requires_visuals = data.get("requires_visuals", False)
            requires_web_search = data.get("requires_web_search", False)
            requires_web_images = data.get("requires_web_images", False)
            image_query = (data.get("image_query") or "").strip()

            if intent != "chat":
                requires_web_images = False
                image_query = ""
            elif not requires_web_images:
                image_query = ""
            elif not image_query:
                requires_web_images = False
                logger.warning("Router Guard: requires_web_images=True but image_query was empty; disabling web image fetch.")

            if intent == "quiz" and category in self.visual_categories:
                requires_visuals = True
                logger.info(f"Router Override: Enforcing requires_visuals=True for {category} quiz to apply visual doctrine styling.")

            if intent == "quiz" and category in self.humanities_categories:
                requires_web_search = True
                logger.info(f"Router Override: Enforcing requires_web_search=True for {category} quiz to fetch reading passages.")

            if intent not in ["quiz", "flashcards"]:
                num_questions = 0
            else:
                num_questions = data.get("num_questions", 0)

            phrases = data.get("loading_phrases", [])
            if not phrases:
                phrases = ["Procesando...", "Analizando..."]

            logger.info(
                f"Router: AI classified as category='{category}', intent='{intent}', "
                f"exam_type='{exam_type}', web_search='{requires_web_search}', "
                f"web_images='{requires_web_images}', image_query='{image_query}', "
                f"visual_rationale='{visual_rationale}'"
            )
            return {
                "category": category,
                "display_name": data.get("display_name", "General"),
                "custom_topic": data.get("custom_topic", ""),
                "intent": intent,
                "exam_type": exam_type,
                "requires_visuals": requires_visuals,
                "requires_web_search": requires_web_search,
                "requires_web_images": requires_web_images,
                "image_query": image_query,
                "num_questions": num_questions,
                "loading_phrases": phrases
            }

        except Exception as e:
            logger.error(f"Router: Error calling OpenAI Responses API: {e}")
            raise e


# Singleton instance required for module import by lambda_ai_worker_handler
semantic_router = SemanticRouter()