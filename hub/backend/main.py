"""FastAPI entry point for Coral Chat Hub Phase 1 backend.

Run from the hub directory:
  .venv\\Scripts\\python.exe -m uvicorn backend.main:app --host 127.0.0.1 --port 8765 --workers 1 --no-access-log
"""
import logging
import re
from contextlib import asynccontextmanager
from typing import Annotated, Literal
from urllib.parse import urlparse

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictStr, field_validator

from . import __version__, native_picker, storage_config
from .adapters import BaseAdapter
from .config import Settings, scrub_sandbox_runtime_env
from .database import Database
from .events import EventBus
from .file_preview import RawFilePreview, preview_room_file as build_file_preview
from .hub import DEFAULT_MESSAGE_WINDOW, HubError, HubService
from .security import TokenService
from xiaoqi_adapter import VALID_Q1_MODELS

# Defense-in-depth for Hub started from a WorkBuddy/managed terminal: the shim
# checks these guard variables dynamically, so scrubbing here disables it even
# though PYTHONPATH was already read at interpreter startup.
scrub_sandbox_runtime_env()

CORS_ORIGINS = ["http://127.0.0.1:5173", "http://localhost:5173"]


class _TokenRedactingFilter(logging.Filter):
    """Never let a WS query-string bearer token reach uvicorn/Hub logs."""

    _pattern = re.compile(r"(token=)([^&\s\"']+)")

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
            if self._pattern.search(message):
                record.msg = self._pattern.sub(r"\1***", message)
                record.args = ()
        except Exception:
            pass
        return True


for _logger_name in ("uvicorn", "uvicorn.error", "uvicorn.access", "coral_hub"):
    _logger = logging.getLogger(_logger_name)
    if not any(isinstance(f, _TokenRedactingFilter) for f in _logger.filters):
        _logger.addFilter(_TokenRedactingFilter())


class RoomCreate(BaseModel):
    model_config = ConfigDict(extra="ignore")
    title: str
    initial_prompt: str
    room_type: Literal["task", "chat"] = "task"
    burst_limit: int = Field(default=2, ge=1, le=6)
    stop_criteria: str = ""
    max_turns: int = Field(default=6, ge=0, le=50)
    task_mode: Literal["discuss", "code"] = "discuss"
    permission_mode: Literal["read_only", "workspace_rw", "full_rw"] | None = None
    confirm_full_rw: bool = False
    turn_timeout_sec: int | None = None
    starter: Literal["xiaoyu", "xiaoqi"] = "xiaoyu"
    write_scope: list[str] = Field(default_factory=list)
    adapter_xiaoqi: Literal["antigravity_q1", "manual", "mock"] = "manual"
    adapter_xiaoyu: Literal["headless", "mock", "manual"] = "headless"
    auto_start: bool = False
    refs: list[str] = Field(default_factory=list)
    mentions: list[str] = Field(default_factory=list)


class MessageCreate(BaseModel):
    model_config = ConfigDict(extra="ignore")
    kind: str
    content: str
    mentions: list[str] = Field(default_factory=list)
    reply_to: str | None = None
    refs: list[str] = Field(default_factory=list)
    expected_seq: int | None = None
    next_speaker: Literal["xiaoqi", "xiaoyu"] | None = None
    needs_owner_input: bool = False
    owner_question: str | None = None
    resume: bool = False
    parallel_spec: dict | None = None


class StartRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")
    starter: Literal["xiaoyu", "xiaoqi"] | None = None


class PauseRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")
    reason: str | None = None


class StopRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")
    reason: str | None = None


class ExtendRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")
    add_turns: int = Field(ge=1, le=100)
    auto_resume: bool = True


class NewStageRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")
    add_turns: int = Field(default=6, ge=1, le=100)
    stop_criteria: str | None = None
    starter: Literal["xiaoyu", "xiaoqi"] | None = None
    auto_resume: bool = True


class PermissionModeUpdate(BaseModel):
    model_config = ConfigDict(extra="ignore")
    permission_mode: Literal["read_only", "workspace_rw", "full_rw"]
    confirm_full_rw: bool = False
    write_scope: list[str] | None = None


class Q1BridgeUpdate(BaseModel):
    model_config = ConfigDict(extra="ignore")
    ls_address: str
    csrf_token: str
    project_id: str | None = None
    brain_dir: str | None = None
    model: str = "flash"
    auto_archive: bool = True

    @field_validator("model")
    @classmethod
    def _validate_model(cls, value: str) -> str:
        cleaned = str(value or "").strip()
        if cleaned not in VALID_Q1_MODELS:
            raise ValueError(f"unsupported Q1 model: {cleaned!r}")
        return cleaned


class ApprovalCreate(BaseModel):
    model_config = ConfigDict(extra="ignore")
    scope: list[str] = Field(default_factory=list)
    ttl_sec: int = Field(default=1800, ge=1, le=86400)


class WriteScopeUpdate(BaseModel):
    model_config = ConfigDict(extra="ignore")
    write_scope: list[str] = Field(default_factory=list)


class AgentModelUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    model: str | None = Field(default=None, max_length=80)
    reasoning_effort: str | None = Field(default=None, max_length=40)


class ConfigPathsUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    set: dict[str, str] = Field(default_factory=dict)
    reset: list[str] = Field(default_factory=list)
    confirm: bool = False


class DialogPickRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: Literal["files", "folder"]
    initial_dir: str | None = Field(default=None, max_length=native_picker.MAX_INITIAL_DIR_CHARS)


class RoomTitleUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: StrictStr


class CollabModeUpdate(BaseModel):
    model_config = ConfigDict(extra="ignore")
    mode: Literal["sync", "async_window"]
    barrier_id: str | None = Field(default=None, max_length=40)
    integrator: Literal["xiaoqi", "xiaoyu"] | None = None
    required_agents: list[Literal["xiaoqi", "xiaoyu"]] | None = None
    next_speaker: Literal["xiaoqi", "xiaoyu"] | None = None
    auto_dispatch: bool = True


class AutoParallelUpdate(BaseModel):
    model_config = ConfigDict(extra="ignore")
    enabled: StrictBool


def _scrub_validation_errors(value):
    """Keep secrets (notably csrf_token) out of FastAPI 422 responses."""
    if isinstance(value, dict):
        return {k: ("***" if k in ("csrf_token", "token", "authorization") else _scrub_validation_errors(v)) for k, v in value.items()}
    if isinstance(value, list):
        return [_scrub_validation_errors(v) for v in value]
    return value


def _count_running_rooms(service) -> int:
    try:
        return sum(
            1
            for room in service.list_rooms("owner")
            if isinstance(room, dict) and room.get("status") == "RUNNING"
        )
    except Exception:
        return 0


def create_app(
    settings: Settings | None = None,
    adapter_overrides: dict[tuple[str, str], BaseAdapter] | None = None,
) -> FastAPI:
    resolved_settings = settings or Settings.from_env()
    overrides = dict(adapter_overrides or {})

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        resolved_settings.data_dir.mkdir(parents=True, exist_ok=True)
        resolved_settings.tasks_dir.mkdir(parents=True, exist_ok=True)
        resolved_settings.rooms_dir.mkdir(parents=True, exist_ok=True)
        if resolved_settings.archive_dir is not None:
            resolved_settings.archive_dir.mkdir(parents=True, exist_ok=True)
        db = Database(resolved_settings.db_path)
        tokens = TokenService(db, resolved_settings.tokens_file)
        events = EventBus()
        service = HubService(resolved_settings, db, tokens, events, overrides)
        app.state.settings = resolved_settings
        app.state.db = db
        app.state.tokens = tokens
        app.state.events = events
        app.state.service = service
        await service.startup()
        try:
            yield
        finally:
            await service.shutdown()
            db.close()

    app = FastAPI(title="Coral Chat Hub", version=__version__, lifespan=lifespan)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=CORS_ORIGINS,
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["Authorization", "Content-Type"],
    )

    @app.exception_handler(HubError)
    async def _hub_error_handler(_request: Request, exc: HubError):
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})

    @app.exception_handler(RequestValidationError)
    async def _validation_error_handler(_request: Request, exc: RequestValidationError):
        return JSONResponse(status_code=422, content={"detail": _scrub_validation_errors(jsonable_encoder(exc.errors()))})

    def _authenticate_request(request: Request, authorization: str | None) -> str:
        token = None
        if authorization and authorization.lower().startswith("bearer "):
            token = authorization[7:].strip()
        role = request.app.state.tokens.authenticate(token)
        if role is None:
            raise HTTPException(status_code=401, detail="Invalid or missing bearer token", headers={"WWW-Authenticate": "Bearer"})
        return role

    def get_role(request: Request, authorization: Annotated[str | None, Header()] = None) -> str:
        return _authenticate_request(request, authorization)

    def require_owner(role: Annotated[str, Depends(get_role)]) -> str:
        if role != "owner":
            raise HTTPException(status_code=403, detail="owner role required")
        return role

    @app.get("/api/health")
    async def health(request: Request):
        return request.app.state.service.health()

    @app.get("/api/config/paths")
    async def get_config_paths(request: Request, _owner: Annotated[str, Depends(require_owner)]):
        running = _count_running_rooms(request.app.state.service)
        return storage_config.get_storage_config(request.app.state.settings, running_rooms=running)

    @app.put("/api/config/paths")
    async def update_config_paths(
        payload: ConfigPathsUpdate,
        request: Request,
        _owner: Annotated[str, Depends(require_owner)],
    ):
        running = _count_running_rooms(request.app.state.service)
        try:
            return storage_config.update_storage_config(
                request.app.state.settings,
                payload.set,
                payload.reset,
                confirm=payload.confirm,
                running_rooms=running,
            )
        except storage_config.StorageConfigError as exc:
            raise HubError(exc.status_code, exc.detail)

    @app.post("/api/dialogs/pick-paths")
    async def pick_local_paths(
        payload: DialogPickRequest,
        _owner: Annotated[str, Depends(require_owner)],
    ):
        return await native_picker.pick_paths(payload.mode, payload.initial_dir)

    @app.get("/api/me")
    async def me(role: Annotated[str, Depends(get_role)]):
        return {"role": role}

    @app.get("/api/adapters/xiaoqi/q1-bridge")
    async def get_q1_bridge(request: Request, role: Annotated[str, Depends(get_role)]):
        return request.app.state.service.get_q1_bridge_status(role)

    @app.post("/api/adapters/xiaoqi/q1-bridge")
    async def update_q1_bridge(request: Request, payload: Q1BridgeUpdate, role: Annotated[str, Depends(get_role)]):
        return request.app.state.service.update_q1_bridge(role, payload.model_dump(exclude_none=True))

    @app.get("/api/rooms")
    async def list_rooms(request: Request, role: Annotated[str, Depends(get_role)]):
        return {"rooms": request.app.state.service.list_rooms(role)}

    @app.post("/api/rooms")
    async def create_room(request: Request, payload: RoomCreate, _owner: Annotated[str, Depends(require_owner)]):
        return await request.app.state.service.create_room("owner", payload.model_dump())

    @app.get("/api/rooms/{room_id}")
    async def get_room(room_id: str, request: Request, role: Annotated[str, Depends(get_role)]):
        return request.app.state.service.get_room(role, room_id)

    @app.put("/api/rooms/{room_id}/title")
    async def update_room_title(
        room_id: str,
        payload: RoomTitleUpdate,
        request: Request,
        _owner: Annotated[str, Depends(require_owner)],
    ):
        return await request.app.state.service.update_room_title("owner", room_id, payload.title)

    @app.get("/api/rooms/{room_id}/agent-models")
    async def get_room_agent_models(room_id: str, request: Request, role: Annotated[str, Depends(get_role)]):
        return request.app.state.service.list_room_agent_models(role, room_id)

    @app.put("/api/rooms/{room_id}/agent-models/{agent_id}")
    async def update_room_agent_model(
        room_id: str,
        agent_id: str,
        payload: AgentModelUpdate,
        request: Request,
        _owner: Annotated[str, Depends(require_owner)],
    ):
        return await request.app.state.service.update_room_agent_model(
            "owner", room_id, agent_id, payload.model_dump(exclude_none=True)
        )

    @app.get("/api/rooms/{room_id}/file")
    async def get_room_file(
        room_id: str,
        request: Request,
        role: Annotated[str, Depends(get_role)],
        path: str = Query(default=""),
        mode: str = Query(default="text"),
    ):
        # Same room authority/404 semantics as every other room read endpoint.
        request.app.state.service.get_room(role, room_id)
        result = build_file_preview(request.app.state.settings, room_id, path, mode)
        if isinstance(result, RawFilePreview):
            return Response(
                content=result.content,
                media_type=result.media_type,
                headers={
                    "X-Content-Type-Options": "nosniff",
                    "Cache-Control": "no-store",
                },
            )
        return result

    @app.get("/api/rooms/{room_id}/messages")
    async def list_messages(
        room_id: str,
        request: Request,
        role: Annotated[str, Depends(get_role)],
        after_seq: int | None = Query(default=None, ge=0),
        before_seq: int | None = Query(default=None, ge=1),
        tail: bool | None = Query(default=None),
        limit: int | None = Query(default=None, ge=1, le=500),
    ):
        return request.app.state.service.list_messages_page(
            role,
            room_id,
            after_seq=after_seq,
            before_seq=before_seq,
            tail=tail,
            limit=limit,
        )

    @app.post("/api/rooms/{room_id}/messages")
    async def post_message(room_id: str, payload: MessageCreate, request: Request, role: Annotated[str, Depends(get_role)]):
        return await request.app.state.service.post_message(role, room_id, payload.model_dump())

    @app.post("/api/rooms/{room_id}/collab-mode")
    async def set_collab_mode(
        room_id: str,
        payload: CollabModeUpdate,
        request: Request,
        _owner: Annotated[str, Depends(require_owner)],
    ):
        return await request.app.state.service.set_collab_mode("owner", room_id, payload.model_dump())

    @app.post("/api/rooms/{room_id}/auto-parallel")
    async def set_auto_parallel(
        room_id: str,
        payload: AutoParallelUpdate,
        request: Request,
        _owner: Annotated[str, Depends(require_owner)],
    ):
        return await request.app.state.service.set_auto_parallel("owner", room_id, payload.enabled)

    @app.get("/api/rooms/{room_id}/protocol-gate")
    async def get_protocol_gate(room_id: str, request: Request, role: Annotated[str, Depends(get_role)]):
        return request.app.state.service.get_protocol_gate(role, room_id)

    @app.post("/api/rooms/{room_id}/start")
    async def start_room(room_id: str, request: Request, _owner: Annotated[str, Depends(require_owner)], body: StartRequest | None = None):
        starter = body.starter if body is not None else None
        return await request.app.state.service.start_room("owner", room_id, starter=starter)

    @app.post("/api/rooms/{room_id}/pause")
    async def pause_room(room_id: str, request: Request, _owner: Annotated[str, Depends(require_owner)], body: PauseRequest | None = None):
        reason = body.reason if body is not None else None
        return await request.app.state.service.pause_room("owner", room_id, reason=reason)

    @app.post("/api/rooms/{room_id}/stop")
    async def stop_room(room_id: str, request: Request, _owner: Annotated[str, Depends(require_owner)], body: StopRequest | None = None):
        reason = body.reason if body is not None else None
        return await request.app.state.service.stop_room("owner", room_id, reason=reason)

    @app.post("/api/rooms/{room_id}/extend")
    async def extend_room(room_id: str, request: Request, _owner: Annotated[str, Depends(require_owner)], payload: ExtendRequest):
        return await request.app.state.service.extend_room("owner", room_id, payload.add_turns, auto_resume=payload.auto_resume)

    @app.post("/api/rooms/{room_id}/new-stage")
    async def start_new_stage(room_id: str, request: Request, _owner: Annotated[str, Depends(require_owner)], payload: NewStageRequest):
        return await request.app.state.service.start_new_stage(
            "owner",
            room_id,
            add_turns=payload.add_turns,
            stop_criteria=payload.stop_criteria,
            starter=payload.starter,
            auto_resume=payload.auto_resume,
        )

    @app.get("/api/rooms/{room_id}/stages")
    async def list_stages(room_id: str, request: Request, role: Annotated[str, Depends(get_role)]):
        return {"stages": request.app.state.service.list_stages(role, room_id)}

    @app.put("/api/rooms/{room_id}/permission-mode")
    async def update_permission_mode(
        room_id: str,
        request: Request,
        payload: PermissionModeUpdate,
        _owner: Annotated[str, Depends(require_owner)],
    ):
        return await request.app.state.service.update_permission_mode(
            "owner",
            room_id,
            payload.permission_mode,
            confirm_full_rw=payload.confirm_full_rw,
            write_scope=payload.write_scope,
        )

    @app.delete("/api/rooms/{room_id}")
    async def delete_room(
        room_id: str,
        request: Request,
        _owner: Annotated[str, Depends(require_owner)],
        force: bool = Query(default=False),
        delete_summary: bool = Query(default=False),
        delete_workspace: bool = Query(default=False),
    ):
        return await request.app.state.service.delete_room(
            "owner", room_id, force=force, delete_summary=delete_summary, delete_workspace=delete_workspace
        )

    @app.get("/api/archives/workspaces")
    async def list_archived_workspaces(request: Request, role: Annotated[str, Depends(get_role)]):
        return request.app.state.service.list_archived_workspaces(role)

    @app.post("/api/archives/workspaces/{room_id}/archive")
    async def archive_retained_workspace(
        room_id: str,
        request: Request,
        _owner: Annotated[str, Depends(require_owner)],
    ):
        return request.app.state.service.archive_retained_workspace("owner", room_id)

    @app.delete("/api/archives/workspaces/{archive_id}")
    async def delete_archived_workspace(
        archive_id: str,
        request: Request,
        _owner: Annotated[str, Depends(require_owner)],
        confirm: bool = Query(default=False),
    ):
        return request.app.state.service.delete_archived_workspace("owner", archive_id, confirm=confirm)

    @app.get("/api/rooms/{room_id}/approvals")
    async def list_approvals(room_id: str, request: Request, role: Annotated[str, Depends(get_role)]):
        return request.app.state.service.get_approvals_payload(role, room_id)

    @app.post("/api/rooms/{room_id}/approvals")
    async def create_approval(room_id: str, request: Request, payload: ApprovalCreate, _owner: Annotated[str, Depends(require_owner)]):
        approval = request.app.state.service.create_approval("owner", room_id, payload.scope, ttl_sec=payload.ttl_sec)
        return {"approval": approval}

    @app.post("/api/rooms/{room_id}/approvals/{approval_id}/revoke")
    async def revoke_approval(room_id: str, approval_id: str, request: Request, _owner: Annotated[str, Depends(require_owner)]):
        approval = request.app.state.service.revoke_approval("owner", room_id, approval_id)
        return {"approval": approval}

    @app.put("/api/rooms/{room_id}/write-scope")
    async def update_write_scope(room_id: str, request: Request, payload: WriteScopeUpdate, _owner: Annotated[str, Depends(require_owner)]):
        return await request.app.state.service.update_write_scope("owner", room_id, payload.write_scope)

    def _origin_allowed(origin: str | None) -> bool:
        if not origin:
            return True  # non-browser clients; bearer token is still mandatory
        try:
            parsed = urlparse(origin)
            return parsed.scheme in ("http", "https") and parsed.hostname in ("127.0.0.1", "localhost")
        except Exception:
            return False

    @app.websocket("/ws/rooms/{room_id}")
    async def ws_room(websocket: WebSocket, room_id: str, token: str | None = Query(default=None)):
        if not _origin_allowed(websocket.headers.get("origin")):
            await websocket.close(code=1008)
            return
        role = websocket.app.state.tokens.authenticate(token)
        if role is None:
            await websocket.close(code=4401)
            return
        service: HubService = websocket.app.state.service
        try:
            snapshot = service.get_room(role, room_id)
            page = service.list_messages_page(role, room_id, limit=DEFAULT_MESSAGE_WINDOW)
        except HubError:
            await websocket.close(code=4404)
            return
        bus: EventBus = websocket.app.state.events
        await websocket.accept()
        bus.register(room_id, websocket)
        try:
            await websocket.send_json({
                "event": "room_snapshot",
                "room": snapshot["room"],
                "messages": page["messages"],
                "latest_report": snapshot["latest_report"],
                "mode": page["mode"],
                "has_more": page["has_more"],
                "oldest_seq": page["oldest_seq"],
                "latest_seq": page["latest_seq"],
                "room_latest_seq": page["room_latest_seq"],
                "signals": page["signals"],
            })
            while True:
                await websocket.receive_text()
        except WebSocketDisconnect:
            pass
        finally:
            bus.unregister(room_id, websocket)

    return app


app = create_app()
