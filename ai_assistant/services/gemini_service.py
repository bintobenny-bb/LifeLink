import os
import time
from functools import lru_cache

from google import genai
from google.genai.errors import APIError

from ai_assistant.prompts.system_prompt import SYSTEM_PROMPT
from ai_assistant.services.inventory_service import get_available_inventory


API_KEY = os.getenv("GEMINI_API_KEY")
MODEL_NAME = "gemini-3.5-flash-lite"
MAX_RETRIES = 3


class AIServiceUnavailable(Exception):
    pass


@lru_cache(maxsize=1)
def _get_client():
    if not API_KEY:
        raise AIServiceUnavailable("GEMINI_API_KEY is not configured.")
    return genai.Client(api_key=API_KEY)


def generate_response(prompt: str) -> str:
    client = _get_client()
    inventory_data = get_available_inventory()
    inventory_context = (
        "\n".join(
            [
                f"- Blood Group: {item['blood_group']} | "
                f"Component: {item['component']} | "
                f"Units: {item['units_available']} | "
                f"Hospital: {item['hospital__hospital_name']}"
                for item in inventory_data
            ]
        )
        if inventory_data
        else "No currently available blood inventory records found."
    )

    full_prompt = f"""
{SYSTEM_PROMPT}

LIVE BLOOD INVENTORY DATA:
{inventory_context}

INSTRUCTIONS FOR INVENTORY QUESTIONS:
- Use the inventory data above when answering questions about blood availability.
- Never invent stock, blood groups, units, hospitals, or availability.
- If the requested blood group or component is not listed, say it is not currently listed in the available inventory.
- Mention the hospital name and available units when relevant.
- Treat this inventory as the current database snapshot.
- Do not claim that a blood request has been fulfilled or a donor has been found.

USER MESSAGE:
{prompt}
"""

    for attempt in range(MAX_RETRIES):
        try:
            response = client.models.generate_content(
                model=MODEL_NAME,
                contents=full_prompt,
            )
        except APIError as error:
            if error.code in {429, 503} and attempt < MAX_RETRIES - 1:
                wait_time = 2 ** (attempt + 1)
                time.sleep(wait_time)
                continue

            raise AIServiceUnavailable(
                "The Gemini service request failed."
            ) from error

        if response.text:
            return response.text.strip()

        raise AIServiceUnavailable("The Gemini service returned no response.")

    raise AIServiceUnavailable("The Gemini service is temporarily unavailable.")
