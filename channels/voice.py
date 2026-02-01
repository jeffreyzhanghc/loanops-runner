import json
import logging
import os

from dotenv import load_dotenv
import httpx

load_dotenv()

logger = logging.getLogger(__name__)


class VoiceNotConfiguredError(Exception):
    """Raised when voice endpoint is not configured."""
    pass


async def initiate_call(
    phone: str,
    borrower_name: str,
    missing_docs: list[str],
    missing_fields: list[str],
    case_reference: str,
    company_name: str = "LoanOps",
) -> dict:
    """
    Initiate a voice call via AI call agent.

    Returns:
        {
            "call_id": str,
            "status": "initiated" | "queued" | "failed",
            ...
        }
    """
    voice_endpoint = os.environ.get("VOICE_ENDPOINT")
    if not voice_endpoint:
        raise VoiceNotConfiguredError("VOICE_ENDPOINT is not set in environment")

    voice_keywords = os.environ.get("VOICE_KEYWORDS", "")

    # Build the missing items list for the AI script
    missing_items = []
    for doc in missing_docs:
        missing_items.append(doc)
    for field in missing_fields:
        missing_items.append(f"{field} (information needed)")

    missing_items_text = ", ".join(missing_items) if missing_items else "some documents"

    # Build the payload
    payload = {
        "keywords": voice_keywords,
        "lead_name": borrower_name,
        "lead_phone_number": phone,
        "lead_type": "Buyer",
        "should_run": True,
        "skip_checks": True,
        "external_lead_id": case_reference,
        "custom_data": {
            "case_reference": case_reference,
            "company_name": company_name,
            "missing_documents": missing_docs,
            "missing_fields": missing_fields,
            "call_purpose": f"Follow up on loan application, need: {missing_items_text}",
        },
        "notes": f"Calling about loan application {case_reference}. Need to collect: {missing_items_text}. Company: {company_name}",
    }

    logger.info(f"[Voice] Initiating call to {phone} for case {case_reference}")
    logger.info(f"[Voice] Endpoint: {voice_endpoint}")
    logger.info(f"[Voice] Payload: {json.dumps(payload, indent=2)}")

    try:
        async with httpx.AsyncClient() as client:
            response = await client.post(
                voice_endpoint,
                json=payload,
                timeout=30.0,
            )

            logger.info(f"[Voice] Response status: {response.status_code}")
            logger.info(f"[Voice] Response body: {response.text}")

            if response.status_code == 200:
                result = response.json()
                return {
                    "call_id": result.get("call_id") or result.get("id") or case_reference,
                    "status": "initiated",
                    "response": result,
                }
            else:
                return {
                    "call_id": None,
                    "status": "failed",
                    "error": f"Voice API returned {response.status_code}: {response.text}",
                }

    except httpx.TimeoutException:
        logger.error(f"[Voice] Timeout calling {voice_endpoint}")
        return {
            "call_id": None,
            "status": "failed",
            "error": "Voice API timeout",
        }
    except Exception as e:
        logger.error(f"[Voice] Error: {str(e)}")
        return {
            "call_id": None,
            "status": "failed",
            "error": str(e),
        }
