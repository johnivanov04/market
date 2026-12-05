"""Errors of the security-identity layer.

Structural input errors (``InvalidReferenceDataError``) are kept separate from historically
unresolved facts (``NoEligibleInformationError``, ``ConflictingAssertionsError``). A store
can be perfectly valid and still contain unresolved history.
"""


class ReferenceDataError(ValueError):
    """Base class for security-identity and reference-data errors."""


class InvalidReferenceDataError(ReferenceDataError):
    """Structurally invalid input: duplicate record IDs, dangling or invalid revision links."""


class NoEligibleInformationError(ReferenceDataError):
    """No assertion available at the decision covers the requested effective date. This is
    not evidence of any particular value (not "delisted", not "ineligible", not a type)."""


class ConflictingAssertionsError(ReferenceDataError):
    """Several current assertions disagree, and no documented resolution policy applies."""


class UnresolvedIdentityError(ConflictingAssertionsError):
    """A ticker or vendor identifier points to more than one internal security."""
