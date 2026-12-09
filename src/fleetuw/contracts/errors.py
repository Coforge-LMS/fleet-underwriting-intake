"""The base of the stage failures that are not retried."""


class PermanentStageError(Exception):
    """An agent cannot succeed on this input: no retries, the stage parks for an operator."""
