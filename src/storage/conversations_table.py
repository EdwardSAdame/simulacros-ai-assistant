# src/storage/conversations_table.py
import boto3
import uuid
from datetime import datetime
from typing import Optional, List, Dict, Any
from boto3.dynamodb.conditions import Key, Attr

# CONFIG
dynamodb = boto3.resource("dynamodb")
table = dynamodb.Table("UserConversations")

# These keys will be REMOVED if they are empty strings.
KEYS_DISALLOW_EMPTY = {"Email", "ArenaId"}


def _omit_invalid_attrs(item: dict) -> dict:
    """
    Cleans up the dictionary before sending to DynamoDB.
    Removes None values and empty strings for restricted keys.
    """
    cleaned = {}
    for k, v in item.items():
        if v is None:
            continue
        if isinstance(v, str):
            v = v.strip()
            # If forbidden to be empty (e.g. Email), skip adding it
            if k in KEYS_DISALLOW_EMPTY and v == "":
                continue
        cleaned[k] = v
    return cleaned


def _find_conversation_timestamp(user_id: str, conversation_id: str) -> Optional[str]:
    """
    Helper: Finds the Timestamp (Sort Key) for a given ConversationId.
    Required because Primary Key = UserId (Partition) + Timestamp (Sort).
    Handles DynamoDB pagination via LastEvaluatedKey.
    """
    last_evaluated_key = None

    try:
        while True:
            query_kwargs: Dict[str, Any] = {
                "KeyConditionExpression": Key("UserId").eq(user_id),
                "FilterExpression": Attr("ConversationId").eq(conversation_id),
                "ProjectionExpression": "#ts",
                "ExpressionAttributeNames": {"#ts": "Timestamp"},
            }
            if last_evaluated_key:
                query_kwargs["ExclusiveStartKey"] = last_evaluated_key

            response = table.query(**query_kwargs)
            items = response.get("Items", [])
            if items:
                return items[0]["Timestamp"]

            last_evaluated_key = response.get("LastEvaluatedKey")
            if not last_evaluated_key:
                break
    except Exception as e:
        print(f"Error finding timestamp for conversation {conversation_id}: {e}")

    return None


def save_conversation(
    user_id: str,
    name: Optional[str],
    email: Optional[str],
    title: str,
    page: str,
    conversation_id: Optional[str] = None,  # Allow passing an existing ID
    arena_id: Optional[str] = None,         # Link to an Arena
    ai_mode: str = "omega",                 # Persist the selected mode
    channel: str = "text",                  # Distinguish text vs voice chats
    exam_context: str = "GENERAL",          # Persist the locked exam intent
    current_activity: str = "chat",         # Persist the current visual activity
    title_generated: bool = False           # Track whether an AI or manual title has been finalized
) -> Dict[str, Any]:
    """
    Creates a new conversation record in DynamoDB.
    If conversation_id is provided, it uses it; otherwise generates a new one.
    """
    if not user_id or (isinstance(user_id, str) and user_id.strip() == ""):
        raise ValueError("user_id must be a non-empty string")

    # IDEMPOTENCY FIX: Use provided ID or generate new
    if not conversation_id:
        conversation_id = str(uuid.uuid4())

    timestamp = datetime.utcnow().isoformat()

    # CRITICAL: Ensure Name has a fallback if it is None or Empty
    safe_name = name.strip() if name and name.strip() else "Guest"

    item = {
        "UserId": user_id,
        "Timestamp": timestamp,
        "ConversationId": conversation_id,
        "Name": safe_name,
        "Email": email,
        "Title": title,
        "TitleGenerated": title_generated,
        "Page": page,
        "IsPinned": False,                    # Default to false
        "ArenaId": arena_id,
        "LastUpdated": timestamp,             # Initialize LastUpdated same as creation
        "AiMode": ai_mode,                    # Save the mode
        "Channel": channel,                   # Save the channel (text, voice)
        "ExamContext": exam_context,          # Save the exam lock state
        "CurrentActivity": current_activity   # Save the active UI state
    }

    # Clean up (removes empty email, empty arena_id, etc.)
    safe_item = _omit_invalid_attrs(item)

    try:
        table.put_item(Item=safe_item)
        print(f"Conversation saved: {conversation_id} (Arena: {arena_id}, Mode: {ai_mode}, Exam: {exam_context}, Activity: {current_activity})")
    except Exception as e:
        print(f"Error saving conversation: {e}")
        raise e

    return {
        "ConversationId": conversation_id,
        "Timestamp": timestamp,
        "Title": title,
        "TitleGenerated": title_generated,
        "ArenaId": arena_id,
        "AiMode": ai_mode,
        "Channel": channel,
        "ExamContext": exam_context,
        "CurrentActivity": current_activity
    }


def update_conversation_last_active(user_id: str, conversation_id: str) -> Optional[str]:
    """
    Updates the LastUpdated field to the current UTC time.
    Returns the exact ISO timestamp written so callers can pass it to downstream queues.
    """
    timestamp = _find_conversation_timestamp(user_id, conversation_id)
    if not timestamp:
        print(f"Cannot update LastActive: Conversation {conversation_id} not found.")
        return None

    now_iso = datetime.utcnow().isoformat()

    try:
        table.update_item(
            Key={"UserId": user_id, "Timestamp": timestamp},
            UpdateExpression="set LastUpdated = :t",
            ExpressionAttributeValues={":t": now_iso}
        )
        return now_iso
    except Exception as e:
        print(f"Error updating LastActive: {e}")
        return None


def get_conversations_for_user(
    user_id: str,
    limit: int = 50,
    ascending: bool = False
) -> List[Dict[str, Any]]:
    """
    Fetches conversations for a user.
    """
    if not user_id:
        raise ValueError("user_id must be provided")

    # Projecting relevant fields
    expression_attribute_names = {
        "#ts": "Timestamp",
        "#n": "Name"
    }

    # Added TitleGenerated to the projection expression
    projection_expression = (
        "ConversationId, Title, TitleGenerated, #ts, IsPinned, #n, "
        "Page, ArenaId, LastUpdated, AiMode, Channel, ExamContext, CurrentActivity"
    )

    try:
        response = table.query(
            KeyConditionExpression=Key("UserId").eq(user_id),
            ScanIndexForward=ascending,
            Limit=limit,
            ProjectionExpression=projection_expression,
            ExpressionAttributeNames=expression_attribute_names
        )
        items = response.get("Items", [])

        # MANUAL SORT: Re-sort by LastUpdated (fallback to Timestamp)
        def get_sort_key(x):
            return x.get("LastUpdated", x.get("Timestamp", ""))

        # If we asked for descending (newest first), reverse=True
        should_reverse = not ascending

        items.sort(key=get_sort_key, reverse=should_reverse)

        return items
    except Exception as e:
        print(f"Error fetching conversations for {user_id}: {e}")
        return []


def get_latest_conversation_for_user(user_id: str) -> Optional[Dict[str, Any]]:
    """
    Fetches the most recent conversation for a user.
    Used to inherit the global ExamContext when starting a new session.
    """
    # Fetch a small batch of recent conversations and return the top one (most recently active)
    recent_conversations = get_conversations_for_user(user_id, limit=5, ascending=False)
    if recent_conversations:
        return recent_conversations[0]
    return None


# --- MANAGEMENT FUNCTIONS ---

def update_conversation_title(
    user_id: str,
    conversation_id: str,
    new_title: str,
    title_generated: bool = True
):
    """
    Updates the conversation Title and TitleGenerated flag.
    Defaults to title_generated=True so both AI title updates and manual user renames
    lock the title from being overwritten later. Pass title_generated=False when setting
    an interim title from the first real user message.
    """
    timestamp = _find_conversation_timestamp(user_id, conversation_id)
    if not timestamp:
        raise ValueError("Conversation not found")

    table.update_item(
        Key={"UserId": user_id, "Timestamp": timestamp},
        UpdateExpression="set Title = :t, TitleGenerated = :tg",
        ExpressionAttributeValues={
            ":t": new_title,
            ":tg": title_generated
        }
    )
    return True


def delete_conversation(user_id: str, conversation_id: str):
    timestamp = _find_conversation_timestamp(user_id, conversation_id)
    if not timestamp:
        return True  # Treat as already deleted

    table.delete_item(
        Key={"UserId": user_id, "Timestamp": timestamp}
    )
    return True


def update_conversation_pin(user_id: str, conversation_id: str, is_pinned: bool):
    timestamp = _find_conversation_timestamp(user_id, conversation_id)
    if not timestamp:
        raise ValueError("Conversation not found")

    table.update_item(
        Key={"UserId": user_id, "Timestamp": timestamp},
        UpdateExpression="set IsPinned = :p",
        ExpressionAttributeValues={":p": is_pinned}
    )
    return True


def get_conversation_metadata(user_id: str, conversation_id: str) -> Optional[Dict[str, Any]]:
    """
    Fetches basic metadata (Title, TitleGenerated, ArenaId, AiMode, Channel,
    ExamContext, CurrentActivity, LastUpdated) for a conversation.
    """
    timestamp = _find_conversation_timestamp(user_id, conversation_id)
    if not timestamp:
        return None

    try:
        response = table.get_item(
            Key={"UserId": user_id, "Timestamp": timestamp},
            ProjectionExpression=(
                "ConversationId, Title, TitleGenerated, ArenaId, AiMode, "
                "Channel, ExamContext, CurrentActivity, LastUpdated"
            )
        )
        return response.get("Item")
    except Exception as e:
        print(f"Error fetching metadata for {conversation_id}: {e}")
        return None


def update_conversation_arena(user_id: str, conversation_id: str, arena_id: Optional[str]):
    """
    Updates the ArenaId for a conversation (Moves it to a folder or removes it).
    """
    timestamp = _find_conversation_timestamp(user_id, conversation_id)
    if not timestamp:
        raise ValueError("Conversation not found")

    table.update_item(
        Key={"UserId": user_id, "Timestamp": timestamp},
        UpdateExpression="set ArenaId = :a",
        ExpressionAttributeValues={":a": arena_id}
    )
    return True


def update_conversation_mode(user_id: str, conversation_id: str, new_mode: str):
    """
    Updates the AiMode for an existing conversation.
    """
    timestamp = _find_conversation_timestamp(user_id, conversation_id)
    if not timestamp:
        print(f"Cannot update AiMode: Conversation {conversation_id} not found.")
        return False

    try:
        table.update_item(
            Key={"UserId": user_id, "Timestamp": timestamp},
            UpdateExpression="set AiMode = :m",
            ExpressionAttributeValues={":m": new_mode}
        )
        print(f"Successfully updated conversation {conversation_id} to mode: {new_mode}")
        return True
    except Exception as e:
        print(f"Error updating AiMode for {conversation_id}: {e}")
        return False


def update_conversation_exam_context(user_id: str, conversation_id: str, new_exam_context: str):
    """
    Updates the ExamContext (intent lock) for an existing conversation.
    """
    timestamp = _find_conversation_timestamp(user_id, conversation_id)
    if not timestamp:
        print(f"Cannot update ExamContext: Conversation {conversation_id} not found.")
        return False

    try:
        table.update_item(
            Key={"UserId": user_id, "Timestamp": timestamp},
            UpdateExpression="set ExamContext = :e",
            ExpressionAttributeValues={":e": new_exam_context}
        )
        print(f"Successfully locked conversation {conversation_id} to ExamContext: {new_exam_context}")
        return True
    except Exception as e:
        print(f"Error updating ExamContext for {conversation_id}: {e}")
        return False


def update_conversation_activity(user_id: str, conversation_id: str, current_activity: str):
    """
    NEW: Updates the CurrentActivity (sticky UI state) for an existing conversation.
    """
    timestamp = _find_conversation_timestamp(user_id, conversation_id)
    if not timestamp:
        print(f"Cannot update CurrentActivity: Conversation {conversation_id} not found.")
        return False

    try:
        table.update_item(
            Key={"UserId": user_id, "Timestamp": timestamp},
            UpdateExpression="set CurrentActivity = :a",
            ExpressionAttributeValues={":a": current_activity}
        )
        print(f"Successfully updated conversation {conversation_id} to Activity: {current_activity}")
        return True
    except Exception as e:
        print(f"Error updating CurrentActivity for {conversation_id}: {e}")
        return False