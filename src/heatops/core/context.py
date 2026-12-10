from contextvars import ContextVar, Token

DEFAULT_CORRELATION_ID = "-"

_correlation_id: ContextVar[str] = ContextVar(
    "heatops_correlation_id",
    default=DEFAULT_CORRELATION_ID,
)


def get_correlation_id() -> str:
    """Return the correlation ID bound to the current async context."""
    return _correlation_id.get()


def bind_correlation_id(correlation_id: str) -> Token[str]:
    """Bind a correlation ID and return a token used to restore the context."""
    return _correlation_id.set(correlation_id)


def reset_correlation_id(token: Token[str]) -> None:
    """Restore the correlation context to its previous value."""
    _correlation_id.reset(token)
