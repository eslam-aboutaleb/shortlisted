"""Task-sized catalogs. Group selection never grants backend authority."""

from typing import Any

COMMON = frozenset(
    {"get_capabilities", "get_operation", "cancel_operation", "get_dashboard_updates"}
)
GROUPS = {
    "search": frozenset(
        {
            "search_jobs",
            "list_jobs",
            "get_job",
            "verify_job",
            "get_search_preferences",
            "get_fit_task",
            "submit_fit",
            "create_campaign",
            "list_campaigns",
            "inspect_campaign",
            "import_job_by_url",
            "get_user_decisions",
        }
    ),
    "cv": frozenset(
        {
            "get_cv_parse_task",
            "submit_cv_parse",
            "get_profile",
            "record_cv_facts",
            "get_rating_task",
            "submit_rating",
            "get_tailoring_task",
            "submit_tailoring",
            "rate_resume",
            "tailor_resume",
            "screen_jobs",
        }
    ),
    "apply": frozenset(
        {
            "prepare_application",
            "open_application",
            "fill_application",
            "pause_application",
            "resume_application",
            "get_answer_task",
            "submit_answers",
            "answer_pending_questions",
            "answer_application",
            "get_apply_route",
            "get_application_preview",
            "get_application_review",
            "submit_application",
            "inspect_application",
        }
    ),
    "review": frozenset(
        {
            "list_applications",
            "inspect_application",
            "get_application_review",
            "get_application_preview",
            "list_application_answers",
            "get_application_confirmation",
            "check_confirmation_mail",
            "get_user_decisions",
        }
    ),
}


def focused_tools(tools: list[dict[str, Any]], group: str) -> list[dict[str, Any]]:
    if group == "all":
        return tools
    if group not in GROUPS:
        raise ValueError("Unknown tool group")
    return [tool for tool in tools if tool["name"] in COMMON | GROUPS[group]]
