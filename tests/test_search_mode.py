# tests/test_search_mode.py

import logging
import os
import sys
import time
from dotenv import load_dotenv

sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
load_dotenv(override=True)

from src.assistant.assistant_client import send_message_to_assistant
from src.config.model_config import get_model_config

logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
logger = logging.getLogger(__name__)

SEARCH_TRIGGER_KEYWORDS = (
    "icfes",
    "unal",
    "nacional",
    "andes",
    "beca",
    "fecha",
    "fechas",
    "calendario",
    "precio",
    "costo",
    "inscripcion",
    "inscripción",
    "noticias",
)


def should_enable_web_search(query: str) -> bool:
    """Simulates router-driven web search triggering for CLI testing."""
    normalized = query.lower()
    return any(keyword in normalized for keyword in SEARCH_TRIGGER_KEYWORDS)


def run_interactive_cli(mode: str = "omega") -> None:
    cfg = get_model_config(mode)

    print("\n" + "=" * 50)
    print("INTERACTIVE WEB SEARCH CLI")
    print(f"Active Mode:  {mode}")
    print(f"Active Model: {cfg.model}")
    print("=" * 50 + "\n")

    while True:
        print("-" * 50)
        query = input("Enter query (or 'exit'): ").strip()

        if query.lower() in {"exit", "quit", "e"}:
            print("Exiting...")
            break

        if not query:
            continue

        requires_web_search = should_enable_web_search(query)
        mode_label = "OPEN WEB SEARCH" if requires_web_search else "STANDARD CHAT (NO WEB SEARCH)"
        print(f"\n[ROUTING] {mode_label}")
        print(f"[INFO] Calling {cfg.model}...")

        start_time = time.time()

        try:
            conversation_input = [
                {"role": "user", "content": [{"type": "input_text", "text": query}]}
            ]

            response_text, assets, sources, usage_data, container_id = send_message_to_assistant(
                conversation_input=conversation_input,
                user_id="interactive-user",
                page="test-cli",
                mode=mode,
                requires_web_search=requires_web_search,
            )

            latency = time.time() - start_time

            print(f"\n[RESPONSE] ({latency:.2f}s)\n")
            print(response_text)
            print("-" * 50)

            if sources:
                print(f"[SOURCES] Found {len(sources)}:")
                for idx, src in enumerate(sources, 1):
                    title = src.get("title", "Untitled")
                    url = src.get("url", "")
                    print(f"  {idx}. [{title}]({url})")
            else:
                print("[SOURCES] None cited.")

            if assets:
                print(f"[ASSETS] Generated {len(assets)} file(s).")

            if usage_data:
                print(f"[USAGE] {usage_data}")

            if container_id:
                print(f"[CONTAINER] {container_id}")

        except Exception as exc:
            logger.error("Request failed: %s", exc)


if __name__ == "__main__":
    if not os.getenv("OPENAI_API_KEY"):
        logger.error("OPENAI_API_KEY not found in .env")
        sys.exit(1)

    run_interactive_cli()