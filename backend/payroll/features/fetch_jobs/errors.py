"""fetch_jobs failures, in the public {code, message} format (api_access.errors.ApiError)."""

from rest_framework import status

from payroll.features.api_access.errors import ApiError


def job_not_found():
    return ApiError("job_not_found", "No such job for this account.", status.HTTP_404_NOT_FOUND)


def file_not_found():
    return ApiError("file_not_found", "No such file in this job.", status.HTTP_404_NOT_FOUND)


def files_expired():
    return ApiError("files_expired", "This job's files were deleted (3 hours after it finished, or on "
                    "request). Submit a new job to fetch them again.", status.HTTP_410_GONE)


def job_in_progress():
    return ApiError("job_in_progress", "A job for this PAN is already queued or running in your account. "
                    "Wait for it to finish.", status.HTTP_409_CONFLICT)


def idempotency_conflict():
    return ApiError("idempotency_conflict", "This Idempotency-Key was already used for a different request.",
                    status.HTTP_409_CONFLICT)


def wrong_password_reused():
    return ApiError("wrong_password_reused", "The portal already rejected this password for this PAN. "
                    "Send the correct password (retrying a wrong one can lock the taxpayer's account).",
                    status.HTTP_422_UNPROCESSABLE_ENTITY)


def client_disabled():
    return ApiError("client_disabled", "This account is disabled. Contact support.", status.HTTP_403_FORBIDDEN)
