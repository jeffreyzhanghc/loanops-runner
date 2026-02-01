"""
Borrower Outreach Runner Service

FastAPI app for managing borrower outreach sequences with email + voice channels.
Uses GCP Cloud Tasks for scheduling.

Run with: uvicorn main:app --port 8001
"""
import logging
import os
from datetime import datetime
from typing import Literal

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
)
logger = logging.getLogger(__name__)

from pathlib import Path
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

# Load .env from runner directory
load_dotenv(Path(__file__).parent / ".env")
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from models import (
    OutreachRequest,
    ExecuteTaskPayload,
    BorrowerResponsePayload,
)
from cadence import (
    create_sequence,
    get_sequence,
    get_sequence_by_case,
    cancel_sequence,
    cancel_sequence_by_case,
    mark_task_completed,
    get_all_sequences,
)
from channels.email import (
    send_document_request_email,
    send_followup_email,
    send_payoff_request,
    send_title_order,
    send_insurance_request,
)
from channels.voice import initiate_call, VoiceNotConfiguredError
from webhooks import (
    handle_borrower_response,
    process_email_reply,
    process_call_completion,
    handle_voice_call_result,
    forward_email_result_to_ui,
)

app = FastAPI(
    title="LoanOps Outreach Runner",
    description="Borrower outreach automation with email + voice channels",
    version="1.0.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
    """Log validation errors with the request body for debugging."""
    body = await request.body()
    logger.error(f"[Validation Error] Path: {request.url.path}")
    logger.error(f"[Validation Error] Body: {body.decode()}")
    logger.error(f"[Validation Error] Errors: {exc.errors()}")
    return JSONResponse(
        status_code=422,
        content={"detail": exc.errors(), "body": body.decode()},
    )


# ---------- Health Check ----------

@app.get("/health")
def health_check():
    return {"status": "ok", "service": "outreach-runner"}


# ---------- Outreach Management ----------

@app.post("/outreach/start")
def start_outreach(request: OutreachRequest):
    """
    Start a new outreach sequence for a case.

    This will:
    1. Create an OutreachSequence with all planned tasks
    2. Schedule GCP Cloud Tasks for each outreach attempt
    3. Return the sequence ID and scheduled tasks

    The sequence will automatically execute at scheduled times.
    """
    logger.info(f"[Start] Received outreach request for case: {request.case_name}")
    logger.info(f"[Start] Borrower: {request.borrower_name}, Email: {request.borrower_email}, Phone: {request.borrower_phone}")
    logger.info(f"[Start] Missing docs: {request.missing_documents}")
    logger.info(f"[Start] Missing fields: {request.missing_fields}")
    logger.info(f"[Start] Cadence: {request.cadence}")

    # Validate contact info based on cadence channels
    has_email_step = any(s.action == "email" for s in request.cadence.steps)
    has_call_step = any(s.action == "call" for s in request.cadence.steps)

    if has_email_step and not request.borrower_email:
        logger.error(f"[Start] Cadence includes email but no borrower_email provided")
        raise HTTPException(
            status_code=400,
            detail="Cadence includes email step but borrower_email is empty",
        )

    if has_call_step and not request.borrower_phone:
        logger.error(f"[Start] Cadence includes call but no borrower_phone provided")
        raise HTTPException(
            status_code=400,
            detail="Cadence includes call step but borrower_phone is empty",
        )

    # Check if there's already an active sequence for this case
    existing = get_sequence_by_case(request.case_name)
    if existing:
        raise HTTPException(
            status_code=409,
            detail=f"Active sequence already exists for case {request.case_name}. Cancel it first.",
        )

    try:
        sequence = create_sequence(request)
        logger.info(f"[Start] Created sequence {sequence.id} with {len(sequence.tasks)} tasks")
        for t in sequence.tasks:
            logger.info(f"[Start] Task {t.id}: {t.channel} at {t.scheduled_time.isoformat()}, GCP task: {t.gcp_task_name}")
        return {
            "status": "created",
            "sequence_id": sequence.id,
            "case_name": sequence.case_name,
            "tasks": [
                {
                    "id": t.id,
                    "attempt": t.attempt_number,
                    "channel": t.channel,
                    "scheduled_time": t.scheduled_time.isoformat(),
                    "status": t.status,
                }
                for t in sequence.tasks
            ],
        }
    except Exception as e:
        logger.error(f"[Start] Error creating sequence: {str(e)}")
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/outreach/{case_name}/cancel")
def cancel_outreach(case_name: str):
    """
    Cancel all pending outreach tasks for a case.

    Use this when:
    - Borrower has responded
    - Case is being closed
    - Manual intervention needed
    """
    cancelled = cancel_sequence_by_case(case_name)
    if not cancelled:
        raise HTTPException(
            status_code=404,
            detail=f"No active sequence found for case {case_name}",
        )

    return {
        "status": "cancelled",
        "case_name": case_name,
    }


@app.get("/outreach/{case_name}/status")
def get_outreach_status(case_name: str):
    """
    Get the current outreach status for a case.
    """
    sequence = get_sequence_by_case(case_name)
    if not sequence:
        return {
            "status": "no_sequence",
            "case_name": case_name,
            "message": "No active outreach sequence for this case",
        }

    return {
        "status": sequence.status,
        "sequence_id": sequence.id,
        "case_name": case_name,
        "created_at": sequence.created_at.isoformat(),
        "tasks": [
            {
                "id": t.id,
                "attempt": t.attempt_number,
                "channel": t.channel,
                "scheduled_time": t.scheduled_time.isoformat(),
                "status": t.status,
            }
            for t in sequence.tasks
        ],
    }


@app.get("/outreach/sequences")
def list_sequences():
    """List all outreach sequences."""
    sequences = get_all_sequences()
    return {
        "count": len(sequences),
        "sequences": [
            {
                "id": s.id,
                "case_name": s.case_name,
                "status": s.status,
                "created_at": s.created_at.isoformat(),
                "tasks_count": len(s.tasks),
                "pending_tasks": len([t for t in s.tasks if t.status == "pending"]),
            }
            for s in sequences
        ],
    }


# ---------- Task Execution (called by GCP Cloud Tasks) ----------

@app.post("/outreach/execute")
async def execute_task(payload: ExecuteTaskPayload):
    """
    Execute an outreach task.

    This endpoint is called by GCP Cloud Tasks at the scheduled time.
    It sends the actual email or initiates the voice call.
    """
    logger.info(f"[Execute] Received task execution request")
    logger.info(f"[Execute] Sequence ID: {payload.sequence_id}, Task ID: {payload.task_id}")
    logger.info(f"[Execute] Case: {payload.case_name}, Channel: {payload.channel}, Attempt: {payload.attempt_number}")
    logger.info(f"[Execute] Borrower: {payload.borrower_name}, Email: {payload.borrower_email}, Phone: {payload.borrower_phone}")
    logger.info(f"[Execute] Missing docs: {payload.missing_documents}")
    logger.info(f"[Execute] Missing fields: {payload.missing_fields}")

    sequence = get_sequence(payload.sequence_id)
    if not sequence:
        logger.error(f"[Execute] Sequence {payload.sequence_id} not found")
        return {"status": "error", "message": "Sequence not found"}

    logger.info(f"[Execute] Sequence status: {sequence.status}")
    if sequence.status != "active":
        logger.warning(f"[Execute] Skipping - sequence is {sequence.status}")
        return {"status": "skipped", "message": f"Sequence is {sequence.status}"}

    # Find the task
    task = next((t for t in sequence.tasks if t.id == payload.task_id), None)
    if not task:
        logger.error(f"[Execute] Task {payload.task_id} not found in sequence")
        return {"status": "error", "message": "Task not found"}

    logger.info(f"[Execute] Task status: {task.status}")
    if task.status != "pending":
        logger.warning(f"[Execute] Skipping - task already {task.status}")
        return {"status": "skipped", "message": f"Task already {task.status}"}

    try:
        if payload.channel == "email":
            # Send email
            logger.info(f"[Execute] Sending email to {payload.borrower_email}")
            if payload.attempt_number == 1:
                logger.info(f"[Execute] Sending initial document request email")
                result = send_document_request_email(
                    to=payload.borrower_email,
                    borrower_name=payload.borrower_name,
                    missing_docs=payload.missing_documents,
                    missing_fields=payload.missing_fields,
                    case_reference=payload.case_name,
                    company_name=payload.company_name,
                )
            else:
                logger.info(f"[Execute] Sending followup email (attempt {payload.attempt_number})")
                result = send_followup_email(
                    to=payload.borrower_email,
                    borrower_name=payload.borrower_name,
                    attempt_number=payload.attempt_number,
                    missing_docs=payload.missing_documents,
                    missing_fields=payload.missing_fields,
                    case_reference=payload.case_name,
                    company_name=payload.company_name,
                )

            logger.info(f"[Execute] Email result: {result}")
            email_id = result.get("id")
            email_subject = result.get("subject")
            email_content = result.get("content")
            mark_task_completed(payload.sequence_id, payload.task_id, "sent")
            logger.info(f"[Execute] Task marked as sent, email_id: {email_id}")

            # Forward result to UI
            logger.info(f"[Execute] Forwarding email result to UI")
            forward_result = await forward_email_result_to_ui(
                case_name=payload.case_name,
                email_id=email_id,
                status="sent",
                subject=email_subject,
                content=email_content,
            )
            logger.info(f"[Execute] UI forward result: {forward_result}")

            return {
                "status": "sent",
                "channel": "email",
                "email_id": email_id,
            }

        elif payload.channel == "call":
            # Initiate voice call
            logger.info(f"[Execute] Initiating call to {payload.borrower_phone}")
            try:
                result = await initiate_call(
                    phone=payload.borrower_phone,
                    borrower_name=payload.borrower_name,
                    missing_docs=payload.missing_documents,
                    missing_fields=payload.missing_fields,
                    case_reference=payload.case_name,
                    company_name=payload.company_name,
                )
                logger.info(f"[Execute] Call result: {result}")
                call_id = result.get("call_id")
                call_status = result.get("status")

                if call_status == "failed":
                    logger.error(f"[Execute] Call failed: {result.get('error')}")
                    mark_task_completed(payload.sequence_id, payload.task_id, "failed")
                    return {
                        "status": "failed",
                        "channel": "call",
                        "error": result.get("error"),
                    }

                mark_task_completed(payload.sequence_id, payload.task_id, "sent")
                logger.info(f"[Execute] Task marked as sent, call_id: {call_id}")
                return {
                    "status": "initiated",
                    "channel": "call",
                    "call_id": call_id,
                }
            except VoiceNotConfiguredError as e:
                logger.error(f"[Execute] Voice not configured: {str(e)}")
                mark_task_completed(payload.sequence_id, payload.task_id, "failed")
                return {
                    "status": "failed",
                    "channel": "call",
                    "error": str(e),
                }

    except Exception as e:
        logger.error(f"[Execute] Exception during execution: {str(e)}")
        mark_task_completed(payload.sequence_id, payload.task_id, "failed")
        return {
            "status": "failed",
            "channel": payload.channel,
            "error": str(e),
        }


# ---------- Webhooks ----------

@app.post("/webhook/borrower-response")
def borrower_response_webhook(payload: BorrowerResponsePayload):
    """
    Generic webhook for borrower responses.

    When a borrower responds (email, upload, call), this cancels
    pending outreach tasks for that case.
    """
    result = handle_borrower_response(payload)
    return result


class EmailReplyPayload(BaseModel):
    case_name: str
    sender: str
    subject: str
    body: str


@app.post("/webhook/email-reply")
def email_reply_webhook(payload: EmailReplyPayload):
    """
    Webhook for inbound email replies.

    Connect this to your email provider's inbound webhook.
    """
    result = process_email_reply(
        case_name=payload.case_name,
        sender=payload.sender,
        subject=payload.subject,
        body=payload.body,
    )
    return result


class CallCompletionPayload(BaseModel):
    case_name: str
    call_id: str
    outcome: Literal["answered", "voicemail", "no_answer", "failed"]
    transcript: str | None = None


@app.post("/webhook/call-completion")
def call_completion_webhook(payload: CallCompletionPayload):
    """
    Webhook for call completions.
    """
    result = process_call_completion(
        case_name=payload.case_name,
        call_id=payload.call_id,
        outcome=payload.outcome,
        transcript=payload.transcript,
    )
    return result


@app.post("/webhook/voice")
async def voice_webhook(payload: dict):
    """
    Webhook for Flair voice call completion.

    Accepts raw Flair payload and extracts case_name from:
    lead_data.custom_data.case_reference
    """
    logger.info(f"[Voice Webhook] Received payload: {payload}")

    # Extract case_name from lead_data."custom data".case_reference
    # Note: Flair uses "custom data" with a space, not "custom_data"
    lead_data = payload.get("lead_data", {})
    custom_data = lead_data.get("custom data", {})
    case_name = custom_data.get("case_reference")

    logger.info(f"[Voice Webhook] Extracted case_name: {case_name}")

    if not case_name:
        logger.warning("[Voice Webhook] No case_reference found in lead_data.custom_data")
        return {
            "status": "received",
            "message": "No case_reference found in lead_data.custom_data",
        }

    result = await handle_voice_call_result(payload, case_name)
    return result


# ---------- Vendor Emails (One-off Sends) ----------

class PayoffRequestPayload(BaseModel):
    case_name: str | None = None  # Optional, uses loan_number if not provided
    to: str = "johnxen520@gmail.com"  # Default borrower email
    borrower_name: str
    loan_number: str = ""
    ssn_last4: str
    good_through_date: str = ""
    fax_number: str | None = None
    from_name: str = "Kim Thach"
    company_name: str = "West Capital Lending"


class TitleOrderPayload(BaseModel):
    to: str
    loan_number: str
    borrowers: str
    property_address: str
    closing_date: str
    loan_amount: str
    mortgagee_clause: str
    documents_requested: list[str] = ["Commitment", "CPL", "wire instruction"]
    from_name: str = "Kim Thach"
    company_name: str = "West Capital Lending Inc"
    company_address: str = "17911 Von Karman Ave, Suite 400\nIrvine, CA 92614"


class InsuranceRequestPayload(BaseModel):
    to: str
    borrower_name: str
    property_address: str
    effective_date: str
    policy_number: str
    loan_number: str
    mortgagee_clause: str
    from_name: str = "Kim Thach"
    company_name: str = "West Capital Lending"


@app.post("/vendor/payoff-request")
async def vendor_payoff_request(payload: PayoffRequestPayload):
    """
    Send a payoff request email to a lender/servicer.
    One-off send, no cadence or retry.
    """
    # Use defaults if fields are empty
    to_email = payload.to if payload.to else "johnxen520@gmail.com"
    case_name = payload.case_name or payload.loan_number or "vendor-email"

    try:
        result = send_payoff_request(
            to=to_email,
            borrower_name=payload.borrower_name,
            loan_number=payload.loan_number,
            ssn_last4=payload.ssn_last4,
            good_through_date=payload.good_through_date,
            fax_number=payload.fax_number,
            from_name=payload.from_name,
            company_name=payload.company_name,
        )

        # Forward to UI webhook
        await forward_email_result_to_ui(
            case_name=case_name,
            email_id=result.get("id"),
            status="sent",
            subject=result.get("subject"),
            content=result.get("content"),
            channel="vendor_email",
        )

        return {
            "status": "sent",
            "email_id": result.get("id"),
            "to": to_email,
            "type": "payoff_request",
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/vendor/title-order")
def vendor_title_order(payload: TitleOrderPayload):
    """
    Send a title services order email to a title company.
    One-off send, no cadence or retry.
    """
    try:
        result = send_title_order(
            to=payload.to,
            loan_number=payload.loan_number,
            borrowers=payload.borrowers,
            property_address=payload.property_address,
            closing_date=payload.closing_date,
            loan_amount=payload.loan_amount,
            mortgagee_clause=payload.mortgagee_clause,
            documents_requested=payload.documents_requested,
            from_name=payload.from_name,
            company_name=payload.company_name,
            company_address=payload.company_address,
        )
        return {
            "status": "sent",
            "email_id": result.get("id"),
            "to": payload.to,
            "type": "title_order",
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/vendor/insurance-request")
def vendor_insurance_request(payload: InsuranceRequestPayload):
    """
    Send a mortgagee clause update / insurance request email.
    One-off send, no cadence or retry.
    """
    try:
        result = send_insurance_request(
            to=payload.to,
            borrower_name=payload.borrower_name,
            property_address=payload.property_address,
            effective_date=payload.effective_date,
            policy_number=payload.policy_number,
            loan_number=payload.loan_number,
            mortgagee_clause=payload.mortgagee_clause,
            from_name=payload.from_name,
            company_name=payload.company_name,
        )
        return {
            "status": "sent",
            "email_id": result.get("id"),
            "to": payload.to,
            "type": "insurance_request",
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


# ---------- Dev/Debug Endpoints ----------

@app.post("/outreach/execute-now/{case_name}")
async def execute_now(case_name: str):
    """
    [DEV] Immediately execute the next pending task for a case.

    Useful for testing without waiting for Cloud Tasks.
    """
    sequence = get_sequence_by_case(case_name)
    if not sequence:
        raise HTTPException(status_code=404, detail="No active sequence")

    pending = [t for t in sequence.tasks if t.status == "pending"]
    if not pending:
        return {"status": "no_pending_tasks"}

    task = pending[0]
    payload = ExecuteTaskPayload(
        sequence_id=sequence.id,
        task_id=task.id,
        case_name=sequence.case_name,
        attempt_number=task.attempt_number,
        channel=task.channel,
        borrower_name=sequence.request.borrower_name,
        borrower_email=sequence.request.borrower_email,
        borrower_phone=sequence.request.borrower_phone,
        missing_documents=sequence.request.missing_documents,
        missing_fields=sequence.request.missing_fields,
        company_name=sequence.request.company_name,
    )

    return await execute_task(payload)


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8001)
