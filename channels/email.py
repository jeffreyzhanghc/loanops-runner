import logging
import os

from dotenv import load_dotenv

load_dotenv()

logger = logging.getLogger(__name__)


def get_resend_client(email_type: str = "borrower"):
    """
    Get Resend client with appropriate API key.

    email_type: "borrower" for outreach to borrowers (johnxen520@gmail.com)
                "lender" for vendor emails (jeffreyzhanghc1@gmail.com)
    """
    import resend

    if email_type == "borrower":
        api_key = os.environ.get("RESEND_API_KEY_BORROWER")
        if not api_key:
            raise ValueError("RESEND_API_KEY_BORROWER is not set (check .env)")
    else:
        api_key = os.environ.get("RESEND_API_KEY_LENDER")
        if not api_key:
            raise ValueError("RESEND_API_KEY_LENDER is not set (check .env)")

    resend.api_key = api_key
    logger.info(f"[Email] Using {email_type} API key")
    return resend


def send_document_request_email(
    to: str,
    borrower_name: str,
    missing_docs: list[str],
    missing_fields: list[str],
    case_reference: str,
    company_name: str = "LoanOps",
    from_email: str | None = None,
) -> dict:
    """
    Send a plain text email requesting missing documents/information.
    Returns the Resend response dict with 'id' on success.
    """
    resend = get_resend_client("borrower")

    # Build the missing items list
    items = []
    for doc in missing_docs:
        items.append(f"  - {doc}")
    for field in missing_fields:
        items.append(f"  - {field} (information needed)")

    items_text = "\n".join(items) if items else "  - (No specific items listed)"

    body = f"""Hi {borrower_name},

We're missing the following documents/information to continue processing your loan:

{items_text}

Please reply to this email with the documents attached, or upload them directly.

If you have questions, reply to this email and we'll get back to you shortly.

Reference: {case_reference}

Best,
{company_name} Loan Team
"""

    sender = from_email or os.environ.get("RESEND_FROM_EMAIL", "onboarding@resend.dev")

    logger.info(f"[Email] Sending document request email")
    logger.info(f"[Email] From: {sender}, To: {to}")
    logger.info(f"[Email] Case: {case_reference}, Borrower: {borrower_name}")
    logger.info(f"[Email] Missing docs: {missing_docs}")
    logger.info(f"[Email] Missing fields: {missing_fields}")

    subject = "Action Required: Missing Documents for Your Loan Application"

    try:
        response = resend.Emails.send({
            "from": sender,
            "to": [to],
            "subject": subject,
            "text": body,
        })
        logger.info(f"[Email] Resend response: {response}")
        return {
            "id": response.get("id"),
            "subject": subject,
            "content": body,
        }
    except Exception as e:
        logger.error(f"[Email] Failed to send email: {type(e).__name__}: {str(e)}")
        raise


def send_followup_email(
    to: str,
    borrower_name: str,
    attempt_number: int,
    missing_docs: list[str],
    missing_fields: list[str],
    case_reference: str,
    company_name: str = "LoanOps",
    from_email: str | None = None,
) -> dict:
    """
    Send a follow-up email (2nd, 3rd attempt etc).
    """
    resend = get_resend_client("borrower")

    items = []
    for doc in missing_docs:
        items.append(f"  - {doc}")
    for field in missing_fields:
        items.append(f"  - {field} (information needed)")

    items_text = "\n".join(items) if items else "  - (No specific items listed)"

    body = f"""Hi {borrower_name},

This is a friendly reminder that we're still waiting for the following to process your loan:

{items_text}

We'd love to help you move forward - please reply with any questions or upload the documents at your earliest convenience.

Reference: {case_reference}

Best,
{company_name} Loan Team
"""

    sender = from_email or os.environ.get("RESEND_FROM_EMAIL", "onboarding@resend.dev")

    subject = f"Reminder #{attempt_number}: Missing Documents for Your Loan"

    logger.info(f"[Email] Sending followup email (attempt {attempt_number})")
    logger.info(f"[Email] From: {sender}, To: {to}")
    logger.info(f"[Email] Case: {case_reference}, Borrower: {borrower_name}")

    try:
        response = resend.Emails.send({
            "from": sender,
            "to": [to],
            "subject": subject,
            "text": body,
        })
        logger.info(f"[Email] Resend response: {response}")
        return {
            "id": response.get("id"),
            "subject": subject,
            "content": body,
        }
    except Exception as e:
        logger.error(f"[Email] Failed to send followup email: {type(e).__name__}: {str(e)}")
        raise


# ---------- Vendor Emails (One-off Sends) ----------

def send_payoff_request(
    to: str,
    borrower_name: str,
    loan_number: str,
    ssn_last4: str,
    good_through_date: str,
    fax_number: str | None = None,
    from_email: str | None = None,
    from_name: str = "Kim Thach",
    company_name: str = "West Capital Lending",
) -> dict:
    """Send payoff request to lender/servicer."""
    resend = get_resend_client("borrower")  # Using borrower email API

    fax_line = f"\n\nYou can email or fax to {fax_number}" if fax_number else ""

    body = f"""Hello,

I'm requesting a Payoff for {borrower_name}

Good through: {good_through_date}
Loan #{loan_number}
XXX {ssn_last4}{fax_line}

Thank you,
{from_name}
{company_name}
"""

    sender = from_email or os.environ.get("RESEND_FROM_EMAIL", "onboarding@resend.dev")
    # Use "Name <email>" format only if from_name is provided
    from_address = f"{from_name} <{sender}>" if from_name else sender

    logger.info(f"[Email] Sending payoff request")
    logger.info(f"[Email] From: {from_address}, To: {to}")

    subject = f"{borrower_name} - Payoff Request"

    try:
        response = resend.Emails.send({
            "from": from_address,
            "to": [to],
            "subject": subject,
            "text": body,
        })
        logger.info(f"[Email] Resend response: {response}")
        return {
            "id": response.get("id"),
            "subject": subject,
            "content": body,
        }
    except Exception as e:
        logger.error(f"[Email] Failed to send payoff request: {type(e).__name__}: {str(e)}")
        raise


def send_title_order(
    to: str,
    loan_number: str,
    borrowers: str,
    property_address: str,
    closing_date: str,
    loan_amount: str,
    mortgagee_clause: str,
    documents_requested: list[str],
    from_email: str | None = None,
    from_name: str = "Kim Thach",
    company_name: str = "West Capital Lending Inc",
    company_address: str = "17911 Von Karman Ave, Suite 400\nIrvine, CA 92614",
) -> dict:
    """Send title services order to title company."""
    resend = get_resend_client("lender")

    docs_text = ", ".join(documents_requested) if documents_requested else "Commitment, CPL, wire instruction"

    body = f"""Hello,

May I please order Title Services for Loan # {loan_number}. Please confirm if taxes are paid current.

Borrowers: {borrowers}
Address: {property_address}
Closing: {closing_date}
Loan Amount: {loan_amount}
Clause: {mortgagee_clause}
ISAOA/ATIMA
{company_address}

Title documents: {docs_text}

Please let me know if you need any additional details.

Thank you,
{from_name}
{company_name}
"""

    sender = from_email or os.environ.get("RESEND_FROM_EMAIL", "onboarding@resend.dev")

    response = resend.Emails.send({
        "from": f"{from_name} <{sender}>",
        "to": [to],
        "subject": f"Title Order - Loan #{loan_number}",
        "text": body,
    })

    return response


def send_insurance_request(
    to: str,
    borrower_name: str,
    property_address: str,
    effective_date: str,
    policy_number: str,
    loan_number: str,
    mortgagee_clause: str,
    from_email: str | None = None,
    from_name: str = "Kim Thach",
    company_name: str = "West Capital Lending",
) -> dict:
    """Send mortgagee clause update / insurance request."""
    resend = get_resend_client("lender")

    body = f"""Hello,

I'm requesting for a Mortgagee Clause Update for {borrower_name}. Please send a copy of Binder with Cost Estimator or the 360 Value.

Address: {property_address}
Effective Date: {effective_date}
Policy #: {policy_number}
Loan #: {loan_number}
Mortgagee: {mortgagee_clause}

Thank you,
{from_name}
{company_name}
"""

    sender = from_email or os.environ.get("RESEND_FROM_EMAIL", "onboarding@resend.dev")

    response = resend.Emails.send({
        "from": f"{from_name} <{sender}>",
        "to": [to],
        "subject": "ORDERING INSURANCE",
        "text": body,
    })

    return response
