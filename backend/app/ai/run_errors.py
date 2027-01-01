"""What a user is told about a run that crashed."""
from sqlalchemy.exc import SQLAlchemyError


def run_failure_text(exc: BaseException) -> str:
    """The error's own message, except for a database error: that one names
    sessions, statements and parameters, which belong in the log only."""
    if isinstance(exc, SQLAlchemyError):
        return "an internal database error interrupted the run. Please try again."
    return str(exc)
