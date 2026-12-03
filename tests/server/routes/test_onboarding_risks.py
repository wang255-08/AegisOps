"""The first-run module must not acquire authority to configure providers."""

from pathlib import Path
import ast


def test_first_run_routes_do_not_import_provisioning_or_network_helpers():
    route = Path(__file__).resolve().parents[3] / "aegisops/server/routes/onboarding.py"
    modules = set()
    provider_imports = set()
    for node in ast.walk(ast.parse(route.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            modules.update(alias.name for alias in node.names)
        if isinstance(node, ast.ImportFrom):
            modules.add(node.module or "")
            if node.module == "aegisops.server.routes.provider":
                provider_imports.update(alias.name for alias in node.names)
    assert provider_imports <= {"_get_inline_provider_api_key"}
    assert not any(module.startswith(("aegisops.mcp", "aegisops.server.routes.mcp", "aegisops.config.config_writer", "httpx", "requests")) for module in modules)
