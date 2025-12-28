class SchemaValidationError(Exception):
    """Raised when outputs fail schema or contract validation."""


class ModelUnavailableError(Exception):
    """Raised when a required model cannot be loaded."""
