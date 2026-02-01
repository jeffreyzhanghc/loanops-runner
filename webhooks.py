import json
import logging
import os
from typing import Literal

import httpx

from models import (
    BorrowerResponsePayload,
    VoiceCallResult,
    utc_now,
)
from cadence import cancel_sequence_by_case, get_sequence_by_case

logger = logging.getLogger(__name__)


# --- UI Forwarding ---

async def forward_email_result_to_ui(
    case_name: str,
    email_id: str,
    status: str,
    subject: str | None = None,
    content: str | None = None,
    channel: str = "email",
) -> dict:
    """Forward email send result to UI endpoint."""
    ui_base_url = os.environ.get("UI_BASE_URL")
    if not ui_base_url:
        logger.warning("[Webhook] UI_BASE_URL not set, skipping forward")
        return {"status": "skipped", "reason": "UI_BASE_URL not set"}

    url = f"{ui_base_url}/webhook/email/inbound"
    payload = {
        "case_name": case_name,
        "email_id": email_id,
        "status": status,
        "subject": subject,
        "content": content,
        "channel": channel,
        "timestamp": utc_now().isoformat(),
    }

    logger.info(f"[Webhook] Forwarding email result to UI: {url}")
    logger.info(f"[Webhook] Payload: {payload}")

    try:
        async with httpx.AsyncClient() as client:
            response = await client.post(
                url,
                json=payload,
                timeout=10.0,
            )
            logger.info(f"[Webhook] UI response: {response.status_code} - {response.text}")
            return {"status": "forwarded", "ui_response": response.status_code}
    except httpx.TimeoutException:
        logger.error(f"[Webhook] Timeout forwarding to UI: {url}")
        return {"status": "forward_failed", "error": "Timeout"}
    except httpx.ConnectError as e:
        logger.error(f"[Webhook] Connection error to UI: {type(e).__name__}: {str(e)}")
        return {"status": "forward_failed", "error": f"Connection error: {str(e)}"}
    except Exception as e:
        logger.error(f"[Webhook] Failed to forward to UI: {type(e).__name__}: {str(e)}")
        return {"status": "forward_failed", "error": str(e)}


async def forward_call_result_to_ui(case_name: str, result: VoiceCallResult) -> dict:
    """Forward call transcript/result to UI endpoint."""
    ui_base_url = os.environ.get("UI_BASE_URL", "http://localhost:8000")
    url = f"{ui_base_url}/webhook/call/inbound"

    payload = {
        "case_name": case_name,
        "call_id": result.call_id,
        "transcript": result.transcript,
        "summary": result.summary,
        "status": result.status,
        "duration": result.duration,
        "sentiment": result.sentiment,
        "score": result.score,
        "timestamp": result.timestamp.isoformat(),
    }

    logger.info(f"[Webhook] Forwarding call result to UI: {url}")
    logger.info(f"[Webhook] Payload:\n{json.dumps(payload, indent=2)}")

    try:
        async with httpx.AsyncClient() as client:
            response = await client.post(
                url,
                json=payload,
                timeout=10.0,
            )
            logger.info(f"[Webhook] UI response: {response.status_code} - {response.text}")
            return {"status": "forwarded", "ui_response": response.status_code}
    except httpx.TimeoutException:
        logger.error(f"[Webhook] Timeout forwarding call result to UI: {url}")
        return {"status": "forward_failed", "error": "Timeout"}
    except httpx.ConnectError as e:
        logger.error(f"[Webhook] Connection error to UI: {type(e).__name__}: {str(e)}")
        return {"status": "forward_failed", "error": f"Connection error: {str(e)}"}
    except Exception as e:
        logger.error(f"[Webhook] Failed to forward call result to UI: {type(e).__name__}: {str(e)}")
        return {"status": "forward_failed", "error": str(e)}


# --- Voice Webhook Processing ---

async def handle_voice_call_result(payload: dict, case_name: str) -> dict:
    """
    Handler for voice webhook:
    1. Parse the payload
    2. Forward transcript to UI
    3. Cancel sequence if borrower answered
    """
    logger.info(f"[Webhook] Received voice call result for case: {case_name}")
    logger.info(f"[Webhook] Raw payload: {payload}")

    try:
        result = VoiceCallResult.from_webhook_payload(payload)
        logger.info(f"[Webhook] Parsed result - Call ID: {result.call_id}, Status: {result.status}")
    except Exception as e:
        logger.error(f"[Webhook] Failed to parse voice payload: {type(e).__name__}: {str(e)}")
        raise

    response = {
        "call_id": result.call_id,
        "case_name": case_name,
        "status": result.status,
        "duration": result.duration,
        "transcript_length": len(result.transcript),
    }

    # Forward transcript to UI
    logger.info(f"[Webhook] Forwarding call result to UI")
    forward_result = await forward_call_result_to_ui(case_name, result)
    response["ui_forward"] = forward_result

    # Cancel sequence if borrower picked up
    if result.status == "picked_up":
        logger.info(f"[Webhook] Borrower answered, cancelling sequence for {case_name}")
        cancelled = cancel_sequence_by_case(case_name)
        response["sequence_cancelled"] = cancelled
        response["message"] = "Borrower answered - sequence cancelled"
    else:
        logger.info(f"[Webhook] Call went to voicemail, sequence continues for {case_name}")
        response["sequence_cancelled"] = False
        response["message"] = "Call went to voicemail - sequence continues"

    logger.info(f"[Webhook] Voice webhook response: {response}")
    return response


# --- Borrower Response Handlers ---

def handle_borrower_response(payload: BorrowerResponsePayload) -> dict:
    """Handle an incoming response from a borrower."""
    case_name = payload.case_name
    response_type = payload.response_type

    sequence = get_sequence_by_case(case_name)

    if not sequence:
        return {
            "status": "no_active_sequence",
            "case_name": case_name,
            "message": f"No active outreach sequence found for case {case_name}",
        }

    cancelled = cancel_sequence_by_case(case_name)

    return {
        "status": "sequence_cancelled" if cancelled else "cancellation_failed",
        "case_name": case_name,
        "sequence_id": sequence.id,
        "response_type": response_type,
        "message": f"Cancelled outreach sequence due to borrower {response_type}",
        "timestamp": utc_now().isoformat(),
    }


def process_email_reply(
    case_name: str,
    sender: str,
    subject: str,
    body: str,
) -> dict:
    """Process an inbound email reply from a borrower."""
    payload = BorrowerResponsePayload(
        case_name=case_name,
        response_type="email",
        content=body,
    )
    return handle_borrower_response(payload)


def process_call_completion(
    case_name: str,
    call_id: str,
    outcome: Literal["answered", "voicemail", "no_answer", "failed"],
    transcript: str | None = None,
) -> dict:
    """Process a completed voice call."""
    if outcome != "answered":
        return {
            "status": "call_not_answered",
            "case_name": case_name,
            "call_id": call_id,
            "outcome": outcome,
            "message": "Call did not result in borrower contact, sequence continues",
        }

    payload = BorrowerResponsePayload(
        case_name=case_name,
        response_type="call",
        content=transcript,
    )
    return handle_borrower_response(payload)
