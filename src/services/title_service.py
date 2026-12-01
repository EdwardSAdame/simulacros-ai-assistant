# FILE: src/services/title_service.py

import logging
import re
from typing import Optional
from pydantic import BaseModel, Field

from src.config.settings import get_openai_client
from src.config.model_config import get_model_config
from src.config.title_instructions import build_title_instructions
from src.services.token_usage_service import TokenUsageService

logger = logging.getLogger(__name__)

MAX_TITLE_LENGTH = 50
MAX_USER_SNIPPET_CHARS = 600
MAX_ASSISTANT_SNIPPET_CHARS = 300


class TitleResponse(BaseModel):
    title: str = Field(
        description="A concise 3 to 6 word title in the same language as the user's message, with no quotes or trailing periods."
    )


class TitleService:
    """
    Generates concise, intent-driven conversation titles using a dedicated,
    environment-configured OpenAI model via the Responses API.
    """

    def __init__(self):
        self.client = get_openai_client()

    @staticmethod
    def _sanitize_title(raw_title: Optional[str]) -> Optional[str]:
        if not raw_title or not isinstance(raw_title, str):
            return None

        # Collapse newlines/whitespace and strip surrounding quotes or markdown
        cleaned = re.sub(r"\s+", " ", raw_title).strip()
        cleaned = cleaned.strip("\"'`*_")

        # Remove accidental prefixes like "Title:" or "Título:"
        cleaned = re.sub(r"^(title|t[ií]tulo|topic|tema)\s*:\s*", "", cleaned, flags=re.IGNORECASE).strip()

        # Remove trailing period(s), but preserve '?' if naturally a question
        cleaned = cleaned.rstrip(".,;:")

        # Guard against leaked system tags or empty results
        if not cleaned or cleaned.upper().startswith("[SISTEMA"):
            return None

        if len(cleaned) > MAX_TITLE_LENGTH:
            cleaned = cleaned[:MAX_TITLE_LENGTH].rsplit(" ", 1)[0].strip() or cleaned[:MAX_TITLE_LENGTH]

        return cleaned

    @staticmethod
    def _log_usage(response, model_name: str, user_id: str, conversation_id: str) -> None:
        usage = getattr(response, "usage", None)
        if not usage:
            return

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
                user_id=user_id or "anonymous",
                conversation_id=conversation_id or "unknown",
                source="title",
                tier="title",
                engine=model_name,
                input_tokens=input_val,
                output_tokens=output_val,
                total_tokens=total_val,
                reasoning_tokens=reasoning_val,
                cached_tokens=cached_val,
            )
        except Exception as e:
            logger.error(f"TitleService: Failed to log token usage: {e}")

    def generate_title(
        self,
        user_message: Optional[str],
        assistant_reply: Optional[str] = None,
        user_id: str = "anonymous",
        conversation_id: str = "unknown",
    ) -> Optional[str]:
        """
        Generates a short title for a conversation.
        Returns None on failure or invalid input so the caller retains the interim title.
        """
        if not user_message or not user_message.strip():
            return None

        clean_user_msg = user_message.strip()
        if clean_user_msg.upper().startswith("[SISTEMA:"):
            return None

        cfg = get_model_config()
        title_model = cfg.title_model.lower()

        prompt_parts = [f"User message:\n{clean_user_msg[:MAX_USER_SNIPPET_CHARS]}"]
        if assistant_reply and assistant_reply.strip():
            prompt_parts.append(f"Assistant reply:\n{assistant_reply.strip()[:MAX_ASSISTANT_SNIPPET_CHARS]}")

        api_input = [
            {"role": "system", "content": build_title_instructions()},
            {"role": "user", "content": "\n\n".join(prompt_parts)},
        ]

        is_reasoning_model = (
            (title_model.startswith("o") and not title_model.startswith("gpt"))
            or "reasoning" in title_model
            or cfg.title_reasoning_effort is not None
        )

        request_kwargs = {
            "model": title_model,
            "input": api_input,
            "text_format": TitleResponse,
        }

        if is_reasoning_model:
            if cfg.title_reasoning_effort:
                request_kwargs["reasoning"] = {"effort": cfg.title_reasoning_effort}
        else:
            if cfg.title_temperature is not None:
                request_kwargs["temperature"] = cfg.title_temperature
            if cfg.title_top_p is not None:
                request_kwargs["top_p"] = cfg.title_top_p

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

            self._log_usage(response, title_model, user_id, conversation_id)

            if not parsed_data:
                logger.warning("TitleService: No parsed output returned from Responses API.")
                return None

            raw_title = getattr(parsed_data, "title", None)
            final_title = self._sanitize_title(raw_title)

            if final_title:
                logger.info(f"TitleService: Generated title '{final_title}' for conversation {conversation_id}")
            return final_title

        except Exception as e:
            logger.error(f"TitleService: Failed to generate title for {conversation_id}: {e}")
            return None


# Singleton instance for import by lambda_ai_worker_handler
title_service = TitleService()