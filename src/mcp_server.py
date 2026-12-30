import inspect
import os
from contextvars import ContextVar
from typing import Any, Optional

from dotenv import load_dotenv

load_dotenv()

import jwt  # noqa: E402
from mcp.server.mcpserver import MCPServer  # noqa: E402
from mcp.server.transport_security import TransportSecuritySettings  # noqa: E402
from starlette.requests import Request  # noqa: E402
from starlette.responses import JSONResponse  # noqa: E402

from chatbot.database import sessionMaker  # noqa: E402
from chatbot.llm_model import tools as LANGCHAIN_TOOLS  # noqa: E402
from chatbot.model import User  # noqa: E402

# DNS-rebinding protection (MCP SDK TransportSecurityMiddleware, on by default
# for localhost): rejects Host headers not in `allowed_hosts` with 421 and
# Origin headers not in `allowed_origins` with 403. The SDK only supports
# exact hosts plus a `:*` port wildcard (no `*.domain` matching), so the
# Render hostname is listed explicitly. Extra hosts can be added at deploy
# time via MCP_ALLOWED_HOSTS (comma-separated, entries may end in :*).
_DEFAULT_ALLOWED_HOSTS = [
    "holkar.srijangupta.site",
    "holkar.srijangupta.site:*",
    "chatbot-b94m.onrender.com",
    "chatbot-b94m.onrender.com:*",
    "localhost",
    "localhost:*",
    "127.0.0.1",
    "127.0.0.1:*",
]
_extra_hosts = [h.strip() for h in os.getenv("MCP_ALLOWED_HOSTS", "").split(",") if h.strip()]
ALLOWED_HOSTS = list(dict.fromkeys(_DEFAULT_ALLOWED_HOSTS + _extra_hosts))


def _origins_for_hosts(hosts: list[str]) -> list[str]:
    origins = {
        "http://localhost:*",
        "http://127.0.0.1:*",
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        "https://holkar.srijangupta.site",
        "https://chatbot-b94m.onrender.com",
    }
    for host in hosts:
        bare = host[:-2] if host.endswith(":*") else host
        if bare and "*" not in bare:
            origins.add(f"https://{bare}")
            origins.add(f"http://{bare}")
    return sorted(origins)


TRANSPORT_SECURITY = TransportSecuritySettings(
    enable_dns_rebinding_protection=True,
    validate_host=True,
    validate_origin=True,
    allowed_hosts=ALLOWED_HOSTS,
    allowed_origins=_origins_for_hosts(ALLOWED_HOSTS),
)

SECRET_KEY = os.getenv("JWT_SECRET_KEY") or os.getenv("SECRET_KEY")
ALGORITHM = "HS256"

current_user_id: ContextVar[Optional[str]] = ContextVar("current_user_id", default=None)


def _authenticate(authorization: Optional[str], cookie_token: Optional[str]) -> Optional[str]:
    """Return the authenticated username, or None if invalid."""
    if not SECRET_KEY:
        raise RuntimeError("JWT_SECRET_KEY must be set to authenticate MCP requests")

    bearer = (
        authorization[7:].strip()
        if authorization and authorization.lower().startswith("bearer ")
        else None
    )
    token = bearer or cookie_token
    if not token:
        return None

    try:
        username = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM]).get("sub")
    except jwt.PyJWTError:
        return None
    if not username:
        return None

    with sessionMaker() as db:
        return username if db.query(User.id).filter(User.username == username).first() else None


class MCPAuthMiddleware:
    """ASGI middleware that authenticates requests and sets `current_user_id`."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        if not scope.get("path"):
            scope = {**scope, "path": "/"}

        request = Request(scope)
        username = _authenticate(
            request.headers.get("authorization"),
            request.cookies.get("access_token"),
        )
        if username is None:
            await JSONResponse({"detail": "Not Authorized"}, status_code=401)(scope, receive, send)
            return

        token = current_user_id.set(username)
        try:
            await self.app(scope, receive, send)
        finally:
            current_user_id.reset(token)


def _result_to_text(result: Any) -> str:
    """Normalize a LangChain tool result to plain text."""
    if hasattr(result, "content"):
        result = result.content
    elif isinstance(result, tuple):
        result = result[0]
    if isinstance(result, list):
        return "\n".join(
            item.get("text", "") if isinstance(item, dict) else str(item) for item in result
        )
    return str(result)


def _wrap_tool(langchain_tool):
    """Wrap a LangChain tool to hide `config` and inject the authenticated `user_id`."""
    func = langchain_tool.func or getattr(langchain_tool, "coroutine", None)
    if func is None:
        raise TypeError(f"Tool {langchain_tool.name!r} has no callable implementation")

    sig = inspect.signature(func)
    params = [p for name, p in sig.parameters.items() if name != "config"]
    annotations = {p.name: func.__annotations__.get(p.name, Any) for p in params}
    annotations["return"] = str

    def wrapper(**kwargs):
        user_id = current_user_id.get()
        if not user_id:
            raise PermissionError(f"No authenticated user for tool {langchain_tool.name!r}.")
        result = langchain_tool.invoke(kwargs, config={"configurable": {"user_id": user_id}})
        return _result_to_text(result)

    wrapper.__signature__ = sig.replace(parameters=params)  # type: ignore[attr-defined]
    wrapper.__annotations__ = annotations
    wrapper.__name__ = langchain_tool.name
    wrapper.__doc__ = langchain_tool.description or func.__doc__
    return wrapper


mcp = MCPServer("Holkar")
for _tool in LANGCHAIN_TOOLS:
    mcp.add_tool(_wrap_tool(_tool), name=_tool.name, description=_tool.description)

mcp_http_app = MCPAuthMiddleware(
    mcp.streamable_http_app(
        streamable_http_path="/",
        stateless_http=True,
        transport_security=TRANSPORT_SECURITY,
    )
)


if __name__ == "__main__":
    from contextlib import asynccontextmanager
    import uvicorn
    from fastapi import FastAPI

    @asynccontextmanager
    async def _lifespan(_app: FastAPI):
        async with mcp.session_manager.run():
            yield

    standalone_app = FastAPI(lifespan=_lifespan)
    standalone_app.mount("/mcp", mcp_http_app)
    uvicorn.run(standalone_app, host="0.0.0.0", port=int(os.getenv("PORT", "8000")))
