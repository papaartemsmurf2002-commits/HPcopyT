from __future__ import annotations

import asyncio
import json
import os
import time
from decimal import Decimal
from typing import Optional

import typer

from .config import load_config
from .models import to_jsonable
from .ops import readiness_snapshot
from .service import CopyTraderService


app = typer.Typer(help="Hyperliquid copy-trader operator CLI.")


def _load_env() -> None:
    try:
        from dotenv import load_dotenv
    except Exception:
        return
    load_dotenv()


def _print_json(payload: object) -> None:
    typer.echo(json.dumps(to_jsonable(payload), indent=2, sort_keys=True))


@app.command()
def preflight(mode: Optional[str] = typer.Option(None, help="Override mode for this check.")) -> None:
    _load_env()
    config = load_config(mode)
    service = CopyTraderService(config)
    _print_json(service.preflight())


@app.command()
def verify(mode: Optional[str] = typer.Option(None, help="Override mode for this verification.")) -> None:
    _load_env()
    config = load_config(mode)
    service = CopyTraderService(config)
    preflight_report = service.preflight()
    dashboard = service.dashboard(security_cached=False)
    payload = {
        "mode": config.mode.value,
        "preflight": preflight_report,
        "readiness": readiness_snapshot(dashboard),
        "security": dashboard["security"],
        "kill_switch_active": dashboard["ops"]["kill_switch_active"],
        "kill_switch_path": dashboard["ops"]["kill_switch_path"],
        "pending_intent_count": dashboard["ops"]["pending_intent_count"],
        "runtime": dashboard["runtime"],
        "ops": dashboard["ops"],
        "journals": {
            "source_events": service.store.count("source_events"),
            "desired_states": service.store.count("desired_states"),
            "follower_intents": service.store.count("follower_intents"),
            "execution_reports": service.store.count("execution_reports"),
            "safe_mode_transitions": service.store.count("safe_mode_transitions"),
        },
    }
    _print_json(payload)


@app.command()
def readiness(mode: Optional[str] = typer.Option(None, help="Override mode for this readiness check.")) -> None:
    _load_env()
    service = CopyTraderService(load_config(mode))
    _print_json(service.readiness())


@app.command()
def run(
    mode: Optional[str] = typer.Option(None, help="Override mode for this run."),
    once: bool = typer.Option(False, help="Run one reconciliation/planning cycle."),
    interval_s: float = typer.Option(5.0, help="Loop interval when --once is not set."),
) -> None:
    _load_env()
    config = load_config(mode)
    service = CopyTraderService(config)
    while True:
        _print_json(service.run_once())
        if once:
            return
        time.sleep(interval_s)


@app.command("observe-source")
def observe_source(
    mode: Optional[str] = typer.Option(None, help="Override mode for websocket observation."),
    messages: Optional[int] = typer.Option(
        None,
        help="Stop after this many non-heartbeat source websocket messages.",
    ),
) -> None:
    _load_env()
    service = CopyTraderService(load_config(mode))
    _print_json(asyncio.run(service.observe_source_websocket(stop_after_messages=messages)))


@app.command("follow-source")
def follow_source(
    mode: Optional[str] = typer.Option(None, help="Override mode for websocket-triggered following."),
    messages: Optional[int] = typer.Option(
        None,
        help="Stop after this many non-heartbeat source websocket messages.",
    ),
) -> None:
    _load_env()
    service = CopyTraderService(load_config(mode))
    _print_json(asyncio.run(service.follow_source_websocket(stop_after_messages=messages)))


@app.command("backfill-source-fills")
def backfill_source_fills(
    mode: Optional[str] = typer.Option(None, help="Override mode for this source fill/TWAP backfill."),
    start_time_ms: Optional[int] = typer.Option(None, help="Inclusive start time in epoch ms."),
    end_time_ms: Optional[int] = typer.Option(None, help="Inclusive end time in epoch ms."),
) -> None:
    _load_env()
    service = CopyTraderService(load_config(mode))
    _print_json(
        service.backfill_source_fills(
            start_time_ms=start_time_ms,
            end_time_ms=end_time_ms,
        )
    )


@app.command()
def reconcile(mode: Optional[str] = typer.Option(None, help="Override mode for this reconcile.")) -> None:
    _load_env()
    service = CopyTraderService(load_config(mode))
    _print_json(service.manual_reconcile())


@app.command("settle-pending")
def settle_pending(
    mode: Optional[str] = typer.Option(None, help="Override mode for this settlement."),
    limit: int = typer.Option(100, help="Maximum pending intents to inspect."),
) -> None:
    _load_env()
    service = CopyTraderService(load_config(mode))
    _print_json(service.settle_pending_intents(limit=limit))


@app.command("testnet-smoke")
def testnet_smoke(
    coin: str = typer.Option("BTC", help="Symbol to smoke test."),
    size: str = typer.Option("0.0001", help="Minimum base size to use."),
) -> None:
    _load_env()
    service = CopyTraderService(load_config("testnet"))
    _print_json(service.testnet_smoke(coin=coin, size=Decimal(size)))


@app.command("testnet-active-smoke")
def testnet_active_smoke(
    coin: str = typer.Option("BTC", help="Symbol to actively fill and close on testnet."),
    size: str = typer.Option("0.0001", help="Minimum base size to use."),
) -> None:
    _load_env()
    service = CopyTraderService(load_config("testnet"))
    _print_json(service.testnet_active_smoke(coin=coin, size=Decimal(size)))


@app.command()
def serve(mode: Optional[str] = typer.Option(None, help="Override mode for the GUI.")) -> None:
    _load_env()
    if mode:
        os.environ["HLCT_MODE"] = mode
    config = load_config(mode)
    import uvicorn

    uvicorn.run(
        "hyperliquid_copytrader.web.app:create_app",
        host=config.host,
        port=config.port,
        factory=True,
        reload=False,
    )


if __name__ == "__main__":
    app()
