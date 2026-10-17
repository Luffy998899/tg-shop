from contextlib import asynccontextmanager
import logging
import traceback
from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from app.api.routes import router
from app.core.config import get_settings
from app.core.db import engine

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_: FastAPI):
    yield
    await engine.dispose()


app = FastAPI(title="Nova Keys API", version="0.1.0", lifespan=lifespan)


@app.exception_handler(Exception)
async def api_error(request: Request, exc: Exception):
    reference = uuid4().hex
    # SQLAlchemy exception strings include SQL parameters (potentially secrets).
    # Record the location and type without serializing the exception or payload.
    logger.error("API failure reference=%s method=%s path=%s type=%s\n%s",
                 reference, request.method, request.url.path, type(exc).__name__,
                 "".join(traceback.format_tb(exc.__traceback__)))
    if isinstance(exc, IntegrityError):
        status, detail = 409, "This change conflicts with an existing or related record. Refresh and check the values."
    elif isinstance(exc, SQLAlchemyError):
        status, detail = 503, "The database could not complete this request. Check API service logs using the error reference."
    else:
        status, detail = 500, "The API could not complete this request. Check API service logs using the error reference."
    return JSONResponse(status_code=status, content={"detail": detail, "error_reference": reference})


# Register database errors explicitly so they are handled before server-error
# middleware and consistently return JSON to every API client.
app.add_exception_handler(SQLAlchemyError, api_error)
app.add_middleware(CORSMiddleware, allow_origins=[get_settings().admin_web_url],
                   allow_credentials=False, allow_methods=["GET"], allow_headers=["*"])
app.include_router(router)
