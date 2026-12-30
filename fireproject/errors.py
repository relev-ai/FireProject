class ServiceError(Exception):
    status_code = 400
    code = "SERVICE_ERROR"

    def __init__(self, message: str, **details):
        super().__init__(message)
        self.message = message
        self.details = details

class NotFound(ServiceError):
    status_code = 404
    code = "NOT_FOUND"

class Conflict(ServiceError):
    status_code = 409
    code = "CONFLICT"

class VersionConflict(Conflict):
    code = "VERSION_CONFLICT"

class InvalidOperation(ServiceError):
    code = "INVALID_OPERATION"

class Forbidden(ServiceError):
    status_code = 403
    code = "FORBIDDEN"
