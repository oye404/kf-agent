"""认证接口：登录、登出、个人资料，以及企业微信 / OIDC 单点登录入口。

关于单点登录的诚实原则：没有配置企业凭据时，接口如实返回"未配置"，
而不是伪造一个登录成功的响应。伪造会让问题在更晚、更贵的地方暴露——
运维以为配好了、用户以为登录了，直到真正需要身份时才一起崩。

同样地，即使配置齐了，真正拿 code 去换用户信息需要访问外网，
这里也如实说明"需要网络访问"，而不是假装成功。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Header, Request
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from kf_agent.auth import AuthService
from kf_agent.infra.db import get_db
from kf_agent.schemas.common import ErrorCode, JsonResult

router = APIRouter()


class LoginRequest(BaseModel):
    username: str
    password: str


class ProfileUpdateRequest(BaseModel):
    nickname: str | None = None
    email: str | None = None
    avatar: str | None = None


def extract_token(authorization: str | None = Header(None)) -> str | None:
    """从 ``Authorization`` 头里取 Bearer 令牌，格式不符返回 None。"""
    if not authorization:
        return None
    parts = authorization.split()
    if len(parts) == 2 and parts[0].lower() == "bearer":
        return parts[1]
    return None


# 登录暴力破解防护：同一「IP + 用户名」在窗口内连续失败超过阈值即拒绝。
# 计数走共享限流器：Redis 正常时全局一致，Redis 故障时降级为进程内计数——
# 曾经是"静默放行"，等于 Redis 一挂暴力破解防护就整体失效，已修正。
_LOGIN_MAX_FAILURES = 5
_LOGIN_LOCK_SECONDS = 15 * 60


def _login_fail_key(username: str, ip: str) -> str:
    return f"login:fail:{ip}:{username}"


async def _login_failures(username: str, ip: str) -> int:
    from kf_agent.infra.rate_limit import read_window

    return await read_window(_login_fail_key(username, ip), _LOGIN_LOCK_SECONDS)


async def _record_login_failure(username: str, ip: str) -> None:
    from kf_agent.infra.rate_limit import incr_window

    await incr_window(_login_fail_key(username, ip), _LOGIN_LOCK_SECONDS)


@router.post("/login", response_model=JsonResult)
async def login(
    req: LoginRequest,
    request: Request,
    session: AsyncSession = Depends(get_db),
) -> JsonResult:
    """密码登录，返回符合前端约定的会话结构。

    IP 与 User-Agent 会记进凭证日志：登录失败记录是识别撞库与暴力破解的唯一线索，
    缺了来源信息就没法做后续的封禁与告警。
    """
    ip = _client_ip(request)
    if await _login_failures(req.username, ip) >= _LOGIN_MAX_FAILURES:
        return JsonResult(
            success=False,
            errorCode=ErrorCode.RATE_LIMITED,
            message="Too many failed attempts, please try again later",
        )
    service = AuthService(session)
    auth_session = await service.login(
        req.username,
        req.password,
        ip=ip,
        user_agent=request.headers.get("user-agent", ""),
    )
    if not auth_session:
        await _record_login_failure(req.username, ip)
        # 刻意不区分"用户不存在"和"密码错误"：区分开等于给撞库者一个用户名枚举接口。
        return JsonResult(
            success=False,
            errorCode=ErrorCode.AUTH_INVALID_ACCOUNT,
            message="Invalid username or password",
        )
    return JsonResult(data=auth_session)


@router.get("/profile", response_model=JsonResult)
async def profile(
    token: str | None = Depends(extract_token),
    session: AsyncSession = Depends(get_db),
) -> JsonResult:
    """按令牌取当前用户资料。

    走 ``get_session_by_token`` 而不是只解码令牌：它会额外校验服务端会话是否仍有效，
    这样被吊销或登出的令牌在这里会立刻失效。
    """
    if not token:
        return JsonResult(
            success=False, errorCode=ErrorCode.AUTH_UNAUTHORIZED, message="Not authenticated"
        )
    service = AuthService(session)
    auth_session = await service.get_session_by_token(token)
    if not auth_session:
        return JsonResult(
            success=False, errorCode=ErrorCode.AUTH_INVALID_TOKEN, message="Invalid or expired token"
        )
    return JsonResult(data=auth_session)


@router.post("/profile/update", response_model=JsonResult)
async def update_profile(
    req: ProfileUpdateRequest,
    token: str | None = Depends(extract_token),
    session: AsyncSession = Depends(get_db),
) -> JsonResult:
    """更新当前用户的资料字段。

    只写"传了值"的字段：``None`` 表示本次不改，而不是"把这一项清空"。
    这个语义很重要——前端表单如果只提交昵称，邮箱不该被顺手清掉。
    """
    from kf_agent.auth import decode_access_token
    from kf_agent.models.user import User

    if not token:
        return JsonResult(
            success=False, errorCode=ErrorCode.AUTH_UNAUTHORIZED, message="Not authenticated"
        )
    payload = decode_access_token(token)
    if not payload:
        return JsonResult(
            success=False, errorCode=ErrorCode.AUTH_INVALID_TOKEN, message="Invalid token"
        )
    result = await session.execute(select(User).where(User.id == payload["user_id"]))
    user = result.scalar_one_or_none()
    if not user:
        return JsonResult(
            success=False, errorCode=ErrorCode.AUTH_INVALID_ACCOUNT, message="User not found"
        )
    if req.nickname is not None:
        user.nickname = req.nickname
    if req.email is not None:
        user.email = req.email
    if req.avatar is not None:
        user.avatar = req.avatar
    await session.flush()
    # 返回更新后的完整会话，前端可以直接替换本地缓存，不必再发一次 /profile。
    service = AuthService(session)
    auth_session = await service.get_session_by_token(token)
    return JsonResult(data=auth_session)


@router.post("/logout", response_model=JsonResult)
async def logout(
    token: str | None = Depends(extract_token),
    session: AsyncSession = Depends(get_db),
) -> JsonResult:
    """登出：吊销服务端会话，使令牌立即失效。

    这一步是 JWT 方案能支持"立刻退出"的关键。只清客户端缓存是不够的——
    令牌被拷走之后，在自然过期前仍然能用。
    """
    from kf_agent.auth import decode_access_token

    revoked = False
    payload = decode_access_token(token) if token else None
    sid = str((payload or {}).get("sid") or "")
    if sid:
        revoked = await AuthService(session).logout(sid)
    # 即使没吊销任何会话，也返回成功：登出是幂等操作，前端不该因此报错。
    return JsonResult(data={"success": True, "revoked": revoked})


def _client_ip(request: Request) -> str:
    """解析客户端真实 IP。

    委托给受信代理感知的解析器（``middleware/client_ip.py``）：
    配置了 ``KF_AGENT_TRUSTED_PROXIES`` 才信任 ``X-Forwarded-For``，
    否则取 socket 对端——曾经无条件取 XFF 第一段，客户端改个头就能
    重置自己的登录失败计数，暴力破解防护形同虚设。
    """
    from kf_agent.middleware.client_ip import client_ip_from_request

    return client_ip_from_request(request)


@router.post("/wxwork_exchange", response_model=JsonResult)
async def wxwork_exchange(code: str = "", state: str = "") -> JsonResult:
    """企业微信单点登录换取。

    真实部署需要把 ``code`` 拿去换企业微信用户 id，再映射到本地账号。
    没有企业凭据时，这里明确报告"未配置"，而不是假装登录成功。
    """
    from kf_agent.config import settings

    if not settings.wxwork_corp_id or not settings.wxwork_secret:
        return JsonResult(
            success=False,
            errorCode=ErrorCode.AUTH_UNAUTHORIZED,
            message="WeCom SSO not configured (set KF_AGENT_WXWORK_CORP_ID/SECRET)",
            data={"configured": False},
        )
    if not code:
        return JsonResult(success=False, errorCode=ErrorCode.INVALID_PARAM, message="code required")
    return JsonResult(
        success=False,
        errorCode=ErrorCode.AUTH_UNAUTHORIZED,
        message="WeCom code exchange requires network access to qyapi.weixin.qq.com",
        data={"configured": True, "state": state},
    )


@router.post("/oidc_exchange", response_model=JsonResult)
async def oidc_exchange(code: str = "", state: str = "") -> JsonResult:
    """OIDC 授权码换取，遵循与企业微信相同的"不假装成功"原则。"""
    from kf_agent.config import settings

    if not settings.oidc_issuer or not settings.oidc_client_id:
        return JsonResult(
            success=False,
            errorCode=ErrorCode.AUTH_UNAUTHORIZED,
            message="OIDC not configured (set KF_AGENT_OIDC_ISSUER/CLIENT_ID)",
            data={"configured": False},
        )
    if not code:
        return JsonResult(success=False, errorCode=ErrorCode.INVALID_PARAM, message="code required")
    return JsonResult(
        success=False,
        errorCode=ErrorCode.AUTH_UNAUTHORIZED,
        message="OIDC token exchange requires access to the configured issuer",
        data={"configured": True, "state": state},
    )


@router.get("/wxwork_login", response_model=None)
async def wxwork_login(redirect: str = "/"):
    """把浏览器重定向到企业微信授权页。

    未配置时不报 500，而是跳回登录页并带上错误标记——
    用户看到的应该是"单点登录不可用，请用密码登录"，而不是一个白屏。
    """
    from fastapi.responses import RedirectResponse

    from kf_agent.config import settings

    if not settings.wxwork_corp_id or not settings.wxwork_redirect_uri:
        return RedirectResponse(f"/login?sso_error=wxwork_not_configured&next={redirect}")
    url = (
        "https://open.weixin.qq.com/connect/oauth2/authorize"
        f"?appid={settings.wxwork_corp_id}"
        f"&redirect_uri={settings.wxwork_redirect_uri}"
        "&response_type=code&scope=snsapi_base"
        f"&state={redirect}#wechat_redirect"
    )
    return RedirectResponse(url)


@router.get("/wxwork_qr_login", response_model=None)
async def wxwork_qr_login(redirect: str = "/"):
    """扫码登录入口（同一个授权体系，走二维码登录变体）。"""
    from fastapi.responses import RedirectResponse

    from kf_agent.config import settings

    if not settings.wxwork_corp_id or not settings.wxwork_redirect_uri:
        return RedirectResponse(f"/login?sso_error=wxwork_not_configured&next={redirect}")
    url = (
        "https://login.work.weixin.qq.com/wwlogin/sso/login"
        f"?login_type=CorpApp&appid={settings.wxwork_corp_id}"
        f"&agentid={settings.wxwork_agent_id or ''}"
        f"&redirect_uri={settings.wxwork_redirect_uri}"
        f"&state={redirect}"
    )
    return RedirectResponse(url)


@router.get("/wxwork_callback", response_model=None)
async def wxwork_callback(code: str = "", state: str = "/") -> JsonResult:
    """OAuth 回调：把授权码转交给换取接口处理。"""
    return await wxwork_exchange(code=code, state=state)


@router.get("/oidc_login", response_model=None)
async def oidc_login(redirect: str = "/"):
    """重定向到 OIDC 提供方的授权端点。"""
    from urllib.parse import urlencode

    from fastapi.responses import RedirectResponse

    from kf_agent.config import settings

    if not settings.oidc_issuer or not settings.oidc_client_id:
        return RedirectResponse(f"/login?sso_error=oidc_not_configured&next={redirect}")
    query = urlencode(
        {
            "client_id": settings.oidc_client_id,
            "response_type": "code",
            "scope": "openid profile email",
            "redirect_uri": settings.oidc_redirect_uri or "",
            "state": redirect,
        }
    )
    return RedirectResponse(f"{settings.oidc_issuer.rstrip('/')}/authorize?{query}")


@router.get("/oidc_callback", response_model=None)
@router.get("/callback/custom", response_model=None)
async def oidc_callback(code: str = "", state: str = "/") -> JsonResult:
    """OIDC 回调。挂两个路径是因为不同部署环境配置的回调地址不一致，
    两个都注册可以免去改配置才能登录的麻烦。
    """
    return await oidc_exchange(code=code, state=state)


@router.post("/profile/avatar/upload", response_model=JsonResult)
async def upload_avatar() -> JsonResult:
    """头像上传。当前为占位实现，开发环境统一返回默认头像。"""
    return JsonResult(data={"assetId": "dev-avatar", "url": "/avatars/default.png"})
