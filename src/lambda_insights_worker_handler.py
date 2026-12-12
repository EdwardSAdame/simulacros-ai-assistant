# Backend: simulacros-ai-assistant
# File: src/lambda_insights_worker_handler.py

import json
import logging
from typing import Any, Dict, List

from src.services.insight_service import analyze_conversation

logger = logging.getLogger()
logger.setLevel(logging.INFO)


def lambda_handler(event: Dict[str, Any], context: Any) -> Dict[str, List[Dict[str, str]]]:
    """
    SQS-triggered Lambda worker that extracts structured product insights
    from idle conversations and stores them in ConversationInsights.

    Uses SQS partial batch failure reporting (batchItemFailures) so transient
    errors retry only the failed message rather than the entire batch.
    """
    records = event.get("Records", [])
    batch_item_failures: List[Dict[str, str]] = []

    for record in records:
        message_id = record.get("messageId", "unknown")
        try:
            body = json.loads(record.get("body", "{}"))
            user_id = body.get("user_id")
            conversation_id = body.get("conversation_id")
            event_last_updated = body.get("event_last_updated")

            if not user_id or not conversation_id:
                logger.warning(
                    "Skipping malformed SQS record %s: missing user_id or conversation_id.",
                    message_id,
                )
                continue

            result = analyze_conversation(
                user_id=user_id,
                conversation_id=conversation_id,
                event_last_updated=event_last_updated,
            )
            logger.info(
                "Processed insight record %s for conversation %s -> status=%s reason=%s",
                message_id,
                conversation_id,
                result.get("status"),
                result.get("reason", "none"),
            )
        except json.JSONDecodeError as e:
            # Malformed JSON will never succeed on retry; log and drop.
            logger.error("Invalid JSON in SQS record %s: %s", message_id, e)
        except Exception as e:
            logger.error("Failed processing SQS record %s: %s", message_id, e, exc_info=True)
            batch_item_failures.append({"itemIdentifier": message_id})

    return {"batchItemFailures": batch_item_failures}