import html
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any, Optional, cast
from uuid import UUID

from fastapi import FastAPI, Request
from fastapi.exceptions import HTTPException, RequestValidationError
from fastapi.responses import JSONResponse
from loguru import logger
from pydantic import BaseModel, Field

from akkudoktoreos.core.emsdiagnostics import report_id_of


@dataclass(slots=True)
class EOSProblem(Exception):
    """Application exception returned as RFC 7807 Problem Details."""

    status: int
    title: str
    detail: str
    type: str = "about:blank"
    cause: Exception | None = None
    report_id: UUID | None = None

    def __str__(self) -> str:
        return self.detail


def _problem_response(
    *,
    request: Request,
    status: int,
    title: str,
    detail: str,
    type: str,
    cause: Exception | None = None,
    report_id: UUID | None = None,
) -> JSONResponse:
    body = {
        "type": type,
        "title": title,
        "status": status,
        "detail": detail,
        "instance": request.url.path,
    }

    if cause is not None:
        report_id = report_id or report_id_of(cause)
        logger.exception(cause)
    if report_id is not None:
        body["report_id"] = str(report_id)

    return JSONResponse(
        status_code=status,
        media_type="application/problem+json",
        content=body,
    )


async def eos_problem_handler(request: Request, exc: Exception) -> JSONResponse:
    # Starlette dispatches this handler by the registered exception class.
    exc = cast(EOSProblem, exc)
    return _problem_response(
        request=request,
        status=exc.status,
        title=exc.title,
        detail=exc.detail,
        cause=exc.cause,
        report_id=exc.report_id,
        type=exc.type,
    )


async def http_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    # Starlette dispatches this handler by the registered exception class.
    http_exc = cast(HTTPException, exc)
    return _problem_response(
        request=request,
        status=http_exc.status_code,
        title="HTTP Error",
        detail=str(http_exc.detail),
        cause=exc if http_exc.status_code >= 500 else None,
        type="about:blank",
    )


async def unexpected_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    return _problem_response(
        request=request,
        status=500,
        title="Internal Server Error",
        detail="An unexpected error occurred.",
        cause=exc,
        type="/problems/internal-server-error",
    )


def validation_detail(errors: Iterable[Mapping[str, Any]]) -> str:
    """Name each rejected field with its message, one per line.

    The ``input`` of an error is left out, it may be a credential. The message of an own validator
    can still hold the value: a validator of a secret field must not name it.

    Args:
        errors: The errors of a ``RequestValidationError`` or of a Pydantic ``ValidationError``.

    Returns:
        The text for the ``detail`` of the error response.
    """
    return "\n".join(f"{'.'.join(map(str, error['loc']))}: {error['msg']}" for error in errors)


async def validation_handler(request: Request, exc: Exception) -> JSONResponse:
    # Starlette dispatches this handler by the registered exception class.
    exc = cast(RequestValidationError, exc)
    return _problem_response(
        request=request,
        status=422,
        title="Validation Error",
        detail=validation_detail(exc.errors()),
        type="/problems/validation",
    )


class ProblemDetails(BaseModel):
    """Body of an error response (RFC 7807, `application/problem+json`)."""

    type: str = Field(examples=["/problems/validation"])
    title: str = Field(examples=["Validation Error"])
    status: int = Field(examples=[422])
    detail: str = Field(examples=["query.value: Field required"])
    instance: str = Field(examples=["/v1/measurement/value"])
    report_id: Optional[UUID] = Field(
        default=None, description="Report of a failed energy management run, if EOS saved one."
    )


def _describe_validation_errors(app: FastAPI) -> None:
    """Let the OpenAPI schema describe the 422 response of `validation_handler`.

    FastAPI documents its own default response, which the handler replaces.
    """
    create_schema = app.openapi

    def openapi() -> dict[str, Any]:
        if app.openapi_schema is not None:
            return app.openapi_schema
        schema = create_schema()
        default = {"$ref": "#/components/schemas/HTTPValidationError"}
        content = {
            "application/problem+json": {"schema": {"$ref": "#/components/schemas/ProblemDetails"}}
        }
        for path in schema["paths"].values():
            for operation in path.values():
                response = operation.get("responses", {}).get("422", {})
                if response.get("content") == {"application/json": {"schema": default}}:
                    response["content"] = content
        schemas = schema.get("components", {}).get("schemas", {})
        if schemas.pop("HTTPValidationError", None) is not None:
            schemas.pop("ValidationError", None)
            schemas["ProblemDetails"] = ProblemDetails.model_json_schema()
            schema["components"]["schemas"] = dict(sorted(schemas.items()))
        return schema

    app.openapi = openapi  # type: ignore[method-assign]


def register_problem_handlers(app: FastAPI) -> None:
    _describe_validation_errors(app)
    app.add_exception_handler(EOSProblem, eos_problem_handler)
    app.add_exception_handler(HTTPException, http_exception_handler)
    app.add_exception_handler(Exception, unexpected_exception_handler)
    app.add_exception_handler(RequestValidationError, validation_handler)


ERROR_PAGE_TEMPLATE = """
<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>Energy Optimization System (EOS) Error</title>
    <style>
        body {
            font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Oxygen, Ubuntu, sans-serif;
            background-color: #f5f5f5;
            display: flex;
            justify-content: center;
            align-items: center;
            height: 100vh;
            margin: 0;
            padding: 20px;
            box-sizing: border-box;
        }
        .error-container {
            background: white;
            padding: 2rem;
            border-radius: 8px;
            box-shadow: 0 2px 4px rgba(0, 0, 0, 0.1);
            max-width: 500px;
            width: 100%;
            text-align: center;
        }
        .error-code {
            font-size: 4rem;
            font-weight: bold;
            color: #e53e3e;
            margin: 0;
        }
        .error-title {
            font-size: 1.5rem;
            color: #2d3748;
            margin: 1rem 0;
        }
        .error-message {
            color: #4a5568;
            margin-bottom: 1.5rem;
        }
        .error-details {
            background: #f7fafc;
            padding: 1rem;
            border-radius: 4px;
            margin-bottom: 1.5rem;
            text-align: center;
            font-family: monospace;
            white-space: pre-wrap;
            word-break: break-word;
        }
        .back-button {
            background: #3182ce;
            color: white;
            border: none;
            padding: 0.75rem 1.5rem;
            border-radius: 4px;
            text-decoration: none;
            display: inline-block;
            transition: background-color 0.2s;
        }
        .back-button:hover {
            background: #2c5282;
        }
    </style>
</head>
<body>
    <div class="error-container">
        <h1 class="error-code">STATUS_CODE</h1>
        <h2 class="error-title">ERROR_TITLE</h2>
        <p class="error-message">ERROR_MESSAGE</p>
        <div class="error-details">ERROR_DETAILS</div>
        ERROR_LINK
        <a href="DOCS_URL" class="back-button">Back to Home</a>
    </div>
</body>
</html>
"""


def create_error_page(
    status_code: str,
    error_title: str,
    error_message: str,
    error_details: str,
    link_url: Optional[str] = None,
    link_label: str = "Open link",
    docs_url: str = "/docs",
) -> str:
    """Create an error page by replacing placeholders in the template.

    The message and the details are escaped, so they are always shown as text. Markup in
    them is not rendered. Use `link_url` to offer a link on the page.

    Args:
        status_code: The HTTP status code to display.
        error_title: The title of the error.
        error_message: The error message, shown as text.
        error_details: The error details, shown as text.
        link_url: Target of an extra link on the page. No link is added for `None`.
        link_label: The label of the extra link.
        docs_url: Target of the link back to the API documentation.

    Returns:
        str: The error page as HTML.
    """
    link = ""
    if link_url:
        link = (
            f'<a href="{html.escape(link_url, quote=True)}" class="back-button">'
            f"{html.escape(link_label)}</a>"
        )
    # Insert the links first, so escaped text of the other placeholders is never replaced.
    return (
        ERROR_PAGE_TEMPLATE.replace("ERROR_LINK", link)
        .replace("DOCS_URL", html.escape(docs_url, quote=True))
        .replace("STATUS_CODE", status_code)
        .replace("ERROR_TITLE", error_title)
        .replace("ERROR_MESSAGE", html.escape(error_message))
        .replace("ERROR_DETAILS", html.escape(error_details))
    )
