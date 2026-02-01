import json
import logging
import os
from datetime import datetime, timedelta, timezone
from typing import Literal

from models import (
    OutreachRequest,
    OutreachTask,
    OutreachSequence,
    ExecuteTaskPayload,
    CadenceConfig,
    utc_now,
)
from tasks import schedule_outreach_task, cancel_task, use_mock_client, get_mock_client

logger = logging.getLogger(__name__)

# In-memory store for sequences (replace with database in production)
_sequences: dict[str, OutreachSequence] = {}


def get_sequences_store_path() -> str:
    """Path to persist sequences (simple JSON file for now)."""
    return os.path.join(os.path.dirname(__file__), "sequences.json")


def load_sequences() -> dict[str, OutreachSequence]:
    """Load sequences from disk."""
    global _sequences
    path = get_sequences_store_path()
    if os.path.exists(path):
        try:
            with open(path) as f:
                content = f.read().strip()
                if not content:
                    _sequences = {}
                    return _sequences
                data = json.loads(content)
                _sequences = {k: OutreachSequence.model_validate(v) for k, v in data.items()}
        except (json.JSONDecodeError, Exception):
            # If file is corrupted, start fresh
            _sequences = {}
    return _sequences


def save_sequences():
    """Persist sequences to disk."""
    path = get_sequences_store_path()
    with open(path, "w") as f:
        json.dump({k: v.model_dump(mode="json") for k, v in _sequences.items()}, f, indent=2, default=str)


def create_sequence(request: OutreachRequest) -> OutreachSequence:
    """
    Create a new outreach sequence and schedule all tasks.

    Cadence format: [{"call": "4h"}, {"email": "4h"}, {"call": "24h"}]
    Each step specifies the action and the wait time AFTER that action.

    Returns the created sequence with all tasks scheduled.
    """
    logger.info(f"[Cadence] Creating sequence for case: {request.case_name}")

    sequence = OutreachSequence(
        case_name=request.case_name,
        request=request,
    )

    cadence = request.cadence
    current_time = cadence.start_time
    logger.info(f"[Cadence] Cadence start time: {current_time}, Steps: {len(cadence.steps)}")

    # Create tasks for each step in the cadence
    for attempt, step in enumerate(cadence.steps, start=1):
        logger.info(f"[Cadence] Creating task {attempt}: {step.action} at {current_time}")

        task = OutreachTask(
            case_name=request.case_name,
            attempt_number=attempt,
            channel=step.action,
            scheduled_time=current_time,
            status="pending",
        )

        # Schedule the Cloud Task
        payload = ExecuteTaskPayload(
            sequence_id=sequence.id,
            task_id=task.id,
            case_name=request.case_name,
            attempt_number=attempt,
            channel=step.action,
            borrower_name=request.borrower_name,
            borrower_email=request.borrower_email,
            borrower_phone=request.borrower_phone,
            missing_documents=request.missing_documents,
            missing_fields=request.missing_fields,
            company_name=request.company_name,
        )

        logger.info(f"[Cadence] Task payload: {payload.model_dump(mode='json')}")

        if use_mock_client():
            # Mock mode for local development
            logger.info(f"[Cadence] Using mock client for task scheduling")
            mock = get_mock_client()
            result = mock.create_task(
                parent="projects/mock/locations/mock/queues/mock",
                task={"name": f"mock-{task.id}", "payload": payload.model_dump()}
            )
            task.gcp_task_name = result.name
        else:
            try:
                logger.info(f"[Cadence] Scheduling GCP Cloud Task for {step.action} at {current_time}")
                task_name = schedule_outreach_task(
                    task_id=f"{request.case_name}-{attempt}-{task.id[:8]}",
                    execute_time=current_time,
                    payload=payload.model_dump(mode="json"),
                )
                task.gcp_task_name = task_name
                logger.info(f"[Cadence] GCP task created: {task_name}")
            except Exception as e:
                logger.error(f"[Cadence] Failed to schedule GCP task: {type(e).__name__}: {str(e)}")
                raise

        sequence.tasks.append(task)

        # Move to next interval (wait time after this step)
        interval = step.get_interval_timedelta()
        current_time = current_time + interval
        logger.info(f"[Cadence] Next task at: {current_time} (interval: {interval})")

    # Store the sequence
    _sequences[sequence.id] = sequence
    save_sequences()
    logger.info(f"[Cadence] Sequence {sequence.id} saved with {len(sequence.tasks)} tasks")

    return sequence


def get_sequence(sequence_id: str) -> OutreachSequence | None:
    """Get a sequence by ID."""
    load_sequences()
    return _sequences.get(sequence_id)


def get_sequence_by_case(case_name: str) -> OutreachSequence | None:
    """Get the active sequence for a case."""
    load_sequences()
    for seq in _sequences.values():
        if seq.case_name == case_name and seq.status == "active":
            return seq
    return None


def cancel_sequence(sequence_id: str) -> bool:
    """
    Cancel all pending tasks in a sequence.

    Returns True if sequence found and cancelled.
    """
    load_sequences()
    sequence = _sequences.get(sequence_id)
    if not sequence:
        return False

    for task in sequence.tasks:
        if task.status == "pending" and task.gcp_task_name:
            if use_mock_client():
                try:
                    get_mock_client().delete_task(name=task.gcp_task_name)
                except Exception:
                    pass
            else:
                cancel_task(task.gcp_task_name)
            task.status = "cancelled"

    sequence.status = "cancelled"
    sequence.updated_at = utc_now()
    save_sequences()

    return True


def cancel_sequence_by_case(case_name: str) -> bool:
    """Cancel the active sequence for a case."""
    sequence = get_sequence_by_case(case_name)
    if sequence:
        return cancel_sequence(sequence.id)
    return False


def mark_task_completed(sequence_id: str, task_id: str, status: Literal["sent", "failed"]) -> bool:
    """
    Mark a task as sent/failed after execution.
    If this was the last task, mark sequence as completed.
    """
    load_sequences()
    sequence = _sequences.get(sequence_id)
    if not sequence:
        return False

    for task in sequence.tasks:
        if task.id == task_id:
            task.status = status

            # Check if all tasks are done
            pending = [t for t in sequence.tasks if t.status == "pending"]
            if not pending:
                sequence.status = "completed"

            sequence.updated_at = utc_now()
            save_sequences()
            return True

    return False


def get_all_sequences() -> list[OutreachSequence]:
    """Get all sequences."""
    load_sequences()
    return list(_sequences.values())
