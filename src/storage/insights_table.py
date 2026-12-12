# Backend: simulacros-ai-assistant
# File: src/storage/insights_table.py

import logging
import os
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

import boto3
from boto3.dynamodb.conditions import Key

logger = logging.getLogger(__name__)

TABLE_NAME = os.environ.get("INSIGHTS_TABLE_NAME", "ConversationInsights")
ANALYSIS_DATE_INDEX = "AnalysisDateIndex"

dynamodb = boto3.resource("dynamodb")
table = dynamodb.Table(TABLE_NAME)


def _omit_empty_attrs(item: Dict[str, Any]) -> Dict[str, Any]:
    """
    Removes None values and strips whitespace from strings before writing to DynamoDB.
    Empty lists are preserved so downstream analytics can rely on consistent keys.
    """
    cleaned: Dict[str, Any] = {}
    for key, value in item.items():
        if value is None:
            continue
        if isinstance(value, str):
            value = value.strip()
            if value == "":
                continue
        cleaned[key] = value
    return cleaned


def save_insight(
    conversation_id: str,
    user_id: str,
    primary_intent: str,
    goal_achieved: bool,
    sentiment: str,
    feature_requests: List[str],
    friction_signals: List[Dict[str, str]],
    summary: str,
    *,
    message_count: int = 0,
    exam_context: str = "GENERAL",
    ai_mode: str = "omega",
    channel: str = "text",
    last_updated_snapshot: Optional[str] = None,
    model_used: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Creates or overwrites the single insight record for a ConversationId.
    Populates AnalysisDate (YYYY-MM-DD) and AnalyzedAt (UTC ISO) for the GSI.
    """
    if not conversation_id or not user_id:
        raise ValueError("conversation_id and user_id must be provided")

    now_utc = datetime.now(timezone.utc)
    analyzed_at = now_utc.isoformat()
    analysis_date = now_utc.strftime("%Y-%m-%d")

    item = {
        "ConversationId": conversation_id,
        "UserId": user_id,
        "AnalysisDate": analysis_date,
        "AnalyzedAt": analyzed_at,
        "LastUpdatedSnapshot": last_updated_snapshot,
        "MessageCount": message_count,
        "ExamContext": exam_context,
        "AiMode": ai_mode,
        "Channel": channel,
        "PrimaryIntent": primary_intent,
        "GoalAchieved": goal_achieved,
        "Sentiment": sentiment,
        "FeatureRequests": feature_requests,
        "FrictionSignals": friction_signals,
        "Summary": summary,
        "ModelUsed": model_used,
    }

    safe_item = _omit_empty_attrs(item)

    try:
        table.put_item(Item=safe_item)
        logger.info(
            "Saved insight for ConversationId %s (Date: %s, GoalAchieved: %s)",
            conversation_id,
            analysis_date,
            goal_achieved,
        )
    except Exception as e:
        logger.error("Failed to save insight for ConversationId %s: %s", conversation_id, e)
        raise

    return safe_item


def get_insight(conversation_id: str) -> Optional[Dict[str, Any]]:
    """
    Fetches the stored insight record for a single ConversationId.
    Returns None if the conversation has not been analyzed yet.
    """
    if not conversation_id:
        raise ValueError("conversation_id must be provided")

    try:
        response = table.get_item(Key={"ConversationId": conversation_id})
        return response.get("Item")
    except Exception as e:
        logger.error("Failed to fetch insight for ConversationId %s: %s", conversation_id, e)
        return None


def get_insights_by_date(
    analysis_date: str,
    ascending: bool = True,
) -> List[Dict[str, Any]]:
    """
    Fetches all insight records for a single YYYY-MM-DD date using AnalysisDateIndex.
    Handles DynamoDB 1 MB pagination automatically via LastEvaluatedKey.
    """
    if not analysis_date:
        raise ValueError("analysis_date (YYYY-MM-DD) must be provided")

    insights: List[Dict[str, Any]] = []
    last_evaluated_key: Optional[Dict[str, Any]] = None

    while True:
        try:
            query_kwargs: Dict[str, Any] = {
                "IndexName": ANALYSIS_DATE_INDEX,
                "KeyConditionExpression": Key("AnalysisDate").eq(analysis_date),
                "ScanIndexForward": ascending,
            }
            if last_evaluated_key:
                query_kwargs["ExclusiveStartKey"] = last_evaluated_key

            response = table.query(**query_kwargs)
            insights.extend(response.get("Items", []))

            last_evaluated_key = response.get("LastEvaluatedKey")
            if not last_evaluated_key:
                break
        except Exception as e:
            logger.error(
                "Failed during paginated query on AnalysisDateIndex for date %s: %s",
                analysis_date,
                e,
            )
            break

    return insights


def get_insights_for_date_range(
    start_date: str,
    end_date: str,
) -> List[Dict[str, Any]]:
    """
    Fetches all insight records across an inclusive YYYY-MM-DD date range.
    Designed for weekly digest and clustering scripts without full table scans.
    """
    start_dt = datetime.strptime(start_date, "%Y-%m-%d").date()
    end_dt = datetime.strptime(end_date, "%Y-%m-%d").date()

    if start_dt > end_dt:
        raise ValueError("start_date must be on or before end_date")

    all_insights: List[Dict[str, Any]] = []
    current_dt = start_dt

    while current_dt <= end_dt:
        date_str = current_dt.strftime("%Y-%m-%d")
        all_insights.extend(get_insights_by_date(date_str))
        current_dt += timedelta(days=1)

    return all_insights


def delete_insight(conversation_id: str) -> bool:
    """
    Deletes the insight record for a given ConversationId.
    """
    if not conversation_id:
        raise ValueError("conversation_id must be provided")

    try:
        table.delete_item(Key={"ConversationId": conversation_id})
        logger.info("Deleted insight for ConversationId %s", conversation_id)
        return True
    except Exception as e:
        logger.error("Failed to delete insight for ConversationId %s: %s", conversation_id, e)
        raise