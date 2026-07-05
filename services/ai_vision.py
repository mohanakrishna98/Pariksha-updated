import os
import base64
import asyncio
from openai import AsyncOpenAI
import anthropic
from google import genai
from google.genai import types
from config import AI_MODELS, logger

async def analyze_ui_ux_with_ai(base64_image: str, provider_choice: str = "openai") -> str:
    """
    Send a UI screenshot to the chosen AI provider and return UX feedback.
    All calls are async-native to avoid blocking the event loop.
    """
    prompt = (
        "You are an ISTQB-certified QA engineer and senior UX reviewer. "
        "Analyse this UI screenshot. Identify alignment, contrast, usability, "
        "accessibility (WCAG), and UX issues. Return a concise, prioritised list of corrections."
    )

    try:
        # --- OpenAI ---
        if provider_choice == "openai":
            api_key = os.environ.get("OPENAI_API_KEY")
            if not api_key:
                return "ERROR: OPENAI_API_KEY is not set."
            client = AsyncOpenAI(api_key=api_key)
            response = await client.chat.completions.create(
                model=AI_MODELS["openai"],
                messages=[{
                    "role": "user",
                    "content": [
                        {"type": "text", "text": prompt},
                        {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{base64_image}"}}
                    ]
                }],
                max_tokens=600,
            )
            return response.choices[0].message.content

        # --- Claude ---
        elif provider_choice == "claude":
            api_key = os.environ.get("ANTHROPIC_API_KEY")
            if not api_key:
                return "ERROR: ANTHROPIC_API_KEY is not set."
            # Use the sync client in a thread to avoid blocking (anthropic SDK lacks full async)
            client = anthropic.Anthropic(api_key=api_key)
            loop = asyncio.get_event_loop()
            response = await loop.run_in_executor(
                None,
                lambda: client.messages.create(
                    model=AI_MODELS["claude"],
                    max_tokens=600,
                    messages=[{
                        "role": "user",
                        "content": [
                            {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": base64_image}},
                            {"type": "text", "text": prompt}
                        ]
                    }]
                )
            )
            return response.content[0].text

        # --- Gemini ---
        elif provider_choice == "gemini":
            api_key = os.environ.get("GEMINI_API_KEY")
            if not api_key:
                return "ERROR: GEMINI_API_KEY is not set."
            client = genai.Client(api_key=api_key)
            image_bytes = base64.b64decode(base64_image)
            loop = asyncio.get_event_loop()
            response = await loop.run_in_executor(
                None,
                lambda: client.models.generate_content(
                    model=AI_MODELS["gemini"],
                    contents=[prompt, types.Part.from_bytes(data=image_bytes, mime_type="image/png")]
                )
            )
            return response.text

        else:
            return f"ERROR: Unsupported AI provider '{provider_choice}'. Choose openai, claude, or gemini."

    except Exception as e:
        logger.exception("Vision API error with provider '%s'", provider_choice)
        return f"Vision API Error ({provider_choice}): {str(e)}"