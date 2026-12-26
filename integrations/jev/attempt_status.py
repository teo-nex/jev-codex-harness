"""Shared interpretation of attempt receipts across report versions."""


def completed(attempt):
    return (attempt.get("http_status") == 200 and attempt.get("status", 200) == 200
            and attempt.get("terminal_type") == "response.completed"
            and attempt.get("completion") in (None, "response.completed", "completed")
            and not attempt.get("transport_error") and not attempt.get("wire_issue"))
