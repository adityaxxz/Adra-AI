from dotenv import load_dotenv
load_dotenv()

import asyncio
import hmac
from collections import defaultdict
from contextlib import asynccontextmanager
from fastapi import FastAPI, Depends, HTTPException, status, WebSocket, WebSocketDisconnect, Query, Request, BackgroundTasks
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse, JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import sessionmaker, Session
from sqlalchemy import case, delete, select, func, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError
from prometheus_fastapi_instrumentator import Instrumentator
from typing import Optional, List, Dict, Literal
from pydantic import BaseModel, ConfigDict, ValidationError, Field
import os
import re
import uuid
from pathlib import Path
from datetime import datetime, timedelta, timezone
from slowapi.errors import RateLimitExceeded
from fastapi.exceptions import RequestValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.routing import Route
import zipfile
import io
import shutil
import logging
import tempfile

# Load Admin Emails from environment variable (case-insensitive check)
ADMIN_EMAILS_RAW = os.getenv("ADMIN_EMAILS", "")
ADMIN_EMAILS = {email.strip().lower() for email in ADMIN_EMAILS_RAW.split(",") if email.strip()}

from backend.auth import (
    oauth_callback, GoogleOAuth, GitHubOAuth, get_current_user,
    verify_token, Token, OAuthConfig
)
from backend.db_models import Base, DeletedIndex, User, UserRole, Project, Repository, Session, SessionMode, ProjectStatus, AgentRun, EvalResult, Feedback
from backend.websocket_manager import manager, ProgressReporter
from backend.background_tasks import task_manager, _indexing_message
from backend.run_store import record_agent_run
from backend.feedback_store import save_feedback
from backend.online_eval import ON_THUMBS_DOWN, grade_run, grade_run_in_new_session, is_sampled
from backend.guardrails import check_prompt, delete_sessions, enforce_rate_limit, one_at_a_time, request_allowance
from backend.edit_review import apply_review
from backend.other_files import files_left_out, load_other_files, pack_other_files, save_other_files
from backend.storage import CODE_FULL, code_is_full
from backend.usage_store import IndexBudget, RefreshBudget, quota_status, save_usage
from backend.body_limit import BodyLimit
from backend.access_keys import MAX_NAME_CHARS, create_key, delete_key, list_keys
from backend.mcp_server import McpEndpoint
from backend.chat_store import MAX_TITLE_CHARS, delete_chat, get_chat, list_chats, recent_chats, recent_history, rename_chat, save_chat
from agent.llm_client import LLM_PROVIDER, MODEL_NAME
from agent.repository.named_files import named_files
from agent.repository.scanner import IGNORE_DIRS, is_own_file, language_of
from agent.repository.service import index_repository
from backend.rate_limit import limiter, RATE_LIMITS, rate_limit_handler
from backend.error_handlers import (
    http_exception_handler,
    validation_exception_handler,
    sqlalchemy_exception_handler,
    generic_exception_handler,
    not_found_exception_handler
)

# Import agent tools for project root management
import sys
import os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


# Database configuration
DATABASE_URL = os.getenv("DATABASE_URL", "postgresql+asyncpg://adrai:adrai_password@localhost:5433/adrai")
# Normalize scheme: Heroku/Neon inject postgres:// or postgresql://, but
# SQLAlchemy's asyncpg engine requires the postgresql+asyncpg:// scheme.
if DATABASE_URL.startswith("postgres://"):
    DATABASE_URL = DATABASE_URL.replace("postgres://", "postgresql+asyncpg://", 1)
elif DATABASE_URL.startswith("postgresql://"):
    DATABASE_URL = DATABASE_URL.replace("postgresql://", "postgresql+asyncpg://", 1)

# asyncpg does NOT accept sslmode/channel_binding as URL query params
# (those are libpq/psycopg2 conventions). Strip them and pass ssl via connect_args.
_connect_args: dict = {}
if "sslmode=require" in DATABASE_URL or "sslmode=prefer" in DATABASE_URL:
    import urllib.parse as _urlparse
    _parsed = _urlparse.urlparse(DATABASE_URL)
    _qs = _urlparse.parse_qs(_parsed.query)
    # Remove libpq-specific params that asyncpg rejects
    for _param in ("sslmode", "channel_binding"):
        _qs.pop(_param, None)
    _new_query = _urlparse.urlencode({k: v[0] for k, v in _qs.items()})
    DATABASE_URL = _parsed._replace(query=_new_query).geturl()
    _connect_args["ssl"] = True

# echo=False: echo=True attached a second plain-text handler (every statement logged twice), buried
# real events, and logged bound parameters - which included generated source and Q&A answers.
engine = create_async_engine(DATABASE_URL, echo=False, pool_pre_ping=True, connect_args=_connect_args)
async_session = sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)


BUILD_FAILED = "Something went wrong while saving your project. Please try again."
BUILD_TIMEOUT = timedelta(minutes=30)   # a build still going after this is taken to have died


async def end_failed_run(session_id: str, project_id: Optional[str] = None) -> None:
    """Record that a run is over although it could not save a result, so nothing waits for it and it can be tried again.
    In its own database session: the run's own may be what failed. A project keeps the files it had."""
    async with async_session() as db:
        await db.execute(update(Session).where(Session.id == session_id, Session.is_active.is_(True)).values(
            is_active=False, completed_at=datetime.now(timezone.utc),
            result={"success": False, "error": "run did not finish", "user_message": "Something went wrong. Please try again."}))
        if project_id:
            await db.execute(update(Project).where(Project.id == project_id, Project.status == ProjectStatus.IN_PROGRESS)
                             .values(status=ProjectStatus.FAILED, error_message=BUILD_FAILED))
        await db.commit()


ORPHANED_RUN_ERROR = "Run was interrupted by a server restart. Please try again."


async def fail_orphaned_runs() -> None:
    """Mark runs that were killed mid-flight as failed.

    Agent runs execute as in-process background tasks (see
    `_run_generation_task`), so a dyno restart or deploy kills them with no
    chance to record a result: the session stays `is_active` and the project
    stays IN_PROGRESS, leaving the UI spinning forever with no error. Nothing
    can legitimately be running during startup, so anything still marked active
    here was orphaned by the previous process.

    Assumes a single web process (see the Dockerfile's `--workers 1`); with
    multiple dynos/workers this would also cancel runs live on another process.
    """
    async with async_session() as db:
        try:
            sessions = await db.execute(
                update(Session)
                .where(Session.is_active.is_(True))
                .values(
                    is_active=False,
                    completed_at=datetime.utcnow(),
                    result={"success": False, "error": ORPHANED_RUN_ERROR},
                )
            )
            # Leaves status FAILED, which is what the UI offers "Regenerate" on.
            projects = await db.execute(
                update(Project)
                .where(Project.status == ProjectStatus.IN_PROGRESS)
                .values(status=ProjectStatus.FAILED, error_message=ORPHANED_RUN_ERROR)
            )
            await db.commit()

            if sessions.rowcount or projects.rowcount:
                logger.warning(
                    f"Marked orphaned runs as failed after restart: "
                    f"{sessions.rowcount} session(s), {projects.rowcount} project(s)"
                )
        except Exception as e:
            # Never block startup on this - a failed sweep only means stale rows.
            await db.rollback()
            logger.error(f"Failed to sweep orphaned runs: {e}", exc_info=True)


# Clones used to be named after the repository, so repositories with the same name shared a folder. Point each older one
# at its own: it is refilled from `files`, or cloned again if nothing was saved. Does nothing once they are all moved.
SEPARATE_CLONE_FOLDERS = text("""
    UPDATE repositories
    SET local_path = CASE WHEN files IS NULL OR files::text IN ('{}', 'null') THEN NULL ELSE 'temp_repos/' || id END
    WHERE provider = 'github' AND local_path IS NOT NULL AND right(local_path, length(id)) <> id
""")


# Lifespan event handler
@asynccontextmanager
async def lifespan(app: FastAPI):
    """Manage application lifespan events."""
    # Startup
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        from sqlalchemy import text
        await conn.execute(text("ALTER TABLE users ADD COLUMN IF NOT EXISTS projects_created_count INTEGER DEFAULT 0 NOT NULL;"))
        await conn.execute(text("ALTER TABLE repositories ADD COLUMN IF NOT EXISTS files JSON;"))
        await conn.execute(text("ALTER TABLE projects ADD COLUMN IF NOT EXISTS started_at TIMESTAMPTZ;"))
        await conn.execute(text("ALTER TABLE projects ADD COLUMN IF NOT EXISTS repository_id VARCHAR;"))
        await conn.execute(text("ALTER TABLE projects ADD COLUMN IF NOT EXISTS prompt_edits INTEGER DEFAULT 0 NOT NULL;"))
        await conn.execute(text("ALTER TABLE agent_runs ADD COLUMN IF NOT EXISTS prompt_versions JSON;"))
        await conn.execute(text("ALTER TABLE agent_runs ADD COLUMN IF NOT EXISTS problems_found INTEGER, ADD COLUMN IF NOT EXISTS problems_left INTEGER;"))
        await conn.execute(SEPARATE_CLONE_FOLDERS)
    await fail_orphaned_runs()
    leftovers = asyncio.create_task(remove_deleted_indexes())   # noqa: F841 - in the background; kept so it isn't collected
    async with mcp_endpoint.run():
        yield
    # Shutdown
    async with async_session() as db:
        await save_usage(db)
    await engine.dispose()


IN_PRODUCTION = "DYNO" in os.environ   # set by Heroku on every process

# FastAPI app. The API docs are for local development; in production they would only be a map for an attacker.
app = FastAPI(title="Adra-AI API", version="1.0.0", lifespan=lifespan,
              **(dict(docs_url=None, redoc_url=None, openapi_url=None) if IN_PRODUCTION else {}))

# Configure rate limiting
# TEMPORARILY DISABLED FOR TESTING
# app.state.limiter = limiter
# app.add_exception_handler(RateLimitExceeded, rate_limit_handler)

# Configure error handlers
app.add_exception_handler(HTTPException, http_exception_handler)
app.add_exception_handler(RequestValidationError, validation_exception_handler)
app.add_exception_handler(SQLAlchemyError, sqlalchemy_exception_handler)
app.add_exception_handler(Exception, generic_exception_handler)
app.add_exception_handler(StarletteHTTPException, not_found_exception_handler)

# Configure structured (JSON) logging with per-run correlation IDs
from agent.logging_config import configure_logging
configure_logging(level=logging.INFO)
logger = logging.getLogger(__name__)

# The browser checks these first, for a quick answer (frontend/lib/folder.ts); keep the two in step.
MAX_UPLOAD_FILES = int(os.getenv("MAX_UPLOAD_FILES", "1000"))
MAX_UPLOAD_BYTES = int(os.getenv("MAX_UPLOAD_MB", "25")) * 1024 * 1024
MAX_CHAT_SAVE_BYTES = 10 * 1024 * 1024   # an edit's reply carries each file before and after


def _signed_in(token: str) -> bool:
    try:
        return bool(verify_token(token).get("sub"))
    except HTTPException:
        return False


# Added before CORS, so that a refusal still carries the headers the browser needs to read it
app.add_middleware(BodyLimit, signed_in=_signed_in, larger={
    ("POST", r"/upload-folder"): MAX_UPLOAD_BYTES + MAX_UPLOAD_FILES * 1024,   # each file adds up to about 1 KB of headers
    ("PUT", r"/repositories/[^/]+/chats/[^/]+"): MAX_CHAT_SAVE_BYTES,
    ("POST", r"/repositories/[^/]+/edits/[^/]+/resolve"): MAX_CHAT_SAVE_BYTES,
})

# CORS middleware
# Read allowed origins from env so production locks to the Vercel domain.
# ALLOWED_ORIGINS takes precedence (comma-separated list); falls back to FRONTEND_URL.
_frontend_url = os.getenv("FRONTEND_URL", "http://localhost:3000")
_raw_allowed_origins = os.getenv("ALLOWED_ORIGINS")
if _raw_allowed_origins:
    _allowed_origins = [origin.strip() for origin in _raw_allowed_origins.split(",") if origin.strip()]
else:
    _allowed_origins = [_frontend_url]
    if not os.getenv("FRONTEND_URL"):
        # No production config supplied at all - assume local development.
        _allowed_origins.append("http://localhost:3000")
app.add_middleware(
    CORSMiddleware,
    allow_origins=_allowed_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# The MCP server for code editors. Both spellings are the same address, so that neither is redirected.
mcp_endpoint = McpEndpoint(lambda: async_session(), origins=_allowed_origins)
for _path in ("/mcp", "/mcp/"):
    app.router.routes.append(Route(_path, mcp_endpoint))


# Dependency: Database session
async def get_db() -> AsyncSession:
    async with async_session() as session:
        try:
            yield session
        finally:
            await session.close()


# Pydantic models for API
class UserCreate(BaseModel):
    email: str
    name: str
    avatar_url: Optional[str] = None
    provider: str


class ProjectCreate(BaseModel):
    name: str
    description: Optional[str] = None
    prompt: str


class ProjectUpdate(BaseModel):
    name: Optional[str] = None
    description: Optional[str] = None
    status: Optional[ProjectStatus] = None


# Only GitHub repositories are created from a request body. Never accept a folder path here: the server reads,
# edits and deletes whatever folder a repository points at. Uploaded folders go through /upload-folder.
GITHUB_REPO_URL = re.compile(r"https?://(www\.)?github\.com/[A-Za-z0-9-]+/(?!\.{1,2}/?$)[\w.-]+/?", re.ASCII)


class RepositoryCreate(BaseModel):
    name: str
    url: Optional[str] = None


class FeedbackRequest(BaseModel):
    session_id: str
    rating: Literal["up", "down"]
    comment: Optional[str] = Field(default=None, max_length=2000)


class EditReviewRequest(BaseModel):
    accept: List[str] = Field(default_factory=list)
    reject: List[str] = Field(default_factory=list)
    # Hand-edited content for accepted files, {path: text}; written over the agent's version.
    edited: Dict[str, str] = Field(default_factory=dict)


class ChatMessageIn(BaseModel):
    """A message as the chat page built it. Only the id matters here; the rest is stored as sent."""
    model_config = ConfigDict(extra="allow")
    id: str = Field(min_length=1, max_length=100)


class ChatSaveRequest(BaseModel):
    title: str
    messages: List[ChatMessageIn] = Field(min_length=1)   # only the ones added or changed
    origin: Optional[str] = None                          # the browser tab saving it, so it can skip its own update


class RenameRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=MAX_TITLE_CHARS)


class AccessKeyRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=MAX_NAME_CHARS)


class ChatRenameRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    title: str = Field(min_length=1, max_length=MAX_TITLE_CHARS)
    origin: Optional[str] = None


RECURSION_LIMIT = 100   # steps one run may take: far more than MAX_FILES_PER_RUN files need

# The browser names each run, so it can open the run's WebSocket before starting it. Never use the name in a file path.
SESSION_ID = {"pattern": r"^[A-Za-z0-9_-]+$", "max_length": 100}


class GenerationRequest(BaseModel):
    prompt: str
    mode: SessionMode = SessionMode.GENERATION
    project_id: Optional[str] = None
    repository_id: Optional[str] = None
    session_id: Optional[str] = Field(default=None, **SESSION_ID)
    chat_id: Optional[str] = None     # the chat a question belongs to, so it can refer to what was said before


# =========================
# Health Check
# =========================

@app.get("/health")
# @limiter.limit("60/minute")  # TEMPORARILY DISABLED FOR TESTING
async def health_check(request: Request):
    """Health check endpoint. Actually probes Postgres and Qdrant instead of
    returning a static payload, so it can be trusted as a readiness signal."""
    checks: dict[str, str] = {}

    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        checks["database"] = "ok"
    except Exception as e:
        logger.error(f"Health check: database probe failed: {e}", exc_info=True)
        checks["database"] = "error"          # why is in the logs: this page is public

    try:
        from agent.repository.vector_store import client as qdrant_client
        await asyncio.to_thread(qdrant_client.get_collections)
        checks["vector_store"] = "ok"
    except Exception as e:
        logger.error(f"Health check: vector store probe failed: {e}", exc_info=True)
        checks["vector_store"] = "error"

    healthy = all(v == "ok" for v in checks.values())
    body = {
        "status": "healthy" if healthy else "degraded",
        "checks": checks,
        "timestamp": datetime.utcnow().isoformat(),
    }
    return body if healthy else JSONResponse(status_code=503, content=body)


# =========================
# OAuth Endpoints
# =========================

@app.get("/auth/{provider}/login")
# @limiter.limit(RATE_LIMITS["auth"])  # TEMPORARILY DISABLED FOR TESTING
async def oauth_login(request: Request, provider: str, redirect_uri: Optional[str] = None):
    """Get OAuth authorization URL."""
    if redirect_uri is None:
        redirect_uri = f"{os.getenv('FRONTEND_URL', 'http://localhost:3000')}/auth/{provider}/callback"
    
    if provider == "google":
        return {"authorization_url": GoogleOAuth.get_authorization_url(redirect_uri)}
    elif provider == "github":
        return {"authorization_url": GitHubOAuth.get_authorization_url(redirect_uri)}
    else:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unsupported OAuth provider: {provider}"
        )


@app.get("/auth/{provider}/callback")
async def oauth_callback_endpoint(
    provider: str,
    code: str,
    redirect_uri: Optional[str] = None,
    db: AsyncSession = Depends(get_db)
):
    """Handle OAuth callback."""
    if redirect_uri is None:
        redirect_uri = f"{os.getenv('FRONTEND_URL', 'http://localhost:3000')}/auth/{provider}/callback"
    
    # Exchange code for token and get user info
    token_data = await oauth_callback(provider, code, redirect_uri)
    
    # Check if user exists, create if not
    result = await db.execute(select(User).where(User.id == token_data.user["id"]))
    user = result.scalar_one_or_none()
    
    if not user:
        # Check if user exists by email
        email_result = await db.execute(select(User).where(User.email == token_data.user["email"]))
        user = email_result.scalar_one_or_none()
        
        if not user:
            user = User(
                id=token_data.user["id"],
                email=token_data.user["email"],
                name=token_data.user["name"],
                avatar_url=token_data.user.get("avatar_url"),
                provider=token_data.user["provider"]
            )
            db.add(user)
            await db.commit()
            await db.refresh(user)
        else:
            # User exists with the same email but a different OAuth ID (different provider).
            # We sign them in as the existing user and issue a new Token with the existing user's ID.
            from backend.auth import create_access_token
            jwt_token = create_access_token(
                data={
                    "sub": user.id,
                    "email": user.email,
                    "name": user.name,
                    "provider": user.provider
                }
            )
            token_data = Token(
                access_token=jwt_token,
                token_type=token_data.token_type,
                user={
                    "id": user.id,
                    "email": user.email,
                    "name": user.name,
                    "avatar_url": user.avatar_url or token_data.user.get("avatar_url"),
                    "provider": user.provider
                }
            )
    
    return token_data


@app.get("/auth/me")
async def get_current_user_endpoint(current_user: dict = Depends(get_current_user)):
    """Get current user information."""
    return current_user


@app.get("/me/limits")
async def get_my_limits(current_user: dict = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    """What the user may still do. The same rules as POST /projects, /repositories and /upload-folder."""
    user = await db.get(User, current_user["sub"])
    created = user.projects_created_count if user else 0
    providers = (await db.execute(select(Repository.provider).where(Repository.user_id == current_user["sub"]))).scalars().all()
    is_admin = current_user.get("email", "").lower() in ADMIN_EMAILS
    return {
        "requests": await request_allowance(db, current_user["sub"]),
        "can_create_project": is_admin or created < 1,
        "can_add_github": is_admin or not any(p not in ("local", "generated") for p in providers),
        "can_upload_folder": is_admin or "local" not in providers,
        "can_open_admin": user is not None and user.role == UserRole.ADMIN,   # the same rule as require_admin
    }


@app.get("/access-keys")
async def list_access_keys(current_user: dict = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    """The user's keys for the MCP server, without the keys themselves."""
    return await list_keys(db, current_user["sub"])


@app.post("/access-keys")
async def create_access_key(request: AccessKeyRequest, current_user: dict = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    """Make a key. This reply is the only place it is ever shown."""
    key, details = await create_key(db, current_user["sub"], request.name)
    return JSONResponse({"key": key, **details}, headers={"Cache-Control": "no-store"})


@app.delete("/access-keys/{key_id}")
async def delete_access_key(key_id: str, current_user: dict = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    """Delete a key. It stops working at once."""
    if not await delete_key(db, current_user["sub"], key_id):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Key not found")
    return {"deleted": key_id}


# =========================
# Projects Endpoints
# =========================

@app.post("/projects", response_model=dict)
# @limiter.limit(RATE_LIMITS["api"])  # TEMPORARILY DISABLED FOR TESTING
async def create_project(
    request: Request,
    project: ProjectCreate,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """Create a new project."""
    # Enforce limit of 1 project for non-admin users to prevent API key exhaustion
    user_email = current_user.get("email", "").lower()
    db_user = None
    if user_email not in ADMIN_EMAILS:
        await one_at_a_time(db, current_user["sub"])
        result = await db.execute(select(User).where(User.id == current_user["sub"]))
        db_user = result.scalar_one_or_none()
        if db_user and db_user.projects_created_count >= 1:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Limit exceeded: Non-admin users are only allowed to create 1 project."
            )
            
    project_id = str(uuid.uuid4())
    
    db_project = Project(
        id=project_id,
        user_id=current_user["sub"],
        name=project.name,
        description=project.description,
        prompt=project.prompt,
        files={},
        status=ProjectStatus.PENDING
    )
    
    db.add(db_project)
    
    # Increment projects_created_count on the user object
    if user_email not in ADMIN_EMAILS and db_user:
        db_user.projects_created_count += 1
        db.add(db_user)
        
    await db.commit()
    await db.refresh(db_project)
    
    return {
        "id": db_project.id,
        "name": db_project.name,
        "description": db_project.description,
        "prompt": db_project.prompt,
        "status": db_project.status,
        "created_at": db_project.created_at.isoformat()
    }


@app.get("/projects", response_model=List[dict])
async def list_projects(
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """List all projects for the current user."""
    result = await db.execute(
        # Only what the list shows: a row's `files` holds the whole project
        select(Project.id, Project.name, Project.description, Project.status, Project.created_at, Project.updated_at)
        .where(Project.user_id == current_user["sub"]).order_by(Project.created_at.desc())
    )
    projects = result.all()
    
    return [
        {
            "id": p.id,
            "name": p.name,
            "description": p.description,
            "status": p.status,
            "created_at": p.created_at.isoformat(),
            "updated_at": p.updated_at.isoformat() if p.updated_at else None
        }
        for p in projects
    ]


@app.get("/projects/{project_id}", response_model=dict)
async def get_project(
    project_id: str,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """Get a specific project."""
    result = await db.execute(
        select(Project).where(
            Project.id == project_id,
            Project.user_id == current_user["sub"]
        )
    )
    project = result.scalar_one_or_none()
    
    if not project:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Project not found"
        )
    
    if project.status == ProjectStatus.IN_PROGRESS and _build_died(project):
        project.status, project.error_message = ProjectStatus.FAILED, "This build took too long and was stopped. Please try again."
        await db.commit()
        await db.refresh(project)

    return {
        "id": project.id,
        "name": project.name,
        "description": project.description,
        "prompt": project.prompt,
        "files": project.files,
        "status": project.status,
        "error_message": project.error_message,
        "integration_fixes": project.integration_fixes,
        "created_at": project.created_at.isoformat(),
        "updated_at": project.updated_at.isoformat() if project.updated_at else None,
        "started_at": project.started_at.isoformat() if project.started_at else None,
        "completed_at": project.completed_at.isoformat() if project.completed_at else None,
        "repository_id": await _live_project_repo_id(db, project, current_user["sub"]),
        "can_edit_prompt": _may_edit_prompt(project, current_user),
    }


def _may_edit_prompt(project: Project, current_user: dict) -> bool:
    return project.prompt_edits < 1 or current_user.get("email", "").lower() in ADMIN_EMAILS


def _build_died(project: Project) -> bool:
    return project.started_at is not None and datetime.now(timezone.utc) - project.started_at > BUILD_TIMEOUT


async def _claim_build(db: AsyncSession, project_id: str, prompt: str, current_user: dict) -> None:
    """Mark a project as being built from `prompt`, saving the prompt if it was edited. The caller commits, so nothing
    changes (and no edit is used up) unless the build really starts."""
    project = (await db.execute(select(Project).where(Project.id == project_id).with_for_update())).scalar_one()
    if project.status == ProjectStatus.IN_PROGRESS and not _build_died(project):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="This project is already being built.")
    if prompt.strip() != project.prompt.strip():
        if not _may_edit_prompt(project, current_user):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="The prompt of this project can no longer be changed.")
        project.prompt = prompt
        project.prompt_edits += 1
    project.status = ProjectStatus.IN_PROGRESS
    project.error_message = None
    project.started_at = datetime.now(timezone.utc)


async def _live_project_repo_id(db: AsyncSession, project: Project, user_id: str) -> Optional[str]:
    """The repo made from this project, or None if there isn't one or it has since been deleted."""
    if not project.repository_id:
        return None
    result = await db.execute(
        select(Repository.id).where(Repository.id == project.repository_id, Repository.user_id == user_id)
    )
    return result.scalar_one_or_none()


def _write_project_files(root: str, files: dict) -> dict:
    """Write a generated project's files under `root`; returns the {path: content} actually written."""
    real_root = os.path.realpath(root)
    written = {}
    for rel, content in (files or {}).items():
        if content is None:
            continue
        rel = rel.replace("\\", "/").lstrip("/")
        full = os.path.realpath(os.path.join(real_root, rel))
        if os.path.commonpath([real_root, full]) != real_root:
            continue                                   # never write outside the repo folder
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "w", encoding="utf-8", newline="") as f:
            f.write(content)
        written[rel] = content
    return written


@app.post("/projects/{project_id}/repository")
async def open_project_as_repository(
    project_id: str,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """Copy a generated project into a new repository so it can be indexed, asked about and edited.

    The project itself is left as it is. Calling this again returns the same repository instead of
    making another one (`created: false`); if that repository was deleted, a new one is made.
    Generated repositories don't count toward the local/GitHub repository limits: there is at
    most one per project.
    """
    result = await db.execute(
        select(Project).where(Project.id == project_id, Project.user_id == current_user["sub"])
    )
    project = result.scalar_one_or_none()
    if not project:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Project not found")

    existing = await _live_project_repo_id(db, project, current_user["sub"])
    if existing:
        return {"repository_id": existing, "created": False}

    if project.status != ProjectStatus.COMPLETED or not any(v is not None for v in (project.files or {}).values()):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Only a completed project with files can be opened as a repository",
        )

    repo_id = str(uuid.uuid4())
    local_path = os.path.join("temp_repos", f"generated_{repo_id}")
    written = await asyncio.to_thread(_write_project_files, local_path, project.files)

    repository = Repository(
        id=repo_id,
        user_id=current_user["sub"],
        name=project.name,
        local_path=local_path,
        provider="generated",
        collection_name=f"repo_{repo_id.replace('-', '_')}",
        is_indexed=False,
        files=written,                 # snapshot, so the repo survives an ephemeral disk wipe
    )
    db.add(repository)
    project.repository_id = repo_id
    await db.commit()
    return {"repository_id": repo_id, "created": True}


@app.patch("/projects/{project_id}")
async def rename_project(
    project_id: str,
    request: RenameRequest,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """Rename a project. A repository made from it keeps its own name."""
    renamed = await db.execute(
        update(Project).where(Project.id == project_id, Project.user_id == current_user["sub"]).values(name=request.name)
    )
    await db.commit()
    if not renamed.rowcount:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Project not found")
    return {"name": request.name}


@app.delete("/projects/{project_id}")
async def delete_project(
    project_id: str,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """Delete a project."""
    logger.info(f"Delete request for project: {project_id}")

    result = await db.execute(
        select(Project).where(
            Project.id == project_id,
            Project.user_id == current_user["sub"]
        )
    )
    project = result.scalar_one_or_none()

    if not project:
        logger.warning(f"Project not found: {project_id}")
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Project not found"
        )

    logger.info(f"Deleting project: {project.name}")

    try:
        # First its sessions: they reference it
        await delete_sessions(db, Session.project_id == project_id)
        await db.commit()

        # Now delete the project
        await db.delete(project)
        await db.commit()

        logger.info(f"Project deleted successfully: {project_id}")
        return {"message": "Project deleted successfully"}
    except Exception as e:
        logger.error(f"Error deleting project: {e}", exc_info=True)
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Could not delete the project. Please try again."
        )


@app.get("/projects/{project_id}/download")
async def download_project(
    project_id: str,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """Download project files as a ZIP file."""
    from backend.repo_zip import zip_filename

    result = await db.execute(
        select(Project).where(
            Project.id == project_id,
            Project.user_id == current_user["sub"]
        )
    )
    project = result.scalar_one_or_none()
    
    if not project:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Project not found"
        )
    
    if not project.files:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Project has no files to download"
        )
    
    # Create a ZIP file in memory
    zip_buffer = io.BytesIO()
    
    with zipfile.ZipFile(zip_buffer, 'w', zipfile.ZIP_DEFLATED) as zip_file:
        for file_path, file_content in project.files.items():
            if file_content is not None:
                # Add file to ZIP with the proper path structure
                zip_file.writestr(file_path, file_content)
    
    zip_buffer.seek(0)
    
    # Return the ZIP file as a StreamingResponse
    return StreamingResponse(
        io.BytesIO(zip_buffer.getvalue()),
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="{zip_filename(project.name + "-project")}"'
        }
    )


# =========================
# Repositories Endpoints
# =========================

async def _check_may_add(db: AsyncSession, current_user: dict, provider: Literal["github", "local"]) -> None:
    """Refuse another repository over the account's limit, or when there is no room left for its code."""
    if current_user.get("email", "").lower() not in ADMIN_EMAILS:
        providers = (await db.execute(select(Repository.provider).where(Repository.user_id == current_user["sub"]))).scalars().all()
        if provider == "local" and "local" in providers:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Limit exceeded: Non-admin users are only allowed 1 local repository upload.")
        if provider == "github" and any(p not in ("local", "generated") for p in providers):
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Limit exceeded: Non-admin users are only allowed 1 GitHub repository.")
    if await code_is_full(db):
        raise HTTPException(status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, CODE_FULL)   # the page shows 4xx messages


@app.post("/repositories", response_model=dict)
# @limiter.limit(RATE_LIMITS["api"])  # TEMPORARILY DISABLED FOR TESTING
async def create_repository(
    request: Request,
    repository: RepositoryCreate,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """Create a new repository."""
    if not GITHUB_REPO_URL.fullmatch(repository.url or ""):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Please enter a GitHub repository URL, like https://github.com/username/repository."
        )

    await one_at_a_time(db, current_user["sub"])
    await _check_may_add(db, current_user, "github")

    repo_id = str(uuid.uuid4())
    collection_name = f"repo_{repo_id.replace('-', '_')}"
    
    db_repo = Repository(
        id=repo_id,
        user_id=current_user["sub"],
        name=repository.name,
        url=repository.url,
        provider="github",
        collection_name=collection_name,
        is_indexed=False
    )
    
    db.add(db_repo)
    await db.commit()
    await db.refresh(db_repo)
    
    return {
        "id": db_repo.id,
        "name": db_repo.name,
        "url": db_repo.url,
        "provider": db_repo.provider,
        "collection_name": db_repo.collection_name,
        "is_indexed": db_repo.is_indexed,
        "created_at": db_repo.created_at.isoformat()
    }


@app.get("/repositories", response_model=List[dict])
async def list_repositories(
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """List all repositories for the current user."""
    # files_count is 0 until a repository is indexed; count the saved files then, inside the database.
    saved_files = select(func.count()).select_from(func.json_object_keys(Repository.files).alias()).correlate(Repository)
    files_count = case(
        (Repository.files_count > 0, Repository.files_count),
        (func.json_typeof(Repository.files) == "object", saved_files.scalar_subquery()),
        else_=0,
    )
    result = await db.execute(
        # Only what the list shows: a row's `files` holds the whole repository
        select(Repository.id, Repository.name, Repository.url, Repository.provider, Repository.collection_name,
               Repository.is_indexed, Repository.chunks_count, Repository.created_at, Repository.last_indexed_at,
               files_count.label("files_count"))
        .where(Repository.user_id == current_user["sub"]).order_by(Repository.created_at.desc())
    )
    repositories = result.all()
    
    return [
        {
            "id": r.id,
            "name": r.name,
            "url": r.url,
            "provider": r.provider,
            "collection_name": r.collection_name,
            "is_indexed": r.is_indexed,
            "files_count": r.files_count,
            "chunks_count": r.chunks_count,
            "created_at": r.created_at.isoformat(),
            "last_indexed_at": r.last_indexed_at.isoformat() if r.last_indexed_at else None
        }
        for r in repositories
    ]


@app.get("/repositories/{repository_id}", response_model=dict)
async def get_repository(
    repository_id: str,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """Get a specific repository."""
    result = await db.execute(
        select(Repository).where(
            Repository.id == repository_id,
            Repository.user_id == current_user["sub"]
        )
    )
    repository = result.scalar_one_or_none()
    
    if not repository:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Repository not found"
        )
    
    # Get files structure if repository is local, showing the same files the scanner indexes
    await restore_repository(db, repository)

    files = {}
    if repository.local_path and os.path.exists(repository.local_path):
        try:
            for root, dirs, filenames in os.walk(repository.local_path):
                # Filter out ignored directories
                dirs[:] = [d for d in dirs if d not in IGNORE_DIRS]
                
                for filename in filenames:
                    # Skip hidden files
                    if filename.startswith('.'):
                        continue
                    
                    file_path = os.path.join(root, filename)
                    if not is_own_file(Path(file_path), Path(repository.local_path)):
                        continue
                    relative_path = os.path.relpath(file_path, repository.local_path).replace(os.sep, "/")
                    
                    # Check if file extension is supported
                    if language_of(filename) is None:
                        continue
                    
                    try:
                        with open(file_path, 'r', encoding='utf-8') as f:
                            files[relative_path] = f.read()
                    except Exception as e:
                        # Skip files that can't be read as text
                        files[relative_path] = None
        except Exception as e:
            logger.error(f"Error reading repository files: {e}")

        # The walk above only lists indexable extensions, so a file the agent created or
        # edited with another one (todo.txt, a .cc file) never showed up, though it's on
        # disk. Those files are recorded in `repository.files`; list them too, from disk.
        listed = {p.replace("\\", "/") for p in files}
        for rel in repository.files or {}:
            full = os.path.join(repository.local_path, rel)
            if rel in listed or not is_own_file(Path(full), Path(repository.local_path)):
                continue
            try:
                with open(full, "r", encoding="utf-8") as f:
                    files[rel] = f.read()
            except Exception:
                files[rel] = None

    return {
        "id": repository.id,
        "name": repository.name,
        "url": repository.url,
        "local_path": repository.local_path,
        "provider": repository.provider,
        "collection_name": repository.collection_name,
        "is_indexed": repository.is_indexed,
        "files_count": repository.files_count or len(repository.files or {}),
        "chunks_count": repository.chunks_count,
        "created_at": repository.created_at.isoformat(),
        "updated_at": repository.updated_at.isoformat() if repository.updated_at else None,
        "last_indexed_at": repository.last_indexed_at.isoformat() if repository.last_indexed_at else None,
        "files": files,
        "not_saved": await files_left_out(db, repository.id),   # too large to keep: gone after the next restart
    }


@app.get("/repositories/{repository_id}/download")
async def download_repository(
    repository_id: str,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """Download the repository's current files (including edits not yet reviewed) as a ZIP.

    Built on demand into a temp file and streamed, so nothing is stored anywhere.
    """
    from backend.repo_zip import build_repo_zip, zip_filename, RepoZipEmpty, RepoZipTooLarge

    result = await db.execute(
        select(Repository).where(
            Repository.id == repository_id,
            Repository.user_id == current_user["sub"]
        )
    )
    repository = result.scalar_one_or_none()
    if not repository:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Repository not found")

    await restore_repository(db, repository)
    if not repository.local_path or not os.path.isdir(repository.local_path):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Repository has no files to download")

    try:
        zip_file, size = await asyncio.to_thread(build_repo_zip, repository.local_path)
    except RepoZipEmpty:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Repository has no files to download")
    except RepoZipTooLarge:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail="Repository is too large to download as a ZIP",
        )

    def stream():
        try:
            while chunk := zip_file.read(64 * 1024):
                yield chunk
        finally:
            zip_file.close()

    return StreamingResponse(
        stream(),
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="{zip_filename(repository.name)}"',
            "Content-Length": str(size),
        },
    )


indexing_repositories: set[str] = set()   # being indexed right now; two runs on one repository would mix up its index


async def _run_indexing_task(repository_id: str, session_id: str):
    """Resolve the repo on disk (rehydrate or clone) and index it into Qdrant.

    Runs as a background task for the same reason as `_run_generation_task`:
    cloning a repo and embedding every chunk routinely runs past Heroku's 30s
    HTTP router timeout (H12). Progress, completion and errors all reach the
    frontend over the WebSocket, which isn't subject to that timeout.

    The blocking git clone and whole-repo file reads are pushed onto threads -
    this coroutine shares the event loop with every other request (and with
    the WebSocket that reports its own progress), so it must not block it.
    """
    from agent.repository.service import (
        snapshot_repo_files,
        clone_github_repo,
        clone_dir_for,
    )
    from agent.repository.vector_store import count_chunks

    reporter = ProgressReporter(session_id)
    budget = collection_name = None

    async with async_session() as db:
        try:
            result = await db.execute(
                select(Repository).where(Repository.id == repository_id)
            )
            repository = result.scalar_one_or_none()
            if not repository:
                await reporter.error("Repository not found")
                return

            collection_name = repository.collection_name
            await restore_repository(db, repository)

            # Determine repo path - prioritize local path for local repos
            if repository.local_path:
                repo_path = repository.local_path
            elif repository.url:
                # Clone GitHub repositories to local path if needed
                if repository.url.startswith('http'):
                    local_repo_path = clone_dir_for(repository.id)
                    # Ensure temp_repos directory exists
                    os.makedirs("./temp_repos", exist_ok=True)
                    repo_path = await asyncio.to_thread(
                        clone_github_repo, repository.url, local_repo_path
                    )
                    logger.info(f"Cloned repository to: {repo_path}")
                    # Update the repository's local_path in the database
                    repository.local_path = repo_path
                    await db.commit()
                else:
                    repo_path = repository.url
            else:
                await reporter.error("Repository URL or local path must be provided")
                return

            budget = IndexBudget(repository.user_id, async_session)
            task_result = await task_manager.index_repository_task(
                session_id=session_id,
                repo_path=repo_path,
                collection_name=repository.collection_name,
                budget=budget,
            )

            if not task_result["success"]:
                # index_repository_task already reported the error over the socket.
                return

            repository.is_indexed = True
            repository.last_indexed_at = datetime.utcnow()
            repository.files = await asyncio.to_thread(snapshot_repo_files, repo_path)
            await save_other_files(db, repository.id, *await asyncio.to_thread(pack_other_files, repo_path, repository.files))
            # The task's stats are per-run under incremental indexing (a no-change
            # re-index reports 0), so take the totals from the snapshot and the
            # collection instead.
            repository.files_count = len(repository.files)
            total_chunks = await asyncio.to_thread(count_chunks, repository.collection_name)
            if total_chunks is not None:
                repository.chunks_count = total_chunks
            await db.commit()
            # Sent after the commit, so the page can read is_indexed straight away.
            await reporter.update(
                "complete", f"{repository.files_count} files, {repository.chunks_count or 0} chunks",
                progress=100,
            )

        except Exception as e:
            logger.error(f"Background indexing task failed: {e}", exc_info=True)
            await db.rollback()
            await reporter.error(_indexing_message(e))
        finally:
            indexing_repositories.discard(repository_id)
            manager.release_session(session_id)
            if collection_name:
                await drop_index_of_deleted(collection_name)
            if budget:
                await budget.settle()
            await save_usage(db)


@app.post("/repositories/{repository_id}/index")
async def index_repository_endpoint(
    repository_id: str,
    background_tasks: BackgroundTasks,
    session_id: str = Query(**SESSION_ID),
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """Schedule repository indexing and return immediately.

    Ownership is verified synchronously; the clone + embed itself runs in the
    background (see `_run_indexing_task`) and reports over the WebSocket.
    """
    result = await db.execute(
        select(Repository).where(
            Repository.id == repository_id,
            Repository.user_id == current_user["sub"]
        )
    )
    repository = result.scalar_one_or_none()

    if not repository:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Repository not found"
        )

    if not manager.claim_session(session_id, current_user["sub"]):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="That session is already in use")
    if repository_id in indexing_repositories:
        manager.release_session(session_id)
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This repository is already being indexed. Reload the page in a minute."
        )
    indexing_repositories.add(repository_id)

    background_tasks.add_task(
        _run_indexing_task,
        repository_id=repository_id,
        session_id=session_id
    )

    return {
        "session_id": session_id,
        "repository_id": repository_id,
        "status": "processing"
    }


@app.patch("/repositories/{repository_id}")
async def rename_repository(
    repository_id: str,
    request: RenameRequest,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """Rename a repository here. Its folder and index are named by id, so nothing else changes."""
    renamed = await db.execute(
        update(Repository).where(Repository.id == repository_id, Repository.user_id == current_user["sub"]).values(name=request.name)
    )
    await db.commit()
    if not renamed.rowcount:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Repository not found")
    return {"name": request.name}


@app.delete("/repositories/{repository_id}")
async def delete_repository(
    repository_id: str,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """Delete a repository."""
    logger.info(f"Delete request for repository: {repository_id} by user: {current_user['sub']}")

    result = await db.execute(
        select(Repository).where(
            Repository.id == repository_id,
            Repository.user_id == current_user["sub"]
        )
    )
    repository = result.scalar_one_or_none()

    if not repository:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Repository not found"
        )

    logger.info(f"Deleting repository: {repository.name} (local_path={repository.local_path}, collection={repository.collection_name})")

    try:
        # First its sessions: they reference it
        await delete_sessions(db, Session.repository_id == repository_id)
        await db.commit()

        # The row and a note to delete its index go together, so the index can't be forgotten
        name, folder = repository.collection_name, repository.local_path
        await db.execute(insert(DeletedIndex).values(collection_name=name).on_conflict_do_nothing())
        await db.delete(repository)
        await db.commit()

        await remove_deleted_indexes()
        try:
            await asyncio.to_thread(_remove_repository_folder, repository_id, folder)
        except Exception as e:
            logger.warning(f"Failed to delete the files of repository {repository_id}: {e}", exc_info=True)

        logger.info("Repository deleted successfully")

        return {"message": "Repository deleted successfully"}
    except Exception as e:
        logger.error(f"Error deleting repository: {e}", exc_info=True)
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Could not delete the repository. Please try again."
        )


@app.post("/upload-folder")
async def upload_folder(
    request: Request,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """Upload a local folder and create a repository."""
    await _check_may_add(db, current_user, "local")   # again below, when it is saved: this one is so nothing is sent in vain

    # Read by hand rather than as parameters, so an oversized upload is refused before it is received.
    too_large = HTTPException(
        status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
        detail=f"This folder is too large. The limit is {MAX_UPLOAD_FILES:,} files and {MAX_UPLOAD_BYTES / 1024 ** 2:g} MB."
    )
    size = request.headers.get("content-length", "")
    if not size.isdigit():
        raise HTTPException(status_code=status.HTTP_411_LENGTH_REQUIRED, detail="Upload size missing")
    if int(size) > MAX_UPLOAD_BYTES + MAX_UPLOAD_FILES * 1024:   # each file adds up to about 1 KB of headers
        raise too_large
    form = await request.form(max_files=MAX_UPLOAD_FILES + 1)
    files = [f for f in form.getlist("files") if not isinstance(f, str)]
    repository_name = form.get("repository_name")
    if not files or not isinstance(repository_name, str) or not repository_name:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Choose a folder and a repository name")
    if len(files) > MAX_UPLOAD_FILES or sum(f.size or 0 for f in files) > MAX_UPLOAD_BYTES:
        raise too_large

    # Create a permanent directory to store uploaded files. Named by id: the repository name comes from the user.
    repo_id = str(uuid.uuid4())
    upload_dir = os.path.join("uploaded_repos", repo_id)
    os.makedirs(upload_dir, exist_ok=True)
    
    try:
        # Process uploaded files
        for file in files:
            # file.filename is the webkitRelativePath: "folder-name/subdir/file.css"
            # Strip the leading folder component so files land directly in upload_dir
            path_parts = file.filename.replace('\\', '/').split('/')
            relative_path = '/'.join(path_parts[1:]) if len(path_parts) > 1 else file.filename
            
            # Construct the file path without the top-level folder prefix
            file_path = os.path.join(upload_dir, relative_path)
            if Path(upload_dir).resolve() not in Path(file_path).resolve().parents:
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Invalid file path: {file.filename}")
            
            # Create directories if needed
            file_dir = os.path.dirname(file_path)
            if file_dir:
                os.makedirs(file_dir, exist_ok=True)
            
            # Write the file content
            with open(file_path, 'wb') as f:
                content = await file.read()
                f.write(content)
        
        # Create repository record
        collection_name = f"repo_{repo_id.replace('-', '_')}"

        # Snapshot file contents into the DB immediately so the repo can be
        # rehydrated from `repository.files` even if the dyno restarts before
        # the user triggers indexing (Heroku wipes the ephemeral filesystem on
        # every restart, so we can't rely solely on the on-disk copy).
        from agent.repository.service import snapshot_repo_files
        files_snapshot = await asyncio.to_thread(snapshot_repo_files, upload_dir)

        repository = Repository(
            id=repo_id,
            user_id=current_user["sub"],
            name=repository_name,
            local_path=upload_dir,
            provider="local",
            collection_name=collection_name,
            is_indexed=False,
            files=files_snapshot,
        )
        
        await one_at_a_time(db, current_user["sub"])
        await _check_may_add(db, current_user, "local")
        db.add(repository)
        await db.flush()
        await save_other_files(db, repo_id, *await asyncio.to_thread(pack_other_files, upload_dir, files_snapshot))
        await db.commit()
        await db.refresh(repository)
        
        return {
            "success": True,
            "repository_id": repository.id,
            "local_path": upload_dir,
            "files_count": len(files),
            "message": "Folder uploaded successfully"
        }
        
    except HTTPException:
        shutil.rmtree(upload_dir, ignore_errors=True)
        raise
    except Exception as e:
        logger.error(f"Folder upload failed: {e}", exc_info=True)
        shutil.rmtree(upload_dir, ignore_errors=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Could not save the folder. Please try again."
        )


restore_locks: Dict[str, asyncio.Lock] = defaultdict(asyncio.Lock)


async def restore_repository(db: AsyncSession, repository: Repository) -> Optional[str]:
    """Put the repository's files back on disk if a restart wiped them; returns the folder. One request at a time per
    repository, so none can see it half restored."""
    from agent.repository.service import ensure_repo_on_disk, is_repo_on_disk

    async with restore_locks[repository.id]:
        if await asyncio.to_thread(is_repo_on_disk, repository.local_path):
            return repository.local_path
        path = await asyncio.to_thread(
            ensure_repo_on_disk, repository.local_path, repository.files, repository.id, await load_other_files(db, repository.id)
        )
    if path != repository.local_path:
        repository.local_path = path
        await db.commit()
        await db.refresh(repository)   # the commit expired updated_at, which some callers read
    return path


# =========================
# Chat Endpoints
# =========================

# Every page keeps a socket open at /ws/chats; a change made in one browser is announced on it to the user's others.
CHATS_CHANNEL = "chats"


async def _own_repository(repository_id: str, current_user: dict, db: AsyncSession) -> str:
    owned = (await db.execute(select(Repository.id).where(
        Repository.id == repository_id, Repository.user_id == current_user["sub"]))).scalar_one_or_none()
    if owned is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Repository not found")
    return owned


async def _announce_chat(user_id: str, repository_id: str, chat_id: str, origin: Optional[str]) -> None:
    await manager.send_to_user(user_id, CHATS_CHANNEL, {
        "type": "chat_changed", "repository_id": repository_id, "chat_id": chat_id, "origin": origin,
    })


@app.get("/chats/recent")
async def list_recent_chats(current_user: dict = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    """The user's latest chats across all their repositories, for the dashboard."""
    return await recent_chats(db, user_id=current_user["sub"])


@app.get("/repositories/{repository_id}/chats")
async def list_repository_chats(
    repository_id: str,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """The user's chats about a repository, newest first, without their messages."""
    await _own_repository(repository_id, current_user, db)
    return await list_chats(db, user_id=current_user["sub"], repository_id=repository_id)


@app.get("/repositories/{repository_id}/chats/{chat_id}")
async def get_repository_chat(
    repository_id: str,
    chat_id: str,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    chat = await get_chat(db, chat_id=chat_id, user_id=current_user["sub"], repository_id=repository_id)
    if chat is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Chat not found")
    return {"id": chat.id, "title": chat.title, "messages": chat.messages, "updatedAt": chat.updated_at.isoformat()}


@app.put("/repositories/{repository_id}/chats/{chat_id}")
async def save_repository_chat(
    http_request: Request,
    repository_id: str,
    chat_id: str,
    request: ChatSaveRequest,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """Add or update messages in a chat, creating it on the first save."""
    if len(await http_request.body()) > MAX_CHAT_SAVE_BYTES:
        raise HTTPException(status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, detail="This message is too large to save")
    await _own_repository(repository_id, current_user, db)
    saved = await save_chat(
        db, chat_id=chat_id, user_id=current_user["sub"], repository_id=repository_id,
        title=request.title, messages=[m.model_dump() for m in request.messages],
    )
    if not saved:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Chat not found")
    await _announce_chat(current_user["sub"], repository_id, chat_id, request.origin)
    return {"saved": True}


@app.patch("/repositories/{repository_id}/chats/{chat_id}")
async def rename_repository_chat(
    repository_id: str,
    chat_id: str,
    request: ChatRenameRequest,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    if not await rename_chat(db, chat_id=chat_id, user_id=current_user["sub"], repository_id=repository_id, title=request.title):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Chat not found")
    await _announce_chat(current_user["sub"], repository_id, chat_id, request.origin)
    return {"title": request.title}


@app.delete("/repositories/{repository_id}/chats/{chat_id}")
async def delete_repository_chat(
    repository_id: str,
    chat_id: str,
    origin: Optional[str] = None,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    await delete_chat(db, chat_id=chat_id, user_id=current_user["sub"], repository_id=repository_id)
    await _announce_chat(current_user["sub"], repository_id, chat_id, origin)
    return {"deleted": True}


# =========================
# Generation Endpoints
# =========================

async def drop_index_of_deleted(collection_name: str) -> None:
    """After indexing: if the repository was deleted meanwhile, its index has just been made again. Remove it. Never raises."""
    try:
        async with async_session() as db:
            if (await db.execute(select(Repository.id).where(Repository.collection_name == collection_name))).first():
                return
            await db.execute(insert(DeletedIndex).values(collection_name=collection_name).on_conflict_do_nothing())
            await db.commit()
        await remove_deleted_indexes()
    except Exception as e:
        logger.error(f"Could not check for a leftover index {collection_name!r}: {e}", exc_info=True)


async def remove_deleted_indexes() -> None:
    """Delete the indexes of deleted repositories. One that can't be deleted now stays listed, and is tried again the next
    time a repository is deleted and at every start (Heroku restarts the server daily). Never raises."""
    from agent.repository.vector_store import delete_index
    try:
        async with async_session() as db:
            for name in (await db.execute(select(DeletedIndex.collection_name))).scalars().all():
                try:
                    await asyncio.to_thread(delete_index, name)
                except Exception as e:
                    logger.warning(f"The index {name} of a deleted repository can't be deleted yet: {e}")
                    continue
                await db.execute(delete(DeletedIndex).where(DeletedIndex.collection_name == name))
                await db.commit()
    except Exception as e:
        logger.error(f"Could not remove the indexes of deleted repositories: {e}", exc_info=True)


def _remove_repository_folder(repository_id: str, path: Optional[str]) -> None:
    """Delete a repository's files from the disk. Only its own folder: older rows may hold any path."""
    from agent.repository.service import _remove_read_only
    if not path or not os.path.isdir(path):
        return
    folder = Path(path).resolve()
    uploaded, temporary = Path("uploaded_repos").resolve(), Path("temp_repos").resolve()
    if uploaded in folder.parents or (folder.parent == temporary and folder.name in (repository_id, f"generated_{repository_id}")):
        shutil.rmtree(folder, onerror=_remove_read_only)
        logger.info(f"Deleted the files of repository {repository_id}")


async def refresh_repository_index(repo_path: Optional[str], collection_name: Optional[str]) -> None:
    """Bring a repository's search index in line with its files on disk, after an edit run wrote them or a review
    restored or hand-edited them. Without this, Q&A and the edit planner kept retrieving the code as it was before the
    edit (seen live: Ask mode still reported the old button colour after the change was accepted). Incremental: only
    changed files are re-embedded. Never raises - a failed refresh must not break the run or the review."""
    if not repo_path or not collection_name:
        return
    try:
        await asyncio.to_thread(index_repository, repo_path, collection_name, budget=RefreshBudget())
    except Exception as e:
        logger.warning(f"Search index refresh failed for {collection_name!r}: {e}")
    finally:
        await drop_index_of_deleted(collection_name)


# One lock per repository: an edit and the re-indexing after it finish before the next edit on that repository starts.
# A second one (from another tab or browser) waits its turn, then works from the files the first one left.
edit_locks: Dict[str, asyncio.Lock] = defaultdict(asyncio.Lock)

# A review (accept/reject) and an edit both change files and then save the repository's whole list of them: at the same
# time, one would undo the other. Reviews take turns; none happens while a run is writing.
review_locks: Dict[str, asyncio.Lock] = defaultdict(asyncio.Lock)
repositories_being_edited: set[str] = set()


async def _run_generation_task(
    mode: SessionMode,
    session_id: str,
    prompt: str,
    project_root: str,
    project_id: Optional[str],
    repository_id: Optional[str],
    repo_path: Optional[str],
    collection_name: Optional[str],
    recursion_limit: int,
    history: str = "",
    previous_question: str = "",
    files_named: Optional[list] = None,
):
    """Run the agent pipeline and persist its result. Executed as a FastAPI
    background task (after the /generate response is already sent) because
    these pipelines regularly run past Heroku's 30s HTTP router timeout
    (H12) - the caller must not await this inline. Uses its own DB session
    since the request-scoped one is gone by the time this runs. The actual
    answer/result reaches the frontend via the WebSocket `complete` event
    (see websocket_manager.ProgressReporter), which isn't subject to the
    HTTP router timeout."""
    async with async_session() as db:
        try:
            if mode == SessionMode.GENERATION:
                task_result = await task_manager.execute_project_generation(
                    session_id=session_id,
                    user_prompt=prompt,
                    project_root=project_root,
                    recursion_limit=recursion_limit
                )

                if project_id:
                    result = await db.execute(
                        select(Project).where(Project.id == project_id)
                    )
                    project = result.scalar_one_or_none()
                    if project:
                        if task_result["success"]:
                            project.files = task_result["files"]
                            project.status = ProjectStatus.COMPLETED
                            project.integration_fixes = task_result.get("integration_fixes", 0)
                            project.error_message = task_result.get("note")   # shown under the finished build
                            project.completed_at = datetime.now(timezone.utc)
                        else:
                            project.status = ProjectStatus.FAILED
                            project.error_message = task_result["user_message"]   # the raw error stays in the run store
                        await db.commit()

            elif mode == SessionMode.EDITING:
                if edit_locks[repository_id].locked():
                    await manager.broadcast_progress(session_id, step="progress", message="Waiting for the edit before this one to finish")
                async with edit_locks[repository_id]:
                    async with review_locks[repository_id]:
                        repositories_being_edited.add(repository_id)
                    try:
                        task_result = await task_manager.execute_repository_editing(
                            session_id=session_id,
                            user_prompt=prompt,
                            repo_path=repo_path,
                            collection_name=collection_name,
                            recursion_limit=recursion_limit
                        )

                        # Persist edited file contents so they survive a disk wipe even if a
                        # full re-index never runs again before the next restart.
                        if task_result.get("success") and task_result.get("edited_files") and repository_id:
                            result = await db.execute(
                                select(Repository).where(Repository.id == repository_id)
                            )
                            repository = result.scalar_one_or_none()
                            if repository:
                                repository.files = {**(repository.files or {}), **task_result["edited_files"]}
                                await db.commit()
                    finally:
                        repositories_being_edited.discard(repository_id)
                    # The run wrote to disk (the user already has the result): re-index so later questions see the new code.
                    if task_result.get("success") and task_result.get("edited_files"):
                        await refresh_repository_index(repo_path, collection_name)

            else:  # QUESTION_ANSWERING
                task_result = await task_manager.execute_question_answering(
                    session_id=session_id,
                    user_prompt=prompt,
                    repo_path=repo_path,
                    collection_name=collection_name,
                    recursion_limit=recursion_limit,
                    history=history,
                    previous_question=previous_question,
                    named_files=files_named,
                )

            # Keep what the run cost/did, for evaluation. Never raises (see run_store).
            run = await record_agent_run(
                db, session_id=session_id, mode=mode.value, prompt=prompt,
                task_result=task_result, provider=LLM_PROVIDER, model=MODEL_NAME,
            )

            result = await db.execute(select(Session).where(Session.id == session_id))
            db_session = result.scalar_one_or_none()
            if db_session:
                db_session.result = task_result
                db_session.is_active = False
                db_session.completed_at = datetime.utcnow()
                await db.commit()

            # §2.5 online evals: the user already has their result; grade a steady 1 in 10 runs. Never raises.
            # Not a redirect to Edit mode: it isn't an answer to grade.
            if run is not None and is_sampled(run.id) and not task_result.get("suggest_edit"):
                await grade_run(db, run.id, "sample")

        except Exception as e:
            logger.error(f"Background generation task failed: {e}", exc_info=True)
            await db.rollback()
            await end_failed_run(session_id, project_id if mode == SessionMode.GENERATION else None)
            await manager.broadcast_error(session_id, "Something went wrong. Please try again.")
        finally:
            manager.release_session(session_id)
            await save_usage(db)


async def _repository_folder(db: AsyncSession, repository: Repository) -> str:
    """The folder with the repository's files, put back or cloned if they aren't there."""
    path = await restore_repository(db, repository)
    if path:
        return path
    from agent.repository.service import clone_dir_for, clone_github_repo
    try:
        return await asyncio.to_thread(clone_github_repo, repository.url or "", clone_dir_for(repository.id))
    except Exception as e:
        logger.error(f"Failed to clone repository: {e}", exc_info=True)
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=_indexing_message(e))


@app.post("/generate")
async def start_generation(
    http_request: Request,
    request: GenerationRequest,
    background_tasks: BackgroundTasks,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """Start a generation task (project generation, repository editing, or question answering).
    Validates the request and resolves the repo/project path synchronously,
    then schedules the actual agent run as a background task and returns
    immediately - see `_run_generation_task` for why."""
    # §3.1 guardrails: refuse oversized requests, and cap each user's agent runs per hour/day (backend/guardrails.py).
    check_prompt(request.prompt)
    if request.mode == SessionMode.GENERATION and not request.project_id:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="A build needs a project")
    if request.mode != SessionMode.GENERATION and not request.repository_id:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Choose a repository first")
    await enforce_rate_limit(db, current_user["sub"])

    # Agents may only run on the user's own project or repository. Checked before anything is saved, because
    # `_run_generation_task` writes its result to the project or repository by id alone.
    for model, target_id in ((Project, request.project_id), (Repository, request.repository_id)):
        if target_id and not (await db.execute(
            select(model.id).where(model.id == target_id, model.user_id == current_user["sub"])
        )).scalar_one_or_none():
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"{model.__name__} not found")

    if request.mode == SessionMode.GENERATION and request.project_id:
        await _claim_build(db, request.project_id, request.prompt, current_user)

    # Use provided session_id or generate a new one
    session_id = request.session_id if request.session_id else str(uuid.uuid4())

    # Create session record
    db_session = Session(
        id=session_id,
        user_id=current_user["sub"],
        mode=request.mode,
        project_id=request.project_id,
        repository_id=request.repository_id,
        messages=[],
        is_active=True
    )

    db.add(db_session)
    await db.commit()

    project_root = repo_path = collection_name = None
    history = previous_question = ""
    files_named = None
    try:
        if request.mode == SessionMode.GENERATION:
            # Where the run writes. Named by the server: a run saves every file it finds in there to the user's project.
            # The run's own worker sets it as the root; setting it here repointed any run already writing.
            project_root = f"./generated_projects/{uuid.uuid4()}"
            os.makedirs(project_root)
        else:
            repository = (await db.execute(select(Repository).where(Repository.id == request.repository_id))).scalar_one()
            collection_name = repository.collection_name
            if request.mode == SessionMode.EDITING:   # a question only reads the search index and the saved files
                repo_path = await _repository_folder(db, repository)
            else:
                if request.chat_id:
                    chat = await get_chat(db, chat_id=request.chat_id, user_id=current_user["sub"], repository_id=request.repository_id)
                    if chat:
                        history, previous_question = recent_history(chat.messages)
                files_named = named_files(request.prompt, repository.files, previous_question)
    except Exception:
        await end_failed_run(session_id, request.project_id)
        raise

    # The new Session row above already proves the id is unused; this makes its frames go to this user only.
    manager.claim_session(session_id, current_user["sub"])
    background_tasks.add_task(
        _run_generation_task,
        mode=request.mode,
        session_id=session_id,
        prompt=request.prompt,
        project_root=project_root,
        project_id=request.project_id,
        repository_id=request.repository_id,
        repo_path=repo_path,
        collection_name=collection_name,
        recursion_limit=RECURSION_LIMIT,
        history=history,
        previous_question=previous_question,
        files_named=files_named,
    )

    return {
        "session_id": session_id,
        "mode": request.mode,
        "status": "processing"
    }


@app.get("/sessions/{session_id}")
async def get_session(
    session_id: str,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """Get session information."""
    result = await db.execute(
        select(Session).where(
            Session.id == session_id,
            Session.user_id == current_user["sub"]
        )
    )
    session = result.scalar_one_or_none()
    
    if not session:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Session not found"
        )

    result = session.result
    if result and result.get("user_message"):
        result = {**result, "error": result["user_message"]}   # the raw one can name our provider accounts
    
    return {
        "id": session.id,
        "mode": session.mode,
        "project_id": session.project_id,
        "repository_id": session.repository_id,
        "messages": session.messages,
        "result": result,
        "is_active": session.is_active,
        "created_at": session.created_at.isoformat(),
        "completed_at": session.completed_at.isoformat() if session.completed_at else None
    }


@app.get("/sessions")
async def list_sessions(
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    limit: int = 20
):
    """List recent sessions for the current user."""
    result = await db.execute(
        select(Session.id, Session.mode, Session.project_id, Session.repository_id, Session.is_active,
               Session.created_at, Session.completed_at)   # not `result`, which holds whole files
        .where(Session.user_id == current_user["sub"]).order_by(Session.created_at.desc()).limit(limit)
    )
    sessions = result.all()
    
    return [
        {
            "id": s.id,
            "mode": s.mode,
            "project_id": s.project_id,
            "repository_id": s.repository_id,
            "is_active": s.is_active,
            "created_at": s.created_at.isoformat(),
            "completed_at": s.completed_at.isoformat() if s.completed_at else None
        }
        for s in sessions
    ]


@app.post("/feedback")
async def submit_feedback(
    request: FeedbackRequest,
    background_tasks: BackgroundTasks,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """Rate (thumbs up/down) the answer or change a session produced. Rating again replaces the rating."""
    feedback = await save_feedback(
        db, session_id=request.session_id, user_id=current_user["sub"],
        rating=request.rating, comment=request.comment,
    )
    if feedback is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No finished run found for that session"
        )
    # §2.5: every thumbs-down gets graded by the judge, after the response is sent.
    if feedback.rating == "down" and ON_THUMBS_DOWN:
        background_tasks.add_task(grade_run_in_new_session, async_session, feedback.run_id, "thumbs_down")
    return {"run_id": feedback.run_id, "rating": feedback.rating}


async def require_admin(current_user: dict = Depends(get_current_user), db: AsyncSession = Depends(get_db)) -> dict:
    """Only users whose role is ADMIN (set directly in the database)."""
    user = await db.get(User, current_user["sub"])
    if user is None or user.role != UserRole.ADMIN:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Admins only")
    return current_user


@app.get("/admin/quota")
async def admin_quota(_admin: dict = Depends(require_admin), db: AsyncSession = Depends(get_db)):
    """What is left of today's embedding and LLM quotas, and when they come back."""
    return await quota_status(db)


@app.get("/admin/evals")
async def admin_evals(
    limit: int = Query(50, ge=1, le=200),
    _admin: dict = Depends(require_admin),
    db: AsyncSession = Depends(get_db)
):
    """§2.5 online evals: recent judge verdicts on real runs, plus a 7-day summary per mode."""
    rows = (await db.execute(
        select(EvalResult, AgentRun).join(AgentRun, AgentRun.id == EvalResult.run_id)
        .order_by(EvalResult.created_at.desc()).limit(limit)
    )).all()
    run_ids = [run.id for _, run in rows]
    ratings = {}
    if run_ids:
        for run_id, rating in (await db.execute(select(Feedback.run_id, Feedback.rating).where(Feedback.run_id.in_(run_ids)))).all():
            ratings[run_id] = rating

    since = datetime.utcnow() - timedelta(days=7)
    recent = (await db.execute(
        select(AgentRun.mode, EvalResult.score, EvalResult.passed)
        .join(AgentRun, AgentRun.id == EvalResult.run_id).where(EvalResult.created_at >= since)
    )).all()
    summary = []
    for mode in sorted({m for m, _, _ in recent}):
        judged = [(sc, ok) for m, sc, ok in recent if m == mode and ok is not None]
        summary.append({
            "mode": mode,
            "graded": sum(1 for m, _, _ in recent if m == mode),
            "judged": len(judged),
            "avg_score": round(sum(sc or 0 for sc, _ in judged) / len(judged), 3) if judged else None,
            "pass_rate": round(sum(1 for _, ok in judged if ok) / len(judged), 3) if judged else None,
        })

    return {
        "summary": summary,
        "items": [{
            "run_id": run.id, "graded_at": ev.created_at.isoformat() if ev.created_at else None,
            "mode": run.mode, "trigger": ev.trigger, "score": ev.score, "passed": ev.passed,
            "rationale": ev.rationale, "evaluator": ev.evaluator_name, "user_rating": ratings.get(run.id),
            "prompt": (run.user_prompt or "")[:300],
        } for ev, run in rows],
    }


@app.post("/repositories/{repository_id}/edits/{session_id}/resolve")
async def resolve_edits(
    repository_id: str,
    session_id: str,
    request: EditReviewRequest,
    background_tasks: BackgroundTasks,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """Accept or reject the files one editing run changed (rejecting restores the pre-edit content)."""
    async with review_locks[repository_id]:
        if repository_id in repositories_being_edited:   # a run takes minutes: don't wait for it
            raise HTTPException(status.HTTP_409_CONFLICT, "Another edit is running on this repository. Please try again when it has finished.")
        return await _resolve_edits(repository_id, session_id, request, background_tasks, current_user, db)


async def _resolve_edits(repository_id, session_id, request, background_tasks, current_user, db) -> dict:
    result = await db.execute(
        select(Session).where(
            Session.id == session_id,
            Session.user_id == current_user["sub"],
            Session.repository_id == repository_id,
        )
    )
    session = result.scalar_one_or_none()
    result = await db.execute(
        select(Repository).where(
            Repository.id == repository_id,
            Repository.user_id == current_user["sub"],
        )
    )
    repository = result.scalar_one_or_none()
    if not session or not repository or not (session.result or {}).get("edited_files"):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No edits found for that session")

    repo_path = await restore_repository(db, repository)
    outcome = await asyncio.to_thread(
        apply_review, repo_path, session.result, request.accept, request.reject, request.edited
    )

    # Reassign (don't mutate): JSON columns aren't change-tracked in place.
    session.result = {**session.result, "edit_review": outcome["review"]}
    files = dict(repository.files or {})
    for path, content in outcome["files"].items():
        if content is None:
            files.pop(path, None)
        else:
            files[path] = content
    repository.files = files
    await db.commit()
    if outcome["files"]:   # a reject restored a file or an accept wrote a hand edit: the index must follow the disk
        background_tasks.add_task(refresh_repository_index, repo_path, repository.collection_name)
    return {"review": outcome["review"], "conflicts": outcome["conflicts"]}


# =========================
# WebSocket Endpoint
# =========================

# Heroku's router drops WebSocket connections idle for ~55s with no traffic,
# so the server must send its own keepalive instead of relying on the client.
WS_PING_INTERVAL_SEC = 30
WS_AUTH_TIMEOUT_SEC = 10   # how long a new connection has to send its login token


@app.websocket("/ws/{session_id}")
async def websocket_endpoint(websocket: WebSocket, session_id: str):
    """WebSocket endpoint for real-time progress updates.

    The first message must be {"type": "auth", "token": <login token>}. Browsers can't set headers on a WebSocket,
    and a token in the URL would end up in the router's request logs."""
    await websocket.accept()
    try:
        first = await asyncio.wait_for(websocket.receive_json(), timeout=WS_AUTH_TIMEOUT_SEC)
        user_id = verify_token(first["token"])["sub"]
    except WebSocketDisconnect:
        return
    except Exception:   # no message in time, not JSON, no token, or an invalid or expired one
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
        return

    await manager.connect(websocket, session_id, user_id)

    try:
        while True:
            # Keep connection alive and handle incoming messages
            try:
                data = await asyncio.wait_for(websocket.receive_json(), timeout=WS_PING_INTERVAL_SEC)
            except asyncio.TimeoutError:
                # No client traffic within the interval - send a server-initiated ping
                await websocket.send_json({"type": "ping"})
                continue

            # Handle incoming messages if needed
            if data.get("type") == "ping":
                await websocket.send_json({"type": "pong"})

    except WebSocketDisconnect:
        manager.disconnect(websocket, session_id)


# Prometheus metrics: request-level histograms/counters plus the custom LLM
# token/cost/latency and agent-run counters registered in agent/observability.py
# (they share the default registry, so they show up on the same /metrics page).
# Called after all routes are registered so path templates are captured correctly.
def require_metrics_key(request: Request) -> None:
    """In production /metrics (traffic, AI usage, cost) needs `Authorization: Bearer <METRICS_TOKEN>`; it is off without one."""
    key = os.getenv("METRICS_TOKEN")
    sent = request.headers.get("authorization", "")
    if IN_PRODUCTION and not (key and hmac.compare_digest(sent.encode(), f"Bearer {key}".encode())):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Resource not found")


Instrumentator().instrument(app).expose(
    app, endpoint="/metrics", include_in_schema=False, dependencies=[Depends(require_metrics_key)])


# =========================
# Main Entry Point
# =========================

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=int(os.getenv("PORT", 8000)))