from __future__ import annotations

from collections.abc import Callable
from decimal import Decimal, DecimalException
from hmac import compare_digest
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI, Form, HTTPException, Request, status as http_status
from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from ..address_analysis import AddressAnalysisService, valid_address
from ..config import load_config
from ..leaderboard import LeaderboardService
from ..models import Mode, SafeModeReason
from ..service import CopyTraderService


TEMPLATE_DIR = Path(__file__).with_name("templates")
templates = Jinja2Templates(directory=str(TEMPLATE_DIR))


def _origin_matches_request(request: Request, origin: str) -> bool:
    parsed = urlsplit(origin)
    if not parsed.scheme or not parsed.netloc:
        return False
    request_host = request.headers.get("host", request.url.netloc).lower()
    return parsed.scheme.lower() == request.url.scheme.lower() and parsed.netloc.lower() == request_host


def _client_is_local(request: Request) -> bool:
    host = (request.client.host if request.client else "").lower()
    return host in {"127.0.0.1", "::1", "localhost", "testclient"}


def _assert_control_allowed(request: Request, token: str = "") -> None:
    service = request.app.state.service
    configured_token = service.config.ops.gui_token
    origin = request.headers.get("origin")
    referer = request.headers.get("referer")
    if origin and not _origin_matches_request(request, origin):
        raise HTTPException(http_status.HTTP_403_FORBIDDEN, "cross-origin control request blocked")
    if not origin and referer and not _origin_matches_request(request, referer):
        raise HTTPException(http_status.HTTP_403_FORBIDDEN, "cross-origin control request blocked")
    if not origin and not referer and not _client_is_local(request):
        raise HTTPException(http_status.HTTP_403_FORBIDDEN, "control request missing same-origin evidence")
    if configured_token:
        header_token = request.headers.get("x-operator-token", "")
        candidate = token or header_token
        if not compare_digest(candidate, configured_token):
            raise HTTPException(http_status.HTTP_403_FORBIDDEN, "operator token required")


def _control_failure_reason(service: CopyTraderService, exc: Exception) -> SafeModeReason:
    detail = str(exc).lower()
    local_validation = (
        isinstance(exc, (ValueError, DecimalException))
        or "only runs in testnet mode" in detail
        or "missing from testnet mids or metadata" in detail
        or "would exceed max notional cap" in detail
    )
    if local_validation or service.config.mode not in {Mode.TESTNET, Mode.LIVE}:
        return SafeModeReason.CONFIG_INVALID
    return SafeModeReason.AMBIGUOUS_EXCHANGE_RESPONSE


def _run_control(request: Request, control_name: str, action: Callable[[], object]) -> RedirectResponse:
    service = request.app.state.service
    try:
        action()
    except HTTPException:
        raise
    except Exception as exc:
        reason = _control_failure_reason(service, exc)
        detail = f"GUI control {control_name} failed: {exc}"
        if reason == SafeModeReason.AMBIGUOUS_EXCHANGE_RESPONSE:
            service.shield.exchange_error(detail)
        else:
            service.safe_mode.trip(reason, detail)
    service.invalidate_security_audit_cache()
    return RedirectResponse("/", status_code=303)


def create_app() -> FastAPI:
    config = load_config()
    service = CopyTraderService(config)
    app = FastAPI(title="Hyperliquid Copytrader", docs_url=None, redoc_url=None)
    app.state.service = service
    app.state.leaderboard = LeaderboardService(config.leaderboard)
    app.state.address_analysis = AddressAnalysisService(config.address_analytics)

    @app.get("/", response_class=HTMLResponse)
    def index(request: Request) -> HTMLResponse:
        return templates.TemplateResponse(
            request,
            "index.html",
            {
                "dashboard": app.state.service.dashboard(),
                "operator_token": app.state.service.config.ops.gui_token,
            },
        )

    @app.get("/api/status")
    def status(include_recent: bool = True) -> dict:
        return app.state.service.dashboard(include_recent=include_recent)

    @app.get("/api/readiness")
    def readiness() -> dict:
        return app.state.service.readiness()

    @app.get("/api/leaderboard")
    def leaderboard(force_refresh: bool = False) -> dict:
        return app.state.leaderboard.snapshot(force_refresh=force_refresh)

    @app.get("/api/address-analysis")
    def address_analysis(
        address: str,
        force_refresh: bool = False,
        window_days: int | None = None,
    ) -> dict:
        normalized = address.strip().lower()
        if not valid_address(normalized):
            raise HTTPException(422, "invalid address")
        return app.state.address_analysis.analyze(
            normalized,
            force_refresh=force_refresh,
            window_days=window_days,
        )

    @app.get("/metrics", response_class=PlainTextResponse)
    def metrics() -> str:
        return app.state.service.metrics_text()

    @app.post("/controls/pause")
    def pause(
        request: Request,
        reason: str = Form("operator pause"),
        operator_token: str = Form(""),
    ) -> RedirectResponse:
        _assert_control_allowed(request, operator_token)
        return _run_control(request, "pause", lambda: app.state.service.pause(reason))

    @app.post("/controls/resume")
    def resume(
        request: Request,
        detail: str = Form("operator resume"),
        operator_token: str = Form(""),
    ) -> RedirectResponse:
        _assert_control_allowed(request, operator_token)
        return _run_control(request, "resume", lambda: app.state.service.resume(detail))

    @app.post("/controls/reconcile")
    def reconcile(request: Request, operator_token: str = Form("")) -> RedirectResponse:
        _assert_control_allowed(request, operator_token)
        return _run_control(request, "reconcile", app.state.service.manual_reconcile)

    @app.post("/controls/settle-pending")
    def settle_pending(request: Request, operator_token: str = Form("")) -> RedirectResponse:
        _assert_control_allowed(request, operator_token)
        return _run_control(request, "settle-pending", app.state.service.settle_pending_intents)

    @app.post("/controls/run-once")
    def run_once(request: Request, operator_token: str = Form("")) -> RedirectResponse:
        _assert_control_allowed(request, operator_token)
        return _run_control(request, "run-once", app.state.service.run_once)

    @app.post("/controls/testnet-smoke")
    def testnet_smoke(
        request: Request,
        coin: str = Form("BTC"),
        size: str = Form("0.0001"),
        operator_token: str = Form(""),
    ) -> RedirectResponse:
        _assert_control_allowed(request, operator_token)
        return _run_control(
            request,
            "testnet-smoke",
            lambda: app.state.service.testnet_smoke(coin=coin, size=Decimal(size)),
        )

    @app.post("/controls/testnet-active-smoke")
    def testnet_active_smoke(
        request: Request,
        coin: str = Form("BTC"),
        size: str = Form("0.0001"),
        operator_token: str = Form(""),
    ) -> RedirectResponse:
        _assert_control_allowed(request, operator_token)
        return _run_control(
            request,
            "testnet-active-smoke",
            lambda: app.state.service.testnet_active_smoke(coin=coin, size=Decimal(size)),
        )

    return app
