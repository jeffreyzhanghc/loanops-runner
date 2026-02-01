import json
import logging
import os
from datetime import datetime
from dotenv import load_dotenv

load_dotenv()

logger = logging.getLogger(__name__)


def get_cloud_tasks_client():
    """Get the Cloud Tasks client. Requires google-cloud-tasks package."""
    from google.cloud import tasks_v2
    return tasks_v2.CloudTasksClient()


def get_queue_path() -> str:
    """Build the full queue path from env vars."""
    project = os.environ.get("GCP_PROJECT_ID")
    location = os.environ.get("GCP_LOCATION", "us-central1")
    queue = os.environ.get("GCP_QUEUE_NAME", "hackathon-demo")

    if not project:
        raise ValueError("GCP_PROJECT_ID must be set in .env")

    from google.cloud import tasks_v2
    client = tasks_v2.CloudTasksClient()
    return client.queue_path(project, location, queue)


def schedule_outreach_task(
    task_id: str,
    execute_time: datetime,
    payload: dict,
) -> str:
    """
    Create a Cloud Task that calls /outreach/execute at the scheduled time.

    Args:
        task_id: Unique ID for this task
        execute_time: When to execute (UTC)
        payload: JSON payload to send to the execute endpoint

    Returns:
        The full task name (for cancellation)
    """
    from google.cloud import tasks_v2
    from google.protobuf import timestamp_pb2

    runner_url = os.environ.get("RUNNER_BASE_URL")
    if not runner_url:
        logger.error("[Tasks] RUNNER_BASE_URL not set")
        raise ValueError("RUNNER_BASE_URL must be set in .env")

    logger.info(f"[Tasks] Scheduling task {task_id} for {execute_time}")
    logger.info(f"[Tasks] Runner URL: {runner_url}")

    client = get_cloud_tasks_client()
    queue_path = get_queue_path()
    logger.info(f"[Tasks] Queue path: {queue_path}")

    # Build the task
    target_url = f"{runner_url}/outreach/execute"
    task = {
        "name": f"{queue_path}/tasks/{task_id}",
        "http_request": {
            "http_method": tasks_v2.HttpMethod.POST,
            "url": target_url,
            "headers": {"Content-Type": "application/json"},
            "body": json.dumps(payload).encode(),
        },
    }

    logger.info(f"[Tasks] Task target URL: {target_url}")
    logger.info(f"[Tasks] Task name: {task['name']}")

    # Set the scheduled time
    timestamp = timestamp_pb2.Timestamp()
    timestamp.FromDatetime(execute_time)
    task["schedule_time"] = timestamp

    # Create the task
    try:
        response = client.create_task(parent=queue_path, task=task)
        logger.info(f"[Tasks] Task created successfully: {response.name}")
        return response.name
    except Exception as e:
        logger.error(f"[Tasks] Failed to create task: {type(e).__name__}: {str(e)}")
        raise


def cancel_task(task_name: str) -> bool:
    """
    Cancel/delete a scheduled Cloud Task.

    Args:
        task_name: Full task name returned from schedule_outreach_task

    Returns:
        True if deleted, False if task not found
    """
    from google.api_core.exceptions import NotFound

    logger.info(f"[Tasks] Cancelling task: {task_name}")
    client = get_cloud_tasks_client()

    try:
        client.delete_task(name=task_name)
        logger.info(f"[Tasks] Task cancelled successfully")
        return True
    except NotFound:
        logger.warning(f"[Tasks] Task not found (already executed?): {task_name}")
        return False
    except Exception as e:
        logger.error(f"[Tasks] Failed to cancel task: {type(e).__name__}: {str(e)}")
        raise


def list_tasks_for_case(case_name: str) -> list[dict]:
    """
    List all pending tasks for a given case.
    Task names include the case_name, so we can filter by prefix.
    """
    client = get_cloud_tasks_client()
    queue_path = get_queue_path()

    tasks = []
    for task in client.list_tasks(parent=queue_path):
        # Task names are like: .../tasks/{case_name}-{attempt}-{uuid}
        if case_name in task.name:
            tasks.append({
                "name": task.name,
                "schedule_time": task.schedule_time.ToDatetime() if task.schedule_time else None,
            })

    return tasks


# For local development without GCP
class MockCloudTasksClient:
    """Mock client for local development."""

    def __init__(self):
        self.tasks = {}

    def create_task(self, parent: str, task: dict) -> dict:
        task_name = task.get("name", f"{parent}/tasks/mock-{len(self.tasks)}")
        self.tasks[task_name] = task
        print(f"[MOCK] Scheduled task: {task_name}")
        return type("Task", (), {"name": task_name})()

    def delete_task(self, name: str) -> None:
        if name in self.tasks:
            del self.tasks[name]
            print(f"[MOCK] Deleted task: {name}")
        else:
            from google.api_core.exceptions import NotFound
            raise NotFound(f"Task not found: {name}")

    def list_tasks(self, parent: str):
        return list(self.tasks.values())


_mock_client = None


def get_mock_client() -> MockCloudTasksClient:
    global _mock_client
    if _mock_client is None:
        _mock_client = MockCloudTasksClient()
    return _mock_client


def use_mock_client() -> bool:
    """Check if we should use mock client (for local dev)."""
    return os.environ.get("USE_MOCK_TASKS", "").lower() in ("1", "true", "yes")
