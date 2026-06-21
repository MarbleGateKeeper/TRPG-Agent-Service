from enum import StrEnum


class ValidationStatus(StrEnum):
    PENDING = "pending"
    VALID = "valid"
    INVALID = "invalid"
    SKIPPED = "skipped"


class BundleStatus(StrEnum):
    NOT_BUNDLE = "not-bundle"
    PENDING = "pending"
    VALID = "valid"
    INVALID = "invalid"
