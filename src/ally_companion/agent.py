"""CLI helpers for `ally-companion agent`, `bridge`, `pair-mobile`, and `devices`."""

from __future__ import annotations

import argparse
import json
import socket
import sys
import threading
from pathlib import Path
from typing import TYPE_CHECKING, Any, TextIO

from .config import CompanionConfig, load_config

if TYPE_CHECKING:
    from .api.pairing import PairingSession
    from .api.server import MobileServerState, MobileTLSHTTPServer

DEFAULT_AGENT_PORT = 8766
DEFAULT_BRIDGE_PORT = 8767
DEFAULT_PAIRING_TTL_SECONDS = 120.0


def _report_missing_cryptography(stream: TextIO, exc: ModuleNotFoundError) -> int:
    missing_name = str(getattr(exc, "name", "") or "")
    if not (missing_name.startswith("cryptography") or "cryptography" in str(exc)):
        raise exc
    stream.write(
        "Error: Mobile TLS & Ed25519 companion mode requires the optional 'cryptography' package.\n"
        'Install it with: python -m pip install "cryptography>=42.0"\n'
    )
    stream.flush()
    return 1


def register_mobile_cli_subparsers(subparsers: Any) -> None:
    """Attach `agent`, `bridge`, `pair-mobile`, and `devices` subcommands to an ArgumentParser."""
    agent_p = subparsers.add_parser(
        "agent",
        help="Run opt-in TLS mobile companion listener directly on a Windows handheld (Mode A)",
    )
    agent_p.add_argument("--bind", default="0.0.0.0", help="Bind address (default 0.0.0.0)")
    agent_p.add_argument("--port", type=int, default=DEFAULT_AGENT_PORT)
    agent_p.add_argument("--demo", action="store_true", help="Serve sample handheld data")
    agent_p.add_argument("--pair", action="store_true", help="Open a 120s QR pairing window on startup")
    agent_p.add_argument("--name", default="", help="Friendly device display name")
    agent_p.add_argument("--svg-out", default="", help="Optional output path for pairing card SVG")

    bridge_p = subparsers.add_parser(
        "bridge",
        help="Run opt-in TLS mobile bridge on a pairing PC/Mac proxying over SSH (Mode B)",
    )
    bridge_p.add_argument("--bind", default="0.0.0.0", help="Bind address (default 0.0.0.0)")
    bridge_p.add_argument("--port", type=int, default=DEFAULT_BRIDGE_PORT)
    bridge_p.add_argument("--demo", action="store_true", help="Serve sample bridge data")
    bridge_p.add_argument("--pair", action="store_true", help="Open a 120s QR pairing window on startup")
    bridge_p.add_argument("--name", default="", help="Friendly bridge display name")
    bridge_p.add_argument("--svg-out", default="", help="Optional output path for pairing card SVG")

    pair_p = subparsers.add_parser(
        "pair-mobile",
        help="Generate a 120-second single-use QR pairing URI and fallback code for the mobile app",
    )
    pair_p.add_argument("--role", choices=("handheld", "bridge"), default="handheld")
    pair_p.add_argument("--bind", default="0.0.0.0")
    pair_p.add_argument("--port", type=int, default=None, help="Override advertised port (8766, 8767, or 0 for ephemeral)")
    pair_p.add_argument("--ttl", type=float, default=DEFAULT_PAIRING_TTL_SECONDS)
    pair_p.add_argument("--name", default="", help="Friendly device display name")
    pair_p.add_argument("--svg-out", default="", help="Write inline SVG pairing card to file")
    pair_p.add_argument("--json", action="store_true", help="Output pairing session details as JSON")
    pair_p.add_argument("--serve", action="store_true", help="Run TLS listener until pairing completes")
    pair_p.add_argument("--demo", action="store_true", help="Use preview mode while serving")

    dev_p = subparsers.add_parser(
        "devices",
        help="List or instantly revoke paired mobile phones",
    )
    dev_sub = dev_p.add_subparsers(dest="devices_cmd", required=True)
    d_list = dev_sub.add_parser("list", help="List paired mobile devices")
    d_list.add_argument("--include-revoked", action="store_true")
    d_list.add_argument("--json", action="store_true")

    d_rev = dev_sub.add_parser("revoke", help="Revoke a paired mobile device by client_id")
    d_rev.add_argument("client_id")
    d_rev.add_argument("--json", action="store_true")

    d_rev_all = dev_sub.add_parser("revoke-all", help="Revoke all paired mobile devices immediately")
    d_rev_all.add_argument("--json", action="store_true")


def build_mobile_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="ally-companion-mobile")
    sub = parser.add_subparsers(dest="cmd", required=True)
    register_mobile_cli_subparsers(sub)
    return parser


def _print_pairing_banner(
    session: PairingSession,
    *,
    svg_out: str = "",
    stream: TextIO,
) -> None:
    if svg_out.strip():
        from .api.pairing import render_pairing_card_svg

        svg_path = Path(svg_out.strip()).expanduser()
        svg_path.parent.mkdir(parents=True, exist_ok=True)
        svg_path.write_text(render_pairing_card_svg(session), encoding="utf-8")
    stream.write("================================================================\n")
    stream.write(f"Ally Companion Mobile Pairing ({session.role.upper()})\n")
    stream.write(f"  Device Name   : {session.device_name}\n")
    stream.write(f"  Device ID     : {session.device_id}\n")
    stream.write(f"  SPKI SHA-256  : {session.spki_sha256}\n")
    stream.write(f"  Fallback Code : {session.manual_code} (expires in {int(session.ttl_seconds)}s)\n")
    stream.write(f"  Endpoints     : {', '.join(session.endpoints)}\n")
    stream.write(f"  Pairing URI   : {session.uri}\n")
    if svg_out.strip():
        stream.write(f"  QR Card SVG   : {svg_out.strip()}\n")
    stream.write("================================================================\n")
    stream.flush()


def _serve_loop(
    server: MobileTLSHTTPServer,
    state: MobileServerState,
    *,
    stop_event: threading.Event | None = None,
) -> int:
    watcher_stop = threading.Event()
    if stop_event is not None:

        def _watch_external_stop() -> None:
            while not watcher_stop.is_set():
                if stop_event.is_set() or state.shutdown_event.is_set():
                    server.shutdown()
                    return
                watcher_stop.wait(0.1)

        t = threading.Thread(target=_watch_external_stop, name="ally-mobile-stop-watch", daemon=True)
        t.start()

    try:
        server.serve_forever(poll_interval=0.2)
    except KeyboardInterrupt:
        pass
    finally:
        watcher_stop.set()
        server.server_close()
    return 0


def _run_listener(
    command: str,
    args_or_argv: argparse.Namespace | list[str] | None,
    *,
    port: int,
    bind: str = "0.0.0.0",
    demo: bool = False,
    pair: bool = False,
    name: str = "",
    svg_out: str = "",
    cfg: CompanionConfig | None = None,
    tls_dir: Path | None = None,
    devices_path: Path | None = None,
    stop_event: threading.Event | None = None,
    out: TextIO | None = None,
) -> int:
    """Start the TLS listener for the `agent` or `bridge` command."""
    role, title = ("handheld", "Mobile Agent") if command == "agent" else ("bridge", "Mobile PC Bridge")
    stream = out if out is not None else sys.stdout
    if isinstance(args_or_argv, list):
        parsed = build_mobile_arg_parser().parse_args([command, *args_or_argv])
        args_or_argv = parsed
    if isinstance(args_or_argv, argparse.Namespace):
        bind = getattr(args_or_argv, "bind", bind)
        port = int(getattr(args_or_argv, "port", port))
        demo = bool(getattr(args_or_argv, "demo", demo))
        pair = bool(getattr(args_or_argv, "pair", pair))
        name = str(getattr(args_or_argv, "name", name) or "")
        svg_out = str(getattr(args_or_argv, "svg_out", svg_out) or "")

    active_cfg = cfg if cfg is not None else load_config()
    host_override = getattr(args_or_argv, "host", "") if isinstance(args_or_argv, argparse.Namespace) else ""
    if host_override:
        active_cfg.host = str(host_override)
        if role == "bridge":
            active_cfg.mode = "remote_ssh"

    try:
        from .api.server import create_mobile_server
    except ModuleNotFoundError as exc:
        return _report_missing_cryptography(stream, exc)

    server, state = create_mobile_server(
        role=role,
        bind_host=bind,
        port=port,
        demo=demo,
        cfg=active_cfg,
        device_name=name,
        tls_dir=tls_dir,
        devices_path=devices_path,
    )
    endpoints = state.advertised_endpoints()
    stream.write(
        f"Ally Companion {title} listening on {', '.join(endpoints)} "
        f"(SPKI: {state.tls_identity.spki_sha256_b64url})\n"
    )
    stream.flush()
    if pair or demo:
        session = state.pairing_manager.start_pairing(
            spki_sha256_b64url=state.tls_identity.spki_sha256_b64url,
            endpoints=endpoints,
        )
        _print_pairing_banner(session, svg_out=svg_out, stream=stream)
    return _serve_loop(server, state, stop_event=stop_event)


def run_agent_cli(args_or_argv: argparse.Namespace | list[str] | None = None, **options: Any) -> int:
    """Start Mode A (`role='handheld'`) TLS listener on port 8766."""
    return _run_listener("agent", args_or_argv, **{"port": DEFAULT_AGENT_PORT, **options})


def run_bridge_cli(args_or_argv: argparse.Namespace | list[str] | None = None, **options: Any) -> int:
    """Start Mode B (`role='bridge'`) TLS listener on port 8767."""
    return _run_listener("bridge", args_or_argv, **{"port": DEFAULT_BRIDGE_PORT, **options})


def run_pair_mobile_cli(
    args_or_argv: argparse.Namespace | list[str] | None = None,
    *,
    role: str = "handheld",
    bind: str = "0.0.0.0",
    port: int | None = None,
    ttl: float = DEFAULT_PAIRING_TTL_SECONDS,
    name: str = "",
    svg_out: str = "",
    as_json: bool = False,
    serve: bool = False,
    demo: bool = False,
    cfg: CompanionConfig | None = None,
    tls_dir: Path | None = None,
    devices_path: Path | None = None,
    stop_event: threading.Event | None = None,
    out: TextIO | None = None,
) -> int:
    """Create a 120-second QR pairing session (and optionally serve until paired)."""
    stream = out if out is not None else sys.stdout
    if isinstance(args_or_argv, list):
        parsed = build_mobile_arg_parser().parse_args(["pair-mobile", *args_or_argv])
        args_or_argv = parsed
    if isinstance(args_or_argv, argparse.Namespace):
        role = str(getattr(args_or_argv, "role", role) or "handheld")
        bind = str(getattr(args_or_argv, "bind", bind) or "0.0.0.0")
        raw_port = getattr(args_or_argv, "port", port)
        port = int(raw_port) if raw_port is not None else None
        ttl = float(getattr(args_or_argv, "ttl", ttl))
        name = str(getattr(args_or_argv, "name", name) or "")
        svg_out = str(getattr(args_or_argv, "svg_out", svg_out) or "")
        as_json = bool(getattr(args_or_argv, "json", as_json))
        serve = bool(getattr(args_or_argv, "serve", serve))
        demo = bool(getattr(args_or_argv, "demo", demo))

    active_cfg = cfg if cfg is not None else load_config()
    host_override = (
        getattr(args_or_argv, "host", "")
        if isinstance(args_or_argv, argparse.Namespace)
        else ""
    )
    if host_override:
        active_cfg.host = str(host_override)
    if role == "bridge":
        active_cfg.mode = "remote_ssh"

    default_role_port = DEFAULT_AGENT_PORT if role == "handheld" else DEFAULT_BRIDGE_PORT
    eff_port = (
        int(port)
        if (port is not None and (port > 0 or serve))
        else default_role_port
    )
    eff_name = name.strip() or (socket.gethostname() if not demo else "Ally Companion Preview")

    try:
        from .api.pairing import PairingManager, render_pairing_card_svg
        from .api.server import create_mobile_server, detect_advertised_hosts
        from .api.tls import ensure_tls_identity
    except ModuleNotFoundError as exc:
        return _report_missing_cryptography(stream, exc)

    if serve:
        server, state = create_mobile_server(
            role=role,
            bind_host=bind,
            port=eff_port,
            demo=demo,
            cfg=active_cfg,
            device_name=eff_name,
            tls_dir=tls_dir,
            devices_path=devices_path,
        )
        session = state.pairing_manager.start_pairing(
            spki_sha256_b64url=state.tls_identity.spki_sha256_b64url,
            endpoints=state.advertised_endpoints(),
            ttl_seconds=ttl,
        )
        if as_json:
            stream.write(
                json.dumps(
                    {
                        "device_id": session.device_id,
                        "device_name": session.device_name,
                        "role": session.role,
                        "spki_sha256": session.spki_sha256,
                        "manual_code": session.manual_code,
                        "uri": session.uri,
                        "endpoints": session.endpoints,
                        "ttl_seconds": session.ttl_seconds,
                    },
                    indent=2,
                )
                + "\n"
            )
            stream.flush()
        else:
            _print_pairing_banner(session, svg_out=svg_out, stream=stream)
        return _serve_loop(server, state, stop_event=stop_event)

    adv_hosts = detect_advertised_hosts(bind)
    tls_id = ensure_tls_identity(
        tls_dir=tls_dir,
        common_name=f"Ally Companion ({role})",
        extra_hosts=adv_hosts,
    )
    endpoints = []
    for h in adv_hosts:
        host_fmt = f"[{h}]" if ":" in h and not h.startswith("[") else h
        endpoints.append(f"https://{host_fmt}:{eff_port}")
    pm = PairingManager(devices_path=devices_path, device_name=eff_name, role=role)
    session = pm.start_pairing(
        spki_sha256_b64url=tls_id.spki_sha256_b64url,
        endpoints=endpoints,
        ttl_seconds=ttl,
    )
    if svg_out.strip():
        svg_p = Path(svg_out.strip()).expanduser()
        svg_p.parent.mkdir(parents=True, exist_ok=True)
        svg_p.write_text(render_pairing_card_svg(session), encoding="utf-8")

    if as_json:
        stream.write(
            json.dumps(
                {
                    "device_id": session.device_id,
                    "device_name": session.device_name,
                    "role": session.role,
                    "spki_sha256": session.spki_sha256,
                    "manual_code": session.manual_code,
                    "pairing_token": session.pairing_token,
                    "uri": session.uri,
                    "endpoints": session.endpoints,
                    "ttl_seconds": session.ttl_seconds,
                    "svg_path": svg_out.strip(),
                },
                indent=2,
            )
            + "\n"
        )
        stream.flush()
    else:
        _print_pairing_banner(session, svg_out=svg_out, stream=stream)
    return 0


def run_devices_cli(
    args_or_argv: argparse.Namespace | list[str] | None = None,
    *,
    action: str = "list",
    client_id: str = "",
    include_revoked: bool = False,
    as_json: bool = False,
    devices_path: Path | None = None,
    out: TextIO | None = None,
) -> int:
    """List, revoke, or revoke-all paired mobile devices in paired_devices.json."""
    stream = out if out is not None else sys.stdout
    if isinstance(args_or_argv, list):
        parsed = build_mobile_arg_parser().parse_args(["devices", *args_or_argv])
        args_or_argv = parsed
    if isinstance(args_or_argv, argparse.Namespace):
        action = str(getattr(args_or_argv, "devices_cmd", action) or "list")
        client_id = str(getattr(args_or_argv, "client_id", client_id) or "")
        include_revoked = bool(getattr(args_or_argv, "include_revoked", include_revoked))
        as_json = bool(getattr(args_or_argv, "json", as_json))

    from .api.pairing import PairingManager

    pm = PairingManager(devices_path=devices_path)

    if action == "list":
        devices = pm.list_devices(include_revoked=include_revoked)
        if as_json:
            stream.write(json.dumps({"ok": True, "devices": devices}, indent=2) + "\n")
        elif not devices:
            stream.write("No paired mobile devices.\n")
        else:
            for d in devices:
                state_lbl = "REVOKED" if d.get("revoked") else "ACTIVE"
                stream.write(
                    f"{d['client_id']}  [{state_lbl}]  {d['client_name']} ({d['platform']})  "
                    f"paired={d['paired_at']}\n"
                )
        stream.flush()
        return 0

    if action == "revoke":
        target = client_id.strip()
        if not target:
            stream.write("Error: client_id is required for revoke.\n")
            stream.flush()
            return 1
        existed = pm.get_device(target) is not None
        revoked = pm.revoke_device(target)
        if as_json:
            stream.write(
                json.dumps(
                    {"ok": existed, "client_id": target, "newly_revoked": revoked},
                    indent=2,
                )
                + "\n"
            )
            stream.flush()
            return 0 if existed else 1
        if not existed:
            stream.write(f"Unknown mobile device client_id: {target}\n")
            stream.flush()
            return 1
        stream.write(f"Revoked mobile device: {target}\n")
        stream.flush()
        return 0

    if action == "revoke-all":
        count = pm.revoke_all()
        if as_json:
            stream.write(json.dumps({"ok": True, "revoked_count": count}, indent=2) + "\n")
        else:
            stream.write(f"Revoked {count} paired mobile device(s).\n")
        stream.flush()
        return 0

    stream.write(f"Unsupported devices action: {action}\n")
    stream.flush()
    return 1
