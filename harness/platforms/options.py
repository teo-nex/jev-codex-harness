"""Validated, non-secret routing options shared by the service managers."""

ROUTING_OPTIONS = {"JEV_OMNIROUTE_PORT", "JEV_OMNIROUTE_HOST", "JEV_DISABLE_AUTO_ASTRA"}


def routing_options(env, mode):
    options = {name: str(env[name]) for name in sorted(ROUTING_OPTIONS) if name in env}
    if options.get("JEV_DISABLE_AUTO_ASTRA", "0") not in {"0", "1"}:
        raise ValueError("JEV_DISABLE_AUTO_ASTRA must be 0 or 1")
    if mode != "active" and any(name.startswith("JEV_OMNIROUTE_") for name in options):
        raise ValueError("Gateway options require the active provider ladder")
    if options.get("JEV_OMNIROUTE_HOST", "127.0.0.1") not in ("127.0.0.1", "localhost", "::1"):
        raise ValueError("Gateway must use loopback")
    port = options.get("JEV_OMNIROUTE_PORT", "20128")
    if not port.isascii() or not port.isdecimal() or not 1 <= int(port) <= 65535:
        raise ValueError("Invalid gateway port")
    return options
