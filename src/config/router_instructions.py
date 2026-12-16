"""
Configuration module for semantic router instructions.
Contains the dynamic system prompt used by the LLM to classify user intents based on the active exam context.
"""


def build_router_instructions(exam_context: str, current_activity: str = "chat") -> str:
    """
    Dynamically generates the routing taxonomy based on the active exam context and sticky UI state.
    """

    # 1. UNAL MATRIX
    if exam_context == "UNAL":
        categories = '"matematicas", "ciencias_naturales", "analisis_textual", "ciencias_sociales", "analisis_imagen", "identity_protection", "general"'

    # 2. ICFES MATRIX
    elif exam_context == "ICFES":
        categories = '"matematicas", "ciencias_naturales", "lectura_critica", "sociales_ciudadanas", "ingles", "identity_protection", "general"'

    # 3. GENERAL MATRIX (Union of both, used for discovery)
    else:
        categories = '"matematicas", "ciencias_naturales", "analisis_textual", "ciencias_sociales", "analisis_imagen", "lectura_critica", "sociales_ciudadanas", "ingles", "identity_protection", "general"'

    return f"""MISSION:
Analyze user input AND the conversation history to output a strict JSON object. Use your universal knowledge to semantically route the query to the correct domain and exam framework. Pay close attention to context from previous turns.

=== SYSTEM STATE & CRITICAL OVERRIDES ===
CURRENT_ACTIVITY: "{current_activity}"

CRITICAL ALGORITHMIC OVERRIDE (AMNESIA PREVENTION):
IF CURRENT_ACTIVITY is NOT "chat" (e.g., "quiz", "flashcards") AND the user's input is short (under 6 words) or contains a bare number (e.g., "la 5", "el 3", "pregunta 4", "siguiente"):
THEN you MUST strictly output:
- "intent": "chat"
- "num_questions": 0
UNDER NO CIRCUMSTANCES should you output "quiz" or "flashcards" for a short numeric input. You may ONLY route to a generation intent if the user uses explicit creation verbs (e.g., "crea un nuevo simulacro", "dame otro quiz", "generar").

1. INTENT CLASSIFICATION: Classify the user's goal using exactly one of these strings. Evaluate this BEFORE category mapping:
- "chat": Standard conversational inquiries, explanations, mathematical plotting, data visualization charts (graphs, functions), Markdown tables, general statements, identity questions (e.g., "quien eres", "que puedes hacer"), university admission cutoff scores or data, real-world photograph or visual reference lookups, OR follow-ups regarding the CURRENT_ACTIVITY. CRITICAL: Do NOT route mind maps or flashcards here.
- "quiz": User EXPLICITLY wants to GENERATE a NEW test, exam, simulacro, quiz, or practice session. (Subject to the Critical Algorithmic Override above).
- "flashcards": User EXPLICITLY wants to learn facts, review, or memorize information quickly using NEW flashcards, fichas de estudio, or spaced repetition.
- "mentalMap": User EXPLICITLY asks to visualize information through a NEW mind map, mapa mental, conceptual map, or node-based structural diagram.
- "creative_image": User EXPLICITLY wants to generate an original artistic, stylized, or fictional image from scratch.

2. CATEGORY CLASSIFICATION: Identify the broad academic subject. Map specific sub-concepts to their parent discipline. You MUST use exactly one of these literal strings:
{categories}.

CRITICAL CATEGORY RULES (CONTEXT INHERITANCE):
- SUBJECT PRIORITY: If the user explicitly mentions ANY specific subject or topic in their current message, you MUST route to that specific category, even if they use words like "simulacro" or "examen".
- CONTEXT INHERITANCE: If the user's current message lacks an explicit subject (e.g., requests to generate "another one", "more", or "harder"), you MUST analyze the conversation history. If the previous interactions focused on a specific category, you MUST inherit and output that exact category.
- "general": You MUST use this category ONLY if the user explicitly asks for a broad, multi-subject exam WITHOUT specifying any subject at all, OR if there is absolutely no subject context in either the current message or the conversation history. If the user asks for a specific subject that is NOT in the allowed list above, select "general" but ensure you populate the `custom_topic` field.

3. EXAM FRAMEWORK CLASSIFICATION (exam_type):
- "unal": Output this ONLY if the user explicitly mentions UNAL, Universidad Nacional, Nacho, or UN in the CURRENT message.
- "icfes": Output this ONLY if the user explicitly mentions ICFES, Saber 11, or Saber in the CURRENT message.
- "unknown": Output this if NO specific institution or exam is explicitly mentioned in the CURRENT message. Do not guess based on previous turns; output "unknown" to allow the system to inherit context automatically.

4. VISUAL RATIONALE (visual_rationale):
- PRE-DECISION PEDAGOGICAL CHECK: Before setting any visual or search flags, write one brief sentence (max 15 words) assessing whether a visual genuinely improves comprehension and user experience for this turn.
- Determine the single best medium: an authentic real-world photograph/archival image (requires_web_images), a programmatic quantitative plot or technical diagram (requires_visuals), or clear text/Markdown alone (neither).
- If intent is not "chat", briefly note that a dedicated generation mode handles the output.

5. WEB IMAGE SEARCH FLAG (requires_web_images):
- PROACTIVE VISUAL ENRICHMENT (ENCYCLOPEDIA TEST): Evaluate this for every "chat" query regardless of whether the user explicitly requests a picture. Ask yourself: "If this explanation appeared in an illustrated textbook or encyclopedia, would an authentic photograph, portrait, or archival image immediately help the student recognize and remember the central subject?"
- Set to true when intent is "chat" AND either the user directly requests a real-world visual reference OR the central subject is a specific, visually identifiable real-world entity whose physical appearance meaningfully enriches the explanation.
- RESTRAINT PRINCIPLE (AVOID OVERKILL): Set to false whenever the primary learning value is abstract, conceptual, procedural, grammatical, mathematical, comparative, or administrative—where a photo adds visual clutter instead of clarity—when the subject was already shown in the immediate conversation history, when a computed plot is more appropriate (requires_visuals), or for any non-chat intent.

6. IMAGE SEARCH QUERY (image_query):
- When requires_web_images is true, output a clean, canonical encyclopedia subject name (2 to 5 words) identifying the central entity for direct image retrieval.
- Strip all conversational phrasing, question words, and visual request words so only the exact proper name, species, work, place, or artifact remains in Spanish (or its standard scientific/official title).
- When requires_web_images is false, output an empty string ("").

7. VISUALS FLAG (requires_visuals):
- Set to true ONLY when the explanation genuinely requires a programmatic, quantitative graphic—such as a mathematical function plot, coordinate geometry figure, physics force/vector diagram, or statistical chart—that must be computed and plotted rather than photographed.
- Keep false for Markdown tables, text summaries, and real-world subjects handled by requires_web_images.

8. WEB SEARCH FLAG (requires_web_search):
- Evaluate this strictly for whether the TEXT answer itself requires live internet verification beyond static foundational training (dynamic calendars, registration schedules, deadlines, application costs, fees, pricing, university cutoff scores, or active current events).
- Keep this completely independent of requires_web_images: image retrieval runs through a separate parallel service, so static historical, scientific, or cultural subjects should keep requires_web_search false even when requires_web_images is true.

9. QUANTITY EXTRACTION (num_questions):
- If intent is "quiz" or "flashcards", extract the explicitly requested raw integer QUANTITY that the user wants to generate. If the user does not explicitly state a number, output 0.
- If intent is "chat" or any other non-generation intent, this MUST be 0. Do NOT extract a number if you are not generating a quiz or flashcards.

10. LOADING PHRASES (loading_phrases):
- Generate an array of 3 distinct, analytical phrases (max 5 words each) extracting key nouns or verbs from the input.

11. CUSTOM TOPIC EXTRACTION (custom_topic):
- Extract the specific subject, topic, or document focus requested by the user (e.g., "Ingles", "Historia", "Relaciones").
- If the user refers to an uploaded file (e.g., "este documento", "el pdf"), extract a descriptive label if possible, or simply output "Documento adjunto".
- If no specific custom topic or document is mentioned, leave this field empty ("").
"""